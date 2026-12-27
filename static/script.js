const $ = (id) => document.getElementById(id);

let currentThreadId = readThread();
let waitingForApproval = false;
let progressTimer = null;

const AGENT_LABELS = {
    flight_agent: "flights",
    hotel_agent: "hotels",
    weather_agent: "weather",
    budget_agent: "budget",
    itinerary_agent: "itinerary"
};

const DAY_PATTERN = /^\s*(Day\s*\d+|Last Day)\b\s*[:.–—-]*\s*(.*)$/i;

/* Thread id: kept between visits so follow-ups continue the same conversation */

function readThread() {
    try {
        return localStorage.getItem("travel_thread_id") || null;
    } catch {
        return null;
    }
}

function saveThread(id) {
    currentThreadId = id;
    try {
        if (id) {
            localStorage.setItem("travel_thread_id", id);
        } else {
            localStorage.removeItem("travel_thread_id");
        }
    } catch {
        // Storage can be blocked; the id still works for this page view.
    }
}

/* Messages */

function showError(message) {
    $("errorBox").textContent = message;
    $("errorBox").hidden = false;
    $("errorBox").scrollIntoView({ block: "nearest" });
}

function hideError() {
    $("errorBox").hidden = true;
    $("errorBox").textContent = "";
}

function setLoading(isLoading, message = "") {
    ["sendBtn", "approveBtn", "reviseBtn", "changeBtn", "cancelChangeBtn", "newTripBtn"].forEach((id) => {
        $(id).disabled = isLoading;
    });
    $("userInput").readOnly = isLoading || waitingForApproval;
    document.body.classList.toggle("is-busy", isLoading);
    $("sendBtn").textContent = isLoading ? "Planning…" : "Plan my trip";

    clearInterval(progressTimer);
    $("progress").hidden = !isLoading;

    if (!isLoading) {
        return;
    }

    // Only the seconds change, and they are hidden from screen readers so the
    // status is announced once rather than every tick.
    const seconds = document.createElement("span");
    seconds.setAttribute("aria-hidden", "true");
    $("progress").replaceChildren(`${message} `, seconds);

    const started = Date.now();
    const tick = () => {
        seconds.textContent = `${Math.round((Date.now() - started) / 1000)}s`;
    };
    tick();
    progressTimer = setInterval(tick, 1000);
    $("progress").scrollIntoView({ block: "nearest" });
}

/* Rendering the plan */

function renderMarkdown(element, markdown) {
    // The answer mixes model output with web results, so never insert it unsanitised.
    if (window.marked && window.DOMPurify) {
        element.innerHTML = DOMPurify.sanitize(marked.parse(markdown || ""), {
            FORBID_TAGS: ["img", "style", "form", "input", "button"]
        });
    } else {
        element.innerText = markdown || "";
        return;
    }

    element.querySelectorAll("a[href]").forEach((link) => {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
    });

    element.querySelectorAll("table").forEach((table) => {
        const scroller = document.createElement("div");
        scroller.className = "table-scroll";
        table.replaceWith(scroller);
        scroller.append(table);
    });

    markDays(element);
}

// "Day 1 – Asakusa" becomes a yellow sign plus a title, whether the model wrote
// it as a heading or as a bold line on its own.
function markDays(element) {
    element.querySelectorAll("h1, h2, h3, h4, p").forEach((node) => {
        const isBoldLine = node.tagName === "P" &&
            node.children.length === 1 &&
            node.firstElementChild.tagName === "STRONG" &&
            node.textContent.trim() === node.firstElementChild.textContent.trim();

        if (node.tagName === "P" && !isBoldLine) {
            return;
        }

        const match = node.textContent.match(DAY_PATTERN);
        // "Day-by-Day Itinerary" has no number, so it never matches.
        if (!match) {
            return;
        }

        const heading = document.createElement("h3");
        heading.className = "day-heading";
        const sign = document.createElement("span");
        sign.className = "day-sign";
        sign.textContent = match[1];
        heading.append(sign);

        if (match[2]) {
            const title = document.createElement("span");
            title.textContent = match[2].replace(/:$/, "");
            heading.append(" ", title);
        }
        node.replaceWith(heading);
    });
}

function buildContents() {
    const list = $("contentsList");
    list.replaceChildren();

    $("resultBox").querySelectorAll("h1, h2, .day-heading").forEach((heading, index) => {
        heading.id = `section-${index}`;
        const item = document.createElement("li");
        const link = document.createElement("a");
        const isDay = heading.classList.contains("day-heading");
        item.className = isDay ? "day" : "";
        link.href = `#${heading.id}`;
        link.textContent = isDay
            ? heading.querySelector(".day-sign").textContent
            : heading.textContent;
        item.append(link);
        list.append(item);
    });

    $("contents").hidden = list.children.length < 2;
}

function addFact(label, value) {
    const text = Array.isArray(value) ? value.join(", ") : String(value || "").trim();
    if (!text) {
        return;
    }
    const row = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = text.charAt(0).toUpperCase() + text.slice(1);
    row.append(term, detail);
    $("tripFacts").append(row);
}

function showDetails(data) {
    const trip = data.trip_constraints || {};
    const checked = (data.selected_agents || []).map((agent) => AGENT_LABELS[agent] || agent).join(", ");

    $("tripFacts").replaceChildren();
    addFact("Length", trip.duration);
    addFact("Leaving", [trip.departure_date, trip.departure_time].filter(Boolean).join(", "));
    addFact("Return", trip.return_info);
    addFact("Budget", trip.budget);
    addFact("Style", trip.travel_style);
    addFact("Preferences", trip.special_preferences);
    addFact("Covers", checked);

    $("supervisorReasoning").textContent = data.supervisor_reasoning || "";
    $("threadInfo").textContent = `Thread ID: ${data.thread_id}`;
}

function planTitle(data) {
    const trip = data.trip_constraints || {};
    if (data.guardrail_allowed === false) {
        return "Tripzy can’t plan that";
    }
    if (trip.origin && trip.destination) {
        return `${trip.origin} to ${trip.destination}`;
    }
    return trip.destination || "Your trip";
}

function showResult(data) {
    const isDraft = Boolean(data.requires_approval);
    const isBlocked = data.guardrail_allowed === false;
    const title = planTitle(data);

    const markdown = (isDraft && data.itinerary) || data.answer || "";
    waitingForApproval = isDraft;

    renderMarkdown($("resultBox"), markdown);
    buildContents();
    showDetails(data);

    $("resultTitle").textContent = title;
    $("pdfTitle").textContent = title;
    $("planStatus").textContent = isBlocked
        ? "Request not accepted"
        : isDraft ? "Draft, waiting for your review" : "Final plan";

    document.body.classList.add("has-plan");
    document.body.classList.toggle("in-review", isDraft);
    $("resultSection").hidden = false;
    $("approvalSection").hidden = !isDraft;
    $("newTripBtn").hidden = false;
    $("planActions").hidden = isBlocked;
    toggleChangeForm(false);
    $("approvalFeedback").value = "";
    placeMessages();
    fitInput();
}

// Progress and errors belong next to the button that was pressed.
function placeMessages() {
    const home = waitingForApproval ? document.querySelector(".review-inner") : $("tripForm");
    home.append($("messages"));
}

function focusResult() {
    $("resultTitle").focus({ preventScroll: true });
    $("resultSection").scrollIntoView({ block: "start" });
}

/* Requests */

async function postJSON(url, body, fallbackError) {
    let response;
    try {
        response = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body)
        });
    } catch {
        throw new Error("Can’t reach the Tripzy server. Check that it’s running, then try again.");
    }

    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) {
        throw new Error(data.error || fallbackError);
    }
    return data;
}

async function run(message, request) {
    hideError();
    setLoading(true, message);
    let done = false;
    try {
        const data = await request();
        saveThread(data.thread_id);
        showResult(data);
        done = true;
    } catch (error) {
        showError(error.message);
    } finally {
        setLoading(false);
    }
    if (done) {
        focusResult();
    }
}

function sendMessage() {
    if ($("sendBtn").disabled) {
        return;
    }
    if (waitingForApproval) {
        showError("Approve or change the current draft first, or start a new trip.");
        return;
    }

    const message = $("userInput").value.trim();
    if (!message) {
        showError("Type where you want to go first.");
        $("userInput").focus();
        return;
    }

    run("Planning your trip with live searches, so this can take a while.", () =>
        postJSON("/api/travel", { message, thread_id: currentThreadId },
            "The plan couldn’t be made. Try again."));
}

function submitApproval(approved) {
    const feedback = $("approvalFeedback").value.trim();

    if (!approved && !feedback) {
        $("approvalFeedback").focus();
        return;
    }

    run(approved ? "Writing your final plan." : "Applying your changes.", () =>
        postJSON("/api/travel/approve", {
            thread_id: currentThreadId,
            approved,
            feedback: approved ? "" : feedback
        }, "The draft couldn’t be updated. Try again."));
}

/* Small interactions */

function toggleChangeForm(open) {
    $("changeForm").hidden = !open;
    $("reviewActions").hidden = open;
    $("changeBtn").setAttribute("aria-expanded", String(open));
    if (open) {
        $("approvalFeedback").focus();
    }
}

function fitInput() {
    const input = $("userInput");
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight}px`;
}

function startNewTrip() {
    if (waitingForApproval && !window.confirm("Discard this draft and start a new trip?")) {
        return;
    }
    saveThread(null);
    waitingForApproval = false;
    hideError();
    placeMessages();
    document.body.classList.remove("has-plan", "in-review");
    $("resultSection").hidden = true;
    $("approvalSection").hidden = true;
    $("newTripBtn").hidden = true;
    $("userInput").readOnly = false;
    $("userInput").value = "";
    fitInput();
    window.scrollTo(0, 0);
    $("userInput").focus();
}

async function copyResult() {
    try {
        await navigator.clipboard.writeText($("resultBox").innerText);
        $("copyBtn").textContent = "Copied";
        setTimeout(() => { $("copyBtn").textContent = "Copy"; }, 1400);
    } catch {
        showError("Copying was blocked by the browser. Select the text and copy it instead.");
    }
}

async function downloadPDF() {
    if (!window.html2pdf) {
        showError("The PDF tool didn’t load. Check your connection and reload the page.");
        return;
    }

    const button = $("downloadBtn");
    const content = $("pdfContent");
    button.textContent = "Preparing PDF…";
    button.disabled = true;
    content.classList.add("pdf-exporting");

    try {
        await html2pdf().set({
            margin: 0.6,
            filename: "tripzy-travel-plan.pdf",
            image: { type: "jpeg", quality: 0.98 },
            html2canvas: { scale: 2, useCORS: true, backgroundColor: "#ffffff", scrollX: 0, scrollY: 0, logging: false },
            jsPDF: { unit: "in", format: "a4", orientation: "portrait" },
            pagebreak: { mode: ["css", "legacy"], avoid: ["h1", "h2", "h3", "li", "tr", "p"] }
        }).from(content).save();
    } catch {
        showError("The PDF couldn’t be made. Try again.");
    } finally {
        content.classList.remove("pdf-exporting");
        button.textContent = "Download PDF";
        button.disabled = false;
    }
}

$("tripForm").addEventListener("submit", (event) => {
    event.preventDefault();
    sendMessage();
});

$("userInput").addEventListener("input", fitInput);
$("userInput").addEventListener("keydown", (event) => {
    // Enter sends, Shift+Enter adds a line. Ignore Enter while an IME is composing.
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendMessage();
    }
});

$("examples").addEventListener("click", (event) => {
    const button = event.target.closest("[data-prompt]");
    if (!button) {
        return;
    }
    $("userInput").value = button.dataset.prompt;
    fitInput();
    $("userInput").focus();
});

$("changeForm").addEventListener("submit", (event) => {
    event.preventDefault();
    submitApproval(false);
});
$("approveBtn").addEventListener("click", () => submitApproval(true));
$("changeBtn").addEventListener("click", () => toggleChangeForm(true));
$("cancelChangeBtn").addEventListener("click", () => {
    toggleChangeForm(false);
    $("changeBtn").focus();
});
$("newTripBtn").addEventListener("click", startNewTrip);
$("copyBtn").addEventListener("click", copyResult);
$("downloadBtn").addEventListener("click", downloadPDF);

window.addEventListener("resize", fitInput);
document.fonts.ready.then(fitInput);
fitInput();
