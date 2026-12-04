"""Synthetic aviation demo and authenticated HTTP adapters over the read API."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import hmac
import importlib.util
import json
import logging
import math
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections import OrderedDict, deque
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

try:  # ZeroGPU Spaces refuse to start without a @spaces.GPU function; elsewhere `spaces` is absent
    import spaces

    _gpu = spaces.GPU
except ImportError:

    def _gpu(*args: Any, **kwargs: Any):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return lambda fn: fn


@_gpu(duration=1)
def _startup_check_stub() -> None:
    """Never called. It exists only so a ZeroGPU Space passes its startup check; nothing here
    uses a GPU."""


BATCH_SIZES = (75, 80)
WINDOW_START = "2026-10-29T12:00:00Z"
WINDOW_END = "2026-10-29T12:15:00Z"
LATEST = "latest"
# Live mode expires old snapshots every N successful appends, keeping Settings.expire_retain_last
# (default 10, ~10 min at 60 s polls): far longer than a map read pinned to the latest one.
# ponytail: table peaks at retain_last + N snapshots; expire every poll if metadata still drags.
EXPIRE_EVERY_BATCHES = 10


class Backend:
    """The throwaway warehouse plus the in-process read API, with a lock around every call."""

    def __init__(self, workdir: Path | None = None, *, settings=None, source=None) -> None:
        """``source`` overrides the live OpenSky source in opensky mode (tests inject a stub)."""
        from fastapi.testclient import TestClient

        from rtdp.api.app import create_app
        from rtdp.config import Settings, StorageBackend
        from rtdp.ingest import run_ingest
        from rtdp.sources.base import PrefetchedSource, RawBatch

        self.settings = settings or Settings(_env_file=None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ingest_thread = None
        self.ingest_summary = []
        self.rows_ingested = 0
        self.workdir = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="rtdp-space-"))
        self.settings = self.settings.model_copy(
            update={
                "storage_backend": StorageBackend.FILE,
                "local_warehouse_dir": self.workdir / "warehouse",
                "catalog_db_path": self.workdir / "warehouse" / "catalog.db",
            }
        )
        live = self.settings.demo_data_mode == "opensky"
        if not live:
            records = fixture_records()
            for number, batch in enumerate((records[:75], records[75:]), 1):
                result = run_ingest(
                    self.settings,
                    PrefetchedSource(
                        "opensky_synthetic_demo", RawBatch(batch, "opensky_synthetic_demo")
                    ),
                )
                self.ingest_summary.append(
                    {
                        "batch": number,
                        "rows_in_batch": result.dq.n_rows,
                        "rows_written": result.rows_written,
                        "dq_failure_cases": result.dq.n_failures,
                        "dq_warning_cases": result.dq.n_warnings,
                    }
                )
        self._client = TestClient(create_app(self.settings))
        # Enter first: the app's startup builds the catalog tables, so the writer never races it.
        self._client.__enter__()
        if live:
            if source is None:
                from rtdp.sources.opensky import OpenSkyLiveSource

                source = OpenSkyLiveSource(self.settings)
            self._ingest_thread = threading.Thread(
                target=self._ingest_forever, args=(source,), name="rtdp-ingest", daemon=True
            )
            self._ingest_thread.start()

    def _ingest_forever(self, source) -> None:
        """Poll ``source`` with the stream loop until ``close()``.

        ponytail: appends are not serialized with reads. Iceberg commits swap the metadata
        pointer atomically after the files are written, every request reloads the table, and
        the map pins one snapshot; what's left is a SQLite busy window that surfaces as a
        transient 503 read or a failed tick that run_stream retries with backoff. Add a
        write-side lock only if those show up in logs.
        """
        from rtdp.maintenance import expire_snapshots
        from rtdp.query import load_bronze_table  # the table handle `rtdp maintain` expires
        from rtdp.stream import run_stream

        log = logging.getLogger(__name__)

        def sleep(seconds: float) -> None:
            if self._stop.wait(seconds):
                raise KeyboardInterrupt  # run_stream's clean-exit path

        appends = 0

        def on_batch(index: int, result) -> None:
            nonlocal appends
            self.ingest_summary.append(
                {
                    "batch": index + 1,
                    "source": source.name,
                    "rows_in_batch": result.dq.n_rows,
                    "rows_written": result.rows_written,
                    "dq_failure_cases": result.dq.n_failures,
                    "dq_warning_cases": result.dq.n_warnings,
                }
            )
            self.rows_ingested += result.rows_written
            del self.ingest_summary[:-50]  # keep the DQ panel to recent batches
            appends += 1
            if appends % EXPIRE_EVERY_BATCHES == 0:
                try:  # same thread as the appends, so expiry never races an ingest commit
                    table = load_bronze_table(self.settings)
                    expire_snapshots(table, retain_last=self.settings.expire_retain_last)
                except Exception as exc:
                    log.error("snapshot expiry failed: %s", type(exc).__name__)

        def on_error(index: int, exc: Exception) -> None:
            log.error("live ingest poll %d failed: %s", index, type(exc).__name__)

        try:
            run_stream(
                self.settings,
                source,
                interval_seconds=self.settings.stream_interval_seconds,
                sleep=sleep,
                on_batch=on_batch,
                on_error=on_error,
            )
        except Exception as exc:
            log.error("live ingest stopped: %s", type(exc).__name__)

    def get(self, url: str, **kwargs):
        with self._lock:
            return self._client.get(url, **kwargs)

    def call(self, path: str, **params: Any) -> dict:
        """One read-only GET through the real routes. Returns the endpoint called and the reply."""
        clean = {k: v for k, v in params.items() if v is not None}
        resp = self.get(path, params=clean)
        url = resp.request.url
        endpoint = f"GET {url.path}" + (f"?{url.query.decode()}" if url.query else "")
        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text}
        return {"endpoint": endpoint, "status": resp.status_code, "response": body}

    def snapshot_choices(self) -> list[str]:
        snapshots = self.call("/snapshots")["response"]
        ids = [str(s["snapshot_id"]) for s in snapshots] if isinstance(snapshots, list) else []
        return [LATEST, *ids]

    def dq_summary(self) -> dict:
        return {
            "endpoint": "computed at ingest (not an API endpoint)",
            "status": None,
            "response": {
                "note": "Stage 1 data-quality gate results for the two startup batches"
                if self._ingest_thread is None
                else "Stage 1 data-quality gate results for recent live batches",
                "batches": self.ingest_summary,
            },
        }

    def close(self) -> None:
        self._stop.set()
        if self._ingest_thread is not None:
            # A poll in flight finishes first (OpenSky requests time out after 30 s).
            self._ingest_thread.join(timeout=60)
        client, self._client = self._client, None
        if client is None:  # already closed
            return
        try:
            client.__exit__(None, None, None)
        finally:
            # Drop the last reference to the app (and its cached catalog) so collection closes
            # SQLite's handle; Windows cannot delete an open file.
            del client
            gc.collect()
            if self.workdir is not None:
                shutil.rmtree(self.workdir, ignore_errors=True)


def _as_snapshot_id(choice: str | None) -> int | None:
    return None if not choice or choice == LATEST else int(choice)


def build_ui(backend: Backend):
    """The Gradio Blocks UI (gradio is imported here so the backend works without it)."""
    import gradio as gr

    def show(result: dict) -> tuple[str, dict]:
        status = f" -> HTTP {result['status']}" if result["status"] is not None else ""
        return f"{result['endpoint']}{status}", result["response"]

    def health() -> tuple[str, dict]:
        return show(backend.call("/health"))

    def livez() -> tuple[str, dict]:
        return show(backend.call("/livez"))

    def snapshots() -> tuple[str, dict]:
        return show(backend.call("/snapshots"))

    def counts(interval: str, by_country: bool, snapshot: str) -> tuple[str, dict]:
        return show(
            backend.call(
                "/stats/flights-per-interval",
                interval=interval,
                group_by="origin_country" if by_country else None,
                as_of_snapshot_id=_as_snapshot_id(snapshot),
            )
        )

    def flights(limit: int, snapshot: str) -> tuple[str, dict]:
        return show(
            backend.call("/flights", limit=int(limit), as_of_snapshot_id=_as_snapshot_id(snapshot))
        )

    def dq() -> tuple[str, dict]:
        return show(backend.dq_summary())

    live = backend.settings.demo_data_mode == "opensky"
    mode_copy = (
        "**Live OpenSky data.** A background thread appends the latest aircraft states to an "
        "Apache Iceberg table in this Space's local, ephemeral warehouse; data resets when "
        "the Space restarts or sleeps."
        if live
        else "**Synthetic data only.** Two coherent synthetic batches were ingested into an "
        "Apache Iceberg table when this Space started."
    )
    title = "live OpenSky data" if live else "synthetic data"
    with gr.Blocks(title=f"rtdp read API demo ({title})") as demo:
        gr.Markdown(
            "# rtdp read API demo\n"
            f"{mode_copy} Each button calls one read-only "
            "endpoint of the real FastAPI app, in-process. The agent uses authenticated "
            "demo transport, and "
            "nothing on this page writes data. The warehouse lives on a local `file://` path, "
            "a dev/CI convenience only, not the target architecture."
        )
        called = gr.Textbox(label="Endpoint called", interactive=False)
        reply = gr.JSON(label="Response")
        outputs = [called, reply]
        snapshot = gr.Dropdown(
            choices=backend.snapshot_choices(), value=LATEST, label="Read snapshot (time travel)"
        )
        with gr.Row():
            gr.Button("/health").click(health, None, outputs, api_name="health")
            gr.Button("/livez").click(livez, None, outputs, api_name="livez")
            gr.Button("/snapshots").click(snapshots, None, outputs, api_name="snapshots")
            gr.Button("Data-quality summary (at ingest)").click(dq, None, outputs, api_name="dq")
        with gr.Row():
            interval = gr.Radio(["day", "hour"], value="day", label="Interval")
            by_country = gr.Checkbox(value=False, label="Group by origin country")
            gr.Button("/stats/flights-per-interval").click(
                counts, [interval, by_country, snapshot], outputs, api_name="counts"
            )
        with gr.Row():
            limit = gr.Slider(1, 20, value=5, step=1, label="Rows")
            gr.Button("/flights").click(flights, [limit, snapshot], outputs, api_name="flights")
    return demo


def fixture_records() -> list[dict]:
    """Five historical synthetic tracks shared by the map and agent."""
    starts = [(-5, 51.6), (-0.7, 54), (0.2, 49.7), (4, 48.1), (7.4, 53.8)]
    ends = [(-1.7, 52), (2.3, 53.2), (3.6, 50.8), (6.5, 49.5), (9.8, 52.7)]
    epoch = int(datetime.fromisoformat(WINDOW_START.replace("Z", "+00:00")).timestamp())
    bearings, speeds = [], []
    for start, end in zip(starts, ends, strict=True):
        lat1, lat2 = map(math.radians, (start[1], end[1]))
        dlon = math.radians(end[0] - start[0])
        dlat = lat2 - lat1
        hav = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        speeds.append(6371000 * 2 * math.asin(math.sqrt(hav)) / 900)
        bearings.append(
            math.degrees(
                math.atan2(
                    math.sin(dlon) * math.cos(lat2),
                    math.cos(lat1) * math.sin(lat2)
                    - math.sin(lat1) * math.cos(lat2) * math.cos(dlon),
                )
            )
            % 360
        )
    rows = []
    for step in range(31):
        for aircraft, (start, end) in enumerate(zip(starts, ends, strict=True), 1):
            rows.append(
                dict(
                    icao24=f"f0000{aircraft}",
                    callsign=f"DEMO0{aircraft}",
                    origin_country="Synthetic",
                    time_position=epoch + step * 30,
                    last_contact=epoch + step * 30,
                    longitude=round(start[0] + (end[0] - start[0]) * step / 30, 6),
                    latitude=round(start[1] + (end[1] - start[1]) * step / 30, 6),
                    baro_altitude=10000.0,
                    geo_altitude=10100.0,
                    on_ground=False,
                    velocity=speeds[aircraft - 1],
                    true_track=bearings[aircraft - 1],
                    vertical_rate=0.0,
                    squawk="1000",
                    spi=False,
                    position_source=0,
                    category=4,
                )
            )
    return rows


def browser_value(value):
    """Keep snapshot identifiers exact at the JavaScript boundary."""
    if is_dataclass(value):
        value = asdict(value)
    if isinstance(value, dict):
        return {
            key: (str(item) if "snapshot_id" in key and item is not None else browser_value(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [browser_value(item) for item in value]
    return value


STREAM_KEEPALIVE_SECONDS = 15
SESSION_HEADER = "X-Demo-Session"
SESSION_TTL_SECONDS = 1800
MAX_SESSIONS = 50
MAX_SESSION_QUESTIONS = 10
HISTORY_QUESTIONS = 4
PROPOSAL_TTL_SECONDS = 300
REFRESH_ACTION = "refresh_map"
REFRESH_DESCRIPTION = "Refresh the map from the latest table snapshot."
REFRESH_TOOL_DEFINITION = {
    "type": "function",
    "function": {
        "name": "refresh_map",
        "description": (
            "Propose refreshing the demo map from the latest table snapshot. This only proposes "
            "it: a person must approve it in the demo UI before it runs, and they may reject it. "
            "Use it only when the user asks to refresh or update the map."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
# ponytail: memory ceiling. Per-session state is bounded by MAX_SESSION_QUESTIONS x the existing
# per-question caps (8 tool calls x 100 rows), compacted to one checkpoint; the total by
# MAX_SESSIONS. Upgrade path: a byte cap per session if it shows up in memory graphs.


def _in_memory_saver():
    from langgraph.checkpoint.memory import InMemorySaver

    return InMemorySaver()


def _fail(status, code, message):
    raise HTTPException(status, detail={"code": code, "message": message})


def public_proposal(pending):
    return {"id": pending["id"], "action": REFRESH_ACTION, "description": REFRESH_DESCRIPTION}


class Session:
    """One conversation: an id and a private checkpoint saver holding only thread ``demo``."""

    thread_id = "demo"

    def __init__(self, session_id, new_saver, now):
        self.id = session_id
        self._new_saver = new_saver
        self.saver = new_saver()
        self.questions = 0
        self.last_used = now
        self.pending = None  # {"id", "interrupts", "question", "created"} awaiting a decision
        self.decided = set()
        self.expired = set()

    def reset(self):
        """Drop the history; the id and question count stay."""
        self.saver = self._new_saver()

    def compact(self):
        """Keep only the latest checkpoint, so the saver does not grow with every step."""
        config = {"configurable": {"thread_id": self.thread_id, "checkpoint_ns": ""}}
        latest = self.saver.get_tuple(config)
        if latest is None or latest.pending_writes:
            return
        fresh = self._new_saver()
        fresh.put(config, latest.checkpoint, latest.metadata, latest.checkpoint["channel_versions"])
        self.saver = fresh


class SessionStore:
    """In-process conversation sessions. Nothing is written to disk.

    Each session owns its own saver, so one conversation can never read another's history. The
    A session holds at most one pending approval proposal; ``claim`` spends it exactly once and
    the run resumes on the same saver and thread. Session ids are secrets: never log them.
    """

    def __init__(self, clock, new_saver=None):
        self._clock = clock
        self._new_saver = new_saver or _in_memory_saver
        self._sessions = OrderedDict()
        self._lock = threading.Lock()

    def _sweep(self, now):
        for key in [
            k for k, v in self._sessions.items() if now - v.last_used >= SESSION_TTL_SECONDS
        ]:
            del self._sessions[key]

    @staticmethod
    def _expire(session):
        session.expired.add(session.pending["id"])
        session.pending = None
        session.reset()

    def claim(self, supplied, proposal_id):
        """Spend a pending proposal. Never creates a session. Returns ``(session, proposal)``."""
        with self._lock:
            now = self._clock()
            self._sweep(now)
            session = self._sessions.get(supplied) if _SESSION_ID.fullmatch(supplied) else None
            pending = session.pending if session else None
            known = pending and pending["id"] == proposal_id
            if session is None or not (
                known or proposal_id in session.decided or proposal_id in session.expired
            ):
                _fail(404, "proposal_not_found", "This proposal is unknown or has expired.")
            if proposal_id in session.decided:
                _fail(409, "proposal_decided", "This proposal was already decided.")
            if known and now - pending["created"] >= PROPOSAL_TTL_SECONDS:
                self._expire(session)
            if proposal_id in session.expired:
                _fail(410, "proposal_expired", "This proposal expired. Ask again.")
            session.pending = None
            session.decided.add(proposal_id)
            session.last_used = now
            return session, pending

    def resolve(self, supplied):
        """Return the supplied session, or a new one if it is unknown, malformed or expired."""
        with self._lock:
            now = self._clock()
            self._sweep(now)
            if _SESSION_ID.fullmatch(supplied) and supplied in self._sessions:
                session = self._sessions[supplied]
                self._sessions.move_to_end(supplied)
            else:
                while len(self._sessions) >= MAX_SESSIONS:
                    self._sessions.popitem(last=False)
                session = Session(secrets.token_urlsafe(32), self._new_saver, now)
                self._sessions[session.id] = session
            if session.pending and now - session.pending["created"] >= PROPOSAL_TTL_SECONDS:
                self._expire(session)
            if session.pending:
                raise HTTPException(
                    409,
                    detail={
                        "code": "decision_pending",
                        "message": "Approve or reject the proposed action first.",
                        "proposal": public_proposal(session.pending),
                    },
                )
            if session.questions >= MAX_SESSION_QUESTIONS:
                raise HTTPException(
                    409,
                    detail={
                        "code": "conversation_full",
                        "message": "This conversation reached its question limit. "
                        "Start a new conversation.",
                    },
                )
            session.questions += 1
            session.last_used = now
            return session


class _ClientGone(BaseException):
    """Raised inside the run when the stream consumer disconnected; BaseException so the
    agent run's ``except Exception`` handlers never classify it as a provider failure."""


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class Decision(BaseModel):
    proposal_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    decision: Literal["approve", "reject"]


def is_model_timeout(error: Exception) -> bool:
    """Recognize transport and optional SDK timeouts without requiring the SDK."""
    import httpx

    timeout_types = (TimeoutError, httpx.TimeoutException)
    try:
        from openai import APITimeoutError
    except ImportError:
        pass
    else:
        timeout_types += (APITimeoutError,)
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, timeout_types):
            return True
        current = current.__cause__ or current.__context__
    return False


def create_demo_app(backend: Backend, *, answer=None, clock=time.monotonic) -> FastAPI:
    """Authenticated demo transport; core read-API routes are unchanged.

    ``POST /demo/ask/stream`` streams the same run as Server-Sent Events (tool and text events,
    then one ``done`` or ``error``). It is demo transport only: no Stage 2A route.
    ``POST /demo/ask`` remains the non-streaming fallback.

    Conversation memory is opt-in: send an ``X-Demo-Session`` header (any value, e.g. ``new``) on
    either route. An unknown, malformed or expired id starts a new conversation; the response
    carries the id to send next time. Without the header every question is independent.

    With a session the agent may propose refreshing the map. The run then pauses (``complete``
    false, ``proposal`` set) and the session accepts nothing else until
    ``POST /demo/ask/decision`` approves or rejects it; that call resumes the same run.
    """
    from rtdp.telemetry import instrument_fastapi, span

    app = FastAPI()
    instrument_fastapi(app, backend.settings)
    admission = threading.Lock()
    cache_lock = threading.Lock()
    last_started = [float("-inf")]
    cached = [None, float("-inf")]
    failed_refresh = [float("-inf")]
    recent_runs = deque()
    sessions = SessionStore(clock)
    app.state.sessions = sessions

    def fail(status, code, message, headers=None):
        raise HTTPException(status, detail={"code": code, "message": message}, headers=headers)

    def authorize(request):
        token = backend.settings.demo_service_token
        if token is None or not token.get_secret_value():
            fail(503, "unconfigured", "Demo access is not configured.")
        supplied = request.headers.get("authorization", "")
        if not hmac.compare_digest(
            supplied.encode(), ("Bearer " + token.get_secret_value()).encode()
        ):
            fail(401, "unauthorized", "Demo access denied.")

    def model_configured():
        return bool(
            backend.settings.agent_base_url
            and backend.settings.agent_model
            and importlib.util.find_spec("langchain")
            and importlib.util.find_spec("langchain_openai")
        )

    class DemoGuard:
        """Authenticate /demo/* before reading any body; cap and replay POST bodies.

        Plain ASGI so the buffered body reaches the route through ``receive`` rather than
        Starlette's private request attributes.
        """

        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            from fastapi.responses import JSONResponse

            if scope["type"] != "http" or not scope["path"].startswith("/demo/"):
                return await self.inner(scope, receive, send)
            try:
                authorize(Request(scope))
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                return await response(scope, receive, send)
            if scope["method"] == "POST":
                body = bytearray()
                more = True
                while more:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body.extend(message.get("body", b""))
                    more = message.get("more_body", False)
                    if len(body) > 16000:
                        response = JSONResponse(
                            {"detail": {"code": "too_large", "message": "Question is too large."}},
                            status_code=413,
                        )
                        return await response(scope, receive, send)
                replayed = [False]
                upstream = receive

                async def receive():
                    if replayed[0]:
                        return await upstream()
                    replayed[0] = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}

            await self.inner(scope, receive, send)

    app.add_middleware(DemoGuard)

    @app.get("/demo/status")
    def status(request: Request):
        authorize(request)
        from fastapi.responses import JSONResponse

        try:
            ready = backend.call("/health")["status"] == 200
        except Exception as exc:
            logging.getLogger(__name__).error("demo readiness failure: %s", type(exc).__name__)
            ready = False
        result = {
            "status": "ready" if ready else "unavailable",
            "mode": backend.settings.demo_data_mode,
            "model_configured": model_configured(),
            "busy": admission.locked(),
        }
        if backend.settings.demo_data_mode == "opensky":
            batches = backend.ingest_summary[-1:]
            result["source"] = batches[0]["source"] if batches else None
            result["rows_ingested"] = backend.rows_ingested
        if not ready:
            result["detail"] = {"code": "unavailable", "message": "Read API is unavailable."}
        return JSONResponse(result, status_code=200 if ready else 503)

    def build_frame():
        """Read the latest snapshot into a map frame. Raises ``HTTPException`` or any error."""
        meta = backend.call("/meta")
        if meta["status"] != 200:
            fail(503, "unavailable", "Read API is unavailable.")
        snapshot = meta["response"]["current_snapshot_id"]
        if backend.settings.demo_data_mode == "synthetic":
            start, end = WINDOW_START, WINDOW_END
            expected_source = "opensky_synthetic_demo"
        else:
            now = datetime.now(UTC)
            start, end = (now - timedelta(minutes=15)).isoformat(), now.isoformat()
            expected_source = "opensky_live"
        rows, partial = [], False
        if snapshot is not None:
            page_size = min(1000, backend.settings.api_max_limit)
            offset = 0
            for _ in range(5):
                result = backend.call(
                    "/flights",
                    start=start,
                    end=end,
                    as_of_snapshot_id=snapshot,
                    limit=page_size,
                    offset=offset,
                )
                if result["status"] != 200:
                    fail(503, "unavailable", "Read API is unavailable.")
                items = result["response"]["items"]
                if result["response"].get("snapshot_id") != snapshot:
                    fail(503, "unavailable", "Snapshot changed during read.")
                rows.extend(row for row in items if row.get("source_name") == expected_source)
                offset += len(items)
                # Remote settings may clamp our requested page size. Only an
                # empty remote page proves completion; local limits are known.
                if not items or (
                    backend.settings.demo_data_mode == "synthetic" and len(items) < page_size
                ):
                    break
            else:
                partial = True
        fields = (
            "icao24",
            "callsign",
            "latitude",
            "longitude",
            "true_track",
            "time_position",
            "last_contact",
            "event_time",
            "ingest_time",
            "source_name",
            "origin_country",
            "baro_altitude",
            "geo_altitude",
            "on_ground",
            "velocity",
            "vertical_rate",
            "squawk",
            "spi",
            "position_source",
            "category",
        )
        frame = {
            "snapshot_id": str(snapshot) if snapshot is not None else None,
            "mode": backend.settings.demo_data_mode,
            "window": {"start": start, "end": end},
            "partial": partial,
            "observations": [{key: row.get(key) for key in fields} for row in rows],
        }
        return frame

    def force_refresh():
        """Rebuild the map now, ignoring the cache window and failure backoff. Read-only."""
        from rtdp.agent.runtime import ToolResult

        name, endpoint = REFRESH_ACTION, "demo:refresh_map"
        if not cache_lock.acquire(timeout=30):
            return ToolResult(
                tool_name=name,
                endpoint=endpoint,
                params={},
                ok=False,
                error="A map refresh is already in progress.",
            )
        try:
            frame = build_frame()
            cached[:] = [frame, clock()]
        except Exception as exc:
            failed_refresh[0] = clock()
            logging.getLogger(__name__).error("demo refresh failure: %s", type(exc).__name__)
            return ToolResult(
                tool_name=name, endpoint=endpoint, params={}, ok=False, error="Map refresh failed."
            )
        finally:
            cache_lock.release()
        return ToolResult(
            tool_name=name,
            endpoint=endpoint,
            params={},
            ok=True,
            snapshot_id=int(frame["snapshot_id"] or 0) or None,
            data={
                "mode": frame["mode"],
                "observations": len(frame["observations"]),
                "partial": frame["partial"],
            },
        )

    @app.get("/demo/map")
    def map_frame(request: Request):
        authorize(request)
        frame, cached_at = cached
        if frame is not None and clock() - cached_at < 30:
            return frame
        if clock() - failed_refresh[0] < 30:
            if frame is not None:
                return frame
            fail(503, "unavailable", "Map refresh is temporarily unavailable.")
        if not cache_lock.acquire(blocking=False):
            if frame is not None:
                return frame
            fail(503, "refresh_busy", "Map refresh is already in progress.")
        try:
            if cached[0] is not None and clock() - cached[1] < 30:
                return cached[0]
            try:
                frame = build_frame()
                cached[:] = [frame, clock()]
                return frame
            except HTTPException:
                failed_refresh[0] = clock()
                raise
            except Exception as exc:
                failed_refresh[0] = clock()
                logging.getLogger(__name__).error("demo map failure: %s", type(exc).__name__)
                fail(503, "unavailable", "Read API is unavailable.")
        finally:
            cache_lock.release()

    def start_run(request, body):
        """Shared pre-run checks. On success the admission lock is HELD; the caller releases it."""
        authorize(request)
        if not body.question.strip():
            fail(422, "invalid_question", "Enter a question.")
        if answer is None and not model_configured():
            fail(503, "unconfigured", "Agent model is not configured.")
        if not admission.acquire(blocking=False):
            fail(429, "busy", "The agent is busy. Try again shortly.")
        try:
            if clock() - last_started[0] < 10:
                fail(429, "cooldown", "Wait before asking another question.")
            while recent_runs and clock() - recent_runs[0] >= 3600:
                recent_runs.popleft()
            if len(recent_runs) >= 60:
                fail(429, "quota", "The demo hourly request budget is exhausted.")
            supplied = request.headers.get("x-demo-session")
            session = sessions.resolve(supplied) if supplied is not None else None
            recent_runs.append(clock())
            last_started[0] = clock()
            return run_settings(), session
        except BaseException:
            admission.release()
            raise

    def run_settings():
        # RTDP_AGENT_MAX_TURNS may raise the demo's 4-turn default, up to 10.
        turns = (
            backend.settings.agent_max_turns
            if "agent_max_turns" in backend.settings.model_fields_set
            else 4
        )
        return backend.settings.model_copy(
            update={
                "agent_max_turns": max(1, min(turns, 10)),
                "agent_max_tool_calls": 8,
                "agent_timeout_seconds": 30.0,
                "agent_max_rows": 100,
            }
        )

    def run_question(
        settings, question, on_event=None, stream_text=False, session=None, resume=None
    ):
        """Run one question. Returns ``(output, None)`` or ``(None, (status, code, message))``.

        ``on_event`` receives sanitized events; ``_ClientGone`` raised by it propagates.
        """
        events = []
        userinfo = re.compile(r"(?<=://)[^/\s@]+@")
        read_api = urlsplit(userinfo.sub("", backend.settings.agent_api_base_url))
        read_api_origin = f"{read_api.scheme}://{read_api.netloc}"

        def sanitize(value):
            if isinstance(value, dict):
                return {key: sanitize(item) for key, item in value.items()}
            if isinstance(value, list):
                return [sanitize(item) for item in value]
            if isinstance(value, str):
                return userinfo.sub("", value).replace(read_api_origin, "[read API]")
            return value

        def collect(event, data):
            data = browser_value(data)
            if event != "text":
                events.append({"event": event, "data": data})
            if on_event is not None:
                on_event(event, sanitize(data))

        extra = {"stream_text": True} if stream_text else {}
        with span("rtdp.demo.agent_request") as trace:
            try:
                execute = answer
                if execute is None:
                    from rtdp.agent.runtime import answer_question

                    execute = answer_question
                if session is not None:
                    extra.update(
                        checkpointer=session.saver,
                        thread_id=session.thread_id,
                        history_questions=HISTORY_QUESTIONS,
                        gated_tools=[(REFRESH_TOOL_DEFINITION, force_refresh)],
                    )
                if resume is not None:
                    extra["resume"] = resume
                try:
                    result = execute(settings, question, client=backend, on_event=collect, **extra)
                except BaseException:
                    if session is not None:
                        session.reset()  # an aborted run may leave half a tool exchange
                    raise
                if session is not None and result.approvals:
                    session.pending = {
                        "id": secrets.token_urlsafe(16),
                        "interrupts": [item["id"] for item in result.approvals],
                        "question": question,
                        "created": clock(),
                    }
                elif session is not None:
                    if (result.error or "").startswith("model refused"):
                        session.reset()
                    else:
                        session.compact()
                trace.set_attribute("complete", result.complete)
                output = browser_value(result)
                output.pop("approvals", None)
                output["proposal"] = (
                    public_proposal(session.pending) if session and session.pending else None
                )
                output["tool_events"] = events
                return sanitize(output), None
            except Exception as exc:
                logging.getLogger(__name__).error("demo agent failure: %s", type(exc).__name__)
                timeout = is_model_timeout(exc)
                internal = isinstance(exc, (ImportError, TypeError, AttributeError))
                code = "timeout" if timeout else "internal_error" if internal else "provider_error"
                trace.set_attribute("error_category", code)
                message = "The model request timed out." if timeout else "The model request failed."
                return None, (504 if timeout else 502, code, message)

    @app.post("/demo/ask")
    def ask(request: Request, body: Question, response: Response):
        settings, session = start_run(request, body)
        try:
            output, failure = run_question(settings, body.question.strip(), session=session)
        finally:
            admission.release()
        headers = {SESSION_HEADER: session.id} if session else None
        if failure is not None:
            fail(*failure, headers=headers)
        if headers:
            response.headers.update(headers)
        return output

    @app.post("/demo/ask/decision")
    def decide(request: Request, body: Decision, response: Response):
        authorize(request)
        if answer is None and not model_configured():
            fail(503, "unconfigured", "Agent model is not configured.")
        if not admission.acquire(blocking=False):
            fail(429, "busy", "The agent is busy. Try again shortly.")
        try:
            while recent_runs and clock() - recent_runs[0] >= 3600:
                recent_runs.popleft()
            if len(recent_runs) >= 60:
                fail(429, "quota", "The demo hourly request budget is exhausted.")
            session, proposal = sessions.claim(
                request.headers.get("x-demo-session") or "", body.proposal_id
            )
            recent_runs.append(clock())
            last_started[0] = clock()
            first, *rest = proposal["interrupts"]
            resume = {first: {"type": body.decision}, **{i: {"type": "reject"} for i in rest}}
            output, failure = run_question(
                run_settings(), proposal["question"], session=session, resume=resume
            )
        finally:
            admission.release()
        headers = {SESSION_HEADER: session.id}
        if failure is not None:
            fail(*failure, headers=headers)
        response.headers.update(headers)
        return output

    try:  # fastapi.sse needs FastAPI >= 0.135; older installs keep /demo/ask and skip streaming
        from fastapi.sse import KEEPALIVE_COMMENT, EventSourceResponse, format_sse_event
    except ImportError:
        logging.getLogger(__name__).warning("fastapi.sse unavailable: /demo/ask/stream disabled")
        return app

    @app.post("/demo/ask/stream")
    async def ask_stream(request: Request, body: Question):
        settings, session = start_run(request, body)
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        stop = threading.Event()

        def send(frame):
            if stop.is_set():
                raise _ClientGone
            try:
                loop.call_soon_threadsafe(queue.put_nowait, frame)
            except RuntimeError:  # event loop closed
                raise _ClientGone from None

        def worker():
            # Owns the admission lock from here on.
            try:
                output, failure = run_question(
                    settings,
                    body.question.strip(),
                    on_event=lambda k, d: send((k, d)),
                    stream_text=True,
                    session=session,
                )
                if failure is None:
                    if output["proposal"]:
                        send(("proposal", output["proposal"]))
                    send(("done", output))
                else:
                    send(("error", {"detail": {"code": failure[1], "message": failure[2]}}))
            except _ClientGone:
                pass
            except Exception as exc:
                logging.getLogger(__name__).error("demo stream failure: %s", type(exc).__name__)
                try:
                    send(
                        (
                            "error",
                            {
                                "detail": {
                                    "code": "internal_error",
                                    "message": "The model request failed.",
                                }
                            },
                        )
                    )
                except _ClientGone:
                    pass
            finally:
                admission.release()  # before the stream ends, so the next question is not "busy"
                try:
                    send(None)
                except _ClientGone:
                    pass

        try:
            threading.Thread(
                target=contextvars.copy_context().run, args=(worker,), daemon=True
            ).start()
        except BaseException:
            admission.release()
            raise

        async def frames():
            try:
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), STREAM_KEEPALIVE_SECONDS)
                    except TimeoutError:
                        yield KEEPALIVE_COMMENT
                        continue
                    if item is None:
                        return
                    kind, data = item
                    yield format_sse_event(data_str=json.dumps(data), event=kind)
            finally:
                stop.set()

        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        if session:
            headers[SESSION_HEADER] = session.id
        return EventSourceResponse(frames(), headers=headers)

    return app


def launch(backend: Backend, *, host="0.0.0.0", port=7860, prevent_thread_lock=False):
    """Start through Gradio's own ``launch`` (required on ZeroGPU) with the demo routes attached.

    ``app_kwargs`` is passed to the FastAPI constructor, whose documented ``routes`` and
    ``middleware`` parameters carry the /demo/* routes and their DemoGuard middleware.
    """
    demo_app = create_demo_app(backend)
    ui = build_ui(backend)
    ui.launch(
        server_name=host,
        server_port=port,
        prevent_thread_lock=prevent_thread_lock,
        # Spaces turn on SSR, where a Node server owns the public port and serves only Gradio
        # paths; /demo/* would get the Gradio page instead of these routes.
        ssr_mode=False,
        app_kwargs={
            "routes": [r for r in demo_app.routes if r.path.startswith("/demo/")],
            "middleware": list(demo_app.user_middleware),
        },
    )
    return ui


if __name__ == "__main__":
    launch(Backend())
