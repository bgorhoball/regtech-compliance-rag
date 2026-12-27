// Runs the real frontend/app.js against a small fake DOM and a fake fetch. No dependencies:
//   node --test tests/frontend/app.test.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const APP = fs.readFileSync(path.join(__dirname, "../../frontend/app.js"), "utf8");
const sse = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

class El {
  constructor() { this.attrs = {}; this.children = []; this.style = {}; this.text = ""; this.value = ""; }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  get hidden() { return "hidden" in this.attrs; }
  addEventListener() {}
  appendChild(c) { this.children.push(c); }
  replaceChildren(...c) { this.children = c; this.text = ""; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this.text = String(v); this.children = []; }
  set innerHTML(v) {
    assert.equal(v, "", "innerHTML may only be used to clear an element (ADR-023)");
    this.textContent = "";
  }
}

function load(fetch) {
  const els = {};
  const storage = { demo_token: "t" };
  const context = vm.createContext({
    document: { getElementById: (id) => (els[id] ??= new El()), createElement: () => new El() },
    localStorage: {
      getItem: (k) => storage[k] ?? null,
      setItem: (k, v) => { storage[k] = v; },
      removeItem: (k) => { delete storage[k]; },
    },
    fetch, TextDecoder, console,
  });
  vm.runInContext(APP, context);
  return { ask: context.askQuestion, el: (id) => els[id], storage };
}

function streaming(...chunks) {
  const calls = [];
  const fetch = async (url, init) => {
    calls.push({ url, init });
    const body = new ReadableStream({
      start(c) { chunks.forEach((x) => c.enqueue(new TextEncoder().encode(x))); c.close(); },
    });
    return { status: 200, ok: true, body };
  };
  return { calls, app: load(fetch) };
}

test("answer and grouped citations are shown; the question is not in the URL", async () => {
  const { app, calls } = streaming(
    sse("token", { text: "CDD " }), sse("token", { text: "means\nX." }),
    sse("done", { refused: false, citations: ["AML-2.pdf p.19", "AML-2.pdf p.12"] }));
  await app.ask("What is CDD?");
  assert.equal(app.el("answer-zone").textContent, "CDD means\nX.");
  assert.ok(app.el("status-message").hidden);
  assert.ok(!app.el("citation-zone").hidden);
  assert.equal(app.el("citation-list").textContent, "HKMA AML/CFT Guideline (AIs) — p.19, p.12");
  assert.ok(calls[0].url.endsWith("/query"));
  assert.equal(calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(calls[0].init.body), { question: "What is CDD?" });
});

test("messages split across network chunks are reassembled", async () => {
  const whole = sse("token", { text: "split ok" }) + sse("done", { refused: true, citations: [] });
  const { app } = streaming(whole.slice(0, 9), whole.slice(9, 40), whole.slice(40));
  await app.ask("q");
  assert.equal(app.el("answer-zone").textContent, "split ok");
  assert.ok(app.el("citation-zone").hidden);
});

test("a server error is shown as text with its reference", async () => {
  const { app } = streaming(sse("error", { message: "<b>Failed</b>", request_id: "ab12cd34" }));
  await app.ask("q");
  assert.ok(!app.el("status-message").hidden);
  assert.equal(app.el("status-message").textContent, "<b>Failed</b> (ref: ab12cd34)");
});

for (const [name, chunks] of [["empty", []], ["cut off", [sse("token", { text: "Partial" })]]]) {
  test(`${name} stream reports a lost connection`, async () => {
    const { app } = streaming(...chunks);
    await app.ask("q");
    assert.ok(!app.el("status-message").hidden);
    assert.match(app.el("status-message").textContent, /Connection lost/);
    assert.ok(!("disabled" in app.el("submit-btn").attrs));
  });
}

test("401 returns to the login screen and forgets the token", async () => {
  const app = load(async () => ({ status: 401, ok: false }));
  await app.ask("q");
  assert.ok(app.el("main-app-section").hidden);
  assert.ok(!app.el("auth-section").hidden);
  assert.equal(app.storage.demo_token, undefined);
});
