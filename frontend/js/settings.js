// Settings. Every control here changes something real, and saves as it is changed.

import { changePassword, get, put, signOut } from "./api.js";
import { dictation } from "./aura.js";
import { ModelSettings } from "./models.js";
import { Field, app, changed, fail, html, toast, useEffect, useState, useStore } from "./ui.js";

const zones = Intl.supportedValuesOf?.("timeZone") ?? [];

export async function saveSettings(change) {
  try {
    const settings = await put("/settings", change);
    app.set({ settings });
    if (change.theme) window.applyTheme(change.theme);
    changed();
    return true;
  } catch (error) { fail(error); return false; }
}

function Switch({ checked, onChange, children, hint }) {
  return html`<label class="switch"><input type="checkbox" role="switch" checked=${checked} onChange=${(e) => onChange(e.target.checked)} />
    <span>${children}${hint && html`<small>${hint}</small>`}</span></label>`;
}

function Notes({ value }) {
  const [text, setText] = useState(value);
  return html`<textarea rows="3" maxlength="1200" value=${text} placeholder="Keep answers short. I study marine biology. Call me Ro."
    onInput=${(e) => setText(e.target.value)} onBlur=${() => text !== value && saveSettings({ assistant_notes: text }).then((ok) => ok && toast("Saved."))}></textarea>`;
}

function Password() {
  const [open, setOpen] = useState(false);
  const [now, setNow] = useState("");
  const [next, setNext] = useState("");
  const save = async (event) => {
    event.preventDefault();
    try {
      await changePassword(now, next);
      setOpen(false); setNow(""); setNext("");
      toast("Password changed. Other browsers have been signed out.");
    } catch (error) { fail(error); }
  };
  if (!open) return html`<button class="link" onClick=${() => setOpen(true)}>Change password</button>`;
  return html`<form onSubmit=${save}>
    <${Field} label="Current password"><input type="password" autocomplete="current-password" required value=${now} onInput=${(e) => setNow(e.target.value)} /><//>
    <${Field} label="New password" hint="At least 8 characters"><input type="password" autocomplete="new-password" required minlength="8" value=${next} onInput=${(e) => setNext(e.target.value)} /><//>
    <div class="row"><button class="button">Change it</button><button type="button" class="button plain" onClick=${() => setOpen(false)}>Cancel</button></div></form>`;
}

async function download() {
  try {
    const data = await get("/export");
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    const link = Object.assign(document.createElement("a"), { href: url, download: `aura-${new Date().toISOString().slice(0, 10)}.json` });
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { fail(error); }
}

export function Settings({ section }) {
  const { settings, user } = useStore(app);
  const [name, setName] = useState(settings.username);
  const [speaking, setSpeaking] = useState(dictation.on);
  const [permission, setPermission] = useState(window.Notification?.permission ?? "unsupported");
  useEffect(() => { if (section) document.getElementById(`settings-${section}`)?.scrollIntoView(); }, [section]);
  const time = (key) => html`<input type="time" required value=${settings[key]} onChange=${(e) => e.target.value && saveSettings({ [key]: e.target.value })} />`;
  return html`<div class="view settings"><h1>Settings</h1>
    <section><h2>You</h2>
      <${Field} label="Name"><input maxlength="100" value=${name} onInput=${(e) => setName(e.target.value)} onBlur=${() => name.trim() && name !== settings.username && saveSettings({ username: name })} /><//>
      <${Field} label="Time zone"><select value=${settings.timezone ?? "UTC"} onChange=${(e) => saveSettings({ timezone: e.target.value })}>
        ${[...new Set([settings.timezone ?? "UTC", "UTC", ...zones])].map((zone) => html`<option value=${zone}>${zone.replaceAll("_", " ")}</option>`)}</select><//>
      <div class="pair"><${Field} label="Your day starts">${time("day_start")}<//><${Field} label="and ends">${time("day_end")}<//></div>
      <p class="aside">Aura only offers free time between these.</p></section>
    <section id="settings-model"><h2>Model</h2><${ModelSettings} /></section>
    <section><h2>Aura</h2>
      <${Field} label="What should Aura keep in mind, always?"><${Notes} value=${settings.assistant_notes} /><//>
      <${Switch} checked=${settings.ask_first} onChange=${(on) => saveSettings({ ask_first: on })}
        hint="Otherwise Aura asks before deleting, and when it is unsure what you meant.">Ask me before every change<//>
      <${Field} label="Manner" hint="Steady is better for getting things done; loose is better for ideas.">
        <select value=${String(settings.ai_temperature)} onChange=${(e) => saveSettings({ ai_temperature: Number(e.target.value) })}>
          ${[...new Set([0.2, 0.4, 0.8, settings.ai_temperature])].map((v) => html`<option value=${String(v)}>${{ 0.2: "Steady", 0.4: "Balanced", 0.8: "Loose" }[v] ?? v}</option>`)}</select><//>
      ${dictation.possible && html`<${Switch} checked=${speaking} onChange=${(on) => { dictation.on = on; setSpeaking(on); }}
        hint="Uses your browser’s own recogniser. Chrome and Edge send the audio to Google or Microsoft to turn it into text.">Dictate with the microphone<//>`}</section>
    <section><h2>Reminders</h2>
      <${Field} label="When you give a day but no time, remind at">${time("default_reminder_time")}<//>
      ${settings.desktop_available && html`<${Switch} checked=${settings.desktop_notifications} onChange=${(on) => saveSettings({ desktop_notifications: on })}
        hint="As long as Aura itself is running.">Show reminders in Windows when this page is closed<//>`}
      ${permission === "default" && html`<button class="link" onClick=${async () => setPermission(await Notification.requestPermission())}>Let this browser show reminders when it is in the background</button>`}
      ${permission === "denied" && html`<p class="aside">This browser is blocking notifications from Aura. Reminders still appear on this page.</p>`}</section>
    <section><h2>Appearance</h2><div class="themes" role="radiogroup" aria-label="Theme">
      ${[["graphite", "Graphite"], ["daybreak", "Daybreak"], ["system", "Follow the system"]].map(([id, label]) => html`<button role="radio" aria-checked=${settings.theme === id} onClick=${() => saveSettings({ theme: id })}>${label}</button>`)}</div></section>
    <section><h2>Account</h2><p class="aside">Signed in as ${user.identifier}</p>
      <div class="stack"><button class="link" onClick=${download}>Download everything Aura holds about you</button><${Password} /><button class="link" onClick=${signOut}>Sign out</button></div></section>
  </div>`;
}
