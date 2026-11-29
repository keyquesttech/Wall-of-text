"""/api/schedules, /api/scheduler, /api/sources (BUILD_PLAN 7, 9.1)."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from ..scheduler.engine import CONDITIONS, parse_hm
from ..sources.hub import SECTION_TYPES

router = APIRouter(prefix="/api")


class ScheduleBody(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    enabled: bool | None = None
    time: str | None = None
    days: list[int] | None = None
    sections: list[dict[str, Any]] | None = Field(default=None, max_length=20)
    conditions: list[dict[str, Any]] | None = Field(default=None, max_length=5)
    icon: str | None = Field(default=None, max_length=20)
    once: str | None = None  # YYYY-MM-DD: print on this date only, then switch off
    cut_lines: bool | None = None  # a dashed cut line between blocks (default), or one continuous print

    @field_validator("once")
    @classmethod
    def _once(cls, v):
        if v in (None, ""):
            return None
        from datetime import date
        date.fromisoformat(v)
        return v

    @field_validator("time")
    @classmethod
    def _time(cls, v):
        if v in (None, ""):
            return None
        parse_hm(v)
        return v

    @field_validator("sections")
    @classmethod
    def _sections(cls, v):
        for s in v or []:
            if s.get("type") not in SECTION_TYPES:
                raise ValueError(f"unknown section {s.get('type')}")
        return v


def _sched(request: Request):
    return request.app.state.svc.extras["scheduler"]


@router.get("/schedules")
async def list_schedules(request: Request):
    return {"items": _sched(request).list(), "status": _sched(request).status(),
            "sections": SECTION_TYPES, "conditions": CONDITIONS}


@router.post("/schedules", status_code=201)
async def create(body: ScheduleBody, request: Request):
    data = body.model_dump(exclude_none=True)
    data.setdefault("time", None)
    return _sched(request).save(data)


@router.get("/schedules/{sid}")
async def get_one(sid: str, request: Request):
    s = _sched(request).get(sid)
    return s or JSONResponse({"error": "not_found"}, status_code=404)


@router.patch("/schedules/{sid}")
async def update(sid: str, body: ScheduleBody, request: Request):
    if not _sched(request).get(sid):
        return JSONResponse({"error": "not_found"}, status_code=404)
    data = body.model_dump(exclude_unset=True)
    return _sched(request).save(data, sid)


@router.delete("/schedules/{sid}")
async def delete(sid: str, request: Request):
    return {"ok": _sched(request).delete(sid)}


@router.post("/schedules/{sid}/run", status_code=201)
async def run_now(sid: str, request: Request):
    return {"message": await _sched(request).run_now(sid)}


@router.post("/schedules/preview")
async def preview(body: ScheduleBody, request: Request):
    svc = request.app.state.svc
    data = {"sections": body.sections or [], "conditions": body.conditions or [],
            "cut_lines": body.cut_lines is not False}
    doc = await _sched(request).preview_doc(data)
    res = await asyncio.to_thread(svc.renderer.render, doc)
    return Response(await asyncio.to_thread(res.png), media_type="image/png",
                    headers={"X-Wot-Rows": str(res.rows), "X-Wot-Length-Mm": f"{res.rows / 8:.0f}",
                             "X-Wot-Coverage": f"{res.coverage:.3f}", "Cache-Control": "no-store"})


@router.get("/scheduler")
async def status(request: Request):
    return _sched(request).status()


# ----------------------------------------------------------- sources --
class PlaceBody(BaseModel):
    place: str = Field(min_length=2, max_length=80)


@router.post("/sources/weather/place")
async def set_place(body: PlaceBody, request: Request):
    src = request.app.state.svc.extras["sources"]
    try:
        res = await src.set_place(body.place)
    except Exception:
        return JSONResponse({"error": "unreachable", "message": "Can't reach the weather service right now."},
                            status_code=502)
    if not res:
        return JSONResponse({"error": "not_found", "message": "Couldn't find that place. Try a nearby town."},
                            status_code=404)
    return res


class MetOfficeKeyBody(BaseModel):
    api_key: str | None = Field(default=None, max_length=4000)  # None or "" = forget the key


@router.get("/sources/weather/metoffice")
async def metoffice_status(request: Request):
    key = request.app.state.svc.extras["sources"]._secrets().get("metoffice").get("api_key")
    return {"has_key": bool(key), "key_end": key[-4:] if key else None}


@router.post("/sources/weather/metoffice")
async def metoffice_key(body: MetOfficeKeyBody, request: Request):
    """Save (after checking it with a real forecast for the saved place) or forget the API key."""
    from ..sources.metoffice import MetOffice, MetOfficeError
    svc = request.app.state.svc
    src = svc.extras["sources"]
    key = (body.api_key or "").strip()
    if not key:
        src._secrets().set("metoffice", {"api_key": None})
        if svc.app_settings.get("weather").get("provider") == "metoffice":
            svc.app_settings.patch({"weather": {"provider": "open-meteo"}})
        return {"has_key": False}
    w = svc.app_settings.get("weather")
    if w.get("lat") is not None:
        mo = MetOffice(lambda: key, src.tz, None, src.http)
        try:
            await mo.forecast(w["lat"], w["lon"], w.get("place") or "Here", w.get("units", "C"))
        except MetOfficeError as exc:
            return JSONResponse({"error": "rejected", "message": str(exc)}, status_code=400)
        except Exception:
            return JSONResponse({"error": "unreachable", "message": "Can't reach the Met Office right now. Check the key and try again."},
                                status_code=502)
    src._secrets().set("metoffice", {"api_key": key})
    src._weather_cache = None
    return {"has_key": True, "key_end": key[-4:], "checked": w.get("lat") is not None}


@router.get("/sources/weather")
async def weather_now(request: Request):
    f, stale = await request.app.state.svc.extras["sources"].weather()
    return {"forecast": f.to_dict() if f else None, "stale_minutes": stale}


@router.get("/sources/status")
async def sources_status(request: Request):
    src = request.app.state.svc.extras["sources"]
    return {"sources": src.status(), "google": src.google.status()}
