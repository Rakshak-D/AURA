// Aura's half of the screen: presence, conversation, approvals.

import { ApiError, del, get, post, stream } from "./api.js";
import { ModelSetup } from "./models.js";
import { Prose } from "./prose.js";
import { Signal } from "./signal.js";
import {
  Confirm, Icon, app, changed, createStore, fail, html, relativeDay, toast, useCallback, useEffect, useKey,
  useLayoutEffect, useLoad, useRef, useState, useStore,
} from "./ui.js";

const fresh = { id: null, title: null, messages: [], phase: "idle", label: null, running: false, waitingRun: null };
export const talk = createStore(fresh);
let controller = null;

// Text arriving moves the Signal directly, without re-rendering anything.
const pulseListeners = new Set();
const pulses = (listener) => {
  pulseListeners.add(listener);
  return () => pulseListeners.delete(listener);
};

const PHASE_TEXT = {
  idle: "", off: "No model connected", loading: "Waking the model", thinking: "Thinking", reading: "Looking at your day",
  searching: "Searching", acting: "Working", writing: "Writing", waiting: "Waiting for you", done: "Done", failed: "That did not work",
};

// --- running a request ----------------------------------------------------------

const amend = (change) => talk.set((now) => {
  const messages = [...now.messages];
  const last = { ...messages.at(-1) };
  last.parts = change([...last.parts]);
  messages[messages.length - 1] = last;
  return { messages };
});

function receive(kind, data) {
  if (kind === "started") {
    talk.set((now) => ({ id: data.conversation_id, title: data.title ?? now.title, waitingRun: null }));
  } else if (kind === "state") {
    talk.set({ phase: data.phase, label: data.label || null });
  } else if (kind === "delta") {
    pulseListeners.forEach((listener) => listener(data.text.length));
    amend((parts) => {
      const last = parts.at(-1);
      if (last?.type === "text") parts[parts.length - 1] = { ...last, text: last.text + data.text };
      else parts.push({ type: "text", text: data.text });
      return parts;
    });
  } else if (kind === "retract") {
    amend((parts) => {
      const last = parts.at(-1);
      if (last?.type !== "text") return parts;
      const text = last.text.slice(0, -data.characters);
      return text ? [...parts.slice(0, -1), { ...last, text }] : parts.slice(0, -1);
    });
  } else if (kind === "action") {
    placeAction(data.action);
    if (data.action.status === "done" && data.action.data.changed) changed();
  } else if (kind === "dropped") {
    // A first try that failed and has since worked.
    amend((parts) => parts.filter((part) => part.action?.id !== data.id));
  } else if (kind === "notice") {
    amend((parts) => [...parts, { type: "notice", text: data.text }]);
  } else if (kind === "failed") {
    if (data.code !== "no_model") amend((parts) => [...parts, { type: "error", text: data.message }]);
    settle("failed");
  } else if (kind === "done") {
    const waiting = data.state === "waiting";
    settle(waiting ? "waiting" : "done");
  }
}

// An approved action updates where it was first shown; a new one joins the reply.
function placeAction(action) {
  let found = false;
  const messages = talk.get().messages.map((message) => ({
    ...message,
    parts: message.parts.map((part) => {
      if (part.type !== "action" || part.action.id !== action.id) return part;
      found = true;
      return { type: "action", action };
    }),
  }));
  talk.set({ messages });
  if (!found) amend((parts) => [...parts, { type: "action", action }]);
}

let resting = null;
function settle(phase) {
  clearTimeout(resting);
  const run = phase === "waiting" ? pendingRun() : null;
  talk.set({ phase, label: null, running: false, waitingRun: run });
  if (phase === "done" || phase === "failed") {
    resting = setTimeout(() => talk.set((now) => (now.running || now.phase !== phase ? {} : { phase: "idle" })), phase === "done" ? 900 : 5000);
  }
}
const pendingRun = () => talk.get().messages.flatMap((m) => m.parts).findLast((p) => p.action?.status === "proposed")?.action.run_id ?? null;

async function run(path, body) {
  controller = new AbortController();
  clearTimeout(resting);
  talk.set({ running: true, phase: "thinking", label: null });
  try {
    await stream(path, body, receive, controller.signal);
    if (talk.get().running) throw new ApiError("The reply was cut off.", 0);
  } catch (error) {
    if (error.name === "AbortError") {
      amend((parts) => [...parts, { type: "notice", text: "You stopped this." }]);
      settle("idle");
      changed();
    } else {
      amend((parts) => [...parts, { type: "error", text: error.message }]);
      settle("failed");
    }
  }
  app.get().model?.state === "ready" || refreshModel();
}

export const stop = () => controller?.abort();

export function say(text) {
  const message = text.trim();
  if (!message || talk.get().running) return;
  app.set({ side: "aura" });
  const { focus } = app.get();
  talk.set((now) => ({
    messages: [
      ...now.messages,
      { id: `u${Date.now()}`, role: "user", parts: [{ type: "text", text: message }] },
      { id: `a${Date.now()}`, role: "assistant", parts: [] },
    ],
  }));
  const about = focus && { kind: focus.kind, ...(focus.id ? { id: focus.id } : {}), ...(focus.date ? { date: focus.date } : {}) };
  run("/chat/stream", { message, conversation_id: talk.get().id, focus: about || null });
}

const decide = (runId, approve) => run(`/runs/${runId}/decide`, { approve });

export async function undo(action, done) {
  try {
    const next = await post(`/ledger/${action.id ?? action}/undo`);
    placeIfShown(next);
    changed();
    toast("Undone.");
    done?.();
  } catch (error) { fail(error); }
}
function placeIfShown(action) {
  if (talk.get().messages.some((m) => m.parts.some((p) => p.action?.id === action.id))) placeAction(action);
}

export async function refreshModel() {
  try { app.set({ model: await get("/settings/models/status") }); } catch { /* shown as offline elsewhere */ }
}

export async function openConversation(id) {
  if (talk.get().running) stop();
  if (!id) { talk.set(fresh); return; }
  try {
    const found = await get(`/conversations/${id}`);
    talk.set({
      ...fresh, id, title: found.title, waitingRun: found.waiting_run_id, phase: found.waiting_run_id ? "waiting" : "idle",
      messages: found.messages.map((m) => ({
        ...m,
        parts: m.role === "assistant" && m.state === "stopped" ? [...m.parts, { type: "notice", text: "You stopped this." }] : m.parts,
      })),
    });
    app.set({ side: "aura" });
  } catch (error) { fail(error); }
}

// --- pieces ---------------------------------------------------------------------

const QUIET = new Set(["look_at_day", "find_tasks", "recall", "search_library", "read_document"]);

function Sources({ sources }) {
  if (!sources?.length) return null;
  const files = Map.groupBy ? [...Map.groupBy(sources, (s) => s.document_id).values()] : sources.map((s) => [s]);
  return html`<ul class="sources">${files.map((list) => html`<li>
    ${files.length > 1 && html`<span>${list[0].document}</span>`}
    ${list.map((source) => html`<button class="link" title=${source.text} onClick=${() => {
      app.set({ side: "world" });
      location.hash = `#library/${source.document_id}/${source.position}`;
    }}>${source.locator || `Passage ${source.position + 1}`}</button>`)}</li>`)}
  </ul>`;
}

function ActionLine({ action }) {
  const { status, summary, reason } = action;
  if (status === "failed" && QUIET.has(action.tool)) return null;
  if (QUIET.has(action.tool)) {
    return html`<div class="action quiet"><span>${summary}</span><${Sources} sources=${action.data.sources} /></div>`;
  }
  const word = { failed: "Not done", declined: "Left as it was", undone: "Undone" }[status];
  return html`<div class="action ${status}">
    <span class="mark">${status === "done" && html`<${Icon} name="check" size="15" />`}${status === "undone" && html`<${Icon} name="undo" size="15" />`}</span>
    <span class="what">${summary}${status === "failed" && reason ? html`<small>${reason}</small>` : null}</span>
    ${action.can_undo ? html`<button class="link" onClick=${() => undo(action)}>Undo</button>` : word && html`<span class="word">${word}</span>`}
  </div>`;
}

function Approval({ actions, live }) {
  const runId = actions[0].run_id;
  const [chosen, setChosen] = useState(() => new Set(actions.map((action) => action.id)));
  const asking = useRef();
  // Focus comes near the buttons, never onto one: an Enter meant for something else must not approve.
  useEffect(() => { if (live && !document.getElementById("say")?.value) asking.current?.focus({ preventScroll: true }); }, [live]);
  const several = actions.length > 1;
  const flip = (id) => setChosen((now) => {
    const next = new Set(now);
    if (!next.delete(id)) next.add(id);
    return next;
  });
  return html`<div class="approval" ref=${asking} tabindex="-1" role="group" aria-label="Aura is asking first">
    ${actions.map((action) => html`<label class="ask">
      ${several && html`<input type="checkbox" checked=${chosen.has(action.id)} onChange=${() => flip(action.id)} />`}
      <span>${action.summary}${action.reason && html`<small>${action.reason}</small>`}</span>
    </label>`)}
    <div class="row">
      <button class="button" disabled=${!live || !chosen.size} onClick=${() => decide(runId, [...chosen])}>
        ${several ? `Go ahead with ${chosen.size}` : "Go ahead"}</button>
      <button class="button plain" disabled=${!live} onClick=${() => decide(runId, [])}>Leave it</button>
    </div>
  </div>`;
}

function Message({ message, live, writing }) {
  if (message.role === "user") return html`<div class="said">${message.parts.map((part) => part.text)}</div>`;
  const out = [];
  for (const part of message.parts) {
    if (part.type === "text") out.push(html`<div class="voice prose"><${Prose} text=${part.text} /></div>`);
    else if (part.type === "notice") out.push(html`<p class="aside">${part.text}</p>`);
    else if (part.type === "error") out.push(html`<p class="problem" role="alert">${part.text}</p>`);
    else if (part.action.status === "proposed") {
      const group = out.at(-1)?.asking;
      if (group) group.push(part.action);
      else out.push({ asking: [part.action] });
    } else out.push(html`<${ActionLine} action=${part.action} key=${part.action.id} />`);
  }
  return html`<div class="reply ${writing ? "writing" : ""}">
    ${out.map((item) => (item.asking ? html`<${Approval} key=${item.asking[0].id} actions=${item.asking} live=${live} />` : item))}
  </div>`;
}

// Openers come from what is actually in the person's day, not a fixed menu.
function Openers() {
  const { version } = useStore(app);
  const { data } = useLoad(() => Promise.all([get("/tasks?completed=false"), get("/documents")]), [version]);
  if (!data) return html`<div class="openers"></div>`;
  const [tasks, documents] = data;
  const next = tasks.find((task) => task.due_date && !task.planned_start) || tasks.find((task) => task.due_date);
  const blank = !tasks.length && !documents.length;
  // Made-up examples are put in the box to be changed; questions about real things are simply asked.
  const lines = blank
    ? ["Remind me to call home tomorrow at 6pm", "Dentist on Tuesday at 4pm, and I need to pay rent by Friday", "Remember that I never take meetings before 11"]
    : [
      next ? `When could I work on “${next.title}”?` : "What should I do first?",
      "What does tomorrow look like?",
      documents[0] ? `What are the main points of ${documents[0].filename}?` : "What is due this week?",
    ];
  return html`
    ${blank && html`<p class="lead">Tell me about something you have to do, be at or remember, in your own words. I put it where it belongs, and you can undo it.</p>`}
    <ul class="openers">${lines.map((line) => html`<li><button onClick=${() => (blank ? app.set({ draft: line }) : say(line))}>${line}</button></li>`)}</ul>`;
}

const greeting = (name) => {
  const hour = Number(new Intl.DateTimeFormat("en-GB", { hour: "2-digit", hourCycle: "h23", timeZone: app.get().settings?.timezone || undefined }).format());
  return `${hour < 5 ? "Still up" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening"}, ${name}.`;
};

function History({ onClose }) {
  const { data } = useLoad(() => get("/conversations"), []);
  const [gone, setGone] = useState([]);
  const current = useStore(talk).id;
  useKey("Escape", onClose);
  const list = data?.filter((item) => !gone.includes(item.id));
  return html`<div class="history" role="dialog" aria-label="Conversations">
    ${list && !list.length && html`<p class="aside">Nothing yet. Conversations are kept here, on this computer.</p>`}
    <ul>${list?.map((item) => html`<li key=${item.id} class=${item.id === current ? "current" : ""}>
      <button class="open" onClick=${() => { openConversation(item.id); onClose(); }}>
        <span>${item.title}</span><time>${relativeDay(item.updated_at)}</time></button>
      <${Confirm} sure="Delete for good" aria-label="Delete conversation" onConfirm=${() => del(`/conversations/${item.id}`).then(() => {
        setGone((now) => [...now, item.id]);
        if (item.id === current) openConversation(null);
      }, fail)}>Delete<//>
    </li>`)}</ul>
  </div>`;
}

// --- dictation, off unless the person turns it on in Settings ---------------------

const Recogniser = window.SpeechRecognition || window.webkitSpeechRecognition;
export const dictation = {
  possible: Boolean(Recogniser),
  get on() { try { return localStorage.getItem("aura-dictation") === "on"; } catch { return false; } },
  set on(value) { try { localStorage.setItem("aura-dictation", value ? "on" : "off"); } catch { /* ignore */ } },
};
function Dictate({ onText }) {
  const [listening, setListening] = useState(false);
  const session = useRef();
  useEffect(() => () => session.current?.abort(), []);
  const toggle = () => {
    if (listening) { session.current.stop(); return; }
    const recogniser = new Recogniser();
    recogniser.lang = navigator.language;
    recogniser.onresult = (event) => onText(event.results[0][0].transcript);
    recogniser.onerror = (event) => { if (!["aborted", "no-speech"].includes(event.error)) toast("The microphone could not be used.", { tone: "late" }); };
    recogniser.onend = () => setListening(false);
    recogniser.start();
    session.current = recogniser;
    setListening(true);
  };
  return html`<button type="button" class="icon-button ${listening ? "on" : ""}" aria-pressed=${listening}
    aria-label=${listening ? "Stop listening" : "Dictate"} onClick=${toggle}><${Icon} name="mic" /></button>`;
}

function Composer({ running, off }) {
  const { focus, draft } = useStore(app);
  const [text, setText] = useState("");
  const box = useRef();
  useEffect(() => {
    if (!draft) return;
    setText(draft);
    app.set({ draft: null });
    box.current.focus();
  }, [draft]);
  useLayoutEffect(() => {
    box.current.style.height = "auto";
    box.current.style.height = `${Math.min(box.current.scrollHeight, 200)}px`;
  }, [text]);
  const send = (event) => {
    event?.preventDefault();
    if (running || !text.trim()) return;
    say(text);
    setText("");
  };
  const about = focus && focus.kind !== "day" ? focus : null;
  return html`<form class="composer" onSubmit=${send}>
    ${about && html`<p class="about">About <strong>${about.title}</strong>
      <button type="button" class="icon-button small" aria-label="Talk about something else" onClick=${() => app.set({ focus: null })}><${Icon} name="close" size="13" /></button></p>`}
    <div class="row">
      <textarea ref=${box} id="say" rows="1" maxlength="8000" aria-label="Message to Aura" value=${text}
        placeholder=${off ? "Choose a model above to start" : "Ask Aura, or say what to do"} disabled=${off}
        onInput=${(event) => setText(event.target.value)}
        onKeyDown=${(event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) send(event); }}></textarea>
      ${dictation.possible && dictation.on && !off && html`<${Dictate} onText=${(heard) => setText((now) => (now ? `${now} ${heard}` : heard))} />`}
      ${running
        ? html`<button type="button" class="icon-button send" aria-label="Stop" onClick=${stop}><${Icon} name="stop" /></button>`
        : html`<button class="icon-button send" aria-label="Send" disabled=${off || !text.trim()}><${Icon} name="send" /></button>`}
    </div>
  </form>`;
}

export function Aura() {
  const { settings, model } = useStore(app);
  const state = useStore(talk);
  const [browsing, setBrowsing] = useState(false);
  const scroller = useRef();
  const pinned = useRef(true);
  const { messages, running, phase, label } = state;
  const off = model?.state === "none";
  const empty = !messages.length;
  const shown = off ? "off" : phase;

  useLayoutEffect(() => {
    if (pinned.current) scroller.current.scrollTop = scroller.current.scrollHeight;
  }, [messages, phase]);
  useEffect(() => { pinned.current = true; }, [state.id, messages.length]);
  const onScroll = useCallback(() => {
    const box = scroller.current;
    pinned.current = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  }, []);
  useKey("Escape", stop, running);

  return html`<section class="aura ${empty ? "empty" : "busy"}" aria-label="Aura">
    <header class="aura-head">
      <button class="link" aria-expanded=${browsing} onClick=${() => setBrowsing(!browsing)}>${browsing ? "Back" : "Conversations"}</button>
      ${!empty && html`<button class="link" onClick=${() => { setBrowsing(false); openConversation(null); document.getElementById("say")?.focus(); }}>New conversation</button>`}
    </header>
    ${browsing && html`<${History} onClose=${() => setBrowsing(false)} />`}
    <div class="presence">
      <${Signal} key=${empty ? "large" : "small"} state=${shown} size=${empty ? 208 : 56} pulses=${pulses} />
      ${!empty && html`<p class="phase" role="status">${label || PHASE_TEXT[shown] || state.title}</p>`}
    </div>
    <div class="transcript" ref=${scroller} onScroll=${onScroll}>
      ${empty && (off
        ? html`<${ModelSetup} />`
        : html`<div class="welcome"><h2 class="voice">${greeting(settings.username)}</h2><${Openers} /></div>`)}
      ${messages.map((message, i) => html`<${Message} key=${message.id} message=${message}
        live=${!running && state.waitingRun !== null && i >= messages.length - 2} writing=${running && i === messages.length - 1 && phase === "writing"} />`)}
    </div>
    ${model?.state === "unavailable" && html`<p class="problem inline">${model.model_id || "The model"} cannot be reached.
      ${model.locality === "local" ? " Start Ollama, then" : " Check Settings, then"} <button class="link" onClick=${refreshModel}>try again</button>.</p>`}
    ${model?.state === "blocked" && html`<p class="problem inline">The chosen model is in the cloud, and Aura is set to keep everything on this computer. <a href="#settings">Open Settings</a>.</p>`}
    <${Composer} running=${running} off=${off} />
  </section>`;
}
