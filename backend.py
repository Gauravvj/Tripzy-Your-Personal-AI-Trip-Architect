import os
import certifi
from dotenv import load_dotenv

load_dotenv()
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

from typing import Any, TypedDict, Annotated
import operator
import re
import time
import uuid
import requests
import asyncio
import json
import psycopg
from psycopg.rows import dict_row
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command, interrupt
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    AIMessage,
    SystemMessage,
)
from langchain_groq import ChatGroq
from tools.flight_tool import search_flights, search_flights_structured


from mcp_client import (
    tavily_mcp_search,
    extract_destination,
    forecast_mcp_search,
    weather_mcp_search,
)


def get_database_url():
    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        raise ValueError(
            "DATABASE_URL is missing. Please add your Render PostgreSQL External Database URL to .env"
        )

    if "sslmode=" not in database_url:
        separator = "&" if "?" in database_url else "?"
        database_url = f"{database_url}{separator}sslmode=require"

    return database_url


GROQ_API_KEY = os.getenv("GROQ_API_KEY")
if not GROQ_API_KEY:
    raise ValueError("GROQ_API_KEY is missing. Please add it to your .env file.")


# =========================
# LLM
# =========================

llm = ChatGroq(
    model="openai/gpt-oss-120b",
    api_key=GROQ_API_KEY,
    reasoning_effort="low",
    max_retries=2,
)


# =========================
# State
# =========================

class TravelState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], operator.add]
    user_query: str

    # Supervisor + guardrail state
    guardrail_allowed: bool
    guardrail_reason: str
    intent_type: str
    requested_flight_count: int | None
    selected_agents: list[str]
    trip_constraints: dict[str, Any]
    supervisor_reasoning: str

    # Original specialist results
    flight_results: str
    hotel_results: str
    weather_results: str
    itinerary: str

    # New budget + HITL state
    budget_results: str
    approval_request: str
    approved: bool
    human_feedback: str
    final_response: str

    llm_calls: int
    token_usage: dict[str, int]


# =========================
# Shared helpers
# =========================
KNOWN_AGENTS = {
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
}

AGENT_ORDER = [
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
]


def _empty_usage() -> dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def _accumulate_usage(
    current: dict[str, int] | None,
    response: Any,
) -> dict[str, int]:
    totals = dict(_empty_usage())
    if current:
        for k in totals:
            totals[k] = int(current.get(k, 0) or 0)

    usage = getattr(response, "usage_metadata", None)
    if not usage:
        meta = getattr(response, "response_metadata", {}) or {}
        usage = meta.get("token_usage") or {}

    if isinstance(usage, dict):
        in_tok = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
        out_tok = usage.get("output_tokens") or usage.get("completion_tokens") or 0
        tot_tok = usage.get("total_tokens") or (int(in_tok) + int(out_tok))
        totals["input_tokens"] += int(in_tok or 0)
        totals["output_tokens"] += int(out_tok or 0)
        totals["total_tokens"] += int(tot_tok or 0)

    return totals


def _finish_reason(response: Any) -> str:
    meta = getattr(response, "response_metadata", {}) or {}
    return str(meta.get("finish_reason") or "").lower()


def _is_token_limit_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    markers = (
        "rate_limit",
        "tokens per minute",
        "tpm",
        "request too large",
        "413",
        "429",
        "context_length",
        "maximum context length",
        "max_tokens",
    )
    return any(m in msg for m in markers)


def _compact_text(value: Any, max_chars: int = 1500) -> str:
    """Convert any state value into a compact, readable string within budget."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)

    # Collapse excessive blank lines while keeping line structure
    lines = [line.rstrip() for line in text.splitlines()]
    compact_lines: list[str] = []
    prev_blank = False
    for line in lines:
        is_blank = not line.strip()
        if is_blank and prev_blank:
            continue
        compact_lines.append(line)
        prev_blank = is_blank

    cleaned = "\n".join(compact_lines).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit("\n", 1)[0] + "\n... [trimmed for token budget]"
    return cleaned


def _looks_truncated(text: str, finish_reason: str = "") -> bool:
    """Detect signs that LLM output stopped mid-thought, mid-table, or mid-section."""
    stripped = (text or "").strip()
    if not stripped:
        return True

    if finish_reason == "length":
        return True

    if stripped.count("```") % 2 != 0:
        return True

    last_line = stripped.splitlines()[-1].strip()
    # Trailing heading with no body after it
    if last_line.startswith("#"):
        return True

    # Incomplete markdown table row (starts with '|' but doesn't end with '|')
    if last_line.startswith("|") and not last_line.endswith("|"):
        return True

    # Trailing incomplete punctuation
    if last_line.endswith((",", ";", "(", "[", "\\")):
        return True

    if last_line.endswith("-") and not last_line.endswith("---"):
        return True

    return False


def _merge_continuation(prefix: str, continuation: str) -> str:
    cont = (continuation or "").lstrip()
    if not cont:
        return prefix

    # Remove overlapping trailing line/phrase if the model repeated boundary text
    prefix_tail = prefix[-300:]
    cont_lines = cont.splitlines()
    if cont_lines and cont_lines[0].strip() and cont_lines[0].strip() in prefix_tail:
        cont = "\n".join(cont_lines[1:]).lstrip()

    if not cont:
        return prefix

    if prefix.endswith((" ", "\n")) or cont.startswith((".", ",", ";", ":", ")", "]", "\n")):
        return prefix + cont
    return prefix + ("\n" if prefix.splitlines()[-1].strip().startswith("|") else " ") + cont


def _parse_retry_after_seconds(exc: Exception) -> float | None:
    match = re.search(r"try again in\s+(\d+(?:\.\d+)?)\s*s", str(exc), re.IGNORECASE)
    if match:
        return float(match.group(1))
    return None


def _invoke_llm(
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int = 1200,
    temperature: float = 0.2,
) -> tuple[AIMessage, str]:
    bound = llm.bind(max_tokens=max_tokens, temperature=temperature)
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt),
    ]
    max_tpm_waits = 2
    for attempt in range(max_tpm_waits + 1):
        try:
            response = bound.invoke(messages)
            return response, str(response.content or "")
        except Exception as exc:
            wait_s = _parse_retry_after_seconds(exc)
            if (
                attempt < max_tpm_waits
                and wait_s is not None
                and _is_token_limit_error(exc)
                and wait_s <= 30.0
            ):
                time.sleep(min(wait_s + 1.0, 31.0))
                continue
            raise


def _invoke_with_continuation(
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int = 2800,
    temperature: float = 0.2,
    max_continuations: int = 2,
    require_section: str | None = None,
    usage_acc: dict[str, int] | None = None,
) -> tuple[str, int, dict[str, int], AIMessage]:
    """
    Invoke the LLM and inspect finish_reason / structural completeness.
    If truncated, perform bounded continuation from the exact stopping point
    without repeating already generated content.
    """
    response, text = _invoke_llm(
        system_prompt,
        user_prompt,
        max_tokens=max_tokens,
        temperature=temperature,
    )
    calls = 1
    usage = _accumulate_usage(usage_acc, response)
    finish = _finish_reason(response)

    for _ in range(max_continuations):
        needs_more = (
            finish == "length"
            or _looks_truncated(text, finish)
            or (
                require_section
                and finish == "length"
                and require_section.lower() not in text.lower()
            )
        )
        if not needs_more:
            break

        tail = text[-1200:]
        cont_prompt = (
            "Continue the response from the EXACT point where it stopped.\n"
            "Rules:\n"
            "- Do NOT repeat any heading, table row, bullet, or sentence already written.\n"
            "- Finish the incomplete sentence/table/section cleanly.\n"
            + (
                f"- Ensure the '{require_section}' section is completed at the end.\n"
                if require_section and require_section.lower() not in text.lower()
                else ""
            )
            + f"\nALREADY GENERATED TAIL (continue immediately after this):\n{tail}"
        )
        cont_resp, cont_text = _invoke_llm(
            system_prompt,
            cont_prompt,
            max_tokens=min(max_tokens, 1600),
            temperature=temperature,
        )
        calls += 1
        usage = _accumulate_usage(usage, cont_resp)
        finish = _finish_reason(cont_resp)

        if not cont_text.strip():
            break

        text = _merge_continuation(text, cont_text)
        response = cont_resp

    return text, calls, usage, response


def _json_from_llm(text: str) -> dict[str, Any]:
    """Extract the first complete JSON object returned by the model."""
    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end == -1 or end < start:
        raise ValueError("The model did not return a JSON object.")

    return json.loads(text[start : end + 1])


def _empty_constraints() -> dict[str, Any]:
    return {
        "destination": "",
        "origin": "",
        "duration": "",
        "departure_date": "",
        "departure_time": "",
        "return_info": "",
        "budget": "",
        "travel_style": "",
        "special_preferences": [],
    }


def _has_itinerary_intent(query: str) -> bool:
    q = (query or "").lower()
    itinerary_markers = (
        "itinerary",
        "plan a ",
        "plan an ",
        "plan my ",
        "trip plan",
        "travel plan",
        "day-by-day",
        "day by day",
        "sightseeing",
        "schedule for",
        "things to do",
        "complete trip",
        "day trip",
        "days trip",
        "day-trip",
        "-day trip",
        "week trip",
    )
    return any(m in q for m in itinerary_markers)


def _heuristic_route(query: str) -> tuple[list[str], str]:
    q = (query or "").lower()
    selected: list[str] = []

    if any(w in q for w in ("flight", "flights", "airline", "fly", "airport")):
        selected.append("flight_agent")
    if any(w in q for w in ("hotel", "hotels", "stay", "accommodation", "resort", "hostel")):
        selected.append("hotel_agent")
    if any(w in q for w in ("weather", "forecast", "temperature", "climate", "rain")):
        selected.append("weather_agent")
    if any(w in q for w in ("budget", "cost", "price", "affordable", "expense", "under ")):
        selected.append("budget_agent")

    has_itin = _has_itinerary_intent(q)
    if has_itin:
        # If user asked for a full trip without narrowing components, include specialists
        if not selected and ("trip" in q or "plan" in q):
            selected = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent"]
        selected.append("itinerary_agent")

    selected = [a for a in AGENT_ORDER if a in selected]
    if selected == ["flight_agent"]:
        intent = "flight_only"
    elif selected == ["weather_agent"]:
        intent = "weather_only"
    elif selected == ["hotel_agent"]:
        intent = "hotel_only"
    elif selected == ["budget_agent"]:
        intent = "budget_only"
    elif "itinerary_agent" in selected:
        intent = "full_trip"
    elif selected:
        intent = "combined_info"
    else:
        intent = "general_travel"

    return selected, intent


def _enforce_intent_boundaries(query: str, selected_agents: list[str], intent_type: str) -> tuple[list[str], str]:
    """Ensure specialist-only requests do not accidentally invoke itinerary_agent."""
    cleaned = [a for a in AGENT_ORDER if a in selected_agents and a in KNOWN_AGENTS]

    if "itinerary_agent" in cleaned and not _has_itinerary_intent(query):
        cleaned = [a for a in cleaned if a != "itinerary_agent"]

    if cleaned == ["flight_agent"]:
        intent_type = "flight_only"
    elif cleaned == ["weather_agent"]:
        intent_type = "weather_only"
    elif cleaned == ["hotel_agent"]:
        intent_type = "hotel_only"
    elif cleaned == ["budget_agent"]:
        intent_type = "budget_only"
    elif "itinerary_agent" in cleaned:
        intent_type = "full_trip"
    elif cleaned:
        intent_type = "combined_info"
    elif not intent_type:
        intent_type = "general_travel"

    return cleaned, intent_type


# =========================
# Supervisor Agent + Input Guardrail
# =========================
def supervisor_agent(state: TravelState):
    query = state["user_query"]
    llm_calls = state.get("llm_calls", 0)
    token_usage = dict(state.get("token_usage") or _empty_usage())

    supervisor_prompt = f"""
Validate and route this user request in ONE JSON response.

1. Guardrail: allow valid travel queries (destinations, flights, hotels, weather, budgets, visas, transport, sightseeing, packing, itineraries). Block unrelated or harmful/illegal requests.
2. Intent routing — select ONLY agents explicitly needed by the user:
- flight_agent: flights, airlines, airports, air routes, flight timings/status
- hotel_agent: hotels, stays, accommodation
- weather_agent: weather, forecast, climate, temperature
- budget_agent: costs, expenses, budget feasibility
- itinerary_agent: ONLY when the user asks to plan a trip, build an itinerary, or schedule sightseeing/days. NEVER include itinerary_agent for flight-only, weather-only, hotel-only, or budget-only queries.
3. Constraints: extract destination/origin/duration/dates/budget ONLY if stated. Always fill "destination" whenever a city or country is asked about (even for weather-only or hotel-only queries like "weather in Mumbai" -> destination: "Mumbai"). Leave duration "" if not explicitly provided.

Return strict JSON only:
{{
  "allowed": true,
  "guardrail_reason": "",
  "intent_type": "flight_only|weather_only|hotel_only|budget_only|combined_info|full_trip|general_travel",
  "selected_agents": [],
  "requested_flight_count": null,
  "trip_constraints": {{
    "destination": "",
    "origin": "",
    "duration": "",
    "departure_date": "",
    "departure_time": "",
    "return_info": "",
    "budget": "",
    "travel_style": "",
    "special_preferences": []
  }},
  "reasoning": ""
}}

User request:
{query}
"""

    try:
        resp, supervisor_raw = _invoke_llm(
            "You are the input guardrail and intent router for Tripzy. Return strict JSON only.",
            supervisor_prompt,
            max_tokens=700,
            temperature=0.0,
        )
        llm_calls += 1
        token_usage = _accumulate_usage(token_usage, resp)
        parsed = _json_from_llm(supervisor_raw)

        allowed = bool(parsed.get("allowed", True))
        guardrail_reason = str(parsed.get("guardrail_reason", "")).strip()

        if not allowed:
            reason = guardrail_reason or (
                "Tripzy can only help with travel-planning requests. "
                "Please ask about a destination, flight, hotel, weather, budget, or itinerary."
            )
            return {
                "guardrail_allowed": False,
                "guardrail_reason": reason,
                "intent_type": "blocked",
                "requested_flight_count": None,
                "selected_agents": [],
                "trip_constraints": _empty_constraints(),
                "supervisor_reasoning": reason,
                "final_response": reason,
                "messages": [AIMessage(content=f"Guardrail blocked request: {reason}")],
                "llm_calls": llm_calls,
                "token_usage": token_usage,
            }

        requested_agents = parsed.get("selected_agents", [])
        if not isinstance(requested_agents, list):
            requested_agents = []
        intent_type = str(parsed.get("intent_type", "")).strip()
        selected_agents, intent_type = _enforce_intent_boundaries(
            query, requested_agents, intent_type
        )

        req_count = parsed.get("requested_flight_count")
        try:
            requested_flight_count = int(req_count) if req_count is not None else None
            if requested_flight_count is not None and requested_flight_count <= 0:
                requested_flight_count = None
        except (TypeError, ValueError):
            requested_flight_count = None

        constraints = _empty_constraints()
        parsed_constraints = parsed.get("trip_constraints", {})
        if isinstance(parsed_constraints, dict):
            for k in constraints:
                if k in parsed_constraints and parsed_constraints[k] is not None:
                    constraints[k] = parsed_constraints[k]

        reasoning = str(parsed.get("reasoning", "")).strip()

    except Exception as exc:
        print(f"Supervisor fallback used: {exc}")
        allowed = True
        guardrail_reason = "Supervisor fallback allowed request."
        selected_agents, intent_type = _heuristic_route(query)
        requested_flight_count = None
        constraints = _empty_constraints()
        reasoning = (
            "Supervisor JSON parsing failed; deterministic intent routing selected "
            f"{selected_agents or ['final_agent']}."
        )

    return {
        "guardrail_allowed": allowed,
        "guardrail_reason": guardrail_reason,
        "intent_type": intent_type,
        "requested_flight_count": requested_flight_count,
        "selected_agents": selected_agents,
        "trip_constraints": constraints,
        "supervisor_reasoning": reasoning,
        "messages": [AIMessage(content=f"Supervisor routed to: {selected_agents or ['final_agent']}")],
        "llm_calls": llm_calls,
        "token_usage": token_usage,
    }


# =========================
# Guardrail blocked response
# =========================
def guardrail_blocked_agent(state: TravelState):
    reason = state.get("final_response") or state.get("guardrail_reason") or (
        "This request was blocked by the travel input guardrail."
    )
    return {
        "final_response": reason,
        "messages": [AIMessage(content=reason)],
    }




# =========================
# Flight Agent
# =========================

def flight_agent(state: TravelState):
    query = state["user_query"]
    requested_count = state.get("requested_flight_count")

    try:
        flight_info = search_flights_structured(query, limit=requested_count)
        flight_results = flight_info["text"]
        count = flight_info.get("count", 0)

        return {
            "flight_results": flight_results,
            "messages": [
                AIMessage(content=f"Retrieved {count} flight record(s) from AviationStack.")
            ],
        }

    except Exception as e:
        print(f"Flight agent error: {e}")
        return {
            "flight_results": f"Flight search failed: {str(e)}",
            "messages": [
                AIMessage(content="Flight search encountered an error.")
            ],
        }




# =========================
# Hotel Agent
# =========================

def _format_tavily_results(raw_results: Any, max_items: int = 5, max_snippet_chars: int = 240) -> str:
    """Compact raw Tavily MCP payload into concise hotel entries."""
    payload = raw_results

    # langchain_mcp_adapters often returns [{'type': 'text', 'text': '...'}]
    if isinstance(payload, list) and payload and isinstance(payload[0], dict) and "text" in payload[0]:
        payload = "\n".join(str(block.get("text", "")) for block in payload if isinstance(block, dict))

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return _compact_text(payload, 1500)

    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        items = payload["results"][:max_items]
        lines = []
        for idx, item in enumerate(items, 1):
            title = str(item.get("title") or "Hotel option").strip()
            url = str(item.get("url") or "").strip()
            content = " ".join(str(item.get("content") or "").split())
            if len(content) > max_snippet_chars:
                content = content[:max_snippet_chars].rsplit(" ", 1)[0] + "..."
            entry = f"{idx}. {title}"
            if url:
                entry += f" ({url})"
            if content:
                entry += f"\n   {content}"
            lines.append(entry)
        return "\n".join(lines) if lines else _compact_text(payload, 1500)

    return _compact_text(payload, 1500)


def hotel_agent(state: TravelState):
    constraints = state.get("trip_constraints") or {}
    dest = str(constraints.get("destination") or "").strip()
    budget = str(constraints.get("budget") or "").strip()
    if dest:
        query = f"Best hotels in {dest}" + (f" budget {budget}" if budget else "")
    else:
        query = f"Best hotels for {state['user_query']}"

    try:
        raw_hotel_results = asyncio.run(
            tavily_mcp_search(query)
        )
        hotel_results = _format_tavily_results(raw_hotel_results)

    except Exception as exc:
        print(
            f"HOTEL AGENT MCP ERROR: "
            f"{type(exc).__name__}: {exc}",
            flush=True,
        )

        hotel_results = (
            "Live hotel search is temporarily unavailable. "
            "Provide general accommodation and neighborhood "
            "guidance based on the destination and clearly "
            "label it as non-live advice."
        )

    return {
        "hotel_results": hotel_results,
        "messages": [
            AIMessage(
                content="Hotel information processed."
            )
        ],
    }




# =========================
# Weather Agent
# =========================

def _unwrap_mcp_json(raw: Any) -> Any:
    payload = raw
    if isinstance(payload, list) and payload and isinstance(payload[0], dict) and "text" in payload[0]:
        payload = "\n".join(str(block.get("text", "")) for block in payload if isinstance(block, dict))
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except Exception:
            return payload
    return payload


def _format_weather_results(weather_raw: Any, forecast_raw: Any) -> str:
    cur = _unwrap_mcp_json(weather_raw)
    fc = _unwrap_mcp_json(forecast_raw)

    lines: list[str] = []
    if isinstance(cur, dict):
        city = cur.get("city", "Destination")
        lines.append(
            f"Current Weather ({city}): {cur.get('temperature_c')}°C "
            f"(feels like {cur.get('feels_like_c')}°C), "
            f"{cur.get('condition')}, humidity {cur.get('humidity')}%, "
            f"wind {cur.get('wind_speed')} m/s."
        )
    else:
        lines.append(f"Current Weather: {_compact_text(cur, 300)}")

    if isinstance(fc, dict) and isinstance(fc.get("forecast"), list):
        lines.append("Short-Term Forecast (3-hour intervals):")
        for entry in fc["forecast"][:5]:
            lines.append(
                f"- {entry.get('datetime')}: {entry.get('temperature_c')}°C, {entry.get('condition')}"
            )
    else:
        lines.append(f"Forecast: {_compact_text(fc, 400)}")

    return "\n".join(lines)


def _extract_city_heuristic(query: str) -> str:
    match = re.search(
        r"\b(?:weather|forecast|temperature|climate|hotels?)\s+(?:in|for|at|of)\s+([A-Za-z][A-Za-z\s]{1,40}?)(?:\s+(?:today|tomorrow|this|next|under|with|for)\b|[?.!,]|$)",
        query or "",
        re.IGNORECASE,
    )
    if match:
        return match.group(1).strip()
    return ""


def weather_agent(state: TravelState):
    constraints = state.get("trip_constraints") or {}
    city = str(constraints.get("destination") or "").strip()
    llm_calls = state.get("llm_calls", 0)

    if not city:
        city = _extract_city_heuristic(state["user_query"])
    if not city:
        city = extract_destination(state["user_query"])
        llm_calls += 1

    try:
        weather_data = asyncio.run(weather_mcp_search(city))
        forecast_data = asyncio.run(forecast_mcp_search(city))
        weather_results = _format_weather_results(weather_data, forecast_data)

    except Exception as exc:
        print(
            f"WEATHER AGENT MCP ERROR: "
            f"{type(exc).__name__}: {exc}",
            flush=True,
        )

        weather_results = (
            f"Live weather information for {city} "
            "is temporarily unavailable. Give general "
            "seasonal guidance and advise the traveler "
            "to verify the forecast before departure."
        )

    return {
        "weather_results": weather_results,
        "messages": [
            AIMessage(
                content="Weather information processed."
            )
        ],
        "llm_calls": llm_calls,
    }



# =========================
# Budget Agent - new specialist
# =========================
def budget_agent(state: TravelState):
    selected = _selected_agents(state)
    context_parts = [
        f"User Query: {state['user_query']}",
        f"Trip Constraints: {json.dumps(state.get('trip_constraints', {}), ensure_ascii=False)}",
    ]
    if "flight_agent" in selected and state.get("flight_results"):
        context_parts.append(f"Flight Info:\n{_compact_text(state['flight_results'], 900)}")
    if "hotel_agent" in selected and state.get("hotel_results"):
        context_parts.append(f"Hotel Info:\n{_compact_text(state['hotel_results'], 900)}")
    if "weather_agent" in selected and state.get("weather_results"):
        context_parts.append(f"Weather Info:\n{_compact_text(state['weather_results'], 400)}")

    prompt = (
        "Analyze budget feasibility using only the context below.\n\n"
        + "\n\n".join(context_parts)
        + "\n\nReturn concisely:\n"
        "1. Estimated cost categories (clearly label estimates as approximate when live fares/rates are absent)\n"
        "2. Budget risks\n"
        "3. Money-saving tips\n"
        "4. Overall feasibility"
    )

    resp, content = _invoke_llm(
        "You are a concise, practical travel budget analyst.",
        prompt,
        max_tokens=850,
        temperature=0.2,
    )
    usage = _accumulate_usage(state.get("token_usage"), resp)

    return {
        "budget_results": content,
        "messages": [AIMessage(content="Budget assessment generated.")],
        "llm_calls": state.get("llm_calls", 0) + 1,
        "token_usage": usage,
    }






# =========================
# Itinerary Agent
# =========================

def itinerary_agent(state: TravelState):
    selected = _selected_agents(state)
    constraints = state.get("trip_constraints") or {}
    duration = str(constraints.get("duration") or "").strip()
    return_info = str(constraints.get("return_info") or "").strip()

    context_sections = [
        f"USER REQUEST: {_compact_text(state.get('user_query'), 500)}",
        f"CONSTRAINTS: {json.dumps(constraints, ensure_ascii=False)}",
    ]
    if "flight_agent" in selected and state.get("flight_results"):
        context_sections.append(f"FLIGHTS:\n{_compact_text(state['flight_results'], 1800)}")
    if "hotel_agent" in selected and state.get("hotel_results"):
        context_sections.append(f"HOTELS:\n{_compact_text(state['hotel_results'], 1100)}")
    if "weather_agent" in selected and state.get("weather_results"):
        context_sections.append(f"WEATHER:\n{_compact_text(state['weather_results'], 500)}")
    if "budget_agent" in selected and state.get("budget_results"):
        context_sections.append(f"BUDGET:\n{_compact_text(state['budget_results'], 900)}")

    duration_rule = (
        f"- Trip duration provided: {duration}."
        if duration
        else "- Trip duration was NOT provided. Do NOT silently assume a 2-night or 3-day trip! "
             "Provide only Day 0 (Travel & Arrival) and Day 1 (First Full Day outline), and explicitly ask the user for their trip duration."
    )
    return_rule = (
        f"- Return travel info provided: {return_info}."
        if return_info
        else "- Return flight/date was NOT provided. Do NOT fabricate a return flight! Note this clearly and ask the user for return flight details."
    )

    prompt = (
        "Create a realistic, well-structured draft itinerary for human review.\n\n"
        + "\n\n".join(context_sections)
        + f"""

CRITICAL SCHEDULING RULES:
1. Calculate itinerary dates from ACTUAL flight arrival dates/times (or stated departure/arrival dates), never confusing departure date with arrival date.
2. Handle overnight and late-night flights realistically:
   - **Day 0 – Travel & Arrival**: Airport reporting and departure -> Flight -> Arrival at destination -> Airport-to-hotel transfer -> Hotel check-in (if available; NEVER assume early hotel check-in) -> Rest. Do NOT schedule sightseeing or full breakfast immediately after an overnight/late-night arrival.
   - **Day 1 – First Full Day**: Begin sightseeing after a reasonable morning start (later if arrival was post-midnight), grouping nearby attractions logically.
   - **Last Day – Departure** (only if trip duration is known): Account for hotel checkout, include activities ONLY if sufficient time remains before airport transfer and flight reporting buffer.
3. Never schedule activities during flight or transfer periods.
4. {duration_rule}
5. {return_rule}
6. Use ONLY retrieved data; never invent confirmed bookings, flight numbers, or ticket prices.
"""
    )

    content, calls, usage, _ = _invoke_with_continuation(
        "You are Tripzy, an expert AI travel planner. Create realistic, grounded itineraries.",
        prompt,
        max_tokens=2200,
        temperature=0.2,
        max_continuations=2,
        usage_acc=state.get("token_usage"),
    )

    approval_request = (
        "Please review the generated draft itinerary. "
        "Approve it to create the final polished plan, or provide feedback for revision."
    )

    return {
        "itinerary": content,
        "approval_request": approval_request,
        "messages": [
            AIMessage(content="Draft itinerary created for human review.")
        ],
        "llm_calls": state.get("llm_calls", 0) + calls,
        "token_usage": usage,
    }



# =========================
# Human-in-the-Loop approval
# =========================
def human_approval_agent(state: TravelState):
    # Do not wrap interrupt() in try/except. LangGraph uses it to pause execution.
    review = interrupt(
        {
            "question": "Do you approve this itinerary?",
            "draft_itinerary": state.get("itinerary", ""),
            "approval_request": state.get("approval_request", ""),
            "selected_agents": state.get("selected_agents", []),
            "supervisor_reasoning": state.get("supervisor_reasoning", ""),
            "expected_response": {
                "approved": True,
                "feedback": "Optional revision feedback",
            },
        }
    )

    approved = bool(review.get("approved", False))
    human_feedback = str(review.get("feedback", "")).strip()

    return {
        "approved": approved,
        "human_feedback": human_feedback,
        "messages": [AIMessage(content="Human approval step completed.")],
    }






# =========================
# Final Response Agent
# =========================

def _build_deterministic_specialist_sections(state: TravelState, selected: list[str]) -> str:
    sections: list[str] = []
    if "flight_agent" in selected and state.get("flight_results"):
        sections.append(f"## Flight Information\n{state['flight_results']}")
    if "hotel_agent" in selected and state.get("hotel_results"):
        sections.append(f"## Hotel Suggestions\n{state['hotel_results']}")
    if "weather_agent" in selected and state.get("weather_results"):
        sections.append(f"## Weather Information\n{state['weather_results']}")
    if "budget_agent" in selected and state.get("budget_results"):
        sections.append(f"## Estimated Budget\n{state['budget_results']}")
    return "\n\n".join(sections)


def _generate_sectioned_final_response(
    state: TravelState,
    selected: list[str],
    review_instruction: str,
) -> tuple[str, int, dict[str, int]]:
    """
    Fallback when a single combined final_agent prompt hits a Groq TPM / token limit:
    keeps verified specialist sections compactly assembled and calls the LLM only
    for the itinerary polish + final recommendation.
    """
    factual_sections = _build_deterministic_specialist_sections(state, selected)
    llm_calls = 0
    usage = dict(state.get("token_usage") or _empty_usage())

    if "itinerary_agent" in selected and state.get("itinerary"):
        sub_prompt = f"""
Polish the itinerary below and write a concise Final Recommendations section.

User Request: {_compact_text(state.get('user_query'), 400)}
Human Review: {review_instruction}
Draft Itinerary:
{_compact_text(state.get('itinerary'), 2400)}

Output ONLY:
## Day-by-Day Itinerary
(Polished Day 0, Day 1, ..., Last Day without inventing return flights or assuming early check-in)

## Final Recommendations
(Concise summary and key practical advice grounded in the retrieved data)
"""
        itin_and_rec, calls, usage, _ = _invoke_with_continuation(
            "You are Tripzy, a concise AI travel assistant.",
            sub_prompt,
            max_tokens=2200,
            temperature=0.2,
            max_continuations=2,
            require_section="Final Recommendations",
            usage_acc=usage,
        )
        llm_calls += calls
        combined = "\n\n".join(part for part in (factual_sections, itin_and_rec) if part.strip())
        return combined, llm_calls, usage

    rec_prompt = f"""
Write a concise Summary and Final Recommendation based ONLY on the retrieved data below.
Do not repeat all raw records or invent prices/availability.

User Request: {_compact_text(state.get('user_query'), 400)}
Retrieved Data:
{_compact_text(factual_sections, 2200)}
"""
    rec_text, calls, usage, _ = _invoke_with_continuation(
        "You are Tripzy, a concise AI travel assistant.",
        rec_prompt,
        max_tokens=800,
        temperature=0.2,
        max_continuations=1,
        usage_acc=usage,
    )
    llm_calls += calls
    combined = "\n\n".join(part for part in (factual_sections, rec_text) if part.strip())
    return combined, llm_calls, usage


def final_agent(state: TravelState):
    selected = _selected_agents(state)
    query = state["user_query"]
    constraints = state.get("trip_constraints") or {}
    has_itinerary = "itinerary_agent" in selected

    review_instruction = ""
    if has_itinerary:
        if state.get("approved", False):
            review_instruction = "Draft approved by user. Keep its Day-0/arrival logic and structure while polishing."
        else:
            feedback = state.get("human_feedback", "").strip()
            review_instruction = (
                f"User requested revisions to the draft. Apply EVERY change in this feedback carefully: {feedback}"
                if feedback
                else "Polish and verify the draft carefully."
            )

    # Build prompt ONLY from requested / executed agents
    if selected == ["flight_agent"]:
        final_prompt = f"""
Present ONLY the requested flight information for the user.

User Request: {query}

Retrieved AviationStack Flight Data:
{_compact_text(state.get('flight_results', ''), 4500)}

Instructions:
1. Show ALL distinct flight options returned above (do NOT truncate down to 3 flights).
2. For each flight, include: airline name, flight number, departure & arrival airports (with IATA), scheduled departure & arrival times, flight status, terminal/gate (if available), delay (if available), and codeshare note (if applicable).
3. Include a brief **Flight Summary & Limitations** section noting total records available (if provided), codeshare distinction, and that AviationStack provides live/scheduled status data only (not ticket prices, bookable inventory, or date-specific filtering).
4. Include a concise **Final Recommendation** recommending the best option(s) based on timing, status, and delays without inventing prices or availability.
5. Do NOT generate hotels, weather, restaurants, sightseeing, budget breakdowns, or an itinerary.
"""
        max_out = 2600
        req_section = "Final Recommendation"

    elif selected == ["weather_agent"]:
        final_prompt = f"""
Present ONLY the requested weather information for the user.

User Request: {query}

Retrieved Weather Data:
{_compact_text(state.get('weather_results', ''), 1500)}

Instructions:
1. Show **Current Weather**, **Forecast** (if available/requested), and brief **Weather Advice / Recommendation**.
2. Do NOT generate flights, hotels, budget, or an itinerary.
"""
        max_out = 900
        req_section = "Weather Advice"

    elif selected == ["hotel_agent"]:
        final_prompt = f"""
Present ONLY the requested hotel/accommodation information for the user.

User Request: {query}

Retrieved Hotel Data:
{_compact_text(state.get('hotel_results', ''), 2000)}

Instructions:
1. Present the retrieved hotel options clearly with neighborhood/source highlights.
2. Add a concise **Final Recommendation** grounded in the retrieved options (never invent live room rates or guaranteed availability).
3. Do NOT generate flights, weather, budget, or an itinerary.
"""
        max_out = 1200
        req_section = "Final Recommendation"

    else:
        context_blocks = [
            f"User Request: {query}",
            f"Constraints: {json.dumps(constraints, ensure_ascii=False)}",
        ]
        allowed_sections: list[str] = []

        if has_itinerary:
            context_blocks.append(f"Human Review: {review_instruction}")
            allowed_sections.append("Trip Summary")
        if "flight_agent" in selected and state.get("flight_results"):
            context_blocks.append(f"Flights:\n{_compact_text(state['flight_results'], 1700)}")
            allowed_sections.append("Flight Information (include all retrieved flight options concisely)")
        if "hotel_agent" in selected and state.get("hotel_results"):
            context_blocks.append(f"Hotels:\n{_compact_text(state['hotel_results'], 900)}")
            allowed_sections.append("Hotel Suggestions")
        if "weather_agent" in selected and state.get("weather_results"):
            context_blocks.append(f"Weather:\n{_compact_text(state['weather_results'], 400)}")
            allowed_sections.append("Weather Information")
        if "budget_agent" in selected and state.get("budget_results"):
            context_blocks.append(f"Budget Analysis:\n{_compact_text(state['budget_results'], 700)}")
            allowed_sections.append("Estimated Budget")
        if has_itinerary and state.get("itinerary"):
            context_blocks.append(f"Draft Itinerary:\n{_compact_text(state['itinerary'], 2100)}")
            allowed_sections.append("Day-by-Day Itinerary")

        allowed_sections.append("Final Recommendations")
        section_list = "\n".join(f"- {s}" for s in allowed_sections)

        final_prompt = (
            "Generate the final response containing ONLY the relevant sections listed below.\n\n"
            + "\n\n".join(context_blocks)
            + f"""

Required Sections (include ONLY these, do not add unrequested sections or repeat the same details across sections):
{section_list}

Important Rules:
- Keep every section accurate to the retrieved data; never invent flight numbers, ticket prices, bookable inventory, or return flights.
- If an itinerary is included: preserve Day-0 (Travel & Arrival / transfer / check-in if available / rest), Day-1 realistic start, Last-Day checkout/departure logic, and explicitly note/ask for missing duration or return-flight info if not provided.
- End with a complete, concise **Final Recommendations** section summarizing the plan/options and key caveats.
"""
        )
        max_out = 2800
        req_section = "Final Recommendations"

    llm_calls = state.get("llm_calls", 0)
    token_usage = dict(state.get("token_usage") or _empty_usage())

    try:
        content, calls, token_usage, response = _invoke_with_continuation(
            "You are Tripzy, a concise and accurate AI travel assistant. Always finish every section completely.",
            final_prompt,
            max_tokens=max_out,
            temperature=0.2,
            max_continuations=2,
            require_section=req_section,
            usage_acc=token_usage,
        )
        llm_calls += calls
    except Exception as exc:
        if _is_token_limit_error(exc):
            print(f"Final agent hit token limit, using sectioned fallback: {exc}")
            content, calls, token_usage = _generate_sectioned_final_response(
                state, selected, review_instruction
            )
            llm_calls += calls
        else:
            raise

    return {
        "final_response": content,
        "messages": [AIMessage(content=content)],
        "llm_calls": llm_calls,
        "token_usage": token_usage,
    }



# =========================
# Dynamic Supervisor Routing
# =========================
ROUTE_MAP = {
    "guardrail_blocked": "guardrail_blocked",
    "flight_agent": "flight_agent",
    "hotel_agent": "hotel_agent",
    "weather_agent": "weather_agent",
    "budget_agent": "budget_agent",
    "itinerary_agent": "itinerary_agent",
    "final_agent": "final_agent",
}


def _selected_agents(state: TravelState) -> list[str]:
    selected = state.get("selected_agents", [])
    return [agent for agent in AGENT_ORDER if agent in selected]


def route_from_supervisor(state: TravelState) -> str:
    if not state.get("guardrail_allowed", True):
        return "guardrail_blocked"

    selected = _selected_agents(state)
    return selected[0] if selected else "final_agent"


def route_after_agent(current_agent: str):
    def route(state: TravelState) -> str:
        selected = _selected_agents(state)
        current_index = AGENT_ORDER.index(current_agent)

        for next_agent in AGENT_ORDER[current_index + 1 :]:
            if next_agent in selected:
                return next_agent

        return "final_agent"

    return route


# =========================
# Build Graph
# =========================
graph = StateGraph(TravelState)

graph.add_node("supervisor", supervisor_agent)
graph.add_node("guardrail_blocked", guardrail_blocked_agent)
graph.add_node("flight_agent", flight_agent)
graph.add_node("hotel_agent", hotel_agent)
graph.add_node("weather_agent", weather_agent)
graph.add_node("budget_agent", budget_agent)
graph.add_node("itinerary_agent", itinerary_agent)
graph.add_node("human_approval", human_approval_agent)
graph.add_node("final_agent", final_agent)

graph.add_edge(START, "supervisor")
graph.add_conditional_edges("supervisor", route_from_supervisor, ROUTE_MAP)

graph.add_conditional_edges(
    "flight_agent", route_after_agent("flight_agent"), ROUTE_MAP
)
graph.add_conditional_edges(
    "hotel_agent", route_after_agent("hotel_agent"), ROUTE_MAP
)
graph.add_conditional_edges(
    "weather_agent", route_after_agent("weather_agent"), ROUTE_MAP
)
graph.add_conditional_edges(
    "budget_agent", route_after_agent("budget_agent"), ROUTE_MAP
)

graph.add_edge("itinerary_agent", "human_approval")
graph.add_edge("human_approval", "final_agent")
graph.add_edge("final_agent", END)
graph.add_edge("guardrail_blocked", END)


# =========================
# PostgreSQL Checkpointer
# =========================
DATABASE_URL = get_database_url()

_conn = psycopg.connect(
    DATABASE_URL,
    autocommit=True,
    row_factory=dict_row
)

checkpointer = PostgresSaver(_conn)
checkpointer.setup()

travel_graph = graph.compile(checkpointer=checkpointer)



# =========================
# Function for FastAPI
# =========================

def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = result.get("__interrupt__", [])
    if not interrupts:
        return None

    first_interrupt = interrupts[0]
    payload = getattr(first_interrupt, "value", first_interrupt)
    return payload if isinstance(payload, dict) else {"value": payload}


def _serialize_result(
    result: dict[str, Any],
    thread_id: str,
) -> dict[str, Any]:
    messages = result.get("messages", [])
    last_message = messages[-1].content if messages else ""
    answer = result.get("final_response") or last_message
    interrupt_payload = _interrupt_payload(result)

    if interrupt_payload:
        answer = interrupt_payload.get("draft_itinerary") or result.get(
            "itinerary", ""
        )

    return {
        "thread_id": thread_id,
        "answer": answer,
        "requires_approval": interrupt_payload is not None,
        "approval_request": (
            interrupt_payload.get("approval_request", "")
            if interrupt_payload
            else result.get("approval_request", "")
        ),
        "flight_results": result.get("flight_results", ""),
        "hotel_results": result.get("hotel_results", ""),
        "weather_results": result.get("weather_results", ""),
        "budget_results": result.get("budget_results", ""),
        "itinerary": (
            interrupt_payload.get("draft_itinerary", "")
            if interrupt_payload
            else result.get("itinerary", "")
        ),
        "intent_type": result.get("intent_type", ""),
        "selected_agents": result.get("selected_agents", []),
        "trip_constraints": result.get("trip_constraints", {}),
        "supervisor_reasoning": result.get("supervisor_reasoning", ""),
        "guardrail_allowed": result.get("guardrail_allowed", True),
        "guardrail_reason": result.get("guardrail_reason", ""),
        "approved": result.get("approved"),
        "human_feedback": result.get("human_feedback", ""),
        "llm_calls": result.get("llm_calls", 0),
        "token_usage": result.get("token_usage", _empty_usage()),
    }


def run_travel_agent(user_input: str, thread_id: str | None = None):
    """Start a new travel-planning run and pause at human approval when needed."""
    if not thread_id:
        thread_id = f"user_{uuid.uuid4().hex}"

    config = {"configurable": {"thread_id": thread_id}}

    result = travel_graph.invoke(
        {
            "messages": [HumanMessage(content=user_input)],
            "user_query": user_input,
            "guardrail_allowed": True,
            "guardrail_reason": "",
            "intent_type": "",
            "requested_flight_count": None,
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": "",
            "flight_results": "",
            "hotel_results": "",
            "weather_results": "",
            "budget_results": "",
            "itinerary": "",
            "approval_request": "",
            "approved": False,
            "human_feedback": "",
            "final_response": "",
            "llm_calls": 0,
            "token_usage": _empty_usage(),
        },
        config=config,
    )

    return _serialize_result(result, thread_id)


def resume_travel_agent(
    thread_id: str,
    approved: bool,
    feedback: str = "",
):
    """Resume the paused LangGraph thread after human review."""
    if not thread_id:
        raise ValueError("thread_id is required to resume a travel plan.")

    config = {"configurable": {"thread_id": thread_id}}
    result = travel_graph.invoke(
        Command(
            resume={
                "approved": approved,
                "feedback": feedback.strip(),
            }
        ),
        config=config,
    )

    return _serialize_result(result, thread_id)