"""Phase 4: scheduler policy (missed runs, quiet hours, DST, conditions, limits) and sources."""
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from walloftext.scheduler.engine import Scheduler, in_quiet
from walloftext.services import build
from walloftext.sources.hub import Sources
from walloftext.sources.weather import Forecast, OpenMeteo

LDN = ZoneInfo("Europe/London")


def ts(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=LDN).timestamp()


class FakeWeather:
    def __init__(self):
        self.rain = 80
        self.temp = 4.0
        self.fail = False

    async def geocode(self, place):
        return {"place": "Leeds, England, GB", "lat": 53.8, "lon": -1.55}

    async def forecast(self, lat, lon, place, units="C"):
        if self.fail:
            raise httpx.ConnectError("down")
        return Forecast(place, self.temp, "Rain", 9, 2, self.rain, "Rain", [("09:00", 5, 60)], units, 0)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def env(settings, fake_nm):
    svc = build(settings, nm=fake_nm)
    clock = Clock(ts(2026, 11, 20, 6, 0))
    svc.queue.clock = clock
    weather = FakeWeather()
    svc.extras["sources"] = Sources(svc, weather=weather)
    svc.app_settings.patch({"weather": {"place": "Leeds", "lat": 53.8, "lon": -1.55},
                            "schedules": {"quiet_hours": {"enabled": False}}})
    synced = {"v": True}
    sch = Scheduler(svc, clock=clock, synced=lambda: synced["v"])
    svc.extras["scheduler"] = sch
    return svc, sch, clock, weather, synced


def jobs(svc, state=None):
    return [j for j in svc.queue.list(limit=100) if state is None or j["state"] == state]


async def test_runs_on_time_once(env):
    svc, sch, clock, *_ = env
    s = sch.save({"name": "Morning", "time": "07:00", "days": list(range(7)), "sections": [{"type": "date"}, {"type": "weather"}]})
    assert datetime.fromtimestamp(s["next_run"], LDN).hour == 7
    clock.t = ts(2026, 11, 20, 6, 59)
    assert await sch.tick() == 0
    clock.t = ts(2026, 11, 20, 7, 0) + 15
    assert await sch.tick() == 1
    assert await sch.tick() == 0  # never twice
    q = jobs(svc, "queued")
    assert len(q) == 1 and q[0]["source"] == "Schedule" and q[0]["title"] == "Morning"
    assert q[0]["meta"]["late"] is False


async def test_new_schedule_does_not_fire_for_past_time(env):
    svc, sch, clock, *_ = env
    clock.t = ts(2026, 11, 20, 9, 0)
    sch.save({"name": "Earlier", "time": "08:00", "sections": [{"type": "fortune"}]})
    assert await sch.tick() == 0


async def test_missed_late_within_60_prints_late_beyond_logs_missed(env):
    svc, sch, clock, *_ = env
    a = sch.save({"name": "A", "time": "07:00", "sections": [{"type": "fortune"}]})
    b = sch.save({"name": "B", "time": "06:10", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 20, 7, 40)  # Pi was off from 06:00 to 07:40
    await sch.tick()
    q = {j["title"]: j for j in jobs(svc)}
    assert q["A"]["state"] == "queued" and q["A"]["meta"]["late"] is True
    assert q["B"]["state"] == "missed" and "06:10" in q["B"]["error"]


async def test_policy_skip(env):
    svc, sch, clock, *_ = env
    svc.app_settings.patch({"schedules": {"missed_policy": "skip"}})
    sch.save({"name": "A", "time": "07:00", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 20, 7, 10)
    await sch.tick()
    assert jobs(svc)[0]["state"] == "missed"


async def test_waits_for_clock(env):
    svc, sch, clock, _, synced = env
    sch.save({"name": "A", "time": "07:00", "sections": [{"type": "fortune"}]})
    synced["v"] = False
    clock.t = ts(2026, 11, 20, 7, 0) + 5
    assert await sch.tick() == 0 and sch.status()["clock_synced"] is False
    synced["v"] = True
    clock.t = ts(2026, 11, 20, 7, 30)
    assert await sch.tick() == 1
    assert jobs(svc)[0]["meta"]["late"] is True


async def test_quiet_hours_hold_and_60_minute_rule(env):
    svc, sch, clock, *_ = env
    svc.app_settings.patch({"schedules": {"quiet_hours": {"enabled": True, "start": "22:00", "end": "07:30"}}})
    clock.t = ts(2026, 11, 20, 5, 0)
    sch.save({"name": "Early", "time": "07:00", "sections": [{"type": "fortune"}]})
    sch.save({"name": "TooEarly", "time": "06:00", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 20, 6, 0) + 10
    await sch.tick()
    clock.t = ts(2026, 11, 20, 7, 0) + 10
    await sch.tick()
    q = {j["title"]: j for j in jobs(svc)}
    assert q["Early"]["state"] == "held"
    assert q["Early"]["held_until"] == ts(2026, 11, 20, 7, 30)
    assert q["TooEarly"]["state"] == "missed" and "quiet hours" in q["TooEarly"]["error"]
    assert svc.queue.release_held(ts(2026, 11, 20, 7, 30)) == 1


def test_quiet_window_across_midnight():
    t = lambda h, m: datetime(2026, 1, 1, h, m, tzinfo=LDN)
    assert in_quiet(t(23, 0), "22:00", "07:00") and in_quiet(t(3, 0), "22:00", "07:00")
    assert not in_quiet(t(7, 0), "22:00", "07:00") and not in_quiet(t(12, 0), "22:00", "07:00")
    assert in_quiet(t(13, 0), "12:00", "14:00") and not in_quiet(t(14, 0), "12:00", "14:00")


async def test_conditions(env):
    svc, sch, clock, weather, _ = env
    sch.save({"name": "Umbrella", "time": "07:00", "sections": [{"type": "weather"}],
              "conditions": [{"type": "rain_above", "value": 50}]})
    weather.rain = 30
    clock.t = ts(2026, 11, 20, 7, 0) + 10
    await sch.tick()
    j = jobs(svc)[0]
    assert j["state"] == "missed" and j["error"].startswith("Skipped") and "30%" in j["error"]
    weather.rain = 90
    clock.t = ts(2026, 11, 21, 7, 0) + 10
    await sch.tick()
    assert jobs(svc)[0]["state"] == "queued"


async def test_condition_with_unavailable_data_prints_anyway(env):
    svc, sch, clock, weather, _ = env
    weather.fail = True
    sch.save({"name": "Cold", "time": "07:00", "sections": [{"type": "weather"}],
              "conditions": [{"type": "temp_below", "value": 0}]})
    clock.t = ts(2026, 11, 20, 7, 0) + 10
    await sch.tick()
    j = svc.queue.get(jobs(svc)[0]["id"], with_blobs=True)
    assert j["state"] == "queued"
    assert "Weather unavailable" in json.dumps(j["document"])


async def test_weather_cache_used_when_down(env):
    svc, sch, clock, weather, _ = env
    src = svc.extras["sources"]
    f, stale = await src.weather()
    assert f and stale is None
    weather.fail = True
    import time as _t
    src._weather_cache.fetched_at = _t.time() - 1200  # older than the 15-minute reuse
    f2, stale2 = await src.weather()
    assert f2 is not None and stale2 == 20
    src._weather_cache.fetched_at = _t.time() - 4 * 3600
    f3, _ = await src.weather()
    assert f3 is None


async def test_holiday_mode_and_daily_limit(env):
    svc, sch, clock, *_ = env
    svc.app_settings.patch({"schedules": {"holiday_mode": True}})
    sch.save({"name": "A", "time": "07:00", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 20, 7, 0) + 10
    await sch.tick()
    assert jobs(svc) == []
    svc.app_settings.patch({"schedules": {"holiday_mode": False, "daily_limit": 1}})
    sch.save({"name": "B", "time": "08:00", "sections": [{"type": "fortune"}]})
    sch.save({"name": "C", "time": "09:00", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 20, 8, 0) + 10
    await sch.tick()
    clock.t = ts(2026, 11, 20, 9, 0) + 10
    await sch.tick()
    q = {j["title"]: j["state"] for j in jobs(svc)}
    assert q == {"B": "queued", "C": "missed"}


async def test_dst_keeps_wall_clock(env):
    svc, sch, clock, *_ = env
    clock.t = ts(2026, 3, 28, 12, 0)  # day before clocks go forward in the UK
    sch.save({"name": "A", "time": "07:00", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 3, 29, 7, 0) + 10
    await sch.tick()
    j = jobs(svc)[0]
    assert j["state"] == "queued" and "07:00:00+01:00" in j["meta"]["due"]


async def test_days_of_week(env):
    svc, sch, clock, *_ = env
    clock.t = ts(2026, 11, 21, 6, 0)  # Saturday morning
    sch.save({"name": "Weekdays", "time": "07:00", "days": [0, 1, 2, 3, 4], "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 21, 7, 0) + 10  # Saturday
    assert await sch.tick() == 0
    clock.t = ts(2026, 11, 23, 7, 0) + 10  # Monday
    assert await sch.tick() == 1


async def test_routine_doc_sections(env):
    svc, sch, *_ = env
    doc = await svc.extras["sources"].routine_doc([
        {"type": "date"}, {"type": "weather"}, {"type": "countdown", "date": "2026-12-25", "label": "Christmas"},
        {"type": "quote", "text": "Be kind"}, {"type": "agenda"}, {"type": "tasks"}, {"type": "divider"}])
    texts = json.dumps(doc, ensure_ascii=False)
    kinds = [b.get("template") for b in doc["blocks"] if b["type"] == "slip"]
    assert kinds == ["date", "unavailable", "countdown", "fortune", "unavailable", "unavailable"]
    assert sum(b["type"] == "cut" for b in doc["blocks"]) == 5
    assert "Christmas" in texts and "Be kind" in texts
    assert "Google isn't connected" in texts
    img = svc.renderer.render(doc).image
    assert img.width == 384


def test_migration_drops_list_blocks(tmp_path):
    """Migration 10: List blocks leave saved schedules; a List-only schedule is switched off."""
    import sqlite3

    from walloftext.store.db import MIGRATIONS, Store

    c = sqlite3.connect(tmp_path / "w.db", isolation_level=None)
    for sql in MIGRATIONS[:9]:
        for stmt in [x for x in sql.split(";") if x.strip()]:
            c.execute(stmt)
    c.execute("PRAGMA user_version=9")
    c.execute("INSERT INTO schedules(id,name,sections,created_at) VALUES('a','A','[{\"type\":\"date\"},{\"type\":\"shopping\"}]',0)")
    c.execute("INSERT INTO schedules(id,name,sections,created_at) VALUES('b','B','[{\"type\":\"shopping\"}]',0)")
    c.close()
    st = Store(tmp_path / "w.db")
    st.migrate()
    got = {r["id"]: r for r in st.conn().execute("SELECT * FROM schedules")}
    assert json.loads(got["a"]["sections"]) == [{"type": "date"}] and got["a"]["enabled"] == 1
    assert got["b"]["enabled"] == 0 and got["b"]["sections"] == "[]"


def test_migration_drops_google_tasks(tmp_path):
    """Saved schedules lose their Google Tasks blocks and condition; a Tasks-only one is switched off."""
    from walloftext.store.db import MIGRATIONS, Store

    import sqlite3

    c = sqlite3.connect(tmp_path / "w.db", isolation_level=None)  # the database as it was before this change
    for sql in MIGRATIONS[:7]:  # the database before migration 8
        for stmt in [x for x in sql.split(";") if x.strip()]:
            c.execute(stmt)
    c.execute("PRAGMA user_version=7")
    rows = [("mix", '[{"type":"date"},{"type":"tasks"},{"type":"fortune"}]', '[{"type":"has_tasks"},{"type":"rain_above","value":50}]', None),
            ("only", '[{"type":"tasks"}]', '[]', "tasks"),
            ("plain", '[{"type":"weather"}]', '[]', None)]
    for name, sec, cond, icon in rows:
        c.execute("INSERT INTO schedules(id,name,sections,conditions,icon,created_at) VALUES(?,?,?,?,?,0)",
                  (name, name, sec, cond, icon))
    c.close()
    st = Store(tmp_path / "w.db")
    st.migrate()
    got = {r["id"]: r for r in st.conn().execute("SELECT * FROM schedules")}
    assert [x["type"] for x in json.loads(got["mix"]["sections"])] == ["date", "fortune"]
    assert json.loads(got["mix"]["conditions"]) == [{"type": "rain_above", "value": 50}]
    assert got["mix"]["enabled"] == 1 and got["plain"]["enabled"] == 1
    assert got["only"]["enabled"] == 0 and got["only"]["sections"] == "[]" and got["only"]["icon"] is None
    assert json.loads(got["plain"]["sections"]) == [{"type": "weather"}]


async def test_open_meteo_parsing():
    def handler(req):
        if "geocoding" in str(req.url):
            return httpx.Response(200, json={"results": [{"name": "Leeds", "admin1": "England", "country_code": "GB",
                                                          "latitude": 53.8, "longitude": -1.5}]})
        return httpx.Response(200, json={
            "current": {"temperature_2m": 6.2, "weather_code": 61},
            "daily": {"temperature_2m_max": [9.1], "temperature_2m_min": [2.4],
                      "precipitation_probability_max": [70], "weather_code": [63]},
            "hourly": {"time": ["2026-11-20T09:00", "2026-11-20T10:00"], "temperature_2m": [5, 6],
                       "precipitation_probability": [40, 50]}})

    om = OpenMeteo(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    g = await om.geocode("leeds")
    assert g["place"] == "Leeds, England, GB"
    f = await om.forecast(g["lat"], g["lon"], g["place"])
    assert f.now_text == "Light rain" and f.rain_chance == 70 and f.hourly == [("09:00", 5, 40)]


async def test_policy_notice_prints_one_slip_with_the_count(env):
    svc, sch, clock, *_ = env
    svc.app_settings.patch({"schedules": {"missed_policy": "notice"}})
    sch.save({"name": "Weather", "time": "07:00", "sections": [{"type": "fortune"}]})
    sch.save({"name": "Fortune", "time": "06:10", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 22, 7, 40)  # off from Fri 06:00 to Sun 07:40: 3 + 3 runs missed
    await sch.tick()
    q = jobs(svc)
    assert sum(j["state"] == "missed" for j in q) == 6
    notes = [j for j in q if j["state"] == "queued"]
    assert len(notes) == 1 and notes[0]["title"] == "Missed 6 prints"
    clock.t += 60  # nothing new is due: no second notice
    await sch.tick()
    assert len([j for j in jobs(svc) if j["state"] == "queued"]) == 1


async def test_policy_notice_still_prints_on_time_runs(env):
    svc, sch, clock, *_ = env
    svc.app_settings.patch({"schedules": {"missed_policy": "notice"}})
    sch.save({"name": "A", "time": "07:00", "sections": [{"type": "fortune"}]})
    clock.t = ts(2026, 11, 20, 7, 0) + 10
    await sch.tick()
    assert [j["title"] for j in jobs(svc)] == ["A"]


async def test_once_schedule_prints_on_its_date_then_switches_off(env):
    svc, sch, clock, *_ = env
    s = sch.save({"name": "Note", "time": "09:00", "once": "2026-11-21", "days": [],
                  "sections": [{"type": "message", "document": {"blocks": [{"type": "text", "text": "Hi"}]}}]})
    assert s["once"] == "2026-11-21" and s["next_run"] == ts(2026, 11, 21, 9, 0)
    clock.t = ts(2026, 11, 20, 9, 0) + 10  # the day before: nothing
    await sch.tick()
    assert jobs(svc) == []
    clock.t = ts(2026, 11, 21, 9, 0) + 10
    await sch.tick()
    assert [j["title"] for j in jobs(svc)] == ["Note"]
    s = sch.get(s["id"])
    assert s["enabled"] is False and s["next_run"] is None


async def test_schedule_cut_lines_or_one_print(env):
    svc, sch, *_ = env
    s = sch.save({"name": "Morning", "time": "07:00", "sections": [{"type": "fortune"}, {"type": "date"}]})
    assert s["cut_lines"] is True
    doc = await sch.preview_doc(s)
    assert [b["type"] for b in doc["blocks"]].count("cut") == 1
    s = sch.save({"cut_lines": False}, s["id"])
    assert s["cut_lines"] is False and sch.get(s["id"])["cut_lines"] is False
    doc = await sch.preview_doc(s)
    assert "cut" not in [b["type"] for b in doc["blocks"]] and len(doc["blocks"]) == 2  # one print
    assert sch.save({"name": "Renamed"}, s["id"])["cut_lines"] is False  # kept when other things change


async def test_lights_show_a_schedule_coming_up(env):
    svc, sch, clock, *_ = env
    svc.app_settings.patch({"schedules": {"quiet_hours": {"enabled": False}, "soon_minutes": 10}})
    seen = []
    svc.events.listeners.append(lambda name, d: name == "schedule_soon" and seen.append(d))
    clock.t = ts(2026, 11, 20, 6, 40)
    s = sch.save({"name": "Morning", "time": "07:00", "days": list(range(7)), "sections": [{"type": "fortune"}]})
    assert sch.upcoming() is None and not seen  # 20 minutes away: not yet
    clock.t = ts(2026, 11, 20, 6, 52)
    sch.check_soon()
    assert seen[-1]["soon"] and seen[-1]["name"] == "Morning"
    assert svc.led_ctl.event() == "schedule_soon"
    sch.check_soon()
    assert len(seen) == 1  # only on change
    svc.app_settings.patch({"schedules": {"soon_minutes": 5}})  # a shorter lead time: off at once
    assert seen[-1]["soon"] is False and svc.led_ctl.event() == "idle"
    svc.app_settings.patch({"schedules": {"soon_minutes": 10, "quiet_hours": {"enabled": True, "start": "06:30", "end": "07:30"}}})
    assert sch.upcoming() is None  # due in quiet hours: it won't print then
    svc.app_settings.patch({"schedules": {"quiet_hours": {"enabled": False}, "soon_minutes": 0}})
    assert sch.upcoming() is None  # 0 = never
    assert s["id"]
