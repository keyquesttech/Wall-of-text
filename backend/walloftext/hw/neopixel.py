"""WS2812 ("NeoPixel") LED strips: what they show, and how the colours reach them.

Driven from an SPI data pin (GPIO10 = SPI0, GPIO20 = SPI1) at 2.4 MHz: every WS2812 bit
becomes 3 SPI bits (1 → 110, 0 → 100), which gives the 0.4/0.8 µs pulses the LEDs expect.
This needs no root (unlike the PWM/PCM drivers), only SPI switched on (deploy/enable_spi.sh)
and the service user in the `spi` group.

Each status event (idle, printing, message waiting, paper out, error, setup) picks an effect
and up to three colours. Effects are pure functions of time, so the mock shows exactly what
a real strip would.
"""
from __future__ import annotations

import colorsys
import logging
import math
import random
import threading
import time
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

EFFECTS = ("off", "solid", "breathe", "blink", "chase", "wipe", "rainbow", "sparkle", "progress")
EVENTS = ("idle", "printing", "schedule_soon", "message_waiting", "paper_out", "error", "setup")
SPI_HZ = 2_400_000
MAX_LEDS = 450  # 9 SPI bytes per LED in one 4096-byte spidev transfer
RESET_BYTES = 15  # > 50 µs low at 2.4 MHz
FPS = 30
MAX_COLOURS = 8  # colours per effect (Settings › Lights: add or remove)

# byte → 3 SPI bytes: each of the 8 bits becomes 1→110 or 0→100 (24 bits)
_LUT = np.zeros((256, 3), dtype=np.uint8)
for _b in range(256):
    bits = 0
    for _i in range(7, -1, -1):
        bits = (bits << 3) | (0b110 if (_b >> _i) & 1 else 0b100)
    _LUT[_b] = [(bits >> 16) & 0xFF, (bits >> 8) & 0xFF, bits & 0xFF]


# LEDs give out light in proportion to the value they're sent, while colours picked on a screen
# assume the eye's curve. Without this, a mixed colour like #39FF88 lights its red and blue far
# too much and looks white-ish instead of green. Standard NeoPixel gamma (2.6).
GAMMA = np.array([round(((i / 255) ** 2.6) * 255) for i in range(256)], dtype=np.uint8)


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = (h or "#000000").lstrip("#")
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except (ValueError, IndexError):
        return 0, 0, 0


def order_from_test(current: str, saw_red: str, saw_green: str) -> str:
    """The strip's real colour order, from what was seen when red and then green were sent with
    the `current` order. Each answer is "R", "G" or "B". The intended colour X goes into byte
    position current.index(X); the strip shows its own colour for that position."""
    current = current.upper()
    if sorted(current) != ["B", "G", "R"] or saw_red == saw_green or {saw_red, saw_green} - {"R", "G", "B"}:
        raise ValueError("bad answers")
    real = [""] * 3
    real[current.index("R")] = saw_red
    real[current.index("G")] = saw_green
    real[current.index("B")] = ({"R", "G", "B"} - {saw_red, saw_green}).pop()
    return "".join(real)


def led_values(pixels: list[tuple[int, int, int]], brightness: float = 1.0) -> np.ndarray:
    """What is sent to the LEDs: gamma-corrected colour first (so it stays the colour you picked),
    then brightness (so the brightness slider still feels even)."""
    arr = GAMMA[np.array(pixels, dtype=np.uint8).reshape(-1, 3)].astype(np.float32)
    return np.clip(np.round(arr * max(0.0, min(1.0, brightness))), 0, 255).astype(np.uint8)


def encode(pixels: np.ndarray, order: str = "GRB") -> bytes:
    """(n, 3) RGB uint8 → the SPI byte stream, in the strip's colour order."""
    idx = ["RGB".index(c) for c in order.upper() if c in "RGB"][:3] or [1, 0, 2]
    ordered = pixels[:, idx].astype(np.uint8).reshape(-1)
    return bytes(RESET_BYTES) + _LUT[ordered].reshape(-1).tobytes() + bytes(RESET_BYTES)


def _scale(c: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    k = max(0.0, min(1.0, k))
    return (int(c[0] * k), int(c[1] * k), int(c[2] * k))


def render(effect: str, colors: list[tuple[int, int, int]], n: int, t: float,
           speed: float = 50, progress: float = 0.0, seed: int = 0,
           style: str = "smooth", pulse: bool = True) -> list[tuple[int, int, int]]:
    """One frame: n RGB tuples for `effect` at time t (seconds). speed 1-100.
    Print progress `style`: "smooth" (the next LED fades in) or "step" (whole LEDs, one at a time);
    `pulse` makes the LED at the front of the bar glow gently."""
    if n <= 0:
        return []
    c0 = colors[0] if colors else (255, 255, 255)
    c1 = colors[1] if len(colors) > 1 else (0, 0, 0)
    rate = 0.2 + 2.8 * (max(1.0, min(100.0, speed)) / 100)  # cycles per second-ish
    off = (0, 0, 0)
    if effect == "off":
        return [off] * n
    if effect == "solid":
        # several colours: the strip is split into equal blocks, one per colour
        cols = colors or [c0]
        return [cols[min(len(cols) - 1, i * len(cols) // n)] for i in range(n)]
    if effect == "breathe":
        cols = colors or [c0]
        phase = t * rate / 4
        k = 0.08 + 0.92 * (0.5 - 0.5 * math.cos(2 * math.pi * phase))
        return [_scale(cols[int(phase) % len(cols)], k)] * n  # each breath in the next colour
    if effect == "blink":
        cols = colors if len(colors) > 1 else [c0, off]
        return [cols[int(t * rate * 2) % len(cols)]] * n  # steps through the colours
    if effect == "chase":
        step = int(t * rate * 6)
        cols = colors or [c0]
        return [cols[((i + step) // 3) % len(cols)] if (i + step) % 3 == 0 else off for i in range(n)]
    if effect == "wipe":
        cols = colors or [c0]
        pos = int(t * rate * n / 2)
        lap, at = divmod(pos, n)
        cur, prev = cols[lap % len(cols)], cols[(lap - 1) % len(cols)] if lap else off
        return [cur if i <= at else prev for i in range(n)]
    if effect == "rainbow":
        out = []
        for i in range(n):
            r, g, b = colorsys.hsv_to_rgb((i / n + t * rate / 5) % 1.0, 1.0, 1.0)
            out.append((int(r * 255), int(g * 255), int(b * 255)))
        return out
    if effect == "sparkle":
        rng = random.Random(int(t * rate * 8) * 7919 + seed)
        base = _scale(c1, 0.25)
        cols = colors[:1] + colors[2:] if len(colors) > 2 else [c0]
        return [rng.choice(cols) if rng.random() < 0.08 else base for _ in range(n)]
    if effect == "progress":
        # A status bar: LED 1 lights first and the bar grows to the last LED as the print comes out.
        # The LED at the front of the bar fades in, so the bar moves smoothly rather than in jumps,
        # and glows a little brighter than the rest so you can see where it is.
        lit = max(0.0, min(1.0, progress)) * n
        full = int(lit + 1e-9)
        frac = 0.0 if style == "step" else lit - full
        head_glow = 0.75 + 0.25 * (0.5 + 0.5 * math.sin(2 * math.pi * t * 1.5))
        out = []
        for i in range(n):
            if i < full:
                out.append(c0)
            elif i == full and lit < n:
                # the next LED: blends from the "to go" colour towards "done" (smooth), and glows
                k = frac
                if pulse and lit > 0:
                    k = max(k, 0.35 * head_glow)
                out.append(tuple(int(c1[j] + (c0[j] - c1[j]) * k) for j in range(3)))
            else:
                out.append(c1)
        return out
    return [off] * n


def layout_frame(effect_px: Callable[[int], list[tuple[int, int, int]]], scfg: dict, count: int) -> list[tuple[int, int, int]]:
    """Map an effect onto a strip's LEDs, as set up in Settings › Lights.

    "line": the effect runs along the whole strip (from LED 1, or from the last LED if reversed).
    "mirror": the strip has two sides, LEDs 1-split and split+1-count. The effect runs along side 1
    and side 2 copies it; with `mirror_reverse` side 2 runs the other way (a strip folded or
    wrapped round, where the last LED sits next to LED 1). E.g. 48 LEDs, split 24, reversed:
    LEDs 1 and 48 light first, then 2 and 47, up to 24 and 25."""
    if scfg.get("layout") == "mirror" and count >= 2:
        n1 = max(1, min(count - 1, int(scfg.get("split") or count // 2)))
        n2 = count - n1
        v = effect_px(n1)
        if scfg.get("reverse"):
            v = v[::-1]
        side2 = v[:] if n2 == n1 else [v[round(j * (n1 - 1) / max(1, n2 - 1))] for j in range(n2)]
        if scfg.get("mirror_reverse", True):
            side2 = side2[::-1]
        return v + side2
    px = effect_px(count)
    return px[::-1] if scfg.get("reverse") else px


class Strip:
    """Mock strip: keeps the last frame (as picked, at brightness) so the settings page can show it."""

    def __init__(self, pin: int, count: int, order: str = "GRB"):
        self.pin, self.count, self.order = pin, min(int(count), MAX_LEDS), order
        self.frame: list[tuple[int, int, int]] = [(0, 0, 0)] * self.count
        self.last: tuple | None = None

    def show(self, pixels: list[tuple[int, int, int]], brightness: float = 1.0) -> None:
        self.last = (pixels, brightness)
        self.frame = [_scale(p, brightness) for p in pixels]

    def close(self) -> None:
        self.frame = [(0, 0, 0)] * self.count


class SpiStrip(Strip):
    def __init__(self, pin: int, count: int, order: str = "GRB"):
        super().__init__(pin, count, order)
        import spidev  # type: ignore

        from .pins import STRIP_PINS
        bus = STRIP_PINS[pin]["bus"]
        self._spi = spidev.SpiDev()
        try:
            self._spi.open(bus, 0)
        except FileNotFoundError:
            raise RuntimeError("SPI is off. On the Pi run: sudo bash deploy/enable_spi.sh, then restart.") from None
        except PermissionError:
            raise RuntimeError("The app can't use SPI yet. Run the update again, then restart the Pi.") from None
        self._spi.max_speed_hz = SPI_HZ
        self._spi.mode = 0

    def show(self, pixels: list[tuple[int, int, int]], brightness: float = 1.0) -> None:
        super().show(pixels, brightness)
        self._spi.writebytes2(encode(led_values(pixels, brightness), self.order))

    def close(self) -> None:
        try:
            self.show([(0, 0, 0)] * self.count)
            self._spi.close()
        except Exception:
            pass


class NeoPixelController:
    """Picks the effect from the printer's state and animates every strip at ~30 fps."""

    def __init__(self, strips: list[Strip], cfg: Callable[[], dict], quiet: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.monotonic):
        self.strips, self.cfg, self.quiet, self.clock = strips, cfg, quiet, clock
        self.event = "idle"
        self.progress = 0.0  # print progress 0-1, from the print worker
        self.shown = 0.0  # what the bar shows: eases towards `progress` so it fills smoothly
        self._last_t: float | None = None
        self.done_until = 0.0  # after a print: keep the full bar on for a moment
        self.preview: tuple[str, float] | None = None  # (event, until): the settings page's Try button
        self.preview_from = 0.0
        self.test_color: tuple[tuple[int, int, int], float] | None = None  # (rgb, until): colour-order test
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._quiet_cache = (0.0, False)

    def _is_quiet(self) -> bool:
        now = self.clock()
        if now - self._quiet_cache[0] > 10:
            try:
                self._quiet_cache = (now, bool(self.quiet()))
            except Exception:
                self._quiet_cache = (now, False)
        return self._quiet_cache[1]

    def current(self) -> tuple[str, dict]:
        ev = self.event
        if ev == "idle" and self.clock() < self.done_until:
            ev = "printing"  # the finished bar stays full for a moment
        if self.preview and self.clock() < self.preview[1]:
            ev = self.preview[0]
        c = self.cfg()
        return ev, (c.get("events") or {}).get(ev) or {"effect": "off", "colors": []}

    def frame(self, t: float | None = None) -> tuple[list[list[tuple[int, int, int]]], float]:
        """(one frame per strip at full brightness, the brightness to show it at)."""
        t = self.clock() if t is None else t
        c = self.cfg()
        if self.test_color and self.clock() < self.test_color[1]:
            # the colour-order test: one plain colour, bright enough to tell apart
            k = max(0.3, max(0, min(100, int(c.get("brightness", 40)))) / 100)
            return [[self.test_color[0]] * s.count for s in self.strips], k
        ev, e = self.current()
        bright = max(0, min(100, int(c.get("brightness", 40)))) / 100
        previewing = bool(self.preview and self.clock() < self.preview[1])
        if self._is_quiet() and not previewing:
            bright *= max(0, min(100, int(c.get("quiet_brightness", 10)))) / 100
        colors = [hex_rgb(x) for x in (e.get("colors") or ["#ffffff"])][:MAX_COLOURS]
        scfg = c.get("strips") or []
        prog = self._progress_at(t, previewing)
        style, pulse = c.get("progress_style", "smooth"), bool(c.get("progress_pulse", True))
        out = []
        for i, s in enumerate(self.strips):
            fx = lambda n, i=i: render(e.get("effect", "off"), colors, n, t, float(c.get("speed", 50)), prog,  # noqa: E731
                                       seed=i, style=style, pulse=pulse)
            out.append(layout_frame(fx, scfg[i] if i < len(scfg) else {}, s.count))
        return out, bright

    def _progress_at(self, t: float, previewing: bool) -> float:
        """The bar's fill (0-1). Try fills it over the preview; a real print eases towards its progress."""
        if previewing and self.preview and self.preview[0] == "printing":
            span = max(0.5, (self.preview[1] - self.preview_from) * 0.8)
            return max(0.0, min(1.0, (t - self.preview_from) / span))
        target = 1.0 if t < self.done_until and self.event == "idle" else self.progress
        dt = 0.0 if self._last_t is None else max(0.0, t - self._last_t)
        self._last_t = t
        if target < self.shown:
            self.shown = target  # a new print starts from LED 1
        else:
            self.shown += (target - self.shown) * min(1.0, dt * 8)
            if target - self.shown < 0.002:
                self.shown = target
        return self.shown

    def tick(self) -> None:
        frames, k = self.frame()
        for s, px in zip(self.strips, frames):
            if (px, k) == s.last:
                continue  # nothing changed: don't resend
            try:
                s.show(px, k)
            except Exception:
                log.exception("LED strip write failed")

    def on_event(self, name: str, data: dict, led_event: Callable[[], str]) -> None:
        if name == "progress":
            self.progress = max(0.0, min(1.0, float(data.get("progress", 0)) / 100))
        elif name == "printer" and data.get("state") != "printing":
            if self.event == "printing" and self.progress > 0 and data.get("state") == "ready":
                self.done_until = self.clock() + 2.0  # finished: show the full bar briefly
            self.progress = 0.0
        self.event = led_event()

    def try_event(self, event: str, seconds: float = 6) -> None:
        self.preview_from = self.clock()
        self.preview = (event, self.preview_from + seconds)

    def show_color(self, rgb: tuple[int, int, int] | None, seconds: float = 30) -> None:
        self.test_color = (rgb, self.clock() + seconds) if rgb else None

    def start(self) -> None:
        def loop():
            while not self._stop.wait(1 / FPS):
                self.tick()
        self.tick()
        self._thread = threading.Thread(target=loop, daemon=True, name="neopixel")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        for s in self.strips:
            s.close()
