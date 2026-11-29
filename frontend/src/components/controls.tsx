// Form controls that behave the same with a finger, a mouse and a keyboard, and look like the rest
// of the glass kit instead of the browser's own widgets:
//   Slider      a range input you can tap or drag anywhere on (not only on the thumb), with a live value
//   NumberField a − / + stepper with a typed value (no browser spinners, no scroll-wheel surprises)
//   Select      a list that opens as a glass popover on a computer and a bottom sheet on a phone
//   TimeField   a time that opens the wheel picker
//   ColourWheel a hue / saturation disc for the LED colour editor
import type { ComponentChildren } from "preact";
import { toChildArray, type VNode } from "preact";
import { createPortal } from "preact/compat";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const roundTo = (v: number, step: number, min: number) => {
  const n = Math.round((v - min) / step) * step + min;
  const dp = (String(step).split(".")[1] ?? "").length;
  return Number(n.toFixed(dp));
};
const isWide = () => typeof window !== "undefined" && window.matchMedia("(min-width: 768px)").matches;

// ---------------------------------------------------------------- Slider --
export function Slider(props: {
  id: string; label: ComponentChildren; value: number; min: number; max: number; step?: number;
  onChange: (v: number) => void; onInput?: (v: number) => void;
  format?: (v: number) => string; ends?: [string, string]; tone?: "green" | "pink" | "ink" | "red" | "blue"; ariaLabel?: string; hideHead?: boolean;
}) {
  const step = props.step ?? 1;
  const [live, setLive] = useState<number | null>(null);
  const v = live ?? props.value;
  const drag = useRef<{ id: number; x0: number; y0: number; on: boolean; last: number } | null>(null);
  const track = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  // once the saved value catches up, drop the local one
  useEffect(() => { if (!drag.current) setLive(null); }, [props.value]);

  const fromX = (x: number) => {
    const r = track.current!.getBoundingClientRect();
    const thumb = 28; // the thumb's centre runs from thumb/2 to width - thumb/2
    const k = clamp((x - r.left - thumb / 2) / Math.max(1, r.width - thumb), 0, 1);
    return clamp(roundTo(props.min + k * (props.max - props.min), step, props.min), props.min, props.max);
  };
  const update = (n: number) => {
    if (drag.current) drag.current.last = n;
    setLive(n);
    props.onInput?.(n);
  };
  const onDown = (e: PointerEvent) => {
    if (e.button !== 0) return;
    drag.current = { id: e.pointerId, x0: e.clientX, y0: e.clientY, on: e.pointerType === "mouse", last: v };
    if (e.pointerType === "mouse") {
      e.preventDefault();
      input.current?.focus();
      track.current?.setPointerCapture(e.pointerId);
      update(fromX(e.clientX));
    }
  };
  const onMove = (e: PointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    if (!d.on) {
      // a finger: decide between dragging the slider and scrolling the page
      const dx = Math.abs(e.clientX - d.x0), dy = Math.abs(e.clientY - d.y0);
      if (dy > 8 && dy > dx) { drag.current = null; return; }
      if (dx < 6) return;
      d.on = true;
      track.current?.setPointerCapture(e.pointerId);
    }
    update(fromX(e.clientX));
  };
  const onUp = (e: PointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    drag.current = null;
    // a tap (no drag) jumps to where the finger landed
    const n = d.on ? d.last : fromX(e.clientX);
    setLive(n);
    if (n !== props.value) props.onChange(n);
    else setLive(null);
  };
  const pct = ((v - props.min) / Math.max(1e-9, props.max - props.min)) * 100;
  const text = props.format ? props.format(v) : String(v);
  return (
    <div class="sldw">
      {!props.hideHead && (
        <div class="sldhead">
          <label for={props.id}>{props.label}</label>
          <output for={props.id} class="num">{text}</output>
        </div>
      )}
      <div class={`sld ${props.tone ?? ""}`} ref={track} style={{ "--p": `${pct}%` }}
        onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => { drag.current = null; setLive(null); }}>
        <input ref={input} id={props.id} type="range" min={props.min} max={props.max} step={step} value={v}
          aria-label={props.ariaLabel} aria-valuetext={text}
          onInput={(e) => update(Number((e.target as HTMLInputElement).value))}
          onChange={(e) => { if (drag.current) return; const n = Number((e.target as HTMLInputElement).value); if (n !== props.value) props.onChange(n); }} />
      </div>
      {props.ends && <div class="sldends"><span>{props.ends[0]}</span><span>{props.ends[1]}</span></div>}
    </div>
  );
}

// ----------------------------------------------------------- NumberField --
/** − value + . Typing is free; the value is checked and saved when you leave the box or press
 *  Enter. The buttons repeat when held. `onChange` only ever gets a value within min-max. */
export function NumberField(props: {
  id?: string; label: string; value: number; min: number; max: number; step?: number; unit?: string;
  onChange: (v: number) => void; decimals?: boolean; width?: number; compact?: boolean;
}) {
  const step = props.step ?? 1;
  const [text, setText] = useState<string | null>(null);
  const [pending, setPending] = useState<number | null>(null);
  const shown = pending ?? props.value;
  const timer = useRef<number>();
  const rep = useRef<{ t?: number; i?: number }>({});
  const cur = useRef(shown);
  cur.current = shown;
  useEffect(() => { setPending(null); }, [props.value]);
  useEffect(() => () => { window.clearTimeout(timer.current); stopRepeat(); }, []);

  const commitSoon = (n: number) => {
    setPending(n);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { if (n !== props.value) props.onChange(n); else setPending(null); }, 450);
  };
  const bump = (dir: 1 | -1) => {
    const n = clamp(roundTo(cur.current + dir * step, step, props.min), props.min, props.max);
    cur.current = n;
    setText(null);
    commitSoon(n);
  };
  const stopRepeat = () => { window.clearTimeout(rep.current.t); window.clearInterval(rep.current.i); rep.current = {}; };
  const startRepeat = (dir: 1 | -1) => {
    stopRepeat();
    rep.current.t = window.setTimeout(() => { rep.current.i = window.setInterval(() => bump(dir), 90); }, 450);
  };
  const commitText = () => {
    if (text === null) return;
    const n = Number(text.replace(",", ".").trim());
    setText(null);
    if (text.trim() === "" || !Number.isFinite(n)) return; // back to the saved value
    const c = clamp(props.decimals ? roundTo(n, step, props.min) : Math.round(n), props.min, props.max);
    window.clearTimeout(timer.current);
    if (c !== props.value) { setPending(c); props.onChange(c); }
  };
  const btn = (dir: 1 | -1) => (
    <button type="button" class="nfbtn" tabIndex={-1} aria-label={`${dir > 0 ? "More" : "Less"}: ${props.label}`}
      disabled={dir > 0 ? shown >= props.max : shown <= props.min}
      onPointerDown={(e) => { if (e.button === 0) { e.preventDefault(); bump(dir); startRepeat(dir); } }}
      onPointerUp={stopRepeat} onPointerLeave={stopRepeat} onPointerCancel={stopRepeat}
      onClick={(e) => { if (e.detail === 0) bump(dir); /* keyboard activation */ }}>
      <svg viewBox="0 0 24 24" aria-hidden="true">{dir > 0 ? <path d="M12 5v14M5 12h14" /> : <path d="M5 12h14" />}</svg>
    </button>
  );
  return (
    <div class={`nf ${props.compact ? "sm" : ""}`}>
      {btn(-1)}
      <input id={props.id} class="nfin num" type="text" inputMode={props.decimals ? "decimal" : "numeric"} autoComplete="off"
        role="spinbutton" aria-label={props.label} aria-valuemin={props.min} aria-valuemax={props.max} aria-valuenow={shown}
        style={props.width ? { width: `${props.width}px` } : undefined}
        value={text ?? String(shown)}
        onFocus={(e) => (e.target as HTMLInputElement).select()}
        onInput={(e) => setText((e.target as HTMLInputElement).value.replace(/[^0-9.,-]/g, ""))}
        onBlur={commitText}
        onKeyDown={(e) => {
          if (e.key === "Enter") { commitText(); (e.target as HTMLInputElement).blur(); }
          else if (e.key === "Escape") { setText(null); (e.target as HTMLInputElement).blur(); }
          else if (e.key === "ArrowUp") { e.preventDefault(); bump(1); }
          else if (e.key === "ArrowDown") { e.preventDefault(); bump(-1); }
        }} />
      {props.unit && <span class="nfunit" aria-hidden="true">{props.unit}</span>}
      {btn(1)}
    </div>
  );
}

// --------------------------------------------------------------- Popover --
/** Anchored glass panel on a computer, bottom sheet on a phone. Rendered at the end of <body> so
 *  glass parents (backdrop-filter makes a new containing block) can't clip or misplace it. */
export function Popover(props: { anchor: HTMLElement | null; open: boolean; onClose: () => void; title: string; children: ComponentChildren; minWidth?: number }) {
  const panel = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top?: number; bottom?: number; width: number; maxH: number } | null>(null);
  const wide = isWide();
  useLayoutEffect(() => {
    if (!props.open || !wide || !props.anchor) return;
    const place = () => {
      const r = props.anchor!.getBoundingClientRect();
      const width = Math.max(r.width, props.minWidth ?? 220);
      const left = clamp(r.right - width, 12, window.innerWidth - width - 12);
      const below = window.innerHeight - r.bottom - 16, above = r.top - 16;
      setPos(below >= 240 || below >= above
        ? { left, top: r.bottom + 6, width, maxH: Math.max(160, below - 6) }
        : { left, bottom: window.innerHeight - r.top + 6, width, maxH: Math.max(160, above - 6) });
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => { window.removeEventListener("resize", place); window.removeEventListener("scroll", place, true); };
  }, [props.open, props.anchor]);
  useEffect(() => {
    if (!props.open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); props.onClose(); props.anchor?.focus(); } };
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (panel.current?.contains(t) || props.anchor?.contains(t)) return;
      if (wide) props.onClose();
    };
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onDown, true);
    return () => { document.removeEventListener("keydown", onKey, true); document.removeEventListener("pointerdown", onDown, true); };
  }, [props.open, wide]);
  if (!props.open) return null;
  if (wide) {
    if (!pos) return null;
    return createPortal(
      <div ref={panel} class="glass popf" role="dialog" aria-label={props.title}
        style={{ left: `${pos.left}px`, top: pos.top != null ? `${pos.top}px` : undefined, bottom: pos.bottom != null ? `${pos.bottom}px` : undefined, width: `${pos.width}px`, maxHeight: `${pos.maxH}px` }}>
        {props.children}
      </div>, document.body);
  }
  return createPortal(
    <div class="scrimf" onClick={(e) => e.target === e.currentTarget && props.onClose()}>
      <div ref={panel} class="glass sheetf popsheet" role="dialog" aria-modal="true" aria-label={props.title}>
        <button type="button" class="grabbtn" aria-label="Close" onClick={props.onClose}><span class="grab" /></button>
        <h2 class="h2">{props.title}</h2>
        {props.children}
      </div>
    </div>, document.body);
}

// ---------------------------------------------------------------- Select --
export interface Opt { value: string; label: string; note?: string; disabled?: boolean }

const textOf = (c: any): string => toChildArray(c).map((x: any) => (typeof x === "object" ? textOf(x?.props?.children) : String(x))).join("");

/** Drop-in for <select>: takes the same <option> children and calls onChange with an
 *  event-like { target: { value } }, so existing handlers keep working. */
export function SelectEl(props: { id?: string; class?: string; style?: any; value: string | number; "aria-label"?: string; disabled?: boolean;
  onChange: (e: { target: { value: string } }) => void; children: ComponentChildren }) {
  const options: Opt[] = (toChildArray(props.children) as VNode<any>[])
    .filter((o) => o && typeof o === "object")
    .map((o) => ({ value: String(o.props.value ?? textOf(o.props.children)), label: textOf(o.props.children), disabled: !!o.props.disabled }));
  // no aria-label: take the name from the <label for=id> next to it, once it's on the page
  const [found, setFound] = useState<string | null>(null);
  useEffect(() => { if (!props["aria-label"] && props.id) setFound(document.querySelector(`label[for="${props.id}"]`)?.textContent?.trim() || null); }, [props.id]);
  const label = props["aria-label"] ?? found ?? "Choose";
  return <Select id={props.id} class={props.class?.replace(/\binput\b/, "")} style={props.style} disabled={props.disabled}
    label={label} value={String(props.value)} options={options.filter((o) => !o.disabled || o.value === String(props.value))}
    onChange={(v) => props.onChange({ target: { value: v } })} />;
}

export function Select(props: { id?: string; label: string; value: string; options: Opt[]; onChange: (v: string) => void; style?: any; class?: string; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const [q, setQ] = useState("");
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const sel = props.options.find((o) => o.value === props.value);
  const searchable = props.options.length > 15;
  const opts = q ? props.options.filter((o) => o.label.toLowerCase().includes(q.toLowerCase())) : props.options;
  const listId = `${props.id ?? props.label.replace(/\W+/g, "-")}-list`;
  const show = () => { setQ(""); setHi(Math.max(0, props.options.findIndex((o) => o.value === props.value))); setOpen(true); };
  const pick = (v: string) => { setOpen(false); if (v !== props.value) props.onChange(v); btn.current?.focus(); };
  useEffect(() => {
    if (!open) return;
    const t = window.setTimeout(() => {
      const el = list.current?.querySelector<HTMLElement>(`[data-i="${hi}"]`);
      el?.scrollIntoView({ block: "nearest" });
      if (searchable && isWide()) list.current?.parentElement?.querySelector<HTMLInputElement>(".optsearch")?.focus();
      else if (isWide()) list.current?.focus(); else el?.focus();
    }, 20);
    return () => window.clearTimeout(t);
  }, [open]);
  const onListKey = (e: KeyboardEvent) => {
    const n = opts.length;
    if (!n) return;
    let k = hi;
    if (e.key === "ArrowDown") k = Math.min(n - 1, hi + 1);
    else if (e.key === "ArrowUp") k = Math.max(0, hi - 1);
    else if (e.key === "Home") k = 0;
    else if (e.key === "End") k = n - 1;
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(opts[Math.min(hi, n - 1)].value); return; }
    else if (e.key === "Tab") { setOpen(false); return; }
    else if (e.key.length === 1 && !(e.target as HTMLElement).matches("input")) {
      const i = opts.findIndex((o, j) => j > hi && o.label.toLowerCase().startsWith(e.key.toLowerCase()));
      const f = i >= 0 ? i : opts.findIndex((o) => o.label.toLowerCase().startsWith(e.key.toLowerCase()));
      if (f >= 0) k = f;
    } else return;
    e.preventDefault();
    setHi(k);
    list.current?.querySelector<HTMLElement>(`[data-i="${k}"]`)?.scrollIntoView({ block: "nearest" });
  };
  return (
    <>
      <button ref={btn} id={props.id} type="button" class={`input selbtn ${props.class ?? ""}`} style={props.style} disabled={props.disabled}
        aria-haspopup="listbox" aria-expanded={open} aria-label={`${props.label}: ${sel?.label ?? ""}`}
        onClick={() => (open ? setOpen(false) : show())}
        onKeyDown={(e) => { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); show(); } }}>
        <span class="selv">{sel?.label ?? "Choose…"}</span>
        <svg class="selchev" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 10l5 5 5-5" /></svg>
      </button>
      <Popover anchor={btn.current} open={open} onClose={() => setOpen(false)} title={props.label}>
        {searchable && (
          <input class="input optsearch" type="search" placeholder="Search" aria-label={`Search ${props.label}`} value={q}
            aria-controls={listId} onKeyDown={onListKey} onInput={(e) => { setQ((e.target as HTMLInputElement).value); setHi(0); }} />
        )}
        <div ref={list} id={listId} class="optlist" role="listbox" tabIndex={-1} aria-label={props.label}
          aria-activedescendant={opts.length ? `${listId}-${hi}` : undefined} onKeyDown={onListKey}>
          {!opts.length && <div class="opt cap">Nothing matches</div>}
          {opts.map((o, i) => (
            <div id={`${listId}-${i}`} data-i={i} role="option" tabIndex={-1} aria-selected={o.value === props.value}
              class={`opt ${i === hi ? "hi" : ""} ${o.value === props.value ? "on" : ""}`}
              onPointerEnter={(e) => e.pointerType === "mouse" && setHi(i)}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(o.value); } }}
              onClick={() => pick(o.value)}>
              <span class="grow"><span class="ol">{o.label}</span>{o.note && <span class="on2">{o.note}</span>}</span>
              {o.value === props.value && <svg class="otick" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>}
            </div>
          ))}
        </div>
      </Popover>
    </>
  );
}

// ------------------------------------------------------------- TimeField --
/** Wheel picker with drag, tap, mouse wheel and arrow keys. `minuteStep` 1 or 5. */
export function TimeWheel(props: { value: string; onChange: (v: string) => void; minuteStep?: number }) {
  const ms = props.minuteStep ?? 5;
  const [h, m0] = (props.value || "00:00").split(":").map(Number);
  const m = Math.round((m0 || 0) / ms) * ms % 60;
  const set = (hh: number, mm: number) => props.onChange(`${String(((hh % 24) + 24) % 24).padStart(2, "0")}:${String(((mm % 60) + 60) % 60).padStart(2, "0")}`);
  const col = (val: number, max: number, step: number, apply: (v: number) => void, label: string) => {
    const vals = [-2, -1, 0, 1, 2].map((k) => (val + k * step + max * 10) % max);
    let y0 = 0, base = val, id = -1;
    return (
      <div class="wcol" role="spinbutton" tabIndex={0} aria-label={label} aria-valuenow={val} aria-valuemin={0} aria-valuemax={max - step}
        onKeyDown={(e) => { if (e.key === "ArrowUp") { apply(val - step); e.preventDefault(); } if (e.key === "ArrowDown") { apply(val + step); e.preventDefault(); } }}
        onWheel={(e) => { e.preventDefault(); apply(val + (e.deltaY > 0 ? step : -step)); }}
        onPointerDown={(e) => { id = e.pointerId; y0 = e.clientY; base = val; }}
        onPointerMove={(e) => {
          if (e.pointerId !== id) return;
          const k = Math.round((y0 - e.clientY) / 30);
          if (k !== 0) { (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); apply(base + k * step); }
        }}
        onPointerUp={() => { id = -1; }} onPointerCancel={() => { id = -1; }}>
        {vals.map((v, k) => (
          <button type="button" tabIndex={-1} aria-hidden="true" onClick={() => apply(v)}>
            <span class={k === 2 ? "cur" : k === 0 || k === 4 ? "far" : ""}>{String(v).padStart(2, "0")}</span>
          </button>
        ))}
      </div>
    );
  };
  return (
    <div class="wheel" aria-label={`Time ${props.value}`}>
      <div class="glass band" />
      {col(h, 24, 1, (v) => set(v, m), "Hour")}
      <span class="colon">:</span>
      {col(m, 60, ms, (v) => set(h, v), "Minutes")}
    </div>
  );
}

export function TimeField(props: { id?: string; label: string; value: string; onChange: (v: string) => void; minuteStep?: number; style?: any }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(props.value);
  const btn = useRef<HTMLButtonElement>(null);
  const done = () => { setOpen(false); if (draft !== props.value) props.onChange(draft); btn.current?.focus(); };
  return (
    <>
      <button ref={btn} id={props.id} type="button" class="input selbtn timebtn num" style={props.style} aria-haspopup="dialog" aria-expanded={open}
        aria-label={`${props.label}: ${props.value || "not set"}`} onClick={() => { setDraft(props.value || "08:00"); setOpen(!open); }}>
        <span class="selv">{props.value || "--:--"}</span>
        <svg class="selchev" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8" /><path d="M12 8v4l3 2" /></svg>
      </button>
      <Popover anchor={btn.current} open={open} onClose={done} title={props.label} minWidth={260}>
        <div class="timepop">
          <TimeWheel value={draft} onChange={setDraft} minuteStep={props.minuteStep ?? 1} />
          <div class="row">
            <button type="button" class="btn grow" onClick={() => { setOpen(false); btn.current?.focus(); }}>Cancel</button>
            <button type="button" class="btn-green grow" onClick={done}>Done</button>
          </div>
        </div>
      </Popover>
    </>
  );
}

// ----------------------------------------------------------- ColourWheel --
export function rgbToHsv(r: number, g: number, b: number): [number, number, number] {
  r /= 255; g /= 255; b /= 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
  let h = 0;
  if (d) h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [((h * 60) + 360) % 360, mx ? d / mx : 0, mx];
}
export function hsvToRgb(h: number, s: number, v: number): [number, number, number] {
  const f = (n: number) => { const k = (n + h / 60) % 6; return v - v * s * Math.max(0, Math.min(k, 4 - k, 1)); };
  return [Math.round(f(5) * 255), Math.round(f(3) * 255), Math.round(f(1) * 255)];
}

/** Hue around the disc, saturation from the centre out. Brightness is a separate slider. */
export function ColourWheel(props: { rgb: [number, number, number]; onChange: (rgb: [number, number, number]) => void; size?: number }) {
  const size = props.size ?? 232;
  const cv = useRef<HTMLCanvasElement>(null);
  const [h, s, v] = rgbToHsv(...props.rgb);
  // keep hue/saturation steady when brightness is 0 (black has no hue)
  const keep = useRef<[number, number]>([h, s]);
  if (v > 0.001) keep.current = s > 0.001 ? [h, s] : [keep.current[0], 0]; // grey: keep the last hue
  const [kh, ks] = keep.current;
  useEffect(() => {
    const c = cv.current;
    if (!c) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const n = Math.round(size * dpr);
    c.width = n; c.height = n;
    const ctx = c.getContext("2d")!;
    const img = ctx.createImageData(n, n);
    const r0 = n / 2;
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
      const dx = x - r0 + 0.5, dy = y - r0 + 0.5, d = Math.hypot(dx, dy) / r0;
      const i = (y * n + x) * 4;
      if (d > 1) { img.data[i + 3] = 0; continue; }
      const hue = (Math.atan2(dy, dx) * 180 / Math.PI + 450) % 360;
      const [rr, gg, bb] = hsvToRgb(hue, d, 1);
      img.data[i] = rr; img.data[i + 1] = gg; img.data[i + 2] = bb;
      img.data[i + 3] = d > 0.985 ? Math.round(255 * (1 - d) / 0.015) : 255; // soft edge
    }
    ctx.putImageData(img, 0, 0);
  }, [size]);
  const pick = (e: PointerEvent) => {
    const r = cv.current!.getBoundingClientRect();
    const dx = e.clientX - r.left - r.width / 2, dy = e.clientY - r.top - r.height / 2;
    const sat = clamp(Math.hypot(dx, dy) / (r.width / 2), 0, 1);
    const hue = (Math.atan2(dy, dx) * 180 / Math.PI + 450) % 360;
    keep.current = [hue, sat];
    props.onChange(hsvToRgb(hue, sat, v > 0.02 ? v : 1));
  };
  const a = (kh - 90) * Math.PI / 180;
  const mx = size / 2 + Math.cos(a) * ks * (size / 2), my = size / 2 + Math.sin(a) * ks * (size / 2);
  const onKey = (e: KeyboardEvent) => {
    let nh = kh, ns = ks;
    if (e.key === "ArrowLeft") nh = (kh + 355) % 360; else if (e.key === "ArrowRight") nh = (kh + 5) % 360;
    else if (e.key === "ArrowUp") ns = clamp(ks + 0.05, 0, 1); else if (e.key === "ArrowDown") ns = clamp(ks - 0.05, 0, 1);
    else return;
    e.preventDefault();
    keep.current = [nh, ns];
    props.onChange(hsvToRgb(nh, ns, v > 0.02 ? v : 1));
  };
  return (
    <div class="cwheel nodrag" style={{ width: `${size}px`, height: `${size}px` }} role="slider" tabIndex={0}
      aria-label="Colour wheel: left and right change the hue, up and down the strength"
      aria-valuenow={Math.round(kh)} aria-valuemin={0} aria-valuemax={359} aria-valuetext={`Hue ${Math.round(kh)}°, strength ${Math.round(ks * 100)}%`}
      onKeyDown={onKey}
      onPointerDown={(e) => { (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); pick(e); }}
      onPointerMove={(e) => { if ((e.currentTarget as HTMLElement).hasPointerCapture(e.pointerId)) pick(e); }}>
      <canvas ref={cv} style={{ width: `${size}px`, height: `${size}px` }} aria-hidden="true" />
      <div class="cwshade" style={{ opacity: 1 - v }} aria-hidden="true" />
      <i class="cwmark" style={{ left: `${mx}px`, top: `${my}px`, background: `rgb(${props.rgb.join(",")})` }} aria-hidden="true" />
    </div>
  );
}
