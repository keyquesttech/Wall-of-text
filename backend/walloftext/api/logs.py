"""Settings › Logs: read, download and clear the app's own log (store/eventlog.py)."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from ..store.eventlog import CATEGORIES, LEVELS

router = APIRouter(prefix="/api/logs")


def _log(request: Request):
    return request.app.state.svc.extras["eventlog"]


@router.get("")
async def entries(request: Request, category: str | None = Query(default=None, pattern="^[a-z]+$"),
                  level: str | None = Query(default=None, pattern="^(info|warning|error)$"),
                  q: str | None = Query(default=None, max_length=100), before: int | None = None,
                  limit: int = Query(default=100, ge=1, le=500)):
    return {"entries": _log(request).list(category if category in CATEGORIES else None, level, q, before, limit),
            "categories": list(CATEGORIES), "levels": list(LEVELS)}


@router.get("/summary")
async def summary(request: Request):
    return _log(request).counts()


@router.delete("")
async def clear(request: Request):
    n = _log(request).clear()
    _log(request).add("system", "The log was cleared.")
    return {"deleted": n}


@router.get("/download")
async def download(request: Request):
    """The whole log as a plain text file, oldest first."""
    log = _log(request)
    rows, before = [], None
    while True:
        part = log.list(before=before, limit=500)
        if not part:
            break
        rows += part
        before = part[-1]["id"]
    tz = request.app.state.svc.extras["sources"].tz()
    lines = [f"{datetime.fromtimestamp(r['ts'], tz):%Y-%m-%d %H:%M:%S}  {r['level'].upper():7}  {r['category']:9}  {r['message']}"
             for r in reversed(rows)]
    name = f"walloftext-log-{datetime.now(tz):%Y%m%d-%H%M}.txt"
    return Response("\n".join(lines) + "\n", media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
