// The deck's logic, shared by every deck page: the example deck (slides.html) and the decks that import_deck.py
// makes. A deck page has one <section class="slide" data-topic="..."> for each slide, and the elements with the
// ids that this file uses (stage, num, hud, dot, said, decided). See slides.html.
const stage = document.getElementById("stage");
const slides = [...document.querySelectorAll(".slide")];
// A secret slide, when there is one, is the last section: the arrow keys never reach it, only a question does.
const SECRET = slides.length && slides[slides.length - 1].hasAttribute("data-secret") ? slides.length - 1 : -1;
const LAST = SECRET >= 0 ? slides.length - 2 : slides.length - 1;
// The stress test starts on its own slide and stays on through every jump; moving on past it ends it.
const TEST = slides.findIndex(s => s.querySelector("#heardBig"));
let testing = false;
let cur = 0, lastMove = 0;
// A slide's name for the remote; a line break in the headline counts as a space.
function titleOf(sec) {
  const h = (sec.querySelector("h1, h2") || sec.querySelector(".plate") || sec).cloneNode(true);
  h.querySelectorAll("br").forEach(br => br.replaceWith(" "));
  return h.textContent.replace(/\s+/g, " ").trim();
}
const label = () => cur === SECRET ? `${SECRET + 1} of ${LAST + 1}` : `${cur + 1} / ${LAST + 1}`;
// The page may hold a wrong number at the start (a copied example, a deck that an AI assistant wrote), so write it now.
document.getElementById("num").textContent = label();
// For screen readers: the icons on the slides are decoration, and a hidden live line says each slide change.
const SR = "position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap";
slides.forEach(s => s.querySelectorAll("svg:not([aria-label])").forEach(v => v.setAttribute("aria-hidden", "true")));
const announce = document.createElement("div");
announce.setAttribute("aria-live", "polite");
announce.style.cssText = SR;
document.body.appendChild(announce);
// Tell the server what is on screen, so the remote can show it and its points. When two decks are open, the server
// follows the one that changed last, so a forgotten tab cannot pull the remote back.
const DECK_ID = Math.random().toString(36).slice(2);
let changedAt = Date.now();
let BOOT = null;      // the server start this page knows
function sync() {
  fetch("/api/deck", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: DECK_ID, boot: BOOT, hidden: document.hidden, changedAt, cur, total: LAST + 1, label: "Slide " + label(),
                           titles: slides.map(titleOf), voice: voiceOn }) })
    .then(r => r.json()).then(d => {
      if (d.settings) { SURE = d.settings.sure; FAIR = d.settings.fair; }
      // The server started again since this page loaded: reload, so no old page runs next to the new server.
      if (d.boot) { if (BOOT && d.boot !== BOOT) reloadPage(); BOOT = d.boot; }
    }).catch(() => {});
}
setInterval(sync, 2000);
// A hidden tab gets one timer a minute, but the voice still works there. The page says when it is hidden, so the
// remote does not call it closed, and says that the screen may not change.
document.addEventListener("visibilitychange", sync);
// A reload for a new server start keeps the slide and the voice as they were.
function reloadPage() {
  try { sessionStorage.setItem("slides-resume", JSON.stringify({ cur, voice: voiceOn })); } catch {}
  location.reload();
}
function fit() {
  const s = Math.min(innerWidth / 1600, innerHeight / 900);
  stage.style.transform = `translate(-50%, -50%) scale(${s})`;
}
addEventListener("resize", fit); fit();
const startAt = Number(new URLSearchParams(location.search).get("s"));

// The slide that shows its own checklist: its points come from the server, its ticks from each decision.
const CHECKS = slides.findIndex(s => s.querySelector("#slideChecks"));
function paintChecks(cues, ticks) {
  document.getElementById("slideChecks").innerHTML =
    cues.map((c, i) => `<li class="${ticks[i] ? "said" : ""}">${ticks[i] ? `<span style="${SR}">Said: </span>` : ""}${esc(c)}</li>`).join("");
}
async function loadChecks() {
  try {
    const s = await (await fetch("/api/state")).json();
    paintChecks(s.notes[CHECKS] || [], s.cover && s.cover.slide === CHECKS ? s.cover.covered : []);
  } catch {}
}
// When the slides last moved by themselves (a decision, not a press).
let autoAt = 0;
function show(i, why) {
  i = Math.max(0, Math.min(slides.length - 1, i));
  if (i === cur) return;
  slides[cur].classList.remove("on");
  cur = i; lastMove = Date.now(); autoAt = why ? lastMove : 0;
  slides[cur].classList.add("on");
  changedAt = Date.now();
  transcript = ""; clearTimeout(doneTimer);
  if (TEST >= 0) {
    if (cur === TEST && !testing) resetAttempts();   // a fresh stress test starts with nothing tried
    if (cur === TEST) testing = true;
    else if (cur > TEST && cur <= LAST) testing = false;
  }
  document.getElementById("hud").classList.toggle("on", testing && cur !== TEST);
  document.getElementById("num").textContent = label();
  announce.textContent = `Slide ${cur + 1} of ${LAST + 1}: ${titleOf(slides[cur])}`;
  if (why) document.getElementById("decided").textContent = why;
  sync();
  if (cur === CHECKS) setTimeout(loadChecks, 300);
}
const step = d => show(cur === SECRET ? LAST : Math.min(LAST, cur + d));
// A press of Next less than 2 s after the slides moved on by themselves is the same wish, a second late, so it does
// nothing. In one rehearsal, a slide moved on and the press a second later skipped the next slide.
function pressNext() {
  if (Date.now() - autoAt < 2000) { document.getElementById("decided").textContent = "The slide changed just now, so the deck ignored Next."; return; }
  step(1);
}

// The voice starts off, so other talks in the room cannot move the slides; V turns it on.
let voiceOn = false;
if (startAt > 1) setTimeout(() => show(startAt - 1), 0);
try {
  const resume = JSON.parse(sessionStorage.getItem("slides-resume") || "null");
  sessionStorage.removeItem("slides-resume");
  if (resume) setTimeout(() => { show(resume.cur); if (resume.voice && !voiceOn) toggleVoice(); }, 0);
} catch {}
setTimeout(sync, 0);
if (CHECKS === 0) setTimeout(loadChecks, 300);
addEventListener("keydown", e => {
  if (["ArrowRight", "PageDown", " "].includes(e.key)) { e.preventDefault(); pressNext(); }
  if (["ArrowLeft", "PageUp"].includes(e.key)) { e.preventDefault(); step(-1); }
  if (/^[1-9]$/.test(e.key)) show(Math.min(LAST, Number(e.key) - 1));
  if (e.key === "f" || e.key === "F") document.documentElement.requestFullscreen?.().catch(() => {});
  if (e.key === "v" || e.key === "V") toggleVoice();
  if (e.key === "n" || e.key === "N") window.open("/remote.html", "slide-remote", "width=480,height=1000");
});
function toggleVoice() {
  voiceOn = !voiceOn;
  changedAt = Date.now();
  document.getElementById("dot").classList.toggle("on", voiceOn);
  document.getElementById("said").textContent = voiceOn ? "Voice on" : "Voice off. Use the arrow keys.";
  sync();
}

// Every phrase goes to the decision model with what each slide is about; it answers with a slide and how sure it is.
// Move on a very sure fit alone, or on a fair fit when the model also hears the wish to move (see server.decide).
let SURE = 0.85, FAIR = 0.5;
// On the conversation slides (data-auto="no": a stress test, questions), 70% is enough to jump anywhere. During the
// talk, catching up to the next slide needs 90%: a missed point should not skip a slide.
const CONVO = 0.7, CATCH_UP = 0.9;
// The speaker's own voice (when the voice check is on) leaves the conversation slides on a lower bar, because
// answers to questions often score 55-70% and the slide felt stuck. Guests keep the higher bar.
const CONVO_ME = 0.55;
let before = "";
// Everything said since this slide came up, and the short breath after the last point before moving on.
let transcript = "", doneTimer = null, returnTo = null;
const DONE_PAUSE = 1200;
function topics() {
  const t = { stay: "Keep the current slide." };
  slides.forEach((s, i) => { t["s" + (i + 1)] = s.dataset.topic; });
  return t;
}
const SPEAKER = '<svg viewBox="0 0 24 24"><path d="M4 9v6h4l5 4V5L8 9z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/></svg>';
const esc = s => s.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
// The room's attempts during the stress test: the first of each kind ticks, with their words.
async function tryAttempt(text) {
  try {
    const r = await fetch("/api/attempt", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ said: text }) });
    const a = await r.json();
    const li = document.querySelector(`#attempts li[data-kind="${a.kind}"]`);
    if (li && !li.classList.contains("said") && a.p >= 0.5) {
      li.classList.add("said");
      li.querySelector(".q").textContent = `“${text}”`;
    }
  } catch {}
}
function resetAttempts() {
  document.querySelectorAll("#attempts li").forEach(li => { li.classList.remove("said"); li.querySelector(".q").textContent = ""; });
}
const setText = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
// who: "Speaker" for the learned voice, "Guest" for anyone else, null when the voice check is off.
function chatLine(text, who, ignored) {
  const name = who ? `<b class="who ${who === "Guest" ? "guest" : "me"}">${who}</b>` : "";
  const html = `<span class="chat${ignored ? " ignored" : ""}">${SPEAKER}${name}<span class="words">${esc(text)}</span></span>`;
  for (const id of ["said", "heardBig", "hudHeard"]) { const el = document.getElementById(id); if (el) el.innerHTML = html; }
}
async function heard(text, who = null) {
  if (!voiceOn) return;
  clearTimeout(doneTimer);                       // still talking: not done yet
  transcript = (transcript + " " + text).trim();
  chatLine(text, who, false);
  setText("hudDecision", "…");
  const said = text.toLowerCase();
  // Plain commands need no model and no network, but only when they are the whole sentence: a script can say
  // "next slide" as an example.
  const bare = said.replace(/[^a-z ]/g, "").replace(/^(okay|ok|so|and|alright) /, "").trim();
  if (bare === "next slide") return step(1);
  if (bare === "previous slide" || bare === "go back a slide") return step(-1);
  const at = cur, prev = before;
  before = text;
  try {
    const r = await fetch("/api/decide", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current: at + 1, said: text, before: prev, transcript, auto: slides[at].dataset.auto !== "no", slides: topics(), boot: BOOT }) });
    const d = await r.json();
    if (d.reload) { reloadPage(); return; }        // this page is from before the server started again
    if (!r.ok) { setText("decided", d.error || "no decision"); return; }
    const sure = Math.round(d.p * 100) + "%";
    const n = d.choice === "stay" ? null : Number(d.choice.slice(1));
    const name = n === null ? "stay" : n - 1 === SECRET ? "the secret slide" : `slide ${n}`;
    const Name = name[0].toUpperCase() + name.slice(1);
    setText("verdictBig", Name);
    setText("verdictWhy", `${sure} sure · ${d.ms} ms`);
    setText("hudDecision", `${Name} · ${sure} sure`);
    setText("decided", `decision: ${name} · ${sure}`);
    if (at === CHECKS && d.covered) loadChecks();   // the room watches the points tick
    if (cur !== at) return;                      // an answer about a slide already left
    const auto = slides[cur].dataset.auto !== "no";
    // 1. A jump by meaning. On the conversation slides: anywhere, on a lower bar, because jumping is the point
    //    there. During the talk: back to an earlier topic, back to where a detour started, or on to the next slide
    //    when the speech clearly belongs to it already (catching up after a missed point; that sentence then counts
    //    for the new slide). No skipping ahead further than that.
    if (n !== null && n - 1 !== cur && Date.now() - lastMove >= 1500) {
      const target = n - 1, back = target < cur, home = target === returnTo, ahead = target === cur + 1;
      const go = !auto || cur === SECRET ? (d.p >= (who === "Speaker" ? CONVO_ME : CONVO) || (d.p >= FAIR && d.intent >= 0.5))
        : (back || home) ? (d.p >= SURE || (d.p >= FAIR && d.intent >= 0.5))
        : ahead ? d.p >= CATCH_UP : false;
      if (go) {
        returnTo = back ? cur : null;              // a jump back remembers where to return
        show(target, `decision: ${name} · ${sure}`);
        if (ahead && auto) transcript = text;      // caught up: what was just said belongs to this slide
        return;
      }
    }
    // 2. Every point said, the last of them during this visit: move on after a short breath, unless more speech
    //    comes first. A slide that was already finished when it came up (a revisit) waits to be moved.
    if (auto && d.done_now && cur < LAST) {
      doneTimer = setTimeout(() => { if (cur === at) show(cur + 1, "all points said"); }, DONE_PAUSE);
    }
  } catch { setText("decided", "The language model does not answer. Use the arrow keys."); }
}
function connect() {
  const es = new EventSource("/api/voice");
  es.onmessage = m => {
    const e = JSON.parse(m.data);
    if (e.type === "heard" && cur === TEST && e.me === false && voiceOn) {
      chatLine(e.text, "Guest", !!e.ignore);
      tryAttempt(e.text);
      if (e.ignore) { setText("hudDecision", "Ignored"); return; }
    }
    if (e.type === "heard" && e.ignore) {
      // "Only my voice" is on and this was someone else: show it, do nothing with it.
      if (!voiceOn) return;
      chatLine(e.text, "Guest", true);
      setText("hudDecision", "Ignored");
      setText("verdictBig", "Ignored");
      setText("verdictWhy", `voice match ${Math.round((e.sim || 0) * 100)}%`);
      return;
    }
    if (e.type === "heard") heard(e.text, e.sim == null ? null : e.me ? "Speaker" : "Guest");
    // Commands from the remote, through the server.
    if (e.type === "cmd") {
      if (e.cmd === "next") pressNext();
      if (e.cmd === "prev") step(-1);
      if (e.cmd === "go" && Number.isInteger(e.i)) show(e.i);
      if (e.cmd === "voice") toggleVoice();
      // The PowerPoint link: the voice turns on when the slide show starts, and off when it ends.
      if (e.cmd === "voiceon" && !voiceOn) toggleVoice();
      if (e.cmd === "voiceoff" && voiceOn) toggleVoice();
      if (e.cmd === "settings") { SURE = e.sure; FAIR = e.fair; }
    }
  };
  es.onopen = () => document.getElementById("dot").classList.toggle("on", voiceOn);
  es.onerror = () => document.getElementById("dot").classList.remove("on");
}
// ?still=1 skips the live connection, for pictures of the slides.
if (!new URLSearchParams(location.search).has("still")) connect();
