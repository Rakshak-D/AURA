// One panel for looking at and changing a single thing.

import { del, get, post, put } from "./api.js";
import { openConversation, say, talk, undo } from "./aura.js";
import { completeTask } from "./day.js";
import {
  Field, Icon, Problem, app, changed, fail, html, moment, phrase, toast, upper, useCallback, useEffect, useKey, useLoad, useRef, useState, useStore,
} from "./ui.js";

const close = () => app.set((now) => ({ sheet: null, focus: now.focus?.kind === "task" ? null : now.focus }));

async function remove(path, what) {
  try {
    const { undo_id } = await del(path);
    close();
    changed();
    toast(`Deleted ${what}.`, undo_id ? { action: "Undo", run: () => undo(undo_id) } : {});
  } catch (error) { fail(error); }
}

// Fields save when they are left, so there is no separate save step to forget.
function Text({ value, onSave, long, line, ...rest }) {
  const [text, setText] = useState(value ?? "");
  useEffect(() => setText(value ?? ""), [value]);
  const commit = async () => {
    if (text.trim() === (value ?? "").trim()) return;
    if (await onSave(text.trim()) === false) setText(value ?? "");
  };
  const props = {
    ...rest, value: text, onInput: (event) => setText(event.target.value), onBlur: commit,
    onKeyDown: (event) => {
      if (event.key === "Enter" && !long) { event.preventDefault(); event.target.blur(); }
      if (event.key === "Escape") { event.stopPropagation(); setText(value ?? ""); requestAnimationFrame(() => event.target.blur()); }
    },
  };
  return long || line ? html`<textarea rows=${line ? 1 : 4} ...${props}></textarea>` : html`<input ...${props} />`;
}

const LENGTHS = [15, 30, 45, 60, 90, 120, 180, 240, 360, 480];
function Length({ value, onSave }) {
  const options = LENGTHS.includes(value) ? LENGTHS : [...LENGTHS, value].sort((a, b) => a - b);
  return html`<select value=${value} onChange=${(event) => onSave(Number(event.target.value))}>
    ${options.map((m) => html`<option value=${m}>${m < 60 ? `${m} minutes` : `${m / 60} hour${m === 60 ? "" : "s"}`}</option>`)}</select>`;
}

function TaskSheet({ id }) {
  const { version } = useStore(app);
  const { data: task, error } = useLoad(() => get(`/tasks/${id}`), [id, version]);
  useEffect(() => { if (task) app.set({ focus: { kind: "task", id: task.id, title: task.title } }); }, [task?.id, task?.title]);
  if (error) return html`<${Problem} text=${error} />`;
  if (!task) return null;
  const save = async (change) => {
    try { await put(`/tasks/${id}`, change); changed(); return true; } catch (problem) { fail(problem); return false; }
  };
  const plan = async (body) => {
    try {
      const next = await post(`/tasks/${id}/plan`, body);
      if (next.clashes.length) toast(`That overlaps ${next.clashes.join(" and ")}.`, { tone: "late" });
      changed();
      return true;
    } catch (problem) { fail(problem); return false; }
  };
  return html`
    <div class="sheet-title"><input type="checkbox" class="check" checked=${task.completed} aria-label="Finished" onChange=${(e) => completeTask(id, e.target.checked).catch(fail)} />
      <${Text} line class="title-input" aria-label="Title" maxlength="200" value=${task.title} onSave=${(title) => title ? save({ title }) : false} /></div>
    <${Field} label="Due" hint="Write it as you would say it: Friday, or 3 March 5pm"><${Text} placeholder="No deadline" value=${phrase(task.due_date, task.due_all_day)} onSave=${(text) => save({ due: text })} /><//>
    <${Field} label="Time set aside"><${Text} placeholder="None yet" value=${phrase(task.planned_start)} onSave=${(when) => plan(when ? { when } : { clear: true })} /><//>
    ${!task.planned_start && !task.completed && html`<button class="link under" onClick=${() => plan({})}>Find the first free time</button>`}
    <div class="pair">
      <${Field} label="Takes"><${Length} value=${task.duration_minutes} onSave=${(duration_minutes) => save({ duration_minutes })} /><//>
      <${Field} label="Priority"><select value=${task.priority} onChange=${(e) => save({ priority: e.target.value })}>
        ${["low", "medium", "high", "urgent"].map((p) => html`<option value=${p}>${upper(p)}</option>`)}</select><//>
    </div>
    <${Field} label="Repeats"><select value=${task.recurring ?? ""} onChange=${(e) => save({ recurring: e.target.value || null })}>
      <option value="">Never</option><option value="daily">Every day</option><option value="weekly">Every week</option><option value="monthly">Every month</option></select><//>
    <${Field} label="Notes"><${Text} long maxlength="10000" value=${task.description} onSave=${(description) => save({ description })} /><//>
    <footer class="row">
      ${!task.completed && html`<button class="button plain" onClick=${() => { if (talk.get().messages.length) openConversation(null); say("Help me get started on this."); }}>Work on it with Aura</button>`}
      <button class="link danger" onClick=${() => remove(`/tasks/${id}`, `“${task.title}”`)}>Delete</button></footer>`;
}

function EventSheet({ id }) {
  const { version } = useStore(app);
  const { data: event, error } = useLoad(() => get(`/events/${id}`), [id, version]);
  if (error) return html`<${Problem} text=${error} />`;
  if (!event) return null;
  const save = async (change) => {
    try {
      const { title, start, minutes, location, notes } = { ...event, ...change };
      await put(`/events/${id}`, { title, start, minutes, location, notes });
      changed();
      return true;
    } catch (problem) { fail(problem); return false; }
  };
  const move = async (text) => {
    try {
      const seen = await post("/capture/when", { text });
      if (!seen.has_time) { toast("Add a time as well, like “thursday 4pm”.", { tone: "late" }); return false; }
      return save({ start: seen.at });
    } catch (problem) { fail(problem); return false; }
  };
  return html`
    <div class="sheet-title"><${Text} line class="title-input" aria-label="Title" maxlength="200" value=${event.title} onSave=${(title) => title ? save({ title }) : false} /></div>
    <${Field} label="Starts" hint="Write it as you would say it: Thursday 4pm"><${Text} value=${phrase(event.start)} onSave=${move} /><//>
    <${Field} label="Lasts"><${Length} value=${event.minutes} onSave=${(minutes) => save({ minutes })} /><//>
    <${Field} label="Where"><${Text} maxlength="200" value=${event.location} onSave=${(location) => save({ location: location || null })} /><//>
    <${Field} label="Notes"><${Text} long maxlength="10000" value=${event.notes} onSave=${(notes) => save({ notes: notes || null })} /><//>
    <footer class="row"><button class="link danger" onClick=${() => remove(`/events/${id}`, `“${event.title}”`)}>Delete</button></footer>`;
}

const LETTERS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
function RoutineSheet({ id }) {
  const { version } = useStore(app);
  const { data, error } = useLoad(() => get("/routine"), [id, version]);
  const item = data?.find((row) => row.id === id);
  if (error) return html`<${Problem} text=${error} />`;
  if (!item) return null;
  const save = async (change) => {
    const { title, start_time, minutes, days } = { ...item, ...change };
    try { await put(`/routine/${id}`, { title, start_time, minutes, days }); changed(); return true; } catch (problem) { fail(problem); return false; }
  };
  return html`
    <div class="sheet-title"><${Text} line class="title-input" aria-label="Title" maxlength="200" value=${item.title} onSave=${(title) => title ? save({ title }) : false} /></div>
    <div class="pair"><${Field} label="Starts"><input type="time" value=${item.start_time} onChange=${(e) => e.target.value && save({ start_time: e.target.value })} /><//>
      <${Field} label="Lasts"><${Length} value=${item.minutes} onSave=${(minutes) => save({ minutes })} /><//></div>
    <fieldset class="days"><legend class="field-label">Every</legend>${LETTERS.map((name, day) => html`<label><input type="checkbox" checked=${item.days.includes(day)}
      disabled=${item.days.length === 1 && item.days[0] === day}
      onChange=${(e) => save({ days: e.target.checked ? [...item.days, day] : item.days.filter((d) => d !== day) })} /><span>${name}</span></label>`)}</fieldset>
    <p class="aside">Changes apply to every week.</p>
    <footer class="row"><button class="link danger" onClick=${() => remove(`/routine/${id}`, `“${item.title}”, every week`)}>Delete</button></footer>`;
}

function ReminderSheet({ id }) {
  const { version } = useStore(app);
  const { data, error } = useLoad(() => get("/reminders"), [id, version]);
  if (error) return html`<${Problem} text=${error} />`;
  if (!data) return null;
  const item = data.find((row) => row.id === id);
  if (!item) return html`<p class="aside">This reminder has already been given.</p>`;
  const cancel = async () => {
    try { await del(`/reminders/${id}`); close(); changed(); toast("Reminder cancelled."); } catch (problem) { fail(problem); }
  };
  return html`<div class="sheet-title"><h2 class="title-input">${item.text}</h2></div>
    <p>${upper(moment(item.at))}${item.recurrence ? `, then ${{ weekdays: "every weekday", daily: "every day", weekly: "every week", monthly: "every month" }[item.recurrence]}` : ""}.</p>
    <footer class="row"><button class="link danger" onClick=${cancel}>Cancel this reminder</button></footer>`;
}

const SHEETS = { task: TaskSheet, event: EventSheet, routine: RoutineSheet, reminder: ReminderSheet };
const NAMES = { task: "Task", event: "Event", routine: "Every week", reminder: "Reminder" };

export function Sheet() {
  const { sheet } = useStore(app);
  const panel = useRef();
  const back = useRef();
  const leave = useCallback(close, []);
  useKey("Escape", leave, Boolean(sheet));
  useEffect(() => {
    if (sheet) {
      back.current ??= document.activeElement;
      panel.current?.focus({ preventScroll: true });
    } else {
      if (back.current?.isConnected) back.current.focus({ preventScroll: true });
      back.current = null;
    }
  }, [sheet?.kind, sheet?.id]);
  if (!sheet) return null;
  const Body = SHEETS[sheet.kind];
  return html`<aside class="sheet" ref=${panel} tabindex="-1" role="dialog" aria-label=${NAMES[sheet.kind]}>
    <button class="icon-button close" aria-label="Close" onClick=${close}><${Icon} name="close" /></button>
    <${Body} key=${sheet.kind + sheet.id} id=${sheet.id} /></aside>`;
}
