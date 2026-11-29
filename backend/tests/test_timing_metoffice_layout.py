"""Print timing calibration, the Met Office weather source, LED strip layouts and the
two-button Wi-Fi reset."""
import asyncio
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from walloftext.app import create_app
from walloftext.hw.button import RESET_S
from walloftext.hw.neopixel import layout_frame, render
from walloftext.services import build
from walloftext.sources.metoffice import MetOffice, sun_times, to_open_meteo, wmo
from walloftext.sources.weather import normalise


@pytest.fixture
def client(settings, fake_nm):
    svc = build(settings, nm=fake_nm)
    with TestClient(create_app(services=svc), base_url="http://walloftext.local") as c:
        c.post("/api/auth/login", json={"password": "root"})
        c.svc = svc
        yield c


# ----------------------------------------------------------- LED layouts --
def test_mirrored_sides_fill_from_both_bottoms():
    on, off = (0, 255, 0), (0, 0, 0)
    fx = lambda n: render("progress", [on, off], n, 0, progress=0.25, style="step", pulse=False)  # noqa: E731
    px = layout_frame(fx, {"layout": "mirror", "split": 24, "mirror_reverse": True}, 48)
    lit = [i + 1 for i, p in enumerate(px) if p == on]
    assert lit == [1, 2, 3, 4, 5, 6, 43, 44, 45, 46, 47, 48]  # 6 of 24 on each side, from LED 1 and LED 48
    same_way = layout_frame(fx, {"layout": "mirror", "split": 24, "mirror_reverse": False}, 48)
    assert [i + 1 for i, p in enumerate(same_way) if p == on] == [1, 2, 3, 4, 5, 6, 25, 26, 27, 28, 29, 30]
    line = layout_frame(lambda n: render("progress", [on, off], n, 0, progress=0.25, style="step", pulse=False), {"reverse": True}, 8)
    assert line == [off] * 6 + [on] * 2


def test_step_style_lights_whole_leds():
    on, off = (255, 0, 0), (0, 0, 0)
    assert render("progress", [on, off], 10, 0, progress=0.35, style="step", pulse=False) == [on] * 3 + [off] * 7
    smooth = render("progress", [on, off], 10, 0, progress=0.35, style="smooth", pulse=False)
    assert smooth[:3] == [on] * 3 and smooth[3] == (127, 0, 0) and smooth[4:] == [off] * 6


def test_every_strip_is_in_the_preview_even_if_it_cannot_start(client):
    client.patch("/api/settings", json={"neopixel": {"enabled": True, "strips": [
        {"pin": 10, "count": 6}, {"pin": 10, "count": 4}]}})  # strip 2 clashes: can't start
    for _ in range(20):
        st = client.get("/api/hw").json()["neopixel"]
        if st["live"]:
            break
        time.sleep(0.05)
    assert [len(f) for f in st["live"]["frames"]] == [6, 4]
    assert "strip1" in st["strip_errors"]


# ------------------------------------------------------------ print timing --
def test_print_timing_calibration(client):
    job = client.post("/api/printer/timing-print").json()["job"]
    jid = job["id"]
    assert client.post("/api/printer/timing", json={"job_id": 99999}).status_code == 409
    c = client.svc.store.conn()
    for _ in range(100):  # wait for the mock printer to take it
        if c.execute("SELECT state FROM jobs WHERE id=?", (jid,)).fetchone()["state"] in ("printing", "done"):
            break
        time.sleep(0.05)
    height = client.svc.queue.get(jid)  # noqa: F841
    c.execute("UPDATE jobs SET started_at=? WHERE id=?", (time.time() - 20.35, jid))  # pretend: 20 s of paper
    r = client.post("/api/printer/timing", json={"job_id": jid}).json()
    assert 50 < r["rows_per_s"] < 90 and r["seconds"] == pytest.approx(20.0, abs=0.2)
    p = client.get("/api/settings").json()["printer"]
    assert p["rows_per_s"] == r["rows_per_s"] and p["timing_measured_at"]
    c.execute("UPDATE jobs SET started_at=? WHERE id=?", (time.time() - 1, jid))
    assert client.post("/api/printer/timing", json={"job_id": jid}).status_code == 400  # too quick
    assert client.post("/api/printer/timing", json={"job_id": None}).json()["rows_per_s"] == 60.0


def test_driver_uses_the_measured_speed():
    from walloftext.queue.worker import print_seconds
    assert print_seconds(1200, 60) == 20 and print_seconds(1200, 120) == 10 and print_seconds(600, None) == 10


# -------------------------------------------------------------- Met Office --
def _mo_docs(now: datetime):
    start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    hours = [{"time": (start + timedelta(hours=k)).strftime("%Y-%m-%dT%H:%MZ"), "screenTemperature": 10 + k % 5,
              "feelsLikeTemperature": 8, "windSpeed10m": 5.0, "windGustSpeed10m": 10.0, "visibility": 20000,
              "significantWeatherCode": 12 if k % 2 else 7, "probOfPrecipitation": 40 + k % 3,
              "totalPrecipAmount": 0.5, "totalSnowAmount": 0} for k in range(48)]
    d0 = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    days = [{"time": (d0 + timedelta(days=k)).strftime("%Y-%m-%dT%H:%MZ"), "dayMaxScreenTemperature": 14,
             "nightMinScreenTemperature": 4, "dayProbabilityOfPrecipitation": 60, "nightProbabilityOfPrecipitation": 20,
             "daySignificantWeatherCode": 15, "midday10MWindGust": 12.0, "maxUvIndex": 2,
             "nightMinFeelsLikeTemp": 1} for k in range(-1, 7)]
    wrap = lambda ts: {"type": "FeatureCollection", "features": [{"properties": {"timeSeries": ts}}]}  # noqa: E731
    return wrap(hours), wrap(days)


def test_met_office_becomes_the_usual_forecast_shape():
    now = datetime.now(timezone.utc)
    hourly, daily = _mo_docs(now)
    d = to_open_meteo(hourly, daily, 51.5, -0.12, ZoneInfo("Europe/London"), "C", now)
    n = normalise(d, "London", "C")
    assert n["current"]["weatherCode"] in (61, 3) and n["current"]["windGusts"] == 36.0  # m/s → km/h
    assert n["today"]["weatherCode"] == 65 and n["today"]["precipProbMax"] >= 60
    assert n["today"]["sunrise"] and n["today"]["sunset"] and len(n["daily"]) >= 4
    assert len(n["hourly"]) >= 24
    assert wmo(30) == 95 and wmo(None) == 3
    rise, sets = sun_times(date(2026, 6, 21), 51.5, -0.12)  # London midsummer: ~03:43 and ~20:21 UTC
    assert rise.hour == 3 and sets.hour == 20


async def test_met_office_fetch_and_bad_key():
    now = datetime.now(timezone.utc)
    hourly, daily = _mo_docs(now)

    def handler(req: httpx.Request):
        if req.headers.get("apikey") != "good":
            return httpx.Response(401)
        return httpx.Response(200, json=hourly if req.url.path.endswith("/hourly") else daily)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tz = lambda: ZoneInfo("Europe/London")  # noqa: E731
    f = await MetOffice(lambda: "good", tz, None, http).forecast(51.5, -0.12, "London")
    assert f.place == "London" and f.today_max >= 14 and f.data["today"]["weatherCode"] == 65
    with pytest.raises(Exception, match="didn't accept"):
        await MetOffice(lambda: "bad", tz, None, http).forecast(51.5, -0.12, "London")
    with pytest.raises(Exception, match="No Met Office API key"):
        await MetOffice(lambda: None, tz, None, http).forecast(51.5, -0.12, "London")


def test_met_office_key_api(client, monkeypatch):
    from walloftext.sources import metoffice
    from walloftext.sources.weather import Forecast

    async def fake(self, lat, lon, place, units="C"):
        if self.api_key() != "abcd1234":
            raise metoffice.MetOfficeError("The Met Office didn't accept the API key.")
        return Forecast(place, 10, "Rain", 12, 5, 80, "Rain", provider="metoffice")
    monkeypatch.setattr(metoffice.MetOffice, "forecast", fake)
    assert client.get("/api/sources/weather/metoffice").json()["has_key"] is False
    r = client.post("/api/sources/weather/metoffice", json={"api_key": "wrong-key"})
    assert r.status_code == 400 and "didn't accept" in r.json()["message"]
    r = client.post("/api/sources/weather/metoffice", json={"api_key": "abcd1234"}).json()
    assert r["key_end"] == "1234" and r["checked"]  # checked against the default place
    assert client.get("/api/sources/weather/metoffice").json()["has_key"]
    assert "abcd1234" not in client.get("/api/settings").text  # never in the settings
    client.patch("/api/settings", json={"weather": {"provider": "metoffice"}})
    assert client.post("/api/sources/weather/metoffice", json={"api_key": ""}).json()["has_key"] is False
    assert client.get("/api/settings").json()["weather"]["provider"] == "open-meteo"


# ------------------------------------------------------ two-button reset --
def test_two_buttons_reset_needs_both_held(client):
    svc = client.svc
    calls = []

    async def fake_reset():
        calls.append(1)
    svc.wifi.reset = fake_reset
    d1, d2 = svc.hw.detector, svc.hw.detector2
    now = time.monotonic()
    loop = asyncio.new_event_loop()
    try:
        # one button set up: holding it alone resets
        d1.press(now - RESET_S - 1)
        loop.run_until_complete(svc._handle_gesture("reset", 1))
        assert calls == [1]
        d1.release(now)
        client.patch("/api/settings", json={"button2": {"enabled": True}})
        svc._last_reset = -1e9
        # two buttons: button 1 alone is just a long press
        d1.press(now + 1 - RESET_S - 1)
        loop.run_until_complete(svc._handle_gesture("reset", 1))
        assert calls == [1]
        # both held: reset, once
        d2.press(now + 1 - RESET_S - 1)
        loop.run_until_complete(svc._handle_gesture("reset", 1))
        loop.run_until_complete(svc._handle_gesture("reset", 2))
        assert calls == [1, 1]
    finally:
        loop.close()


async def test_met_office_down_falls_back_to_open_meteo_and_logs(client):
    from walloftext.sources.metoffice import MetOffice, MetOfficeError, WeatherSwitch
    from walloftext.sources.weather import Forecast
    svc = client.svc
    src = svc.extras["sources"]

    class OM:
        async def forecast(self, lat, lon, place, units="C"):
            return Forecast(place, 9, "Cloudy", 11, 4, 20, "Cloudy")

    class Down(MetOffice):
        async def forecast(self, lat, lon, place, units="C"):
            raise MetOfficeError("Too many Met Office requests")
    src.weather_provider = WeatherSwitch(lambda: "metoffice", OM(), Down(lambda: "k", src.tz, None), src._weather_fallback)
    f, stale = await src.weather()
    assert f.provider == "open-meteo" and "Met Office unavailable" in f.note and stale is None
    entries = svc.extras["eventlog"].list(category="weather")
    assert any("Met Office unavailable (Too many Met Office requests). Used Open-Meteo instead." == e["message"] for e in entries)
    assert any(e["level"] == "warning" for e in entries)


def test_event_log_settings_and_api(client):
    svc = client.svc
    el = svc.extras["eventlog"]
    svc.log_event("buttons", "Button 1: press.")
    svc.log_event("settings", "Settings changed: Lights.")  # settings are off by default
    svc.log_event("weather", "token 123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQrr leaked")
    got = client.get("/api/logs").json()["entries"]
    msgs = [e["message"] for e in got]
    assert "Button 1: press." in msgs and "Settings changed: Lights." not in msgs
    assert any("<secret>" in m and "AAbb" not in m for m in msgs)  # tokens never stored
    client.patch("/api/settings", json={"logs": {"categories": {"buttons": False}}})
    svc.log_event("buttons", "Button 1: double press.")
    svc.log_event("buttons", "Button wiring broken.", "error")  # errors are always kept
    msgs = [e["message"] for e in client.get("/api/logs?category=buttons").json()["entries"]]
    assert "Button 1: double press." not in msgs and "Button wiring broken." in msgs
    assert client.get("/api/logs?level=error").json()["entries"][0]["level"] == "error"
    client.patch("/api/settings", json={"logs": {"level": "warning"}})
    svc.log_event("printing", "Printed “x”.")
    assert "Printed “x”." not in [e["message"] for e in client.get("/api/logs").json()["entries"]]
    # keep days / max entries
    client.patch("/api/settings", json={"logs": {"level": "info", "max_entries": 3}})
    for i in range(6):
        svc.log_event("printer", f"entry {i}")
    el.prune()
    assert len(el.list(limit=500)) == 3
    old = el.clock
    el.clock = lambda: old() + 30 * 86400  # a month later
    el.prune()
    el.clock = old
    assert el.list(limit=500) == []
    svc.log_event("printer", "after")
    text = client.get("/api/logs/download").text
    assert "after" in text and "INFO" in text
    assert client.delete("/api/logs").json()["deleted"] >= 1
    assert [e["message"] for e in client.get("/api/logs").json()["entries"]] == ["The log was cleared."]


def test_events_become_log_entries(client):
    svc = client.svc
    svc.events.publish("button", {"gesture": "double", "button": 2})
    svc.events.publish("printer", {"state": "ready"})
    svc.events.publish("printer", {"state": "paper_out"})
    svc.events.publish("job", {"id": 7, "state": "failed", "title": "Note", "source": "Manual", "error": "paper_out"})
    msgs = {e["message"]: e["level"] for e in client.get("/api/logs").json()["entries"]}
    assert msgs["Button 2: double press."] == "info"
    assert msgs["The printer is out of paper."] == "warning"
    assert msgs["“Note” didn't print: out of paper."] == "error"


async def test_forecast_reused_for_15_minutes(client):
    from walloftext.sources import hub
    from walloftext.sources.weather import Forecast
    src = client.svc.extras["sources"]
    calls = []

    class Counting:
        async def geocode(self, place):
            return None

        async def forecast(self, lat, lon, place, units="C"):
            calls.append((lat, units))
            return Forecast(place, 9, "Cloudy", 11, 4, 20, "Cloudy", fetched_at=time.time())
    src.weather_provider, src._weather_cache = Counting(), None
    for _ in range(3):
        f, _stale = await src.weather()
    assert len(calls) == 1 and f.now_temp == 9  # three uses, one fetch
    f.fetched_at -= hub.REUSE_S + 1  # 15 minutes later
    await src.weather()
    assert len(calls) == 2
    client.patch("/api/settings", json={"weather": {"units": "F"}})  # new units: fetch at once
    await src.weather()
    assert calls[-1][1] == "F" and len(calls) == 3
