// The frame: signing in, navigation, search, reminders arriving.

import * as api from "./api.js";
import { Aura, openConversation, refreshModel, talk } from "./aura.js";
import { Day } from "./day.js";
import { Ledger, Library, Memory } from "./keep.js";
import { place } from "./models.js";
import { Plan } from "./plan.js";
import { Settings, saveSettings } from "./settings.js";
import { Sheet } from "./sheets.js";
import { Signal } from "./signal.js";
import {
  Field, Icon, Problem, Toasts, Wordmark, app, changed, dateKey, due, fail, html, moment, relativeDay, render, toasts, useCallback, useEffect,
  useKey, useRef, useState, useStore, useWide, createStore,
} from "./ui.js";

const VIEWS = { day: "Today", plan: "Tasks", library: "Documents", memory: "Memory", ledger: "Activity" };
const route = () => location.hash.slice(1).split("/").map(decodeURIComponent);

// --- reminders that have gone off ------------------------------------------------------

const ringing = createStore({ list: [] });
const ring = (item) => ringing.set((now) => (now.list.some((known) => known.id === item.id) ? {} : { list: [...now.list, item] }));
const quiet = (id) => ringing.set((now) => ({ list: now.list.filter((item) => item.id !== id) }));

async function missed() {
  const list = await api.get("/reminders").catch(() => []);
  list.filter((item) => item.status === "sent" && !item.acknowledged).forEach(ring);
}

function Ringing() {
  const { list } = useStore(ringing);
  const settle = (id, path, body) => api.post(`/reminders/${id}/${path}`, body).then(() => { quiet(id); changed(); }, fail);
  return html`<div class="ringing" aria-live="assertive">${list.map((item) => html`<div class="alarm" key=${item.id} role="alertdialog" aria-label="Reminder">
    <${Icon} name="bell" /><div><p class="voice">${item.text}</p><p class="facts">${moment(item.at)}</p>
    <div class="row"><button class="button" onClick=${() => settle(item.id, "acknowledge")}>Got it</button>
      <button class="link" onClick=${() => settle(item.id, "snooze", { minutes: 10 })}>In 10 minutes</button>
      <button class="link" onClick=${() => settle(item.id, "snooze", { minutes: 60 })}>In an hour</button></div></div></div>`)}</div>`;
}

// One quiet line to the server that comes back by itself.
function useNotifications() {
  useEffect(() => {
    let socket;
    let beat;
    let wait = 1000;
    let closed = false;
    let timer;
    const connect = async () => {
      if (closed) return;
      try {
        const { ticket } = await api.post("/auth/ws-ticket");
        if (closed) return;
        socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/notifications?ticket=${ticket}`);
      } catch { again(); return; }
      socket.onmessage = ({ data }) => {
        const message = JSON.parse(data);
        if (message.type === "ready") {
          wait = 1000;
          beat = setInterval(() => socket.send('{"type":"ping"}'), (message.data.heartbeat_interval_seconds || 30) * 1000);
          missed();
        } else if (message.type === "notification" && message.data.kind === "reminder") {
          const item = { id: message.data.reminder_id, text: message.data.task, at: message.data.due_at };
          ring(item);
          changed();
          if (document.hidden && window.Notification?.permission === "granted") {
            new Notification("Aura", { body: item.text, tag: `reminder-${item.id}`, icon: "/static/assets/aura-192.png" }).onclick = () => focus();
          }
        }
      };
      socket.onclose = again;
    };
    const again = () => {
      clearInterval(beat);
      if (closed) return;
      timer = setTimeout(connect, wait);
      wait = Math.min(wait * 2, 30_000);
    };
    connect();
    return () => { closed = true; clearTimeout(timer); clearInterval(beat); socket?.close(); };
  }, []);
}

// --- search -----------------------------------------------------------------------------

// The part of a passage that holds the words being looked for.
function around(passage, query) {
  const plain = passage.replace(/^#+ .*$/gm, "").replace(/\s+/g, " ").trim() || passage;
  const at = Math.max(-1, ...query.toLowerCase().split(/\s+/).filter((w) => w.length > 2).map((w) => plain.toLowerCase().indexOf(w)));
  if (at < 40) return plain;
  return `\u2026${plain.slice(plain.indexOf(" ", at - 30) + 1)}`;
}

function Search({ onClose }) {
  const [text, setText] = useState("");
  const [found, setFound] = useState(null);
  const [at, setAt] = useState(0);
  const input = useRef();
  const dialog = useRef();
  useEffect(() => {
    dialog.current.showModal();
    input.current.focus();
  }, []);
  useEffect(() => {
    setAt(0);
    if (!text.trim()) { setFound(null); return undefined; }
    let live = true;
    const timer = setTimeout(() => api.get(`/search?q=${encodeURIComponent(text)}`).then((value) => live && setFound(value), fail), 160);
    return () => { live = false; clearTimeout(timer); };
  }, [text]);
  // A sheet asked for along with a new place opens once that place is shown.
  const go = (hash, sheet = null) => () => {
    if (location.hash === hash) { app.set({ side: "world", sheet }); return; }
    app.set({ side: "world", arriving: sheet });
    location.hash = hash;
  };
  const groups = found ? [
    ["Tasks", found.tasks.map((t) => ({ title: t.title, note: t.completed ? "finished" : t.due_date ? `due ${due(t)}` : "", run: go("#plan", { kind: "task", id: t.id }) }))],
    ["Events", found.events.map((e) => ({ title: e.title, note: moment(e.start), run: go(`#day/${dateKey(e.start)}`, { kind: "event", id: e.id }) }))],
    ["Documents", found.documents.map((d) => ({ title: around(d.text, text), note: [d.locator, d.document].filter(Boolean).join(", "), run: go(`#library/${d.document_id}/${d.position}`) }))],
    ["Memory", found.memories.map((m) => ({ title: m.content, note: "", run: go("#memory") }))],
    ["Conversations", found.conversations.map((c) => ({ title: around(c.text, text), note: relativeDay(c.at), run: () => openConversation(c.conversation_id) }))],
  ].filter(([, list]) => list.length) : [];
  const flat = groups.flatMap(([, list]) => list);
  const keys = (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      setAt((now) => (flat.length ? (now + (event.key === "ArrowDown" ? 1 : -1) + flat.length) % flat.length : 0));
    } else if (event.key === "Enter" && flat[at]) { event.preventDefault(); flat[at].run(); onClose(); }
  };
  useEffect(() => { dialog.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" }); }, [at]);
  let index = -1;
  return html`<dialog class="search" ref=${dialog} aria-label="Search" onClose=${onClose} onClick=${(e) => e.target === dialog.current && onClose()}>
    <input ref=${input} type="text" role="combobox" aria-expanded=${flat.length > 0} aria-controls="found" aria-activedescendant=${flat.length ? `found-${at}` : undefined}
      aria-label="Search everything" placeholder="Search everything" value=${text} onInput=${(e) => setText(e.target.value)} onKeyDown=${keys} />
    <div id="found" role="listbox">${groups.map(([name, list]) => html`<div role="group" aria-label=${name}><h2>${name}</h2>${list.map((item) => {
      const mine = ++index;
      return html`<button type="button" role="option" id="found-${mine}" tabindex="-1" aria-selected=${mine === at} onMouseMove=${() => setAt(mine)} onClick=${() => { item.run(); onClose(); }}>
        <span>${item.title}</span><small>${item.note}</small></button>`;
    })}</div>`)}
    ${found && !flat.length && html`<p class="aside">Nothing matches “${text}”.</p>`}</div>
  </dialog>`;
}

// --- the frame ----------------------------------------------------------------------------

function ModelNote() {
  const { model } = useStore(app);
  if (!model || model.state === "none") return null;
  const trouble = { unavailable: "not reachable", blocked: "blocked" }[model.state];
  return html`<a class="model ${trouble ? "trouble" : ""}" href="#settings/model" title="Choose a model">
    ${model.model_id ?? "Model"} <span>${trouble ?? place(model.locality)}</span></a>`;
}

function Frame() {
  const [path, setPath] = useState(route());
  const { side, sheet } = useStore(app);
  const { phase } = useStore(talk);
  const [searching, setSearching] = useState(false);
  const wide = useWide();
  const world = useRef();
  useNotifications();
  useEffect(() => {
    const move = () => {
      setPath(route());
      app.set((now) => ({ side: "world", sheet: now.arriving ?? null, arriving: null, focus: now.focus?.kind === "task" ? null : now.focus }));
      world.current?.scrollTo(0, 0);
    };
    addEventListener("hashchange", move);
    refreshModel();
    return () => removeEventListener("hashchange", move);
  }, []);
  useKey("k", useCallback((event) => {
    if (event.ctrlKey || event.metaKey) { event.preventDefault(); setSearching(true); }
  }, []));
  const view = path[0] in VIEWS || path[0] === "settings" ? path[0] : "day";
  const body = {
    day: () => html`<${Day} date=${path[1]} />`, plan: () => html`<${Plan} />`, memory: () => html`<${Memory} />`, ledger: () => html`<${Ledger} />`,
    library: () => html`<${Library} id=${path[1] ? Number(path[1]) : null} position=${path[2]} />`, settings: () => html`<${Settings} section=${path[1]} />`,
  }[view]();
  const link = (id) => html`<a href="#${id}" aria-current=${view === id && (wide || side === "world") ? "page" : undefined} onClick=${() => app.set({ side: "world" })}>${VIEWS[id]}</a>`;
  return html`<div class="frame" data-side=${side}>
    <a class="skip" href="#say" onClick=${(e) => { e.preventDefault(); app.set({ side: "aura" }); document.getElementById("say").focus(); }}>Talk to Aura</a>
    <header class="masthead">
      <${Wordmark} href="#day" aria-label="Aura, today" />
      <nav aria-label="Your world">${Object.keys(VIEWS).map(link)}</nav>
      <div class="tools"><${ModelNote} />
        <button class="finder" onClick=${() => setSearching(true)} aria-label="Search, Control K"><${Icon} name="search" /><span>Search</span><kbd>Ctrl K</kbd></button>
        <a href="#settings" aria-current=${view === "settings" ? "page" : undefined}>Settings</a></div>
    </header>
    <main class="world" ref=${world} inert=${!wide && side !== "world"}>${body}</main>
    <div class="other" inert=${!wide && side !== "aura"}><${Aura} /></div>
    ${sheet && html`<${Sheet} />`}
    ${!wide && html`<nav class="tabs" aria-label="Main">${["day", "plan"].map(link)}
      <button class="centre" aria-current=${side === "aura" ? "page" : undefined} aria-label="Aura" onClick=${() => app.set({ side: "aura", sheet: null })}><${Signal} state=${phase} size=${44} /></button>
      ${["library"].map(link)}<a href="#ledger" aria-current=${side === "world" && ["ledger", "memory", "settings"].includes(view) ? "page" : undefined} onClick=${() => app.set({ side: "world" })}>More</a></nav>
      ${side === "world" && ["ledger", "memory", "settings"].includes(view) && html`<nav class="more" aria-label="More">${link("ledger")}${link("memory")}<a href="#settings" aria-current=${view === "settings" ? "page" : undefined}>Settings</a></nav>`}`}
    ${searching && html`<${Search} onClose=${() => setSearching(false)} />`}
    <${Ringing} />
  </div>`;
}

// --- signing in ------------------------------------------------------------------------------

function Door({ onEnter }) {
  const [isNew, setNew] = useState(false);
  const [door, setDoor] = useState(null);
  const [code, setCode] = useState("");
  useEffect(() => {
    api.registration().then((found) => { setDoor(found); setNew(found.open && found.first); }, () => setDoor({ open: false }));
  }, []);
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [lost, setLost] = useState(false);
  const enter = async (event) => {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    try {
      if (isNew) await api.register(identifier, password, code);
      await api.signIn(identifier, password);
      await onEnter();
    } catch (error) {
      setProblem(error.status === 401 ? "That name and password do not match." : error.status === 409 ? "That name is taken. Try signing in instead." : error.message);
      setBusy(false);
    }
  };
  if (!door) return null;
  const lead = !isNew ? "Sign in to pick up where you were."
    : door.needs_code ? "Nobody has an account here yet. Aura printed a setup code where it was started; it shows that this Aura is yours."
    : "Aura keeps your calendar, tasks, reminders and documents, and acts on them when you ask. All of it stays on the computer Aura runs on.";
  return html`<main class="door">
    <${Wordmark} href="/" />
    <${Signal} state=${busy ? "thinking" : problem ? "failed" : "idle"} size=${260} />
    <form onSubmit=${enter}>
      <h1>${isNew ? "A quiet place for your days." : "Welcome back."}</h1>
      <p class="lead">${lead}</p>
      ${isNew && door.needs_code && html`<${Field} label="Setup code"><input name="setup-code" required autocomplete="off" spellcheck="false" placeholder="ABCD-1234-ABCD" value=${code} onInput=${(e) => setCode(e.target.value)} /><//>`}
      <${Field} label="Name or email"><input name="username" required minlength="3" maxlength="255" autocomplete="username" autocapitalize="none" value=${identifier} onInput=${(e) => setIdentifier(e.target.value)} /><//>
      <${Field} label="Password" hint=${isNew ? "At least 8 characters." : null}><input name="password" type="password" required minlength="8" autocomplete=${isNew ? "new-password" : "current-password"} value=${password} onInput=${(e) => setPassword(e.target.value)} /><//>
      <${Problem} text=${problem} />
      <div class="row"><button class="button" disabled=${busy}>${isNew ? "Create account" : "Sign in"}</button>
        ${(isNew ? !door.first : door.open) && html`<button type="button" class="link" onClick=${() => { setNew(!isNew); setProblem(""); }}>${isNew ? "I already have an account" : "Create an account"}</button>`}
        ${!isNew && !lost && html`<button type="button" class="link faint" onClick=${() => setLost(true)}>Forgot password</button>`}</div>
      ${!isNew && lost && html`<p class="aside">There is no email to send. On the computer Aura runs on, open a terminal in its folder and run <code>python scripts/reset_password.py</code>.</p>`}
    </form></main>`;
}

async function load() {
  const [user, settings, conversations] = await Promise.all([api.get("/auth/me"), api.get("/settings"), api.get("/conversations")]);
  app.set({ user, settings });
  window.applyTheme(settings.theme);
  if (!settings.timezone) await saveSettings({ timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  // Pick up a conversation that was still going; otherwise start clean.
  const last = conversations[0];
  if (last && Date.now() - new Date(last.updated_at) < 6 * 3_600_000) await openConversation(last.id);
  app.set({ side: "world" });
}

function Root() {
  const { user } = useStore(app);
  const [state, setState] = useState("starting");
  const [problem, setProblem] = useState("");
  const start = async () => {
    setProblem("");
    try {
      if (!(await api.renew())) { setState("out"); return; }
      await load();
      setState("in");
    } catch (error) { setProblem(error.message); }
  };
  useEffect(() => {
    api.whenSignedOut(() => {
      talk.set({ id: null, title: null, messages: [], phase: "idle", running: false, waitingRun: null });
      ringing.set({ list: [] });
      toasts.set({ list: [] });
      app.set({ user: null, settings: null, sheet: null, focus: null });
      history.replaceState(null, "", "/");
      setState("out");
    });
    start();
  }, []);
  let body = null;
  if (problem) body = html`<main class="door"><${Signal} state="failed" size=${200} /><div><h1>Aura is not answering.</h1><p class="lead">${problem}</p><button class="button" onClick=${start}>Try again</button></div></main>`;
  else if (state === "out") body = html`<${Door} onEnter=${async () => { await load(); setState("in"); }} />`;
  else if (state === "in" && user) body = html`<${Frame} />`;
  return html`${body}<${Toasts} />`;
}

render(html`<${Root} />`, document.getElementById("app"));
