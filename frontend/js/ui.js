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

// The mark: two strands of the Signal, drawn bold enough to read in a browser tab.
// assets/aura.svg holds the same two paths.
const MARK = "M16.00 5.40C16.69 4.91 17.55 4.33 18.36 4.13C19.17 3.94 20.14 3.95 20.87 4.25C21.59 4.55 22.28 5.23 22.72 5.94C23.16 6.65 23.35 7.67 23.50 8.50C23.64 9.34 23.51 10.24 23.57 10.94C23.62 11.65 23.61 12.21 23.83 12.75C24.06 13.30 24.47 13.68 24.93 14.22C25.39 14.77 26.11 15.31 26.60 16.00C27.09 16.69 27.67 17.55 27.87 18.36C28.06 19.17 28.05 20.14 27.75 20.87C27.45 21.59 26.77 22.28 26.06 22.72C25.35 23.16 24.33 23.35 23.50 23.50C22.66 23.64 21.76 23.51 21.06 23.57C20.35 23.62 19.79 23.61 19.25 23.83C18.70 24.06 18.32 24.47 17.78 24.93C17.23 25.39 16.69 26.11 16.00 26.60C15.31 27.09 14.45 27.67 13.64 27.87C12.83 28.06 11.86 28.05 11.13 27.75C10.41 27.45 9.72 26.77 9.28 26.06C8.84 25.35 8.65 24.33 8.50 23.50C8.36 22.66 8.49 21.76 8.43 21.06C8.38 20.35 8.39 19.79 8.17 19.25C7.94 18.70 7.53 18.32 7.07 17.78C6.61 17.23 5.89 16.69 5.40 16.00C4.91 15.31 4.33 14.45 4.13 13.64C3.94 12.83 3.95 11.86 4.25 11.13C4.55 10.41 5.23 9.72 5.94 9.28C6.65 8.84 7.67 8.65 8.50 8.50C9.34 8.36 10.24 8.49 10.94 8.43C11.65 8.38 12.21 8.39 12.75 8.17C13.30 7.94 13.68 7.53 14.22 7.07C14.77 6.61 15.31 5.89 16.00 5.40ZM16.00 5.40C16.69 5.89 17.23 6.61 17.78 7.07C18.32 7.53 18.70 7.94 19.25 8.17C19.79 8.39 20.35 8.38 21.06 8.43C21.76 8.49 22.66 8.36 23.50 8.50C24.33 8.65 25.35 8.84 26.06 9.28C26.77 9.72 27.45 10.41 27.75 11.13C28.05 11.86 28.06 12.83 27.87 13.64C27.67 14.45 27.09 15.31 26.60 16.00C26.11 16.69 25.39 17.23 24.93 17.78C24.47 18.32 24.06 18.70 23.83 19.25C23.61 19.79 23.62 20.35 23.57 21.06C23.51 21.76 23.64 22.66 23.50 23.50C23.35 24.33 23.16 25.35 22.72 26.06C22.28 26.77 21.59 27.45 20.87 27.75C20.14 28.05 19.17 28.06 18.36 27.87C17.55 27.67 16.69 27.09 16.00 26.60C15.31 26.11 14.77 25.39 14.22 24.93C13.68 24.47 13.30 24.06 12.75 23.83C12.21 23.61 11.65 23.62 10.94 23.57C10.24 23.51 9.34 23.64 8.50 23.50C7.67 23.35 6.65 23.16 5.94 22.72C5.23 22.28 4.55 21.59 4.25 20.87C3.95 20.14 3.94 19.17 4.13 18.36C4.33 17.55 4.91 16.69 5.40 16.00C5.89 15.31 6.61 14.77 7.07 14.22C7.53 13.68 7.94 13.30 8.17 12.75C8.39 12.21 8.38 11.65 8.43 10.94C8.49 10.24 8.36 9.34 8.50 8.50C8.65 7.67 8.84 6.65 9.28 5.94C9.72 5.23 10.41 4.55 11.13 4.25C11.86 3.95 12.83 3.94 13.64 4.13C14.45 4.33 15.31 4.91 16.00 5.40Z";
export const Wordmark = (props) => html`<a class="wordmark" ...${props}>
  <svg width="25" height="25" viewBox="2 2 28 28" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true"><path d=${MARK} /></svg>Aura</a>`;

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
