// What AURA holds: documents, memories, and the ledger of changes.

import { del, get, post, put } from "./api.js";
import { openConversation, undo } from "./aura.js";
import {
  Confirm, Empty, Icon, Problem, app, changed, clock, dateKey, dayDate, dayShort, fail, html, relativeDay, toast, upper, useEffect,
  useLoad, useRef, useState, useStore,
} from "./ui.js";

// --- library ------------------------------------------------------------------------

function Reader({ id, position }) {
  const { data, error } = useLoad(() => get(`/documents/${id}`), [id]);
  const [gone, setGone] = useState(false);
  const target = useRef();
  useEffect(() => {
    if (data) app.set({ focus: { kind: "document", id: data.id, title: data.filename } });
    return () => app.set((now) => (now.focus?.kind === "document" ? { focus: null } : {}));
  }, [data?.id]);
  useEffect(() => { target.current?.scrollIntoView({ block: "center" }); }, [data, position]);
  if (error) return html`<div class="view reader"><a class="link" href="#library">All documents</a><${Problem} text=${error} /></div>`;
  if (!data || gone) return html`<div class="view reader"></div>`;
  const wanted = position === undefined ? null : data.sections[Number(position)];
  // Show the cited passage in place, inside the untouched text of the document.
  const at = wanted ? findPassage(data.text, wanted.text) : null;
  const remove = () => del(`/documents/${id}`).then(() => {
    setGone(true);
    toast(`Deleted ${data.filename}.`);
    changed();
    location.hash = "#library";
  }, fail);
  return html`<div class="view reader">
    <header><a class="link" href="#library">All documents</a>
      <${Confirm} sure="Delete for good" onConfirm=${remove}>Delete<//></header>
    <h1>${data.filename}</h1>
    <p class="aside">Added ${relativeDay(data.uploaded_at)}. While it is open, you can ask Aura about “this”.${data.note ? ` ${data.note}` : ""}</p>
    <article class="document">${at
      ? html`${headed(data.text.slice(0, at[0]))}<mark ref=${target}>${headed(data.text.slice(...at))}</mark>${headed(data.text.slice(at[1]))}`
      : headed(data.text)}</article>
    ${data.truncated && html`<p class="aside">Only the first part is shown here. Aura can search all of it.</p>`}
  </div>`;
}

// Markdown headings read as headings; everything else is shown exactly as written.
const headed = (text) => text.split(/^(#{1,6} .*|--- Page \d+ ---)$/m).map((piece, i) => {
  if (i % 2 === 0) return piece;
  const page = piece.match(/^--- (Page \d+) ---$/);
  return page ? html`<span class="page">${page[1]}</span>` : html`<strong>${piece.replace(/^#+ /, "")}</strong>`;
});

// Passages have tidied spaces, so match on words rather than exact characters.
function findPassage(text, passage) {
  const words = passage.split(/\s+/).filter(Boolean).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const edge = (some) => new RegExp(some.join("\\s+"));
  const head = text.match(edge(words.slice(0, 12)));
  if (!head) return null;
  const tail = text.slice(head.index).match(edge(words.slice(-8)));
  return [head.index, tail ? head.index + tail.index + tail[0].length : head.index + head[0].length];
}

export function Library({ id, position }) {
  const { version, settings } = useStore(app);
  const { data, error } = useLoad(() => get("/documents"), [version]);
  const [adding, setAdding] = useState([]);
  const [over, setOver] = useState(false);
  const picker = useRef();
  if (id) return html`<${Reader} key=${id} id=${id} position=${position} />`;

  const add = async (files) => {
    for (const file of files) {
      setAdding((now) => [...now, file.name]);
      const form = new FormData();
      form.append("file", file);
      try {
        await post("/documents", form);
        changed();
      } catch (problem) { toast(`${file.name}: ${problem.message}`, { tone: "late" }); }
      setAdding((now) => now.filter((name) => name !== file.name));
    }
  };
  const drop = (event) => {
    event.preventDefault();
    setOver(false);
    add([...event.dataTransfer.files]);
  };
  return html`<div class="view library ${over ? "over" : ""}" onDragOver=${(event) => { event.preventDefault(); setOver(true); }}
      onDragLeave=${(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOver(false); }} onDrop=${drop}>
    <h1>Documents</h1>
    <div class="row">
      <button class="button" onClick=${() => picker.current.click()}>Add documents</button>
      <span class="aside">or drop them anywhere here. PDF, Word, text${settings?.ocr_available ? ", scans and photos" : " and Markdown"}.</span>
      <input ref=${picker} type="file" hidden multiple accept=".pdf,.docx,.md,.txt,.png,.jpg,.jpeg,.webp,.tif,.tiff" onChange=${(event) => { add([...event.target.files]); event.target.value = ""; }} />
    </div>
    ${error && html`<${Problem} text=${error} />`}
    <ul class="documents">
      ${adding.map((name) => html`<li key=${`adding ${name}`} class="adding"><span class="title">${name}</span><span class="facts">Reading it</span></li>`)}
      ${data?.map((row) => html`<li key=${row.id}><a href="#library/${row.id}">
        <span class="title">${row.filename}</span>
        <span class="facts"><span>${relativeDay(row.uploaded_at)}</span><span>about ${Math.max(1, Math.round(row.characters / 1800))} page${row.characters > 2700 ? "s" : ""}</span>
        ${row.embedded > 0 && row.embedded < row.passages && html`<span>preparing it for search, ${Math.round((row.embedded / row.passages) * 100)}%</span>`}
        ${row.note && html`<span>${row.note}</span>`}</span></a></li>`)}
    </ul>
    ${data && !data.length && !adding.length && html`<${Empty} title="Nothing here yet.">
      Add a lease, lecture notes or a report, then ask about it. Aura answers from the text and shows you the passage.<//>`}
  </div>`;
}

// --- memory ----------------------------------------------------------------------------

function Remembered({ item }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(item.content);
  const save = async () => {
    setEditing(false);
    if (text.trim() === item.content || text.trim().length < 3) { setText(item.content); return; }
    try { await put(`/memories/${item.id}`, { content: text }); changed(); } catch (error) { fail(error); }
  };
  const forget = async () => {
    try {
      const { undo_id } = await del(`/memories/${item.id}`);
      changed();
      toast("Forgotten.", { action: "Undo", run: () => undo(undo_id) });
    } catch (error) { fail(error); }
  };
  return html`<li>
    ${editing
      ? html`<textarea autofocus rows="2" maxlength="500" aria-label="Edit memory" value=${text} onInput=${(e) => setText(e.target.value)} onBlur=${save}
          ref=${(box) => box && document.activeElement !== box && box.focus()}
          onKeyDown=${(e) => { if (e.key === "Enter") { e.preventDefault(); e.target.blur(); } if (e.key === "Escape") { setText(item.content); setEditing(false); } }}></textarea>`
      : html`<button class="text voice" onClick=${() => setEditing(true)}>${item.content}</button>`}
    <span class="facts"><span>${item.source === "you" ? "You wrote this" : "Aura noted this"} ${relativeDay(item.updated_at)}</span>
      ${item.conversation_id && html`<button class="link" onClick=${() => openConversation(item.conversation_id)}>From a conversation</button>`}
      <button class="link" onClick=${forget}>Forget</button></span>
  </li>`;
}

export function Memory() {
  const { version } = useStore(app);
  const { data, error } = useLoad(() => get("/memories"), [version]);
  const [text, setText] = useState("");
  const add = async (event) => {
    event.preventDefault();
    if (text.trim().length < 3) return;
    try { await post("/memories", { content: text }); setText(""); changed(); } catch (problem) { fail(problem); }
  };
  return html`<div class="view memory"><h1>Memory</h1>
    <p class="lead">These are the notes Aura keeps in mind when it answers you. Nothing is added without you seeing it, and you can change or remove any of it.</p>
    <form class="capture" onSubmit=${add}><input aria-label="Something to remember" placeholder="Something worth remembering" maxlength="500" value=${text} onInput=${(e) => setText(e.target.value)} /></form>
    ${error && html`<${Problem} text=${error} />`}
    <ul class="memories">${data?.map((item) => html`<${Remembered} key=${item.id + item.content} item=${item} />`)}</ul>
    ${data && !data.length && html`<${Empty} title="Nothing yet.">Tell Aura “remember that I never take meetings before 11”, or write it above.<//>`}
  </div>`;
}

// --- ledger -------------------------------------------------------------------------------

function Finished({ days }) {
  const most = Math.max(3, ...days.map((day) => day.count));
  const total = days.reduce((sum, day) => sum + day.count, 0);
  if (!total) return null;
  return html`<figure class="finished"><figcaption>${total} task${total === 1 ? "" : "s"} finished in two weeks</figcaption>
    <ol>${days.map((day) => html`<li key=${day.date} title="${dayDate(day.date)}: ${day.count}"><i style=${{ height: `${(day.count / most) * 40}px` }}></i>
      <span>${dayShort(day.date).charAt(0)}</span><b class="hidden">${day.count} on ${dayDate(day.date)}</b></li>`)}</ol></figure>`;
}

export function Ledger() {
  const { version } = useStore(app);
  const { data, error } = useLoad(() => get("/ledger"), [version]);
  const [older, setOlder] = useState(null);
  useEffect(() => setOlder(null), [version]);
  if (error && !data) return html`<div class="view"><h1>Activity</h1><${Problem} text=${error} /></div>`;
  if (!data) return html`<div class="view"><h1>Activity</h1></div>`;
  const entries = [...data.entries, ...(older?.entries ?? [])];
  const more = older ? older.more : data.more;
  const days = new Map();
  for (const entry of entries) {
    const key = dateKey(entry.at);
    days.set(key, [...(days.get(key) ?? []), entry]);
  }
  const word = (entry) => ({ proposed: "Waiting for you", declined: "Declined", failed: "Not done", undone: "Undone", done: entry.data.changed === false ? "No change needed" : "" }[entry.status]);
  return html`<div class="view ledger"><h1>Activity</h1>
    <p class="lead">Everything Aura changed for you, and what you finished or deleted yourself. Most of it can be undone.</p>
    <${Finished} days=${data.finished} />
    ${[...days].map(([key, list]) => html`<section class="group" key=${key}><h2>${upper(relativeDay(list[0].at))}</h2><ul>
      ${list.map((entry) => html`<li key=${entry.id} class="entry ${entry.status}"><time>${clock(entry.at)}</time>
        <span class="what">${entry.summary}${entry.status === "failed" && entry.reason ? html`<small>${entry.reason}</small>` : null}</span>
        <span class="by">${entry.by === "you" ? "you" : entry.conversation_id ? html`<button class="link" onClick=${() => openConversation(entry.conversation_id)}>Aura</button>` : "Aura"}</span>
        <span class="end">${entry.can_undo ? html`<button class="link" onClick=${() => undo(entry)}><${Icon} name="undo" size="14" /> Undo</button>` : word(entry)}</span></li>`)}</ul></section>`)}
    ${more && html`<button class="button plain" onClick=${() => get(`/ledger?before=${entries.at(-1).id}`).then((next) => setOlder({ entries: [...(older?.entries ?? []), ...next.entries], more: next.more }), fail)}>Show older</button>`}
    ${!entries.length && html`<${Empty} title="No changes yet.">When Aura adds, moves or deletes something, it is written here.<//>`}
  </div>`;
}
