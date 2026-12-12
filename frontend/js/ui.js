// Shared pieces: icons, dates, toasts, the world's refresh signal.

import { html, useEffect, useRef, useState } from "/static/vendor/preact-htm-3.1.1/standalone.module.js";

export * from "/static/vendor/preact-htm-3.1.1/standalone.module.js";

// --- one drawn set of icons, 20 units, 1.4 stroke ---------------------------

const PATHS = {
  send: "M10 16V4.5M5 9l5-5 5 5",
  stop: "M6 6h8v8H6z",
  mic: "M10 3a2.2 2.2 0 0 0-2.2 2.2v4.6a2.2 2.2 0 0 0 4.4 0V5.2A2.2 2.2 0 0 0 10 3zM5.2 9.6a4.8 4.8 0 0 0 9.6 0M10 14.4V17",
  close: "M5 5l10 10M15 5L5 15",
  check: "M4.5 10.5l3.6 3.6 7.4-8",
  plus: "M10 4.5v11M4.5 10h11",
  left: "M12 5l-5 5 5 5",
  right: "M8 5l5 5-5 5",
  search: "M9 4.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12.4 12.4L16 16",
  undo: "M7.5 5L4 8.5 7.5 12M4.4 8.5h7.1a4 4 0 0 1 0 8H9",
  bell: "M5.5 13.5h9c-.9-1-1.2-2-1.2-4.2a3.3 3.3 0 0 0-6.6 0c0 2.2-.3 3.2-1.2 4.2zM8.7 16a1.5 1.5 0 0 0 2.6 0",
  doc: "M5.5 3.5h6l3 3v10h-9zM11.5 3.5v3h3",
  more: "M4.5 10h.01M10 10h.01M15.5 10h.01",
  repeat: "M5 8.5V8a2 2 0 0 1 2-2h7.5M12.5 4l2 2-2 2M15 11.5v.5a2 2 0 0 1-2 2H5.5M7.5 16l-2-2 2-2",
};
export const Icon = ({ name, size = 18 }) => html`
  <svg class="icon" width=${size} height=${size} viewBox="0 0 20 20" fill="none" stroke="currentColor"
    stroke-width=${name === "more" ? 2.2 : 1.4} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d=${PATHS[name]} /></svg>`;

// --- a tiny store ------------------------------------------------------------

export function createStore(initial) {
  let value = initial;
  const listeners = new Set();
  return {
    get: () => value,
    set(change) {
      value = { ...value, ...(typeof change === "function" ? change(value) : change) };
      listeners.forEach((listener) => listener(value));
    },
    listen(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
export function useStore(store) {
  const [value, setValue] = useState(store.get());
  useEffect(() => {
    setValue(store.get());
    return store.listen(setValue);
  }, [store]);
  return value;
}

// `version` moves whenever something in the person's world changes, whoever
// changed it, and every open view reads itself again.
export const app = createStore({ user: null, settings: null, model: null, version: 0, focus: null, sheet: null, side: "world" });
export const changed = () => app.set((now) => ({ version: now.version + 1 }));

export function useLoad(load, inputs) {
  const [result, setResult] = useState({ data: null, error: null });
  const turn = useRef(0);
  useEffect(() => {
    const mine = ++turn.current;
    load().then(
      (data) => mine === turn.current && setResult({ data, error: null }),
      (error) => mine === turn.current && setResult((old) => ({ data: old.data, error: error.message })),
    );
  }, inputs);
  return result;
}

// --- toasts -------------------------------------------------------------------

export const toasts = createStore({ list: [] });
let toastId = 0;
export function toast(text, { action, run, tone, lasting } = {}) {
  const id = ++toastId;
  const dismiss = () => toasts.set((now) => ({ list: now.list.filter((item) => item.id !== id) }));
  toasts.set((now) => ({ list: [...now.list.slice(-2), { id, text, action, run, tone, dismiss }] }));
  if (!lasting) setTimeout(dismiss, action ? 8000 : 4500);
  return dismiss;
}
export const fail = (error) => toast(error.message, { tone: "late" });

export function Toasts() {
  const { list } = useStore(toasts);
  return html`<div class="toasts" role="status" aria-live="polite">
    ${list.map((item) => html`<div class="toast ${item.tone || ""}" key=${item.id}>
      <span>${item.text}</span>
      ${item.action && html`<button class="link" onClick=${() => { item.dismiss(); item.run(); }}>${item.action}</button>`}
      <button class="icon-button small" aria-label="Dismiss" onClick=${item.dismiss}><${Icon} name="close" size="14" /></button>
    </div>`)}
  </div>`;
}

// --- dates, always on the person's own clock ----------------------------------

const zone = () => app.get().settings?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone;
const format = (options) => {
  const made = new Map();
  return (value) => {
    const tz = zone();
    if (!made.has(tz)) made.set(tz, new Intl.DateTimeFormat("en-GB", { timeZone: tz, ...options }));
    return made.get(tz).format(new Date(value));
  };
};
export const clock = format({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const weekday = format({ weekday: "long" });
const dayMonth = format({ day: "numeric", month: "long" });
const dayMonthYear = format({ day: "numeric", month: "long", year: "numeric" });
export const dateKey = (value) => {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: zone(), year: "numeric", month: "2-digit", day: "2-digit" });
  return parts.format(new Date(value));
};
export const today = () => dateKey(Date.now());
export const noon = (key) => new Date(`${key}T12:00:00Z`);
export const addDays = (key, days) => {
  const at = noon(key);
  at.setUTCDate(at.getUTCDate() + days);
  return at.toISOString().slice(0, 10);
};
export const daysBetween = (from, to) => Math.round((noon(to) - noon(from)) / 86_400_000);
const plain = (options) => new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", ...options });
const plainWeekday = plain({ weekday: "long" });
const plainShort = plain({ weekday: "short" });
const plainDate = plain({ day: "numeric", month: "long" });
export const dayName = (key) => plainWeekday.format(noon(key));
export const dayShort = (key) => plainShort.format(noon(key));
export const dayDate = (key) => plainDate.format(noon(key));

export function relativeDay(value) {
  const key = dateKey(value);
  const away = daysBetween(today(), key);
  if (away === 0) return "today";
  if (away === 1) return "tomorrow";
  if (away === -1) return "yesterday";
  if (away > 1 && away < 7) return weekday(value);
  return key.slice(0, 4) === today().slice(0, 4) ? dayMonth(value) : dayMonthYear(value);
}
export const moment = (value) => `${relativeDay(value)} at ${clock(value)}`;
export const due = (task) => (task.due_all_day ? relativeDay(task.due_date) : moment(task.due_date));

// "Friday 3pm" fields accept words; this shows a stored time in a form they accept back.
export function phrase(value, allDay) {
  if (!value) return "";
  const date = dayMonthYear(value);
  return allDay ? date : `${date} ${clock(value)}`;
}

export function spoken(minutes) {
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (!hours) return `${rest} min`;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}
export const upper = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// --- small behaviours -----------------------------------------------------------

export function useKey(key, run, active = true) {
  useEffect(() => {
    if (!active) return undefined;
    const listen = (event) => { if (event.key === key) run(event); };
    addEventListener("keydown", listen);
    return () => removeEventListener("keydown", listen);
  }, [active, run]);
}

export function useWide() {
  const query = "(min-width: 960px)";
  const [wide, setWide] = useState(matchMedia(query).matches);
  useEffect(() => {
    const media = matchMedia(query);
    const update = () => setWide(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  return wide;
}

export function Field({ label, hint, children }) {
  return html`<label class="field"><span class="field-label">${label}</span>${children}
    ${hint && html`<span class="field-hint">${hint}</span>`}</label>`;
}

export function Empty({ title, children }) {
  return html`<div class="empty"><p class="voice">${title}</p>${children && html`<p>${children}</p>`}</div>`;
}

export function Problem({ text }) {
  return text ? html`<p class="problem" role="alert">${text}</p>` : null;
}

// Two presses for anything that cannot be undone, without a dialog.
export function Confirm({ children, sure, onConfirm, ...rest }) {
  const [asking, setAsking] = useState(false);
  useEffect(() => {
    if (!asking) return undefined;
    const timer = setTimeout(() => setAsking(false), 4000);
    return () => clearTimeout(timer);
  }, [asking]);
  return html`<button type="button" ...${rest} class="${rest.class || "link"} ${asking ? "danger" : ""}"
    onClick=${() => (asking ? onConfirm() : setAsking(true))}>${asking ? sure : children}</button>`;
}
