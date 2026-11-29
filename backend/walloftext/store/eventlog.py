"""The app's own log (Settings › Logs): a plain-English record of what the printer did.

Each entry has a time, a level (info / warning / error), a category and one sentence. What is
kept, and for how long, is set in Settings › Logs (`logs` in the settings). Entries go to the
`event_log` table; the system journal keeps the technical log as before.

Categories:
  printing  prints finished, failed or cancelled
  printer   the printer going offline, running out of paper, coming back
  weather   forecasts fetched, failures, falling back to Open-Meteo
  schedules schedules that printed, were held, skipped or missed
  messages  email / Telegram / guest messages: printed, waiting, blocked
  buttons   button presses
  network   Wi-Fi changes
  settings  which settings pages were changed
  system    warnings and errors from the app itself
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .db import Store

CATEGORIES = ("printing", "printer", "weather", "schedules", "messages", "buttons", "network", "settings", "system")
LEVELS = {"info": 0, "warning": 1, "error": 2}

# Never keep a secret: Telegram bot tokens, and any long key-like string (API keys, JWTs).
_SECRET = re.compile(r"(bot)?\d{6,12}:[A-Za-z0-9_-]{30,}|[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}|[A-Za-z0-9+/_\-]{40,}")


def redact(text: str) -> str:
    return _SECRET.sub(lambda m: (m.group(1) or "") + "<secret>", text)


# Settings groups → the name people see, for "Settings changed: Lights".
GROUP_NAMES = {
    "printer": "Printer", "schedules": "Schedules", "history": "History", "fortunes": "Fortunes",
    "weather": "Weather", "google": "Google", "button": "Buttons", "button2": "Buttons", "led": "Lights",
    "neopixel": "Lights", "fan": "Fan", "guest": "Guest page", "remote": "Messages", "telegram": "Telegram",
    "display": "Display", "restart": "Device", "backup": "Backup", "logs": "Logs",
}


class EventLog:
    def __init__(self, store: "Store", settings_get: Callable[[], dict], clock: Callable[[], float] = time.time):
        self.store, self.settings_get, self.clock = store, settings_get, clock
        self._lock = threading.Lock()
        self._added = 0
        self._last: dict[str, float] = {}  # (category+message) → when, for once_per

    def _cfg(self) -> dict:
        try:
            return self.settings_get().get("logs", {}) or {}
        except Exception:
            return {}

    def wants(self, category: str, level: str = "info") -> bool:
        c = self._cfg()
        if not c.get("enabled", True):
            return False
        if level != "error" and not (c.get("categories") or {}).get(category, True):
            return False  # errors are always kept
        return LEVELS.get(level, 0) >= LEVELS.get(c.get("level", "info"), 0)

    def add(self, category: str, message: str, level: str = "info", detail: dict | None = None,
            once_per: float | None = None) -> bool:
        """Record one entry if Settings › Logs wants it. `once_per` (seconds) drops repeats of the same
        message, e.g. a weather service that keeps failing."""
        if not self.wants(category, level):
            return False
        now = self.clock()
        if once_per:
            key = f"{category}:{message}"
            if now - self._last.get(key, -1e12) < once_per:
                return False
            self._last[key] = now
        with self._lock:
            self.store.conn().execute(
                "INSERT INTO event_log (ts, level, category, message, detail) VALUES (?, ?, ?, ?, ?)",
                (now, level, category, redact(message)[:500], redact(json.dumps(detail, default=str))[:2000] if detail else None))
            self._added += 1
            if self._added % 200 == 0:
                self.prune()
        return True

    def prune(self) -> int:
        c = self._cfg()
        days, most = int(c.get("keep_days", 14) or 0), int(c.get("max_entries", 5000) or 0)
        conn = self.store.conn()
        n = 0
        if days > 0:
            n += conn.execute("DELETE FROM event_log WHERE ts < ?", (self.clock() - days * 86400,)).rowcount
        if most > 0:
            n += conn.execute("DELETE FROM event_log WHERE id <= (SELECT id FROM event_log ORDER BY id DESC LIMIT 1 OFFSET ?)",
                              (most,)).rowcount
        return n

    def list(self, category: str | None = None, level: str | None = None, q: str | None = None,
             before: int | None = None, limit: int = 100) -> list[dict]:
        sql, args = "SELECT * FROM event_log WHERE 1=1", []
        if category:
            sql += " AND category = ?"
            args.append(category)
        if level:
            sql += " AND level IN (%s)" % ",".join("?" * len([k for k, v in LEVELS.items() if v >= LEVELS[level]]))
            args += [k for k, v in LEVELS.items() if v >= LEVELS[level]]
        if q:
            sql += " AND message LIKE ?"
            args.append(f"%{q}%")
        if before:
            sql += " AND id < ?"
            args.append(before)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(500, limit)))
        out = []
        for r in self.store.conn().execute(sql, args).fetchall():
            d = dict(r)
            d["detail"] = json.loads(d["detail"]) if d.get("detail") else None
            out.append(d)
        return out

    def counts(self) -> dict:
        rows = self.store.conn().execute("SELECT category, level, COUNT(*) n FROM event_log GROUP BY category, level").fetchall()
        out: dict = {"total": 0, "categories": {}, "warnings": 0, "errors": 0}
        for r in rows:
            out["total"] += r["n"]
            out["categories"][r["category"]] = out["categories"].get(r["category"], 0) + r["n"]
            if r["level"] == "warning":
                out["warnings"] += r["n"]
            elif r["level"] == "error":
                out["errors"] += r["n"]
        return out

    def clear(self) -> int:
        return self.store.conn().execute("DELETE FROM event_log").rowcount


class EventRecorder:
    """Turns the app's own events (EventBus) into log entries."""

    def __init__(self, log: EventLog):
        self.log = log
        self.printer_state: str | None = None
        self.wifi_mode: str | None = None
        self.settings_snapshot: dict | None = None
        self.job_states: dict[int, str] = {}

    def on_event(self, name: str, data: dict) -> None:
        try:
            getattr(self, f"_on_{name}", lambda d: None)(data)
        except Exception:
            pass  # the log must never break the app

    def _on_job(self, j: dict) -> None:
        st, jid = j.get("state"), j.get("id")
        if st == self.job_states.get(jid) or st not in ("done", "failed", "cancelled", "missed"):
            if st in ("printing", "queued", "held"):
                self.job_states[jid] = st
            return
        self.job_states.pop(jid, None)
        title, src = j.get("title") or "Print", j.get("source") or ""
        if st == "done":
            self.log.add("printing", f"Printed “{title}” ({src}).", detail={"job": jid})
        elif st == "cancelled":
            self.log.add("printing", f"Cancelled “{title}”.", detail={"job": jid})
        elif st == "failed":
            err = (j.get("error") or "").replace("paper_out", "out of paper")
            self.log.add("printing", f"“{title}” didn't print{': ' + err if err else ''}.", "error", {"job": jid})

    def _on_printer(self, d: dict) -> None:
        st = d.get("state")
        if st == self.printer_state or st == "printing":
            return
        prev, self.printer_state = self.printer_state, st
        if prev is None and st == "ready":
            return  # first status after start-up
        if st == "offline":
            self.log.add("printer", "The printer is offline (not connected or switched off).", "warning")
        elif st == "paper_out":
            self.log.add("printer", "The printer is out of paper.", "warning")
        elif st == "ready" and prev in ("offline", "paper_out"):
            self.log.add("printer", "The printer is ready again.")

    def _on_button(self, d: dict) -> None:
        g = {"single": "press", "double": "double press", "long": "long press", "reset": "30-second hold (Wi-Fi reset)"}
        self.log.add("buttons", f"Button {d.get('button', 1)}: {g.get(d.get('gesture'), d.get('gesture'))}.")

    def _on_wifi(self, d: dict) -> None:
        mode = d.get("mode")
        if mode == self.wifi_mode:
            return
        prev, self.wifi_mode = self.wifi_mode, mode
        text = {"online": f"Wi-Fi connected{' to ' + d['ssid'] if d.get('ssid') else ''}.",
                "connecting": "Wi-Fi connecting…", "setup_ap": "Wi-Fi setup network is on (no home Wi-Fi set).",
                "fallback_ap": "Couldn't join the home Wi-Fi: the setup network is on.",
                "offline": "Wi-Fi is offline."}.get(mode, f"Wi-Fi: {mode}.")
        if prev is None and mode in ("online", "connecting"):
            return
        self.log.add("network", text, "warning" if mode in ("fallback_ap", "offline") else "info")

    def _on_settings(self, merged: dict) -> None:
        old, self.settings_snapshot = self.settings_snapshot, json.loads(json.dumps(merged, default=str))
        if old is None:
            return
        changed = sorted({GROUP_NAMES.get(k, k.capitalize()) for k in merged if old.get(k) != merged.get(k)})
        if changed:
            self.log.add("settings", f"Settings changed: {', '.join(changed)}.", once_per=20)


class LogHandler(logging.Handler):
    """The app's own warnings and errors (Python logging) → the "system" category."""

    def __init__(self, log: EventLog):
        super().__init__(logging.WARNING)
        self.log = log
        self._busy = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._busy, "on", False) or not record.name.startswith("walloftext"):
            return
        self._busy.on = True
        try:
            msg = record.getMessage().split("\n")[0][:300]
            if record.exc_info and record.exc_info[1] is not None:
                msg += f" ({type(record.exc_info[1]).__name__}: {str(record.exc_info[1])[:120]})"
            self.log.add("system", msg, "error" if record.levelno >= logging.ERROR else "warning",
                         {"logger": record.name}, once_per=60)
        except Exception:
            pass
        finally:
            self._busy.on = False
