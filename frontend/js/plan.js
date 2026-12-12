// Everything to do, and one line to add more.

import { get, post } from "./api.js";
import { completeTask } from "./day.js";
import {
  Empty, Icon, Problem, addDays, app, changed, dateKey, due, fail, html, moment, spoken, toast, today, upper, useEffect,
  useLoad, useRef, useState, useStore,
} from "./ui.js";

const KINDS = { task: "Task", event: "Event", reminder: "Reminder" };

// What will be saved is shown as it is typed; both come from the same reading.
export function Capture({ autofocus }) {
  const [text, setText] = useState("");
  const [kind, setKind] = useState(null);
  const [seen, setSeen] = useState(null);
  const input = useRef();
  useEffect(() => {
    if (!text.trim()) { setSeen(null); return undefined; }
    let live = true;
    const timer = setTimeout(() => post("/capture/preview", { text, kind }).then((value) => live && setSeen(value), () => {}), 140);
    return () => { live = false; clearTimeout(timer); };
  }, [text, kind]);
  useEffect(() => { if (autofocus) input.current.focus(); }, [autofocus]);
  const save = async (event) => {
    event.preventDefault();
    if (!text.trim()) return;
    try {
      const saved = await post("/capture", { text, kind });
      setText("");
      setKind(null);
      changed();
      toast(`${KINDS[saved.kind]} added${saved.when ? `, ${saved.when}` : ""}.`);
    } catch (error) { fail(error); }
  };
  return html`<form class="capture" onSubmit=${save}>
    <input ref=${input} id="capture" aria-label="Add something" maxlength="400" autocomplete="off" value=${text}
      placeholder="Add anything, with a day or time if it has one" onInput=${(event) => setText(event.target.value)}
      onKeyDown=${(event) => { if (event.key === "Escape") { setText(""); setKind(null); } }} />
    ${seen?.kind && html`<div class="preview">
      <span class="kinds" role="radiogroup" aria-label="Kind">${Object.entries(KINDS).map(([id, name]) => html`
        <button type="button" role="radio" aria-checked=${seen.kind === id} onClick=${() => { setKind(id); input.current.focus(); }}>${name}</button>`)}</span>
      <span class="reading">${seen.problem || html`<strong>${seen.title}</strong>${seen.when ? `, ${seen.when}` : ", no date"}${seen.priority && seen.priority !== "medium" ? `, ${seen.priority}` : ""}`}</span>
      <button class="link" disabled=${Boolean(seen.problem)}>Add</button>
    </div>`}
  </form>`;
}

async function plan(task) {
  try {
    const next = await post(`/tasks/${task.id}/plan`, {});
    toast(`${upper(spoken(next.duration_minutes))} set aside, ${moment(next.planned_start)}.`, {
      action: "Undo", run: () => post(`/tasks/${task.id}/plan`, { clear: true }).then(changed, fail),
    });
    changed();
  } catch (error) { fail(error); }
}

function TaskRow({ task, late }) {
  const { sheet } = useStore(app);
  const planned = task.planned_start && new Date(task.planned_start) > Date.now() - 3_600_000;
  return html`<li class="task ${task.completed ? "done" : ""} ${sheet?.kind === "task" && sheet.id === task.id ? "open" : ""}">
    <input type="checkbox" class="check" checked=${task.completed} aria-label="Finish ${task.title}"
      onChange=${(event) => completeTask(task.id, event.target.checked).catch(fail)} />
    <button class="text" onClick=${() => app.set({ sheet: { kind: "task", id: task.id } })}>
      <span class="title">${task.title}</span>
      <span class="facts">
        ${task.due_date && html`<span class=${late ? "late" : ""}>${late ? "was due" : "due"} ${due(task)}</span>`}
        ${planned && html`<span class="planned">planned ${moment(task.planned_start)}</span>`}
        <span>${spoken(task.duration_minutes)}</span>
        ${["high", "urgent"].includes(task.priority) && html`<span class="high">${task.priority}</span>`}
        ${task.recurring && html`<span>${task.recurring}</span>`}
      </span>
    </button>
    ${!task.completed && !planned && html`<button class="link reveal" onClick=${() => plan(task)}>Find time</button>`}
  </li>`;
}

function group(tasks) {
  const now = Date.now();
  const day = today();
  const weekEnd = addDays(day, 6);
  const groups = { Overdue: [], Today: [], "This week": [], Later: [], "No date": [] };
  for (const task of tasks) {
    if (!task.due_date) groups["No date"].push(task);
    else if (new Date(task.due_date) < now) groups.Overdue.push(task);
    else {
      const key = dateKey(task.due_date);
      groups[key === day ? "Today" : key <= weekEnd ? "This week" : "Later"].push(task);
    }
  }
  return Object.entries(groups).filter(([, list]) => list.length);
}

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const rhythm = (days) => {
  const key = days.join("");
  if (key === "0123456") return "every day";
  if (key === "01234") return "weekdays";
  return days.map((day) => (days.length > 2 ? DAYS[day].slice(0, 3) : DAYS[day])).join(", ");
};

export function Plan() {
  const { version } = useStore(app);
  const [finished, setFinished] = useState(false);
  const { data, error } = useLoad(() => Promise.all([get("/tasks"), get("/reminders"), get("/routine")]), [version]);
  const body = () => {
    if (error && !data) return html`<${Problem} text=${error} />`;
    if (!data) return null;
    const [tasks, reminders, routine] = data;
    const open = tasks.filter((task) => !task.completed);
    const done = tasks.filter((task) => task.completed);
    const coming = reminders.filter((reminder) => reminder.status !== "sent");
    return html`
      ${!open.length && html`<${Empty} title=${done.length ? "All clear." : "Nothing to do yet."}>
        ${done.length ? "Everything on your list is finished." : "Write it above the way you would say it: “pay rent on the 1st”, “dentist Tuesday 4pm”."}<//>`}
      ${group(open).map(([name, list]) => html`<section key=${name} class="group"><h2>${name}</h2>
        <ul>${list.map((task) => html`<${TaskRow} key=${task.id} task=${task} late=${name === "Overdue"} />`)}</ul></section>`)}
      ${coming.length > 0 && html`<section class="group"><h2>Reminders</h2><ul class="plain-list">${coming.map((reminder) => html`
        <li key=${reminder.id}><button class="text" onClick=${() => app.set({ sheet: { kind: "reminder", id: reminder.id } })}>
          <span class="title">${reminder.text}</span><span class="facts"><span>${moment(reminder.at)}</span>
          ${reminder.recurrence && html`<span>${{ weekdays: "every weekday" }[reminder.recurrence] ?? reminder.recurrence}</span>`}
          ${reminder.status === "failed" && html`<span class="late">could not be shown</span>`}</span></button></li>`)}</ul></section>`}
      ${routine.length > 0 && html`<section class="group"><h2>Every week</h2><ul class="plain-list">${routine.map((item) => html`
        <li key=${item.id}><button class="text" onClick=${() => app.set({ sheet: { kind: "routine", id: item.id } })}>
          <span class="title">${item.title}</span><span class="facts"><span>${rhythm(item.days)} at ${item.start_time}</span><span>${spoken(item.minutes)}</span></span></button></li>`)}</ul></section>`}
      ${done.length > 0 && html`<section class="group"><h2><button class="fold" aria-expanded=${finished} onClick=${() => setFinished(!finished)}>
        <${Icon} name="right" size="14" />Finished, ${done.length}${done.length === 200 ? " most recent" : ""}</button></h2>
        ${finished && html`<ul>${done.map((task) => html`<${TaskRow} key=${task.id} task=${task} />`)}</ul>`}</section>`}`;
  };
  return html`<div class="view plan"><h1>Plan</h1><${Capture} />${body()}</div>`;
}
