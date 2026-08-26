"""应用入口。"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import scheduler
from app.config import BASE_DIR, settings
from app.db import SessionLocal, init_db
from app.deps import RedirectToLogin
from app.routers import (
    admin, ai, auth, coaching, customers, dashboard, deliverables, reports, salon, training, weekly,
)
from app.services.notify import build_calendar
from app.services.scoring import ensure_thresholds
from app.templating import render

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("peipao")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        ensure_thresholds(db)
        created = build_calendar(db)
        if created:
            log.info("生成 90 天日历条目 %s 条", created)
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title=settings.app_name, lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")

for r in (auth, dashboard, weekly, customers, deliverables, training, coaching, salon,
          reports, ai, admin):
    app.include_router(r.router)


@app.exception_handler(RedirectToLogin)
async def redirect_to_login(request: Request, exc: RedirectToLogin):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    """业务异常渲染成页面，而不是把 JSON 甩给使用者。"""
    if request.url.path.startswith("/api"):
        raise exc
    user = None
    try:
        from app.deps import get_current_user
        from app.db import get_db

        gen = get_db()
        db = next(gen)
        try:
            user = get_current_user(request, db)
        finally:
            gen.close()
    except Exception:
        user = None

    return render(
        request, "error.html",
        {"user": user, "message": exc.detail, "status": exc.status_code},
        status_code=exc.status_code,
    )


@app.get("/healthz")
def healthz():
    return {"status": "ok", "cohort": settings.cohort_name}
