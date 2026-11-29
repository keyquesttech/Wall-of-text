// Settings › Logs: the printer's own log (backend store/eventlog.py), and what it keeps.
import { useEffect, useRef, useState } from "preact/hooks";
import { api, get, send } from "../../lib/api";
import { settings } from "../../lib/state";
import { IconAlert, IconCheck } from "../../components/icons";
import { Seg, Sheet, toast, ToggleRow, Topbar } from "../../components/ui";
import { Select } from "../../components/controls";
import { useBack } from "../Settings";

interface Entry { id: number; ts: number; level: "info" | "warning" | "error"; category: string; message: string }

export const LOG_CATEGORIES: [string, string, string][] = [
  ["printing", "Prints", "Every print: finished, failed or cancelled."],
  ["printer", "Printer", "Offline, out of paper, ready again."],
  ["weather", "Weather", "Forecasts fetched, failures, and when the Met Office was unavailable and Open-Meteo was used."],
  ["schedules", "Schedules", "Schedules that printed, waited for quiet hours, were skipped or missed."],
  ["messages", "Messages", "Email, Telegram and guest notes: printed, waiting for your OK, blocked."],
  ["buttons", "Buttons", "Each press on the panel buttons."],
  ["network", "Wi-Fi", "Connecting, dropping out, the setup network."],
  ["settings", "Settings changes", "Which settings pages were changed. Off by default: it can be busy."],
  ["system", "App warnings and errors", "Problems inside the app itself, in plain words where possible."],
];
const CAT_NAME: Record<string, string> = Object.fromEntries(LOG_CATEGORIES.map(([k, n]) => [k, n]));

function when(ts: number) {
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function dayLabel(ts: number) {
  const d = new Date(ts * 1000), today = new Date();
  const y = new Date(today.getTime() - 86400000);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  return d.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
}

export function LogsPage() {
  const back = useBack();
  const [tab, setTab] = useState<"log" | "settings">("log");
  return (
    <>
      <Topbar title="Logs" back={back} />
      <Seg label="Logs" tabs value={tab} onChange={setTab} options={[{ value: "log", label: "Log" }, { value: "settings", label: "What's kept" }]} />
      {tab === "log" ? <LogView /> : <LogSettings />}
    </>
  );
}

function LogView() {
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [cat, setCat] = useState("");
  const [level, setLevel] = useState<"" | "warning" | "error">("");
  const [q, setQ] = useState("");
  const [more, setMore] = useState(true);
  const [confirm, setConfirm] = useState(false);
  const [summary, setSummary] = useState<{ total: number; warnings: number; errors: number } | null>(null);
  const qs = (before?: number) => {
    const p = new URLSearchParams({ limit: "60" });
    if (cat) p.set("category", cat);
    if (level) p.set("level", level);
    if (q.trim()) p.set("q", q.trim());
    if (before) p.set("before", String(before));
    return `/api/logs?${p}`;
  };
  const load = () => {
    get<{ entries: Entry[] }>(qs()).then((r) => { setEntries(r.entries); setMore(r.entries.length === 60); }).catch(() => {});
    get<any>("/api/logs/summary").then(setSummary).catch(() => {});
  };
  const timer = useRef<number>();
  useEffect(() => { window.clearTimeout(timer.current); timer.current = window.setTimeout(load, q ? 250 : 0); }, [cat, level, q]);
  useEffect(() => { const t = setInterval(() => { if (window.scrollY < 200) load(); }, 8000); return () => clearInterval(t); }, [cat, level, q]);
  const older = () => {
    const last = entries?.[entries.length - 1];
    if (!last) return;
    get<{ entries: Entry[] }>(qs(last.id)).then((r) => { setEntries([...(entries ?? []), ...r.entries]); setMore(r.entries.length === 60); });
  };
  let lastDay = "";
  return (
    <>
      {summary && (
        <div class="logsum" role="status">
          <span><b class="num">{summary.total}</b> entries</span>
          <span class={summary.warnings ? "w" : ""}><b class="num">{summary.warnings}</b> warnings</span>
          <span class={summary.errors ? "e" : ""}><b class="num">{summary.errors}</b> errors</span>
        </div>
      )}
      <div class="glass card stack">
        <div class="row" style="gap:10px;flex-wrap:wrap">
          <Select label="Show" value={cat} style="flex:1;min-width:150px"
            options={[{ value: "", label: "Everything" }, ...LOG_CATEGORIES.map(([v, l]) => ({ value: v, label: l }))]} onChange={setCat} />
          <Seg label="Level" small width="auto" value={level} onChange={setLevel}
            options={[{ value: "", label: "All" }, { value: "warning", label: "Warnings" }, { value: "error", label: "Errors" }]} />
        </div>
        <label class="sr-only" for="logq">Search the log</label>
        <input id="logq" class="input" type="search" placeholder="Search the log" value={q} onInput={(e) => setQ((e.target as HTMLInputElement).value)} />
      </div>
      {entries === null ? <div class="shim" style="height:180px" /> : !entries.length ? (
        <div class="glass empty"><IconCheck /><p style="margin:0">{q || cat || level ? "Nothing matches." : "Nothing logged yet."}</p></div>
      ) : (
        <div class="loglist">
          {entries.map((e) => {
            const d = dayLabel(e.ts);
            const head = d !== lastDay;
            lastDay = d;
            return (
              <>
                {head && <span class="sect">{d}</span>}
                <div class={`logrow ${e.level}`}>
                  <span class="logico" role="img" aria-label={e.level === "info" ? "Info" : e.level === "warning" ? "Warning" : "Error"}>
                    {e.level === "info" ? <i /> : <IconAlert />}
                  </span>
                  <div class="grow">
                    <div class="logmsg">{e.message}</div>
                    <div class="cap num">{when(e.ts)} · {CAT_NAME[e.category] ?? e.category}</div>
                  </div>
                </div>
              </>
            );
          })}
        </div>
      )}
      {entries && more && <button class="btn block" onClick={older}>Show older</button>}
      <div class="row" style="gap:10px">
        <a class="btn grow" href="/api/logs/download" download>Download</a>
        <button class="btn grow btn-danger" disabled={!summary?.total} onClick={() => setConfirm(true)}>Clear log</button>
      </div>
      <Sheet open={confirm} onClose={() => setConfirm(false)} title="Clear the log?">
        <p>Every entry is deleted. This can't be undone.</p>
        <div class="row" style="margin-top:14px">
          <button class="btn grow" onClick={() => setConfirm(false)}>Keep it</button>
          <button class="btn-pink grow" onClick={() => send("DELETE", "/api/logs").then(() => { setConfirm(false); toast("Log cleared"); load(); })}>Clear</button>
        </div>
      </Sheet>
    </>
  );
}

function LogSettings() {
  const s = settings.value;
  if (!s) return null;
  const l = s.logs ?? { enabled: true, keep_days: 14, max_entries: 5000, level: "info", categories: {} };
  const patch = async (p: any) => { settings.value = await api.patchSettings({ logs: p }); };
  return (
    <>
      <div class="glass grp">
        <ToggleRow label="Keep a log" sub="A plain-English record of what the printer did. Errors are always kept while this is on." checked={l.enabled !== false}
          onChange={(v) => patch({ enabled: v })} />
      </div>
      {l.enabled !== false && (
        <>
          <h2 class="section">How long</h2>
          <div class="glass grp">
            <div class="lrow"><span class="grow">Keep entries for</span>
              <Select label="Keep entries for" value={String(l.keep_days)} onChange={(v) => patch({ keep_days: Number(v) })}
                options={[1, 3, 7, 14, 30, 90, 365, 0].map((n) => ({ value: String(n), label: n === 0 ? "Forever" : n === 1 ? "1 day" : n === 365 ? "1 year" : `${n} days` }))} /></div>
            <div class="lrow"><span class="grow">At most</span>
              <Select label="Most entries kept" value={String(l.max_entries)} onChange={(v) => patch({ max_entries: Number(v) })}
                options={[500, 1000, 5000, 20000, 0].map((n) => ({ value: String(n), label: n === 0 ? "No limit" : `${n.toLocaleString("en-GB")} entries` }))} /></div>
          </div>
          <p class="dim tiny" style="margin:8px 6px">Older entries are deleted about once an hour. The log lives on the printer only and never holds passwords or keys.</p>
          <h2 class="section">Detail</h2>
          <div class="glass card stack">
            <Seg label="Lowest level kept" value={l.level ?? "info"} onChange={(v) => patch({ level: v })}
              options={[{ value: "info", label: "Everything" }, { value: "warning", label: "Warnings" }, { value: "error", label: "Errors only" }]} />
            <p class="cap" style="margin:0">{l.level === "error" ? "Only things that went wrong." : l.level === "warning" ? "Problems and warnings, not everyday events." : "Everyday events, warnings and errors."}</p>
          </div>
          <h2 class="section">What's logged</h2>
          <div class="glass grp">
            {LOG_CATEGORIES.map(([k, name, sub]) => (
              <ToggleRow label={name} sub={sub} checked={l.categories?.[k] ?? k !== "settings"} onChange={(v) => patch({ categories: { [k]: v } })} />
            ))}
          </div>
        </>
      )}
    </>
  );
}
