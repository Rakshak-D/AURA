// The Signal: Aura's presence. An engraved ring of fine interlaced lines, like
// the guilloché on a watch dial. What it does always comes from something real:
// the phase reported by the running request, or text actually arriving.

import { html, useEffect, useRef } from "/static/vendor/preact-htm-3.1.1/standalone.module.js";

// petals  lobes around the ring       depth   how far lines swing from the circle
// spread  how widely lines fan apart  spin    turns per second
// beat    slow swelling               sweep   a travelling wave, for searching
// drawn   how much of the ring is closed      tone  0 ivory, 1 brass, 2 rust
// blur    irregularity                        glow  line strength
const STATES = {
  idle:      { petals: 6,  depth: 0.11, spread: 1.0,  spin: 0.008, beat: 0.5, sweep: 0,   drawn: 1,    tone: 0.35, blur: 0,    glow: 0.62 },
  off:       { petals: 6,  depth: 0.02, spread: 1.0,  spin: 0,     beat: 0,   sweep: 0,   drawn: 1,    tone: 0,    blur: 0,    glow: 0.34 },
  loading:   { petals: 6,  depth: 0.05, spread: 1.0,  spin: 0.22,  beat: 0,   sweep: 0,   drawn: 0.32, tone: 0.5,  blur: 0,    glow: 0.8 },
  thinking:  { petals: 5,  depth: 0.17, spread: 1.35, spin: 0.07,  beat: 1.6, sweep: 0,   drawn: 1,    tone: 0.55, blur: 0,    glow: 0.8 },
  reading:   { petals: 9,  depth: 0.07, spread: 0.8,  spin: 0.03,  beat: 0,   sweep: 0.8, drawn: 1,    tone: 0.45, blur: 0,    glow: 0.8 },
  searching: { petals: 8,  depth: 0.06, spread: 0.9,  spin: 0.02,  beat: 0,   sweep: 1.4, drawn: 1,    tone: 0.55, blur: 0,    glow: 0.85 },
  acting:    { petals: 12, depth: 0.13, spread: 0.55, spin: 0.16,  beat: 0,   sweep: 0,   drawn: 1,    tone: 0.9,  blur: 0,    glow: 1 },
  writing:   { petals: 6,  depth: 0.09, spread: 1.1,  spin: 0.03,  beat: 0,   sweep: 0,   drawn: 1,    tone: 0.6,  blur: 0,    glow: 0.85 },
  waiting:   { petals: 4,  depth: 0.05, spread: 0.6,  spin: 0,     beat: 0.9, sweep: 0,   drawn: 0.86, tone: 1,    blur: 0,    glow: 1 },
  done:      { petals: 6,  depth: 0.02, spread: 0.4,  spin: 0.01,  beat: 0,   sweep: 0,   drawn: 1,    tone: 1,    blur: 0,    glow: 1 },
  failed:    { petals: 5,  depth: 0.09, spread: 1.0,  spin: 0,     beat: 0,   sweep: 0,   drawn: 1,    tone: 2,    blur: 0.5,  glow: 0.8 },
};
const KEYS = Object.keys(STATES.idle);
const MOVING = new Set(["loading", "thinking", "reading", "searching", "acting", "writing", "done"]);

const parse = (value) => {
  const hex = value.trim().slice(1);
  return [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16));
};
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));

export class SignalRenderer {
  constructor(canvas) {
    this.canvas = canvas;
    this.context = canvas.getContext("2d");
    this.state = "idle";
    this.now = { ...STATES.idle };
    this.turn = 0;
    this.energy = 0;
    this.clock = 0;
    this.last = 0;
    this.frame = 0;
    this.still = matchMedia("(prefers-reduced-motion: reduce)");
    this.tick = this.tick.bind(this);
    this.wake = () => this.start();
    this.resize = new ResizeObserver(() => { this.measure(); this.start(); });
    this.resize.observe(canvas);
    document.addEventListener("visibilitychange", this.wake);
    addEventListener("aura-theme", this.wake);
    this.still.addEventListener("change", this.wake);
    this.measure();
    this.start();
  }

  measure() {
    const ratio = Math.min(devicePixelRatio || 1, 2);
    const size = this.canvas.clientWidth;
    this.size = size;
    this.canvas.width = this.canvas.height = Math.round(size * ratio);
    this.context.setTransform(ratio, 0, 0, ratio, 0, 0);
  }

  set(state) {
    this.state = STATES[state] ? state : "idle";
    this.start();
  }

  // Called once per piece of text that arrives.
  pulse(characters) {
    this.energy = Math.min(1, this.energy + 0.12 + characters * 0.02);
  }

  start() {
    cancelAnimationFrame(this.frame);
    this.last = performance.now();
    const css = getComputedStyle(document.documentElement);
    this.colours = ["--signal", "--brass", "--late"].map((name) => parse(css.getPropertyValue(name)));
    this.tick(this.last);
  }

  tick(at) {
    const target = STATES[this.state];
    const step = Math.min((at - this.last) / 1000, 0.05);
    if (this.still.matches) {
      // No movement: each state still has its own distinct figure.
      Object.assign(this.now, target);
      this.energy = 0;
      this.clock = 0;
      this.draw();
      return;
    }
    // Resting costs little: about twenty frames a second instead of sixty.
    const resting = !MOVING.has(this.state) && this.settled;
    if (!resting || at - this.last > 48) {
      const elapsed = resting ? (at - this.last) / 1000 : step;
      const ease = 1 - Math.exp(-elapsed * 5);
      let gap = 0;
      for (const key of KEYS) {
        this.now[key] += (target[key] - this.now[key]) * ease;
        gap += Math.abs(target[key] - this.now[key]);
      }
      this.settled = gap < 0.02;
      this.energy *= Math.exp(-elapsed * 3.2);
      this.turn += elapsed * (this.now.spin + this.energy * 0.05);
      this.clock += elapsed;
      this.last = at;
      this.draw();
    }
    if (!document.hidden) this.frame = requestAnimationFrame(this.tick);
  }

  draw() {
    const { context: c, size, now, colours } = this;
    if (!size) return;
    const small = size < 64;
    const lines = small ? 9 : 22;
    const points = small ? 84 : 200;
    const radius = size * 0.36;
    const petals = Math.round(now.petals);
    // Between two whole numbers of lobes the ring passes through a plain circle.
    const between = 1 - Math.min(1, Math.abs(now.petals - petals) * 1.6);
    const breath = 1 + 0.16 * Math.sin(this.clock * now.beat * 2.2) * (now.beat ? 1 : 0);
    const depth = (now.depth * breath + this.energy * 0.085) * (0.25 + 0.75 * between);
    const head = this.clock * 1.5;
    const spin = this.turn * Math.PI * 2;
    const arc = Math.PI * 2 * now.drawn;
    const closed = now.drawn > 0.995;

    c.clearRect(0, 0, size, size);
    c.lineWidth = small ? 1 : 0.85;
    c.lineJoin = "round";
    for (let line = 0; line < lines; line++) {
      const share = line / lines;
      const phase = share * Math.PI * 2 * now.spread;
      const counter = line % 2 ? 1 : -1;
      const tone = Math.max(0, Math.min(2, now.tone + (share - 0.5) * 0.5 * (now.tone < 1.2 ? 1 : 0)));
      const colour = tone <= 1 ? mix(colours[0], colours[1], tone) : mix(colours[1], colours[2], tone - 1);
      const strength = (small ? 0.62 : 0.46) * now.glow * (0.55 + 0.45 * Math.sin(phase + 1));
      c.strokeStyle = `rgba(${colour.join(",")},${Math.max(0.1, strength).toFixed(3)})`;
      c.beginPath();
      for (let i = 0; i <= points; i++) {
        const along = (i / points) * arc;
        const angle = along + spin * (closed ? counter * 0.35 + 0.65 : 1) - Math.PI / 2;
        let swing = Math.sin(petals * along + phase) + 0.45 * Math.sin(petals * 2 * along - phase * 1.5);
        if (now.blur > 0.01) swing += now.blur * Math.sin(11 * along + line * 2.4) * Math.sin(3 * along + line);
        let reach = depth;
        if (now.sweep > 0.01) {
          const away = Math.atan2(Math.sin(angle - head), Math.cos(angle - head));
          reach += 0.1 * now.sweep * Math.exp(-away * away * 3.2);
        }
        const r = radius * (1 + reach * swing);
        const x = size / 2 + r * Math.cos(angle);
        const y = size / 2 + r * Math.sin(angle);
        if (i) c.lineTo(x, y);
        else c.moveTo(x, y);
      }
      c.stroke();
    }
  }

  stop() {
    cancelAnimationFrame(this.frame);
    this.resize.disconnect();
    document.removeEventListener("visibilitychange", this.wake);
    removeEventListener("aura-theme", this.wake);
    this.still.removeEventListener("change", this.wake);
  }
}

// `pulses` is a small emitter; each arrival of text moves the ring once.
export function Signal({ state, size, pulses }) {
  const canvas = useRef();
  const renderer = useRef();
  useEffect(() => {
    renderer.current = new SignalRenderer(canvas.current);
    const leave = pulses?.((characters) => renderer.current.pulse(characters));
    return () => { leave?.(); renderer.current.stop(); };
  }, []);
  useEffect(() => renderer.current.set(state), [state]);
  return html`<canvas ref=${canvas} class="signal" style=${{ width: `${size}px`, height: `${size}px` }} aria-hidden="true"></canvas>`;
}
