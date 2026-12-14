// The day as a ruler of time.

import { get, post, put } from "./api.js";
import { undo } from "./aura.js";
import {
  Icon, Problem, addDays, app, changed, clock, dayDate, dayName, dayShort, fail, html, relativeDay, toast, today, upper,
  useEffect, useLoad, useRef, useState, useStore,
} from "./ui.js";

const HOUR = 54;
const minutesOf = (iso) => Number(iso.slice(11, 13)) * 60 + Number(iso.slice(14, 16));
const label = (minutes) => `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
const FIXED = new Set(["event", "routine", "work"]);

export const openItem = (item) => app.set({
  sheet: { kind: { work: "task", deadline: "task" }[item.kind] ?? item.kind, id: item.id },
});

// Overlapping commitments share the width instead of hiding each other.
function lanes(items) {
  const placed = [];
  let group = [];
  let until = -1;
  const close = () => {
    const width = Math.max(...group.map((entry) => entry.lane), 0) + 1;
    group.forEach((entry) => { entry.of = width; });
    group = [];
  };
  for (const item of items) {
    if (item.from >= until) close();
    const taken = new Set(group.filter((entry) => entry.to > item.from).map((entry) => entry.lane));
    let lane = 0;
    while (taken.has(lane)) lane++;
    const entry = { ...item, lane, of: 1 };
    group.push(entry);
    placed.push(entry);
    until = Math.max(until, item.to);
  }
  close();
  return placed;
}

async function act(action) {
  if (action.op === "show_day") { location.hash = `#day/${action.date}`; return; }
  if (action.op === "show_plan") { location.hash = "#plan"; return; }
  try {
    if (action.op === "complete") await completeTask(action.task_id);
    if (action.op === "plan") {
      const task = await post(`/tasks/${action.task_id}/plan`, { start: action.start });
      toast(`Time set aside at ${clock(task.planned_start)}.`);
      changed();
    }
  } catch (error) { fail(error); }
}

export async function completeTask(id, done = true) {
  const task = await put(`/tasks/${id}`, { completed: done });
  changed();
  if (done) toast(`Finished “${task.title}”.`, { action: "Undo", run: () => undo(task.undo_id) });
}

function Week({ data, current }) {
  const most = Math.max(240, ...data.week.map((day) => day.busy_minutes));
  return html`<nav class="week" aria-label="Seven days">
    <a class="icon-button" href="#day/${addDays(current, -7)}" aria-label="Seven days back"><${Icon} name="left" /></a>
    <ol>${data.week.map((day) => html`<li key=${day.date}>
      <a href=${day.date === data.today ? "#day" : `#day/${day.date}`} aria-current=${day.date === current ? "date" : undefined}
        class=${day.date === data.today ? "today" : ""}
        aria-label="${dayName(day.date)} ${dayDate(day.date)}, ${Math.round(day.busy_minutes / 6) / 10} hours busy, ${day.due} due">
        <span class="name">${dayShort(day.date)}</span>
        <span class="number">${Number(day.date.slice(8))}</span>
        <span class="load"><i style=${{ transform: `scaleX(${day.busy_minutes / most})` }}></i></span>
        <span class="dues">${Array.from({ length: Math.min(day.due, 4) }, () => html`<i></i>`)}</span>
      </a></li>`)}</ol>
    <a class="icon-button" href="#day/${addDays(current, 7)}" aria-label="Seven days on"><${Icon} name="right" /></a>
  </nav>`;
}

function ComingUp({ items }) {
  if (!items.length) return null;
  const note = (item) => [item.all_day ? "due" : item.start.slice(11, 16), item.kind === "reminder" ? "reminder" : item.kind === "work" ? "time set aside" : item.kind === "deadline" && !item.all_day ? "due" : item.detail];
  return html`<section class="group ahead"><h2>Coming up</h2><ul class="plain-list">${items.map((item) => html`
    <li key=${item.kind + item.id}><button class="text" onClick=${() => openItem(item)}>
      <time>${upper(relativeDay(item.start))}</time><span class="title">${item.title}</span><span class="facts">${note(item).filter(Boolean).join(", ")}</span></button></li>`)}</ul></section>`;
}

function NewEntry({ date, at, onClose }) {
  const [title, setTitle] = useState("");
  const input = useRef();
  useEffect(() => input.current.focus(), []);
  const save = async (event) => {
    event.preventDefault();
    if (!title.trim()) { onClose(); return; }
    try {
      await post("/events", { title, start: `${date}T${label(at)}:00`, minutes: 60 });
      changed();
      onClose();
    } catch (error) { fail(error); }
  };
  return html`<form class="slot entry" onSubmit=${save}>
    <input ref=${input} aria-label="New event at ${label(at)}" placeholder="What is at ${label(at)}?" maxlength="200" value=${title}
      onInput=${(event) => setTitle(event.target.value)} onBlur=${() => !title && onClose()}
      onKeyDown=${(event) => event.key === "Escape" && onClose()} />
  </form>`;
}

function Ruler({ data, date }) {
  const [adding, setAdding] = useState(null);
  const [hover, setHover] = useState(null);
  const [, beat] = useState(0);
  const [whole, setWhole] = useState(false);
  useEffect(() => {
    const timer = setInterval(() => beat((n) => n + 1), 30_000);
    return () => clearInterval(timer);
  }, []);
  const isToday = date === today();
  const timed = data.items.filter((item) => !item.all_day);
  // An event that began yesterday or runs past midnight is cut to this day.
  const inDay = (iso, edge) => (iso.slice(0, 10) < date ? 0 : iso.slice(0, 10) > date ? 1440 : minutesOf(iso)) || edge;
  const blocks = lanes(timed.filter((item) => FIXED.has(item.kind)).map((item) => {
    const from = inDay(item.start, 0);
    return { ...item, from, to: Math.max(inDay(item.end, 0), from + 15) };
  }));
  const points = timed.filter((item) => !FIXED.has(item.kind));
  const nowAt = minutesOf(`2000-01-01T${clock(Date.now())}`);
  const edges = [minutesOf(`2000-01-01T${data.day_start}`), ...blocks.map((b) => b.from), ...points.map((p) => minutesOf(p.start)), ...(isToday ? [nowAt] : [])];
  const ends = [minutesOf(`2000-01-01T${data.day_end}`), ...blocks.map((b) => b.to), ...points.map((p) => minutesOf(p.start) + 30), ...(isToday ? [nowAt + 20] : [])];
  const dawn = Math.floor(Math.min(...edges) / 60) * 60;
  // Today opens at about now. What has passed is one press away.
  const running = blocks.filter((b) => b.from <= nowAt && b.to > nowAt).map((b) => b.from);
  const recent = Math.floor((Math.min(nowAt, ...running) - 20) / 60) * 60;
  const folded = isToday && !whole && recent - dawn >= 120;
  const first = folded ? recent : dawn;
  const passed = blocks.filter((b) => b.to <= first);
  const last = Math.min(1440, Math.ceil(Math.max(...ends) / 60) * 60);
  const y = (minutes) => ((minutes - first) / 60) * HOUR;
  const slotAt = (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    return Math.min(last - 30, first + Math.floor(((event.clientY - box.top) / HOUR) * 2) * 30);
  };
  // Points close together would print over each other, so later ones step down.
  let floor = -99;
  const marks = points.filter((item) => minutesOf(item.start) >= first).map((item) => {
    const top = Math.max(y(minutesOf(item.start)), floor + 24);
    floor = top;
    return { ...item, top };
  });

  return html`${folded && html`<button class="earlier" onClick=${() => setWhole(true)}><span>${label(dawn)}</span>
    ${passed.length ? `Earlier: ${passed.map((b) => b.title).join(", ")}` : "Earlier today"}</button>`}
  <div class="ruler" style=${{ height: `${y(last)}px` }}>
    ${Array.from({ length: (last - first) / 60 + 1 }, (_, i) => first + i * 60).map((hour) => html`
      <div class="hour" key=${hour} style=${{ top: `${y(hour)}px` }}><span>${isToday && Math.abs(hour - nowAt) < 18 ? "" : label(hour % 1440)}</span></div>`)}
    <div class="lane" onMouseMove=${(event) => event.target === event.currentTarget ? setHover(slotAt(event)) : setHover(null)} onMouseLeave=${() => setHover(null)}
      onClick=${(event) => event.target === event.currentTarget && setAdding(slotAt(event))}>
      ${hover !== null && adding === null && html`<div class="slot ghost" style=${{ top: `${y(hover)}px` }}>${label(hover)}</div>`}
      ${adding !== null && html`<div style=${{ position: "absolute", top: `${y(adding)}px`, left: 0, right: 0 }}><${NewEntry} date=${date} at=${adding} onClose=${() => setAdding(null)} /></div>`}
      ${blocks.filter((item) => item.to > first).map((item) => {
        const height = Math.max(22, y(item.to) - y(item.from) - 3);
        return html`<button key=${item.kind + item.id} class="block ${item.kind} ${item.done ? "done" : ""} ${item.clashes ? "clash" : ""} ${height < 40 ? "short" : ""}"
          style=${{ top: `${y(item.from)}px`, height: `${height}px`, left: `${(item.lane / item.of) * 100}%`, width: `calc(${100 / item.of}% - 4px)` }}
          onClick=${() => openItem(item)}>
          <span class="title">${item.title}</span>
          <span class="when">${label(item.from)} to ${label(item.to % 1440)}${item.detail ? `, ${item.detail}` : ""}${item.clashes ? ", overlaps" : ""}</span>
        </button>`;
      })}
      ${marks.map((item) => html`<button key=${item.kind + item.id} class="point ${item.kind} ${item.done ? "done" : ""}" style=${{ top: `${item.top}px` }} onClick=${() => openItem(item)}>
        ${item.kind === "reminder" ? html`<${Icon} name="bell" size="15" />` : html`<span class="flag"></span>`}
        <time>${item.start.slice(11, 16)}</time> <span>${item.title}${item.kind === "deadline" ? " is due" : ""}</span></button>`)}
    </div>
    ${isToday && html`<div class="now" style=${{ top: `${y(nowAt)}px` }}><span>${label(nowAt)}</span></div>`}
  </div>`;
}

export function Day({ date: asked }) {
  const { version } = useStore(app);
  const date = /^\d{4}-\d{2}-\d{2}$/.test(asked || "") ? asked : today();
  const [hidden, setHidden] = useState([]);
  const { data, error } = useLoad(() => get(`/day?day=${date}`), [date, version]);
  useEffect(() => {
    app.set((now) => (now.focus && now.focus.kind !== "day" ? {} : { focus: date === today() ? null : { kind: "day", date } }));
  }, [date]);
  if (error && !data) return html`<${Problem} text=${error} />`;
  if (!data) return html`<div class="view day"></div>`;
  const shown = data.date;
  const allDay = data.items.filter((item) => item.all_day);
  const notices = data.notices.filter((notice) => !hidden.includes(notice.id));
  return html`<div class="view day">
    <header class="date">
      <h1>${dayName(shown)} <em>${dayDate(shown)}</em></h1>
      ${shown !== data.today && html`<a class="link" href="#day">Back to today</a>`}
    </header>
    <p class="brief voice">${data.brief}</p>
    ${notices.length > 0 && html`<ul class="notices">${notices.map((notice) => html`<li key=${notice.id} class=${notice.tone}>
      <p>${notice.text}</p>
      <div class="row">${notice.actions.map((action) => html`<button class="link" onClick=${() => act(action)}>${action.label}</button>`)}
        <button class="link faint" onClick=${() => setHidden([...hidden, notice.id])}>Not now</button></div>
    </li>`)}</ul>`}
    <${Week} data=${data} current=${shown} />
    ${allDay.length > 0 && html`<section class="due-today"><h2>${shown === data.today ? "Due today" : "Due"}</h2>
      <ul>${allDay.map((item) => html`<li key=${item.id} class=${item.done ? "done" : ""}>
        <input type="checkbox" class="check" checked=${item.done} aria-label="Finish ${item.title}" onChange=${(e) => completeTask(item.id, e.target.checked).catch(fail)} />
        <button class="text" onClick=${() => openItem(item)}>${item.title}</button></li>`)}</ul></section>`}
    <${Ruler} data=${data} date=${shown} key=${shown} />
    <p class="aside">${shown >= data.today ? "Choose an empty time above to add something there, or tell Aura." : ""}</p>
    <${ComingUp} items=${data.ahead} />
  </div>`;
}
