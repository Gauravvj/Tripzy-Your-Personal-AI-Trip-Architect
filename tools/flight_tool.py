import os
import re
from datetime import datetime
import certifi
import airportsdata
import pycountry
import requests
from dotenv import load_dotenv

load_dotenv()

os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

API_KEY = os.getenv("AVIATIONSTACK_API_KEY") or os.getenv("AVIATION_STACK_API_KEY")

# Default origin when user says only destination, e.g. "Japan trip"
# Change this if your default location is not delhi.
DEFAULT_ORIGIN_IATA = os.getenv("DEFAULT_ORIGIN_IATA", "DEL")

DEFAULT_FLIGHT_LIMIT = 10
MAX_FLIGHT_DISPLAY_LIMIT = 15

BASE_URL = "https://api.aviationstack.com/v1/flights"


AIRPORTS = airportsdata.load("IATA")



COUNTRY_ALIASES = {
    "usa": "US",
    "u.s.a": "US",
    "u.s.": "US",
    "america": "US",
    "united states": "US",
    "uk": "GB",
    "u.k.": "GB",
    "britain": "GB",
    "england": "GB",
    "uae": "AE",
    "dubai": "AE",
    "south korea": "KR",
    "korea": "KR",
    "russia": "RU",
    "vietnam": "VN",
    "bangladesh": "BD",
    "india": "IN",
    "japan": "JP",
    "china": "CN",
    "singapore": "SG",
    "malaysia": "MY",
    "thailand": "TH",
    "indonesia": "ID",
    "nepal": "NP",
    "qatar": "QA",
    "saudi arabia": "SA",
    "turkey": "TR",
    "canada": "CA",
    "australia": "AU",
    "germany": "DE",
    "france": "FR",
    "italy": "IT",
    "spain": "ES",
}


# Preferred main airport for country-level search
COUNTRY_MAIN_AIRPORT = {
    "IN": "DEL",
    "JP": "NRT",
    "US": "JFK",
    "GB": "LHR",
    "AE": "DXB",
    "SG": "SIN",
    "MY": "KUL",
    "TH": "BKK",
    "ID": "CGK",
    "CN": "PEK",
    "KR": "ICN",
    "NP": "KTM",
    "QA": "DOH",
    "BD": "DAC",
    "SA": "JED",
    "TR": "IST",
    "CA": "YYZ",
    "AU": "SYD",
    "DE": "FRA",
    "FR": "CDG",
    "IT": "FCO",
    "ES": "MAD",
}




CITY_MAIN_AIRPORT = {
    "delhi": "DEL",
    "new delhi": "DEL",
    "mumbai": "BOM",
    "kolkata": "CCU",
    "chennai": "MAA",
    "bangalore": "BLR",
    "bengaluru": "BLR",
    "tokyo": "NRT",
    "osaka": "KIX",
    "kyoto": "KIX",
    "new york": "JFK",
    "london": "LHR",
    "dubai": "DXB",
    "singapore": "SIN",
    "kuala lumpur": "KUL",
    "dhaka": "DAC",
    "bangkok": "BKK",
    "doha": "DOH",
    "istanbul": "IST",
    "toronto": "YYZ",
    "sydney": "SYD",
    "paris": "CDG",
    "rome": "FCO",
    "madrid": "MAD",
    "frankfurt": "FRA",
}


def clean_text(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text)
    stop_words = {
        "flight", "flights", "ticket", "tickets", "trip", "travel",
        "plan", "complete", "days", "day", "including", "hotel",
        "hotels", "sightseeing", "under", "budget", "info", "information",
        "departing", "leaving", "arriving", "returning", "show", "find",
        "get", "give", "list", "available", "live", "direct", "night",
        "morning", "evening", "afternoon", "today", "tomorrow", "tonight",
        "weather", "itinerary",
    }
    words = [w for w in text.split() if w not in stop_words]
    return " ".join(words).strip()



def country_name_to_code(text: str):
    text = clean_text(text)

    if text in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[text]

    try:
        country = pycountry.countries.lookup(text)
        return country.alpha_2
    except LookupError:
        pass

    # Detect country name inside longer text
    for country in pycountry.countries:
        country_name = country.name.lower()
        if country_name in text:
            return country.alpha_2

    for alias, code in COUNTRY_ALIASES.items():
        if alias in text:
            return code

    return None



def airport_country_matches(airport: dict, country_code: str) -> bool:
    airport_country = str(airport.get("country", "")).upper().strip()

    if airport_country == country_code:
        return True

    try:
        country = pycountry.countries.get(alpha_2=country_code)
        if country and airport_country.lower() == country.name.lower():
            return True
    except Exception:
        pass

    return False




def get_best_airport_for_country(country_code: str):
    preferred = COUNTRY_MAIN_AIRPORT.get(country_code)

    if preferred and preferred in AIRPORTS:
        return preferred

    candidates = []

    for iata, airport in AIRPORTS.items():
        if not iata:
            continue

        if airport_country_matches(airport, country_code):
            name = str(airport.get("name", "")).lower()
            city = str(airport.get("city", "")).lower()

            score = 0

            if "international" in name:
                score += 50
            if "intl" in name:
                score += 40
            if "capital" in name:
                score += 20
            if city:
                score += 5

            candidates.append((score, iata))

    if not candidates:
        return None

    candidates.sort(reverse=True)
    return candidates[0][1]




def resolve_location_to_iata(location: str):
    """
    Converts country/city/airport/IATA into IATA code.

    Examples:
    India -> DEL
    Japan -> NRT
    Delhi -> DEL
    Tokyo -> NRT
    DAC -> DAC
    """

    if not location:
        return None

    raw_location = location.strip()

    # Direct IATA code
    if re.fullmatch(r"[A-Za-z]{3}", raw_location):
        code = raw_location.upper()
        if code in AIRPORTS:
            return code

    location_clean = clean_text(raw_location)

    if not location_clean:
        return None

    # City preferred airport
    if location_clean in CITY_MAIN_AIRPORT:
        return CITY_MAIN_AIRPORT[location_clean]

    # Country preferred airport
    country_code = country_name_to_code(location_clean)
    if country_code:
        airport = get_best_airport_for_country(country_code)
        if airport:
            return airport

    # Exact city match from airport database
    city_matches = []

    for iata, airport in AIRPORTS.items():
        city = str(airport.get("city", "")).lower().strip()
        name = str(airport.get("name", "")).lower().strip()

        score = 0

        if city == location_clean:
            score += 100
        elif location_clean in city:
            score += 70

        if location_clean in name:
            score += 50

        if "international" in name:
            score += 10

        if score > 0:
            city_matches.append((score, iata))

    if city_matches:
        city_matches.sort(reverse=True)
        return city_matches[0][1]

    # Fallback: check if any known city/country is embedded in the phrase
    mentions = find_location_mentions(raw_location)
    if mentions:
        first_mention = mentions[0]
        if first_mention in CITY_MAIN_AIRPORT:
            return CITY_MAIN_AIRPORT[first_mention]
        code = country_name_to_code(first_mention)
        if code:
            return get_best_airport_for_country(code)

    return None




def find_location_mentions(query: str):
    """
    Finds country or city names inside a natural language query.
    """

    q = query.lower()
    mentions = []

    # Country aliases
    for alias in COUNTRY_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", q):
            mentions.append(alias)

    # Country names from pycountry
    for country in pycountry.countries:
        name = country.name.lower()
        if len(name) >= 4 and re.search(rf"\b{re.escape(name)}\b", q):
            mentions.append(name)

    # City names from our preferred city map
    for city in CITY_MAIN_AIRPORT:
        if re.search(rf"\b{re.escape(city)}\b", q):
            mentions.append(city)

    # Remove duplicate while keeping order
    unique_mentions = []
    for item in mentions:
        if item not in unique_mentions:
            unique_mentions.append(item)

    return unique_mentions


def parse_route(query: str):
    """
    Returns:
    dep_iata, arr_iata

    Can return:
    None, None  -> global live flights
    DAC, NRT    -> filtered route
    DAC, None   -> all flights from DAC
    None, NRT   -> all flights to NRT
    """

    q = query.strip()
    q_lower = q.lower()

    # Global / all-country query
    global_keywords = [
        "all country",
        "all countries",
        "global flight",
        "global flights",
        "all flight",
        "all flights",
        "worldwide flight",
        "worldwide flights",
    ]

    if any(keyword in q_lower for keyword in global_keywords):
        return None, None

    # Direct IATA code route: DAC to NRT (only valid airport IATA codes)
    codes = [c.upper() for c in re.findall(r"\b[A-Z]{3}\b", q) if c.upper() in AIRPORTS]

    if len(codes) >= 2:
        dep = codes[0]
        arr = codes[1]
        return dep, arr

    boundary_words = (
        r"(?:\s+(?:on|for|under|including|with|in|at|departing|leaving|"
        r"arriving|returning|today|tomorrow|tonight|between|and)\b|[.!?]|$)"
    )

    # Pattern: from X to Y
    match = re.search(
        rf"\bfrom\s+(.+?)\s+\bto\s+(.+?){boundary_words}",
        q_lower,
    )

    if match:
        origin_text = match.group(1)
        dest_text = match.group(2)

        dep_iata = resolve_location_to_iata(origin_text)
        arr_iata = resolve_location_to_iata(dest_text)

        return dep_iata, arr_iata

    # Pattern: to Y from X
    match = re.search(
        rf"\bto\s+(.+?)\s+\bfrom\s+(.+?){boundary_words}",
        q_lower,
    )

    if match:
        dest_text = match.group(1)
        origin_text = match.group(2)

        dep_iata = resolve_location_to_iata(origin_text)
        arr_iata = resolve_location_to_iata(dest_text)

        return dep_iata, arr_iata

    # Pattern: flights from X
    match = re.search(rf"\bfrom\s+(.+?){boundary_words}", q_lower)

    if match:
        origin_text = match.group(1)
        dep_iata = resolve_location_to_iata(origin_text)
        return dep_iata, None

    # Pattern: flights to X
    match = re.search(rf"\bto\s+(.+?){boundary_words}", q_lower)

    if match:
        dest_text = match.group(1)
        arr_iata = resolve_location_to_iata(dest_text)
        return None, arr_iata

    # Fallback: find country/city mentions
    mentions = find_location_mentions(q)

    if len(mentions) >= 2:
        dep_iata = resolve_location_to_iata(mentions[0])
        arr_iata = resolve_location_to_iata(mentions[1])
        return dep_iata, arr_iata

    if len(mentions) == 1:
        arr_iata = resolve_location_to_iata(mentions[0])
        return DEFAULT_ORIGIN_IATA, arr_iata

    return None, None


def extract_requested_flight_limit(
    query: str,
    default_limit: int = DEFAULT_FLIGHT_LIMIT,
    max_limit: int = MAX_FLIGHT_DISPLAY_LIMIT,
) -> tuple[int, int | None]:
    """
    Extract a user-requested number of flights (e.g. '5 flights', 'top 8 flights').
    Returns (effective_display_limit, explicit_requested_or_none).
    """
    q_lower = (query or "").lower()
    patterns = [
        r"\b(?:show|find|get|give|list|display|return|top|first)\s+(?:me\s+)?(\d{1,3})\s+(?:available\s+|live\s+|direct\s+|operating\s+)?flights?\b",
        r"\b(\d{1,3})\s+(?:available\s+|live\s+|direct\s+|operating\s+)?flights?\b",
        r"\b(?:limit|max|maximum|up to)\s+(\d{1,3})\s+flights?\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, q_lower)
        if match:
            requested = int(match.group(1))
            if requested > 0:
                return min(requested, max_limit), requested

    return default_limit, None


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _analyze_flight_timing(dep_scheduled: str | None, arr_scheduled: str | None) -> dict:
    dep_dt = _parse_iso_datetime(dep_scheduled)
    arr_dt = _parse_iso_datetime(arr_scheduled)
    if not dep_dt or not arr_dt:
        return {
            "is_overnight": False,
            "is_late_arrival": False,
            "timing_note": "",
        }

    is_overnight = arr_dt.date() > dep_dt.date()
    is_late_arrival = arr_dt.hour >= 21 or arr_dt.hour < 6
    notes = []
    if is_overnight:
        notes.append(
            f"Overnight flight (departs {dep_dt.strftime('%Y-%m-%d %H:%M')}, "
            f"arrives next day {arr_dt.strftime('%Y-%m-%d %H:%M')})"
        )
    elif is_late_arrival:
        notes.append(
            f"Late-night/early-morning arrival ({arr_dt.strftime('%Y-%m-%d %H:%M')})"
        )
    return {
        "is_overnight": is_overnight,
        "is_late_arrival": is_late_arrival,
        "timing_note": "; ".join(notes),
    }


def _deduplicate_and_group_flights(raw_flights: list[dict]) -> list[dict]:
    """
    Separate operating flights from codeshare marketing records so codeshares are
    never presented as independent operating flights.
    """
    operating_by_key: dict[tuple[str, str], dict] = {}
    ordered_entries: list[dict] = []
    codeshare_only_groups: dict[tuple[str, str], dict] = {}

    # Pass 1: collect operating flights (codeshared is None/empty)
    for flight in raw_flights:
        flight_info = flight.get("flight") or {}
        if flight_info.get("codeshared"):
            continue

        dep = flight.get("departure") or {}
        dep_sched = str(dep.get("scheduled") or "")
        flight_id = str(
            flight_info.get("iata")
            or flight_info.get("icao")
            or flight_info.get("number")
            or ""
        ).upper()
        key = (flight_id, dep_sched)

        if flight_id and key in operating_by_key:
            continue

        entry = {
            "flight": flight,
            "is_codeshare": False,
            "operating_airline": None,
            "operating_flight": None,
            "marketing_codeshares": [],
        }
        if flight_id:
            operating_by_key[key] = entry
        ordered_entries.append(entry)

    # Pass 2: attach codeshares to operating flight if present, or group by operating carrier
    for flight in raw_flights:
        flight_info = flight.get("flight") or {}
        codeshared = flight_info.get("codeshared")
        if not codeshared:
            continue

        dep = flight.get("departure") or {}
        dep_sched = str(dep.get("scheduled") or "")
        marketing_id = str(
            flight_info.get("iata")
            or flight_info.get("icao")
            or flight_info.get("number")
            or ""
        ).upper()
        marketing_airline = (flight.get("airline") or {}).get("name") or ""
        marketing_label = f"{marketing_airline} {marketing_id}".strip()

        op_flight_id = str(
            codeshared.get("flight_iata")
            or codeshared.get("flight_icao")
            or codeshared.get("flight_number")
            or ""
        ).upper()
        op_airline = codeshared.get("airline_name") or codeshared.get("airline_iata") or "Operating carrier"
        op_key = (op_flight_id, dep_sched)

        if op_flight_id and op_key in operating_by_key:
            existing = operating_by_key[op_key]
            if marketing_label and marketing_label not in existing["marketing_codeshares"]:
                existing["marketing_codeshares"].append(marketing_label)
        elif op_flight_id and op_key in codeshare_only_groups:
            existing = codeshare_only_groups[op_key]
            if marketing_label and marketing_label not in existing["marketing_codeshares"]:
                existing["marketing_codeshares"].append(marketing_label)
        else:
            entry = {
                "flight": flight,
                "is_codeshare": True,
                "operating_airline": op_airline,
                "operating_flight": op_flight_id,
                "marketing_codeshares": [marketing_label] if marketing_label else [],
            }
            if op_flight_id:
                codeshare_only_groups[op_key] = entry
            ordered_entries.append(entry)

    return ordered_entries


def format_flight(flight: dict, entry_meta: dict | None = None):
    airline = (flight.get("airline") or {}).get("name") or "Unknown airline"
    flight_info = flight.get("flight") or {}
    flight_number = (
        flight_info.get("iata")
        or flight_info.get("icao")
        or flight_info.get("number")
        or "Unknown"
    )
    status = flight.get("flight_status") or "Unknown"

    dep = flight.get("departure") or {}
    arr = flight.get("arrival") or {}

    dep_airport = dep.get("airport") or "Unknown departure airport"
    dep_iata = dep.get("iata") or "Unknown"
    dep_terminal = dep.get("terminal")
    dep_gate = dep.get("gate")
    dep_scheduled = dep.get("scheduled") or "Unknown"
    dep_delay = dep.get("delay")

    arr_airport = arr.get("airport") or "Unknown arrival airport"
    arr_iata = arr.get("iata") or "Unknown"
    arr_terminal = arr.get("terminal")
    arr_gate = arr.get("gate")
    arr_scheduled = arr.get("scheduled") or "Unknown"
    arr_delay = arr.get("delay")

    dep_extras = []
    if dep_terminal:
        dep_extras.append(f"Term {dep_terminal}")
    if dep_gate:
        dep_extras.append(f"Gate {dep_gate}")
    if dep_delay is not None:
        dep_extras.append(f"Delay {dep_delay}m")
    dep_extra_str = f" ({', '.join(dep_extras)})" if dep_extras else ""

    arr_extras = []
    if arr_terminal:
        arr_extras.append(f"Term {arr_terminal}")
    if arr_gate:
        arr_extras.append(f"Gate {arr_gate}")
    if arr_delay is not None:
        arr_extras.append(f"Delay {arr_delay}m")
    arr_extra_str = f" ({', '.join(arr_extras)})" if arr_extras else ""

    timing = _analyze_flight_timing(dep_scheduled, arr_scheduled)

    lines = [f"- **{airline} ({flight_number})** | Status: {status}"]
    lines.append(
        f"  Dep: {dep_airport} ({dep_iata}) @ {dep_scheduled}{dep_extra_str}"
    )
    lines.append(
        f"  Arr: {arr_airport} ({arr_iata}) @ {arr_scheduled}{arr_extra_str}"
    )

    if entry_meta:
        if entry_meta.get("is_codeshare"):
            op_air = entry_meta.get("operating_airline") or "Unknown"
            op_flt = entry_meta.get("operating_flight") or ""
            lines.append(
                f"  Codeshare: Marketed as {airline} {flight_number}; operated by {op_air} {op_flt}".strip()
            )
        elif entry_meta.get("marketing_codeshares"):
            codes = ", ".join(entry_meta["marketing_codeshares"][:4])
            lines.append(
                f"  Operating flight ({airline} {flight_number}); also marketed as codeshares: {codes}"
            )

    if timing["timing_note"]:
        lines.append(f"  Timing note: {timing['timing_note']}")

    return "\n".join(lines)


def search_flights_structured(query: str, limit: int | None = None) -> dict:
    """
    Query AviationStack directly, deduplicate codeshares, respect user-requested
    count (default 10), and return structured metadata + compact formatted text.
    """
    if not API_KEY:
        msg = (
            "Flight API error: AVIATIONSTACK_API_KEY is missing.\n"
            "Please add this in your .env file:\n"
            "AVIATIONSTACK_API_KEY=your_api_key_here"
        )
        return {
            "text": msg,
            "count": 0,
            "total_available": 0,
            "has_overnight": False,
            "error": True,
        }

    default_or_requested, explicit_requested = extract_requested_flight_limit(query)
    display_limit = min(limit, MAX_FLIGHT_DISPLAY_LIMIT) if limit is not None else default_or_requested
    # Fetch extra records in the same single API call so codeshare duplicates
    # do not reduce the number of distinct operating flights shown.
    api_fetch_limit = min(max(display_limit * 3, 30), 100)

    dep_iata, arr_iata = parse_route(query)

    params = {
        "access_key": API_KEY,
        "limit": api_fetch_limit,
    }

    if dep_iata:
        params["dep_iata"] = dep_iata

    if arr_iata:
        params["arr_iata"] = arr_iata

    try:
        response = requests.get(BASE_URL, params=params, timeout=30)
        data = response.json()
    except requests.exceptions.RequestException as e:
        return {
            "text": f"Flight API request failed: {e}",
            "count": 0,
            "total_available": 0,
            "has_overnight": False,
            "error": True,
        }
    except ValueError:
        return {
            "text": "Flight API returned invalid JSON.",
            "count": 0,
            "total_available": 0,
            "has_overnight": False,
            "error": True,
        }

    if "error" in data:
        error = data["error"]
        msg = (
            "Flight API error:\n"
            f"Code: {error.get('code', 'Unknown')}\n"
            f"Message: {error.get('message', 'Unknown error')}"
        )
        return {
            "text": msg,
            "count": 0,
            "total_available": 0,
            "has_overnight": False,
            "error": True,
        }

    raw_flight_data = data.get("data", []) or []
    pagination = data.get("pagination", {}) or {}
    total_available = pagination.get("total")

    if not raw_flight_data:
        route_text = ""
        if dep_iata and arr_iata:
            route_text = f" for route {dep_iata} to {arr_iata}"
        elif dep_iata:
            route_text = f" from {dep_iata}"
        elif arr_iata:
            route_text = f" to {arr_iata}"

        msg = (
            f"No live flight data found{route_text}.\n"
            "Note: AviationStack provides live/scheduled status data only (no ticket prices, "
            "no bookable seat inventory, and date-specific filtering is unavailable on this plan)."
        )
        return {
            "text": msg,
            "count": 0,
            "total_available": total_available or 0,
            "has_overnight": False,
            "error": False,
        }

    grouped_entries = _deduplicate_and_group_flights(raw_flight_data)
    selected_entries = grouped_entries[:display_limit]

    has_overnight = any(
        _analyze_flight_timing(
            (e["flight"].get("departure") or {}).get("scheduled"),
            (e["flight"].get("arrival") or {}).get("scheduled"),
        )["is_overnight"]
        for e in selected_entries
    )

    route_info = "Global live flights"
    if dep_iata and arr_iata:
        route_info = f"Live/scheduled flights from {dep_iata} to {arr_iata}"
    elif dep_iata:
        route_info = f"Live/scheduled flights from {dep_iata}"
    elif arr_iata:
        route_info = f"Live/scheduled flights to {arr_iata}"

    batch_parts = [
        f"Showing {len(selected_entries)} distinct flight(s)"
        f" (from {len(grouped_entries)} unique flights / {len(raw_flight_data)} API records fetched)"
    ]
    if total_available is not None:
        batch_parts.append(f"Total matching records reported by AviationStack: {total_available}")
    if explicit_requested and explicit_requested > MAX_FLIGHT_DISPLAY_LIMIT:
        batch_parts.append(
            f"Displayed first batch of {len(selected_entries)} (requested {explicit_requested})"
        )

    header = (
        f"{route_info}\n"
        + " | ".join(batch_parts)
        + "\nNote: AviationStack returns live/scheduled flight records only — not bookable ticket inventory, "
        "guaranteed future availability, or ticket prices. Date-specific filtering is not applied."
    )

    formatted_flights = [
        format_flight(entry["flight"], entry) for entry in selected_entries
    ]
    text = f"{header}\n\n" + "\n\n".join(formatted_flights)

    return {
        "text": text,
        "count": len(selected_entries),
        "unique_in_batch": len(grouped_entries),
        "total_available": total_available,
        "has_overnight": has_overnight,
        "dep_iata": dep_iata,
        "arr_iata": arr_iata,
        "error": False,
    }


def search_flights(query: str, limit: int | None = None):
    return search_flights_structured(query, limit=limit)["text"]


if __name__ == "__main__":
    print(search_flights("Plan a 7 days Japan trip from Bangladesh"))
    print("\n" + "=" * 80 + "\n")
    print(search_flights("all country flight info"))