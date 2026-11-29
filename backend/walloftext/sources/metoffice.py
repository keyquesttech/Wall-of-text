"""Weather from the Met Office Weather DataHub ("Site-specific" global spot forecasts).

Needs a free API key from https://datahub.metoffice.gov.uk/ (subscribe to "Site Specific
Forecast"). The key lives in secrets.json under "metoffice", never in the settings.

The answers are turned into the same shape Open-Meteo gives (weather.normalise), so every
weather slip prints the same whichever service is used. Place search stays with Open-Meteo:
the Met Office API has none.
"""
from __future__ import annotations

import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import httpx

from .weather import WMO, Forecast, normalise

BASE = "https://data.hub.api.metoffice.gov.uk/sitespecific/v0/point"

# Met Office significant weather code → the WMO code the print kit and Open-Meteo use.
SIG_TO_WMO = {
    -1: 51, 0: 0, 1: 0, 2: 2, 3: 2, 4: 3, 5: 45, 6: 45, 7: 3, 8: 3,
    9: 80, 10: 80, 11: 53, 12: 61, 13: 82, 14: 82, 15: 65,
    16: 66, 17: 66, 18: 67, 19: 96, 20: 96, 21: 96,
    22: 85, 23: 85, 24: 71, 25: 86, 26: 86, 27: 75,
    28: 95, 29: 95, 30: 95,
}


class MetOfficeError(Exception):
    pass


def wmo(code) -> int:
    try:
        return SIG_TO_WMO.get(int(code), 3)
    except (TypeError, ValueError):
        return 3


def sun_times(day: date, lat: float, lon: float) -> tuple[datetime | None, datetime | None]:
    """Sunrise and sunset in UTC (NOAA's approximation, within a minute or two). None when the
    sun doesn't rise or set that day (polar day/night)."""
    n = day.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    cos_ha = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)
    if not -1 <= cos_ha <= 1:
        return None, None
    ha = math.degrees(math.acos(cos_ha))
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    rise = midnight + timedelta(minutes=720 - 4 * (lon + ha) - eqt)
    sets = midnight + timedelta(minutes=720 - 4 * (lon - ha) - eqt)
    return rise, sets


def _parse(t: str) -> datetime:
    return datetime.fromisoformat(t.replace("Z", "+00:00"))


def _series(doc: dict) -> list[dict]:
    try:
        return doc["features"][0]["properties"]["timeSeries"] or []
    except (KeyError, IndexError, TypeError):
        raise MetOfficeError("unexpected answer from the Met Office") from None


def to_open_meteo(hourly_doc: dict, daily_doc: dict, lat: float, lon: float, tz: ZoneInfo,
                  units: str = "C", now: datetime | None = None) -> dict:
    """Met Office hourly + daily answers → an Open-Meteo-shaped forecast, in local time."""
    now = now or datetime.now(timezone.utc)
    temp = (lambda c: None if c is None else round(c * 9 / 5 + 32, 1)) if units == "F" else (lambda c: c)
    kmh = lambda ms: None if ms is None else round(ms * 3.6, 1)  # noqa: E731
    loc = lambda dt: dt.astimezone(tz)  # noqa: E731
    fmt = lambda dt: loc(dt).strftime("%Y-%m-%dT%H:%M")  # noqa: E731

    hours = [h for h in _series(hourly_doc) if h.get("time")]
    for h in hours:
        h["_t"] = _parse(h["time"])
    today = loc(now).date()
    suns: dict[date, tuple] = {}

    def is_day(dt: datetime) -> bool:
        d = loc(dt).date()
        if d not in suns:
            suns[d] = sun_times(d, lat, lon)
        rise, sets = suns[d]
        if rise is None:
            return abs(lat) < 66 or (lat > 0) == (3 <= d.month <= 9)
        return rise <= dt <= sets

    # current: the hour we're in (or the first one after it)
    cur = next((h for h in hours if h["_t"] > now - timedelta(minutes=30)), hours[0] if hours else {})
    current = {
        "time": fmt(cur["_t"]) if cur else None,
        "temperature_2m": temp(cur.get("screenTemperature")),
        "apparent_temperature": temp(cur.get("feelsLikeTemperature")),
        "weather_code": wmo(cur.get("significantWeatherCode")),
        "wind_speed_10m": kmh(cur.get("windSpeed10m")),
        "wind_gusts_10m": kmh(cur.get("windGustSpeed10m")),
        "visibility": cur.get("visibility"),
        "is_day": int(is_day(cur["_t"])) if cur else 1,
    }
    upcoming = [h for h in hours if loc(h["_t"]).date() >= today]
    hourly = {
        "time": [fmt(h["_t"]) for h in upcoming],
        "temperature_2m": [temp(h.get("screenTemperature")) for h in upcoming],
        "precipitation_probability": [h.get("probOfPrecipitation") for h in upcoming],
        "weather_code": [wmo(h.get("significantWeatherCode")) for h in upcoming],
        "visibility": [h.get("visibility") for h in upcoming],
        "wind_gusts_10m": [kmh(h.get("windGustSpeed10m")) for h in upcoming],
        "apparent_temperature": [temp(h.get("feelsLikeTemperature")) for h in upcoming],
        "is_day": [int(is_day(h["_t"])) for h in upcoming],
    }

    # daily: the Met Office dates its days at 00:00Z; the first one is usually yesterday
    days = []
    for d in _series(daily_doc):
        if not d.get("time"):
            continue
        day = _parse(d["time"]).date()
        if day < today:
            continue
        days.append((day, d))
    days = days[:6]
    hours_on = lambda day: [h for h in hours if loc(h["_t"]).date() == day]  # noqa: E731

    def day_max(day, d):
        v = d.get("dayMaxScreenTemperature")
        hs = [h.get("screenTemperature") for h in hours_on(day) if h.get("screenTemperature") is not None]
        return max([x for x in [v] if x is not None] + hs) if (v is not None or hs) else 0

    def day_min(day, d):
        v = d.get("nightMinScreenTemperature")
        hs = [h.get("screenTemperature") for h in hours_on(day) if h.get("screenTemperature") is not None]
        return min([x for x in [v] if x is not None] + hs) if (v is not None or hs) else 0

    def rain_max(day, d):
        vals = [d.get("dayProbabilityOfPrecipitation"), d.get("nightProbabilityOfPrecipitation")]
        vals += [h.get("probOfPrecipitation") for h in hours_on(day)]
        return max([v for v in vals if v is not None] or [0])

    def gust_max(day, d):
        vals = [d.get("midday10MWindGust"), d.get("midnight10MWindGust")]
        vals += [h.get("windGustSpeed10m") for h in hours_on(day)]
        vals = [v for v in vals if v is not None]
        return kmh(max(vals)) if vals else None

    def feels_min(day, d):
        vals = [d.get("nightMinFeelsLikeTemp")] + [h.get("feelsLikeTemperature") for h in hours_on(day)]
        vals = [v for v in vals if v is not None]
        return temp(min(vals)) if vals else None

    def sun(day, i):
        rise, sets = sun_times(day, lat, lon)
        return fmt(rise) if rise and i == 0 else fmt(sets) if sets and i == 1 else None

    daily = {
        "time": [day.isoformat() for day, _ in days],
        "temperature_2m_max": [temp(day_max(day, d)) for day, d in days],
        "temperature_2m_min": [temp(day_min(day, d)) for day, d in days],
        "precipitation_probability_max": [rain_max(day, d) for day, d in days],
        "weather_code": [wmo(d["daySignificantWeatherCode"] if d.get("daySignificantWeatherCode") is not None
                             else d.get("nightSignificantWeatherCode")) for _, d in days],
        "precipitation_sum": [round(sum(h.get("totalPrecipAmount") or 0 for h in hours_on(day)), 1) for day, _ in days],
        "snowfall_sum": [round(sum(h.get("totalSnowAmount") or 0 for h in hours_on(day)) / 10, 1) for day, _ in days],
        "uv_index_max": [d.get("maxUvIndex", 0) for _, d in days],
        "sunrise": [sun(day, 0) for day, _ in days],
        "sunset": [sun(day, 1) for day, _ in days],
        "wind_gusts_10m_max": [gust_max(day, d) for day, d in days],
        "apparent_temperature_min": [feels_min(day, d) for day, d in days],
    }
    return {"current": current, "hourly": hourly, "daily": daily}


class MetOffice:
    """Same interface as OpenMeteo. `api_key` and `tz` are read on every call, so a new key or
    time zone takes effect at once."""

    def __init__(self, api_key: Callable[[], str | None], tz: Callable[[], ZoneInfo], geocoder,
                 client: httpx.AsyncClient | None = None):
        self.api_key, self.tz, self.geocoder, self.client = api_key, tz, geocoder, client

    async def geocode(self, place: str) -> dict | None:
        return await self.geocoder.geocode(place)

    async def _get(self, c: httpx.AsyncClient, kind: str, lat: float, lon: float, key: str) -> dict:
        r = await c.get(f"{BASE}/{kind}", headers={"apikey": key, "accept": "application/json"},
                        params={"latitude": round(lat, 4), "longitude": round(lon, 4),
                                "excludeParameterMetadata": "true", "includeLocationName": "true"})
        if r.status_code in (401, 403):
            raise MetOfficeError("The Met Office didn't accept the API key.")
        if r.status_code == 429:
            raise MetOfficeError("Too many Met Office requests: the plan's limit was reached. It resets later today.")
        r.raise_for_status()
        return r.json()

    async def forecast(self, lat: float, lon: float, place: str, units: str = "C") -> Forecast:
        key = self.api_key()
        if not key:
            raise MetOfficeError("No Met Office API key. Add one in Settings › Weather.")
        c = self.client or httpx.AsyncClient(timeout=15, headers={"User-Agent": "walloftext/0.1"})
        try:
            hourly = await self._get(c, "hourly", lat, lon, key)
            daily = await self._get(c, "daily", lat, lon, key)
        finally:
            if c is not self.client:
                await c.aclose()
        d = to_open_meteo(hourly, daily, lat, lon, self.tz(), units)
        cur, day, hr = d["current"], d["daily"], d["hourly"]
        first = (hr["time"] or [""])[0][:10]
        hourly_pts = [(t[-5:], tp, int(rp or 0)) for t, tp, rp in zip(hr["time"], hr["temperature_2m"], hr["precipitation_probability"])
                      if t[:10] == first and t[-5:] in ("09:00", "12:00", "15:00", "18:00", "21:00")]
        at0 = lambda k, default=0: (day[k] or [default])[0]  # noqa: E731
        return Forecast(
            place=place,
            now_temp=cur["temperature_2m"] if cur["temperature_2m"] is not None else 0,
            now_text=WMO.get(cur["weather_code"], ("—", ""))[0],
            today_max=at0("temperature_2m_max"), today_min=at0("temperature_2m_min"),
            rain_chance=int(at0("precipitation_probability_max") or 0),
            today_text=WMO.get(at0("weather_code", 3), ("—", ""))[0],
            hourly=hourly_pts, units=units, fetched_at=time.time(), provider="metoffice",
            data=normalise(d, place, units),
        )


class WeatherSwitch:
    """Picks Open-Meteo or the Met Office from Settings › Weather on every call."""

    def __init__(self, provider: Callable[[], str], open_meteo, met_office: MetOffice,
                 on_fallback: Callable[[Exception], None] | None = None):
        self.provider, self.open_meteo, self.met_office = provider, open_meteo, met_office
        self.on_fallback = on_fallback or (lambda exc: None)

    async def geocode(self, place: str) -> dict | None:
        return await self.open_meteo.geocode(place)

    async def forecast(self, lat: float, lon: float, place: str, units: str = "C") -> Forecast:
        """The Met Office when chosen; if it can't answer (down, key refused, limit reached), Open-Meteo
        instead, so the slip still prints. `on_fallback` records why (Settings › Logs)."""
        if self.provider() != "metoffice":
            return await self.open_meteo.forecast(lat, lon, place, units)
        try:
            return await self.met_office.forecast(lat, lon, place, units)
        except Exception as exc:
            self.on_fallback(exc)
            f = await self.open_meteo.forecast(lat, lon, place, units)
            f.note = f"Met Office unavailable ({reason(exc)}): used Open-Meteo"
            return f


def reason(exc: Exception) -> str:
    """A short, plain reason for a failed Met Office request."""
    if isinstance(exc, MetOfficeError):
        return str(exc).rstrip(".")
    if isinstance(exc, httpx.TimeoutException):
        return "no answer in time"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"error {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return "can't connect"
    return type(exc).__name__
