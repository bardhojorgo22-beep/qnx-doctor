// Drives the QNX Doctor report in a running Chromium-family browser over the DevTools protocol, like a person would:
// picks runs in the Run menu, drags the replay slider with the mouse, clicks Play, and collects console errors,
// script exceptions and failed requests. Node 22+ only (built-in fetch and WebSocket), no packages.
//
//   node scripts/site_check.mjs --port 9333 --url http://localhost:8000/qnx-doctor/report/
//
// Prints one JSON object; exit 0 when every check passed, 1 otherwise. Started by scripts/site_check.py.
const args = Object.fromEntries(process.argv.slice(2).reduce((a, v, i, all) =>
  (v.startsWith("--") ? a.concat([[v.slice(2), all[i + 1]]]) : a), []));
const PORT = args.port || 9333, URL = args.url;
if (!URL) { console.error("usage: node site_check.mjs --port N --url URL"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const tab = await (await fetch(`http://localhost:${PORT}/json/new?about:blank`, { method: "PUT" })).json();
const ws = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
let id = 0;
const waiting = new Map(), problems = [], requests = [];
ws.onmessage = (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && waiting.has(msg.id)) { waiting.get(msg.id)(msg); waiting.delete(msg.id); return; }
  const p = msg.params || {};
  if (msg.method === "Runtime.exceptionThrown") problems.push("exception: " + (p.exceptionDetails.exception?.description || p.exceptionDetails.text));
  if (msg.method === "Runtime.consoleAPICalled" && (p.type === "error" || p.type === "assert"))
    problems.push("console.error: " + p.args.map((a) => a.value ?? a.description).join(" "));
  if (msg.method === "Log.entryAdded" && p.entry.level === "error" && !/live\.js/.test(p.entry.url || ""))
    problems.push("log: " + p.entry.text + (p.entry.url ? " (" + p.entry.url + ")" : ""));
  if (msg.method === "Network.responseReceived") {
    requests.push(p.response.status + " " + p.response.url);
    if (p.response.status >= 400 && !/live\.js/.test(p.response.url)) problems.push("HTTP " + p.response.status + " " + p.response.url);
  }
  if (msg.method === "Network.loadingFailed" && !/live\.js/.test(p.errorText + (p.requestId || ""))) problems.push("load failed: " + p.errorText);
};
function send(method, params = {}) {
  return new Promise((ok) => { const i = ++id; waiting.set(i, ok); ws.send(JSON.stringify({ id: i, method, params })); });
}
async function js(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.result.exceptionDetails) throw new Error("evaluate failed: " + expr + ": " + r.result.exceptionDetails.text);
  return r.result.result.value;
}
async function until(expr, ms = 8000) {
  for (const t0 = Date.now(); Date.now() - t0 < ms; await sleep(100)) if (await js(expr)) return true;
  return false;
}
async function mouse(type, x, y) {
  await send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1 });
}
const state = () => js(`({ run: document.body.getAttribute("data-run"), meta: document.getElementById("meta").textContent,
  t: document.getElementById("tRead").textContent, play: document.getElementById("playBtn").textContent,
  edges: [...document.querySelectorAll("g.redge")].map(g => g.getAttribute("data-on") + g.getAttribute("data-red")).join(","),
  verdict: document.getElementById("vTitle").textContent, pageErrors: window.QNX_DOCTOR_ERRORS || ["error collector missing"] })`);

const checks = [];
const check = (name, ok, detail) => checks.push({ name, ok: !!ok, detail });
await send("Runtime.enable"); await send("Log.enable"); await send("Network.enable"); await send("Page.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1100, height: 900, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: URL });
check("page loads and renders the default run", await until(`/run=|^$/.test(location.hash) && !!document.getElementById("tRead") && /t = /.test(document.getElementById("tRead").textContent)`),
  await js("location.href"));
const first = await state();
check("opens on the buggy deadlock_demo run with a red verdict", /^deadlock_demo-/.test(first.run || "") && /DEADLOCK/.test(first.verdict), first.run + " | " + first.verdict);

// Run menu: every saved run is listed; pick another one, then come back
const options = await js(`[...document.getElementById("runSel").options].map(o => o.value)`);
const runs = await js(`(window.QNX_DOCTOR_RUNS || []).length`);
check("run menu lists the saved runs", runs > 0 && options.length === runs + 2, `${runs} runs, ${options.length} menu entries`);
const other = options.find((v) => /^inversion_demo-/.test(v)) || options.find((v) => v && v !== "live" && v !== first.run);
await js(`(() => { const s = document.getElementById("runSel"); s.value = ${JSON.stringify(other)}; s.dispatchEvent(new Event("change")); })()`);
const oldApp = JSON.stringify(first.meta.split(" ")[0]);
const switched = await until(`document.body.getAttribute("data-run") === ${JSON.stringify(other)} && document.getElementById("meta").textContent.split(" ")[0] !== ${oldApp}`);
const s2 = await state();
check("picking a run in the menu loads it from runs/", switched && s2.meta.split(" ")[0] !== first.meta.split(" ")[0], other + " -> " + s2.meta);
await js(`(() => { const s = document.getElementById("runSel"); s.value = ${JSON.stringify(first.run)}; s.dispatchEvent(new Event("change")); })()`);
await until(`document.body.getAttribute("data-run") === ${JSON.stringify(first.run)}`);

// Replay slider: drag the thumb with the mouse from the left end to the right end
await js(`document.getElementById("replayCard").scrollIntoView({ block: "center" })`);
await sleep(200);
const box = await js(`(() => { const r = document.getElementById("scrub").getBoundingClientRect(); return { x: r.left, y: r.top + r.height / 2, w: r.width }; })()`);
await mouse("mousePressed", box.x + 2, box.y); await mouse("mouseReleased", box.x + 2, box.y);
await sleep(150);
const atStart = await state();
await mouse("mousePressed", box.x + 2, box.y);
for (let i = 1; i <= 20; i++) { await mouse("mouseMoved", box.x + 2 + (box.w - 4) * i / 20, box.y); await sleep(15); }
await mouse("mouseReleased", box.x + box.w - 2, box.y);
await sleep(300);
const atEnd = await state();
check("dragging the slider moves replay time", atStart.t !== atEnd.t, `${atStart.t} -> ${atEnd.t}`);
check("graph changes with the slider (edges off at the start, red loop at the end)",
  /^(00,?)+$/.test(atStart.edges) && /^(11,?)+$/.test(atEnd.edges), `start [${atStart.edges}] end [${atEnd.edges}]`);

// Play: click the button, time must move on
await mouse("mousePressed", box.x + 2, box.y); await mouse("mouseReleased", box.x + 2, box.y);
await sleep(100);
const pb = await js(`(() => { const r = document.getElementById("playBtn").getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
const before = (await state()).t;
const r0 = await js(`({ t: QNX_DOCTOR_REPLAY.time(), w: QNX_DOCTOR_REPLAY.window(), ms: QNX_DOCTOR_REPLAY.playMs })`);
const w0 = Date.now();
await mouse("mousePressed", pb.x, pb.y); await mouse("mouseReleased", pb.x, pb.y);
await sleep(1500);
const playing = await state();
const r1 = await js(`QNX_DOCTOR_REPLAY.time()`), elapsed = Date.now() - w0;
// smooth = moving at the intended speed: the window plays in PLAY_MS of wall time
const expected = (r0.w[1] - r0.w[0]) * elapsed / r0.ms, got = r1 - r0.t;
check("Play animates the replay at the intended speed", /Pause/.test(playing.play) && got > expected * 0.5 && got < expected * 1.2,
  `${before} -> ${playing.t} (${playing.play}); moved ${got.toFixed(5)} ms of trace in ${elapsed} ms, expected ~${expected.toFixed(5)}`);

const last = await state();
check("no console errors, exceptions or failed requests", problems.length === 0 && last.pageErrors.length === 0,
  problems.concat(last.pageErrors).join(" | ") || `none (${requests.length} responses)`);
const finalUrl = await js("location.href");
console.log(JSON.stringify({ url: URL, location: finalUrl, ok: checks.every((c) => c.ok), checks, requests: requests.length }, null, 1));
await send("Page.close").catch(() => {});
ws.close();
process.exit(checks.every((c) => c.ok) ? 0 : 1);
