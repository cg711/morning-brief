from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import house_limits as house_limits_module
from . import peeks
from . import auth, budget_render, budget_routes, daily_routes, daily_worker, db, deepdive_render, deepdive_routes, house_public, house_render, house_routes, inbox_routes, notes_routes, notify, pipeline, podcast, retention, scheduler, share_routes
from .config import PRICES, TZ, Settings

PKG = Path(__file__).resolve().parent
COVER = PKG / "static" / "cover.png"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FUNNEL_HEADER = "tailscale-funnel-request"
PUBLIC_PREFIXES = ("/s/", "/h/")
FEED_PREFIXES = ("/feed/", "/audio/")
LONG_MINUTES = 30
STAGE_LABELS = {"starting": "Starting", "fetching": "Gathering stories", "waiting": "Waiting for the writer",
                "selecting": "Picking stories", "reading": "Picking stories", "speaking": "Speaking",
                "publishing": "Publishing"}
templates = Jinja2Templates(directory=PKG / "templates")
templates.env.globals["peeks"] = peeks


@functools.lru_cache(maxsize=None)
def static_url(name: str) -> str:
    """A /static URL that changes with the file: browsers otherwise keep showing the old copy after a deploy."""
    return f"/static/{name}?v={hashlib.sha256((PKG / 'static' / name).read_bytes()).hexdigest()[:10]}"


templates.env.globals["static_url"] = static_url


def _configure_logging() -> None:
    """Send morning_brief.* INFO logs to stderr (uvicorn configures only its own loggers)."""
    logger = logging.getLogger("morning_brief")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    # phonemizer logs a harmless "words count mismatch" WARNING for nearly every passage.
    logging.getLogger("phonemizer").setLevel(logging.ERROR)


def _duration(seconds: float) -> str:
    total = round(seconds)
    return f"{total // 60}:{total % 60:02d}"


def _local(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(TZ).strftime("%b %-d, %-I:%M %p")


def create_app(settings: Settings | None = None, *, clock=None, start_run=None, start_render=None,
                start_scheduler=True, notifier=None, start_daily_publish=None,
                start_house=None, house_limits=None, start_budget_render=None) -> FastAPI:
    _configure_logging()
    settings = settings or Settings.from_env()
    clock = clock or (lambda: datetime.now(timezone.utc))
    notifier = notifier or notify.send
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    db.migrate(conn)
    daily_worker.fail_interrupted(conn, clock())
    # Mostly overlaps fail_interrupted above for a past date; the 3 AM prune is where the sweep does real work.
    daily_worker.sweep_stuck(settings, conn, clock())
    db.fail_interrupted_runs(conn, clock().isoformat())
    start_run = start_run or (lambda trigger: scheduler.start_background_run(settings, trigger))
    start_render = start_render or (lambda topic_id: deepdive_render.start(settings, topic_id, notify=notifier))
    start_daily_publish = start_daily_publish or (lambda d: daily_worker.start_publish(settings, d))
    start_house = start_house or (lambda: house_render.start(settings, notify=notifier))
    start_budget_render = start_budget_render or (lambda job_id: budget_render.start(settings, job_id, notify=notifier))
    limits = house_limits or house_limits_module.HouseLimits()
    settings.deep_dives_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sched = None
        if start_scheduler:
            sched = scheduler.build(settings, conn, clock, start_run, notifier)
            sched.start()
            scheduler.catch_up(settings, conn, clock, start_run)
            deepdive_render.resume(settings, conn, notify=notifier)
            budget_render.resume(settings, conn, notify=notifier)
        yield
        if sched:
            sched.shutdown(wait=False)

    app = FastAPI(title="Morning Brief", lifespan=lifespan)
    app.state.conn, app.state.settings, app.state.clock, app.state.start_run = conn, settings, clock, start_run
    app.state.start_render = start_render
    app.state.notifier = notifier
    app.state.house_limits = limits
    app.mount("/static", StaticFiles(directory=PKG / "static"), name="static")

    secret = auth.load_secret(settings.data_dir) if settings.login_enabled else b""
    limiter = auth.FailureLimiter()

    def logged_in(request: Request) -> bool:
        return auth.verify(secret, settings.ui_password, request.cookies.get(auth.COOKIE),
                           int(clock().timestamp()))

    # Registered before funnel_guard, so it runs after it (Starlette runs the last-added middleware first).
    @app.middleware("http")
    async def login_guard(request: Request, call_next):
        path = request.url.path
        if not settings.login_enabled or path == "/login" or path.startswith(auth.OPEN_PREFIXES):
            return await call_next(request)
        if logged_in(request):
            return await call_next(request)
        if "hx-request" in request.headers:
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        target = path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?{urlencode({'next': target})}", status_code=303)

    funnel_allowed = PUBLIC_PREFIXES + (FEED_PREFIXES if settings.funnel_feeds else ())

    @app.middleware("http")
    async def funnel_guard(request: Request, call_next):
        # Requests arriving through Tailscale Funnel may only reach share links (and feeds with FUNNEL_FEEDS=1).
        if FUNNEL_HEADER in request.headers and not request.url.path.startswith(funnel_allowed):
            return Response(status_code=404)
        return await call_next(request)

    def today_str() -> str:
        return clock().astimezone(TZ).date().isoformat()

    def check_token(token: str) -> None:
        if not secrets.compare_digest(token.encode(), settings.feed_token.encode()):
            raise HTTPException(404)

    def check_date(value: str) -> None:
        if not DATE_RE.match(value):
            raise HTTPException(404)

    def check_hx_request(request: Request) -> None:
        # htmx always sends this header; a cross-site form or fetch can't set it without a CORS
        # preflight, so its absence means the request did not come from our own page.
        if "hx-request" not in request.headers:
            raise HTTPException(403)

    def login_page(request: Request, target: str, error: str | None = None, status: int = 200):
        return templates.TemplateResponse(request, "login.html",
                                          {"next": target, "error": error, "days": settings.session_days},
                                          status_code=status)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = "/"):
        target = auth.safe_next(next)
        if not settings.login_enabled or logged_in(request):
            return RedirectResponse(target if settings.login_enabled else "/", status_code=303)
        return login_page(request, target)

    @app.post("/login", response_class=HTMLResponse)
    async def login(request: Request):
        if not settings.login_enabled:
            return RedirectResponse("/", status_code=303)
        form = await request.form()
        target = auth.safe_next(str(form.get("next", "/")))
        now = clock().timestamp()
        if limiter.blocked(now):
            return login_page(request, target, "Too many attempts. Try again in a few minutes.", 429)
        supplied = str(form.get("password", "")).encode()
        if not secrets.compare_digest(supplied, settings.ui_password.encode()):
            limiter.record_failure(now)
            return login_page(request, target, "Wrong password.", 401)
        max_age = settings.session_days * 86400
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(auth.COOKIE, auth.sign(secret, settings.ui_password, int(now) + max_age),
                            max_age=max_age, path="/", httponly=True, samesite="strict")
        return response

    @app.post("/logout")
    def logout(request: Request):
        check_hx_request(request)
        response = Response(status_code=204, headers={"HX-Redirect": "/login"})
        response.delete_cookie(auth.COOKIE, path="/", httponly=True, samesite="strict")
        return response

    dd_router = deepdive_routes.make_router(
        settings=settings, conn=conn, templates=templates, clock=clock, start_render=start_render,
        check_token=check_token, check_hx_request=check_hx_request, notifier=notifier,
    )
    app.include_router(dd_router)
    app.include_router(share_routes.make_router(settings=settings, conn=conn, templates=templates,
                                                episode_view=dd_router.episode_view))

    app.include_router(inbox_routes.make_router(settings=settings, conn=conn, clock=clock))

    notes_router = notes_routes.make_router(settings=settings, conn=conn, templates=templates, clock=clock,
                                            check_hx_request=check_hx_request)
    app.include_router(notes_router)
    house_router = house_routes.make_router(
        settings=settings, conn=conn, templates=templates, clock=clock, check_hx_request=check_hx_request,
        check_token=check_token, start_house=start_house)
    app.include_router(house_router)
    house_public_router = house_public.make_router(settings=settings, conn=conn, templates=templates, clock=clock,
                                                   limits=limits)
    house_public.add_catch_alls(house_public_router)
    app.include_router(house_public_router)

    budget_router = budget_routes.make_router(settings=settings, conn=conn, clock=clock,
                                              check_worker=dd_router.check_worker, start_render=start_budget_render,
                                              templates=templates, check_token=check_token)
    app.include_router(budget_router)

    app.include_router(daily_routes.make_router(
        settings=settings, conn=conn, clock=clock, check_worker=dd_router.check_worker,
        start_publish=start_daily_publish))

    def episode_view(row) -> dict:
        script = json.loads(row["script_json"])
        sources = {r["item_id"]: dict(r) for r in db.episode_sources(conn, row["date"])}
        version = int(datetime.fromisoformat(row["updated_at"]).timestamp())
        return {
            "date": row["date"],
            "version": version,
            "title": podcast.episode_title(row["date"]),
            "duration": _duration(row["duration_s"]),
            "audio_url": f"/audio/{settings.feed_token}/{row['date']}.mp3?v={version}",
            "intro": script["intro"],
            "outro": script["outro"],
            "segments": [
                {"headline": s["headline"], "text": s["text"],
                 "sources": [sources[i] for i in s["item_ids"] if i in sources]}
                for s in script["segments"]
            ],
        }

    def today_view(force_generating: bool = False) -> dict:
        if not settings.daily_brief:
            return {"state": "off", "title": podcast.episode_title(today_str())}
        date = today_str()
        now = clock()
        episode = db.get_episode(conn, date)
        run = db.latest_run_for(conn, date)
        job = daily_worker.get_job(conn, date) if settings.worker_mode else None
        if job is not None and job["status"] in ("waiting", "claimed", "speaking"):
            # follow the live job, not a newer refused or failed regather
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (job["run_id"],)).fetchone()
        view = {"title": podcast.episode_title(date), "run_at": settings.run_at.strftime("%-I:%M %p"),
                "ready_by": settings.ready_by.strftime("%-I:%M %p"), "worker": settings.worker_mode,
                "episode": None, "error": None, "stage": "starting", "stage_label": "Starting", "minutes": 0,
                "long": False, "feed_errors": []}
        running = run is not None and run["status"] == "running"
        if force_generating or running:
            view["state"] = "generating"
            if running:
                stage = run["stage"]
                minutes = max(0, int((now - datetime.fromisoformat(run["started_at"])).total_seconds() // 60))
                stage_start = run["started_at"]
                if job is not None and job["run_id"] == run["id"]:
                    if stage == "writing" and job["claimed_at"]:
                        stage_start = job["claimed_at"]
                    elif stage in ("speaking", "publishing"):
                        stage_start = job["updated_at"]
                stage_minutes = (now - datetime.fromisoformat(stage_start)).total_seconds() // 60
                past_ready = settings.worker_mode and now.astimezone(TZ).time() > settings.ready_by
                label = STAGE_LABELS.get(stage, stage)
                if stage == "writing":
                    label = "The writer is writing" if settings.worker_mode else "Writing"
                view.update(stage=stage, stage_label=label, minutes=minutes,
                            long=(stage != "waiting" and stage_minutes > LONG_MINUTES)
                            or (stage in ("waiting", "writing") and past_ready))
            if episode:
                view["episode"] = episode_view(episode)
        elif episode:
            view["state"] = "ready"
            view["episode"] = episode_view(episode)
            if run and run["status"] == "failed" and run["started_at"] > episode["updated_at"]:
                view["error"] = run["error"]
        elif job is not None and job["status"] == "missed":
            view["state"] = "missed"
            view["error"] = job["error"] or "the writer didn't run"
        elif settings.worker_mode and job is None and db.get_state(conn, "daily_missed_date") == date:
            view["state"] = "missed"
            view["error"] = "no stories were gathered"
        elif run and run["status"] == "failed":
            view["state"] = "failed"
            view["error"] = run["error"]
            view["feed_errors"] = json.loads(run["feed_errors"])
        else:
            view["state"] = "waiting"
        return view

    def month_cost() -> float:
        first = clock().astimezone(TZ).date().replace(day=1).isoformat()
        total = 0.0
        for row in db.usage_by_model(conn, since_date=first):
            price_in, price_out = PRICES.get(row["model"], (0.0, 0.0))
            total += row["input_tokens"] / 1e6 * price_in + row["output_tokens"] / 1e6 * price_out
        return total

    def render_today(request: Request, force_generating: bool = False) -> HTMLResponse:
        return templates.TemplateResponse(request, "partials/today.html",
                                          {"today": today_view(force_generating)})

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        today = today_str()
        last = db.latest_run(conn)
        today_v, dd, nc = today_view(), dd_router.section_view(), notes_router.view()
        return templates.TemplateResponse(request, "index.html", {
            "today": today_v,
            "past": [episode_view(r) for r in db.list_episodes(conn) if r["date"] < today],
            "feed_url": f"{settings.public_base_url}/feed/{settings.feed_token}.xml",
            "deep_feed_url": f"{settings.public_base_url}/feed/deep-dives/{settings.feed_token}.xml",
            "dd": dd,
            "nc": nc,
            "ribbon": peeks.ribbon_items(today=today_v, dd=dd, nc=nc, now=clock().astimezone(TZ)),
            "hs": house_router.view(),
            "bg": budget_router.view(),
            "month_cost": month_cost(),
            "last_run": f"{last['status']} {_local(last['started_at'])}" if last else None,
            "claude_offline": settings.claude_offline,
            "login_enabled": settings.login_enabled,
        })

    @app.get("/partials/today", response_class=HTMLResponse)
    def today_partial(request: Request):
        return render_today(request)

    @app.post("/generate", response_class=HTMLResponse)
    def generate(request: Request):
        check_hx_request(request)
        if not settings.daily_brief:
            raise HTTPException(409, "daily brief is off")
        started = app.state.start_run("manual")
        return render_today(request, force_generating=started or pipeline.is_running())

    @app.delete("/episodes/{date}", response_class=HTMLResponse)
    def delete_episode(request: Request, date: str):
        check_hx_request(request)
        check_date(date)
        retention.delete_episode(conn, settings.audio_dir, date)
        if date == today_str():
            return render_today(request)
        return HTMLResponse("")

    @app.get("/feed/cover.png")
    def cover():
        return FileResponse(COVER, media_type="image/png")

    @app.get("/feed/{token}.xml")
    def feed(token: str):
        check_token(token)
        episodes = []
        for row in db.list_episodes(conn):
            sources = [dict(r) for r in db.episode_sources(conn, row["date"])]
            episodes.append({**dict(row), "description": podcast.describe(json.loads(row["script_json"]), sources)})
        xml = podcast.build_feed(episodes, settings.public_base_url, settings.feed_token)
        return Response(xml, media_type="application/rss+xml")

    @app.get("/audio/{token}/{date}.mp3")
    def audio(token: str, date: str):
        check_token(token)
        check_date(date)
        path = settings.audio_dir / f"{date}.mp3"
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="audio/mpeg")

    return app
