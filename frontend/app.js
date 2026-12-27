const API_URL = "https://krkymxwna73fsyid7vwgxvarkq0sqmxs.lambda-url.us-east-1.on.aws";
let demoToken = localStorage.getItem("demo_token") || null;

const authSection = document.getElementById("auth-section");
const mainAppSection = document.getElementById("main-app-section");
const tokenInput = document.getElementById("token-input");
const loginBtn = document.getElementById("login-btn");
const authError = document.getElementById("auth-error");

const queryForm = document.getElementById("query-form");
const queryInput = document.getElementById("query-input");
const submitBtn = document.getElementById("submit-btn");
const resultCard = document.getElementById("result-card");
const statusMessage = document.getElementById("status-message");
const answerZone = document.getElementById("answer-zone");
const citationZone = document.getElementById("citation-zone");
const citationList = document.getElementById("citation-list");

const SOURCE_NAMES = {
  "AML-1.pdf": "HKMA SPM AML-1 (Supervisory Approach)",
  "AML-2.pdf": "HKMA AML/CFT Guideline (AIs)",
  "AML-Guideline-for-LCs-and-SFC-licensed-VASPs_Eng_1-Jun-2023.pdf": "SFC AML/CFT Guideline (2023)"
};

// Outcome of the stream in flight: "done", "error", or null while still open.
let streamOutcome = null;

if (demoToken) {
  showApp();
}

loginBtn.addEventListener("click", async () => {
  const token = tokenInput.value.trim();
  if (!token) return;
  try {
    const res = await fetch(`${API_URL}/verify`, {
      headers: { "X-Demo-Token": token }
    });

    if (res.ok) {
      demoToken = token;
      localStorage.setItem("demo_token", token);
      authError.setAttribute("hidden", "true");
      showApp();
    } else {
      authError.removeAttribute("hidden");
    }
  } catch {
    authError.removeAttribute("hidden");
  }
});

queryForm.addEventListener("submit", () => {
  const question = queryInput.value.trim();
  if (question) askQuestion(question);
});

function showApp() {
  authSection.setAttribute("hidden", "true");
  mainAppSection.removeAttribute("hidden");
}

function showAuth() {
  localStorage.removeItem("demo_token");
  demoToken = null;
  mainAppSection.setAttribute("hidden", "true");
  authSection.removeAttribute("hidden");
  authError.removeAttribute("hidden");
}

// Status line under the card header. Built with textContent, never innerHTML (ADR-023).
function showStatus(text, { error = false, busy = false } = {}) {
  const span = document.createElement("span");
  span.textContent = text;
  if (error) span.style.color = "red";
  if (busy) span.setAttribute("aria-busy", "true");
  statusMessage.replaceChildren(span);
  statusMessage.removeAttribute("hidden");
}

function hideStatus() {
  statusMessage.setAttribute("hidden", "true");
}

// ----------------------------------------------------
// Send query and parse the SSE stream
// ----------------------------------------------------
async function askQuestion(question) {
  // Reset UI state
  resultCard.removeAttribute("hidden");
  showStatus("Analyzing regulatory sources...", { busy: true });
  streamOutcome = null;
  answerZone.textContent = "";
  citationZone.setAttribute("hidden", "true");
  citationList.innerHTML = "";
  submitBtn.setAttribute("disabled", "true");

  try {
    // POST with a JSON body: a question in the URL would be written to server access logs.
    const res = await fetch(`${API_URL}/query`, {
      method: "POST",
      headers: { "X-Demo-Token": demoToken, "Content-Type": "application/json" },
      body: JSON.stringify({ question })
    });

    if (res.status === 401) {
      showAuth(); // Bad or expired token: back to login
      return;
    }
    if (!res.ok) {
      throw new Error(`Server returned status ${res.status}`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    // The status line stays up until the first event arrives (see handleSSEMessage).
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });

      // Extract every complete SSE message (delimited by \n\n) from the buffer
      let boundaryIndex;
      while ((boundaryIndex = buffer.indexOf("\n\n")) !== -1) {
        // Take the first complete message
        const rawMessage = buffer.substring(0, boundaryIndex).trim();
        // Keep the remainder for the next chunk
        buffer = buffer.substring(boundaryIndex + 2);

        if (rawMessage) {
          handleSSEMessage(rawMessage);
        }
      }
    }

    // The server ends every stream with `done` or `error`. Getting neither means the
    // connection dropped (timeout, network), so say so rather than leave an empty or
    // half-finished answer on screen.
    if (!streamOutcome) {
      showStatus("Connection lost before the answer completed. Please try again.", { error: true });
    }
  } catch (err) {
    showStatus(`Error: ${err.message}`, { error: true });
  } finally {
    submitBtn.removeAttribute("disabled");
  }
}

function handleSSEMessage(raw) {
  // Example raw message:
  // event: token
  // data: {"text": "CDD measures..."}
  
  const lines = raw.split("\n");
  let eventName = "";
  let dataStr = "";

  lines.forEach(line => {
    if (line.startsWith("event:")) {
      eventName = line.replace("event:", "").trim();
    } else if (line.startsWith("data:")) {
      dataStr = line.replace("data:", "").trim();
    }
  });

  if (!eventName || !dataStr) return;

  try {
    const data = JSON.parse(dataStr);

    switch (eventName) {
      case "token":
        hideStatus();
        answerZone.textContent += data.text;
        break;

      case "done":
        streamOutcome = "done";
        hideStatus();
        if (!data.refused && data.citations?.length) {
            renderCitations(data.citations);
            citationZone.removeAttribute("hidden");
        }
        break;

      case "error":
        streamOutcome = "error";
        showStatus(
          data.request_id ? `${data.message} (ref: ${data.request_id})` : data.message,
          { error: true }
        );
        break;
    }
  } catch (e) {
    console.error("Failed to parse SSE JSON:", e, "Raw data:", dataStr);
  }
}

// "AML-2.pdf p.12" → { file: "AML-2.pdf", page: "12" }
function parseCitation(cite) {
  const idx = cite.lastIndexOf(" p.");
  if (idx === -1) return { file: cite, page: null };
  return { file: cite.slice(0, idx), page: cite.slice(idx + 3) };
}

function renderCitations(citations) {
  // Group by file, keeping first-seen order (= relevance order)
  const groups = new Map();
  for (const cite of citations) {
    const { file, page } = parseCitation(cite);
    if (!groups.has(file)) groups.set(file, []);
    if (page && !groups.get(file).includes(page)) groups.get(file).push(page);
  }

  citationList.innerHTML = "";
  for (const [file, pages] of groups) {
    const li = document.createElement("li");

    const name = document.createElement("strong");
    name.textContent = SOURCE_NAMES[file] || file;   // Fall back to the raw filename
    name.title = file;                                // Show raw filename on hover
    li.appendChild(name);

    if (pages.length) {
      const pageText = document.createElement("span");
      pageText.className = "citation-pages";
      pageText.textContent = ` — p.${pages.join(", p.")}`;
      li.appendChild(pageText);
    }
    citationList.appendChild(li);
  }
}
