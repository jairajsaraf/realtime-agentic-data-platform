"""Synthetic aviation demo and authenticated HTTP adapters over the read API."""

from __future__ import annotations

import gc
import hmac
import importlib.util
import math
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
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


class Backend:
    """The throwaway warehouse plus the in-process read API, with a lock around every call."""

    def __init__(self, workdir: Path | None = None, *, settings=None) -> None:
        from rtdp.config import Settings, StorageBackend

        self.settings = settings or Settings(_env_file=None)
        self._lock = threading.Lock()
        self.ingest_summary = []
        self.workdir = None
        self._remote = self.settings.demo_data_mode == "opensky"
        if self._remote:
            import httpx

            if not self.settings.agent_api_url:
                raise ValueError("Real mode requires an explicitly configured read API URL")
            self._client = httpx.Client(timeout=30)
        else:
            from fastapi.testclient import TestClient

            from rtdp.api.app import create_app
            from rtdp.ingest import run_ingest
            from rtdp.sources.base import PrefetchedSource, RawBatch

            self.workdir = (
                Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="rtdp-space-"))
            )
            self.settings = self.settings.model_copy(
                update={
                    "storage_backend": StorageBackend.FILE,
                    "local_warehouse_dir": self.workdir / "warehouse",
                    "catalog_db_path": self.workdir / "warehouse" / "catalog.db",
                }
            )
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
            self._client.__enter__()

    def get(self, url: str, **kwargs):
        with self._lock:
            return self._client.get(url, **kwargs)

    def call(self, path: str, **params: Any) -> dict:
        """One read-only GET through the real routes. Returns the endpoint called and the reply."""
        clean = {k: v for k, v in params.items() if v is not None}
        base = self.settings.agent_api_base_url if self._remote else ""
        resp = self.get(base + path, params=clean)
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
                "note": "Stage 1 data-quality gate results for the two startup batches",
                "batches": self.ingest_summary,
            },
        }

    def close(self) -> None:
        client, self._client = self._client, None
        if client is None:  # already closed
            return
        try:
            if self._remote:
                client.close()
            else:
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

    with gr.Blocks(title="rtdp read API demo (synthetic data)") as demo:
        gr.Markdown(
            "# rtdp read API demo\n"
            "**Synthetic data only.** Two coherent synthetic batches were ingested into an "
            "Apache Iceberg table when this Space started. Each button calls one read-only "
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


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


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
    """Authenticated demo transport; core read-API routes are unchanged."""
    from rtdp.telemetry import instrument_fastapi, span

    app = FastAPI()
    instrument_fastapi(app, backend.settings)
    admission = threading.Lock()
    cache_lock = threading.Lock()
    last_started = [float("-inf")]
    cached = [None, float("-inf")]

    def fail(status, code, message):
        raise HTTPException(status, detail={"code": code, "message": message})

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
        )

    @app.get("/demo/status")
    def status(request: Request):
        authorize(request)
        from fastapi.responses import JSONResponse

        try:
            ready = backend.call("/health")["status"] == 200
        except Exception:
            ready = False
        result = {
            "status": "ready" if ready else "unavailable",
            "mode": backend.settings.demo_data_mode,
            "model_configured": model_configured(),
            "busy": admission.locked(),
        }
        if not ready:
            result["detail"] = {"code": "unavailable", "message": "Read API is unavailable."}
        return JSONResponse(result, status_code=200 if ready else 503)

    @app.get("/demo/map")
    def map_frame(request: Request):
        authorize(request)
        with cache_lock:
            if cached[0] is not None and clock() - cached[1] < 30:
                return cached[0]
            try:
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
                        rows.extend(
                            row for row in items if row.get("source_name") == expected_source
                        )
                        offset += len(items)
                        # Remote settings may clamp our requested page size. Only an
                        # empty remote page proves completion; local limits are known.
                        if not items or (
                            backend.settings.demo_data_mode == "synthetic"
                            and len(items) < page_size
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
                )
                frame = {
                    "snapshot_id": str(snapshot) if snapshot is not None else None,
                    "mode": backend.settings.demo_data_mode,
                    "window": {"start": start, "end": end},
                    "partial": partial,
                    "observations": [{key: row.get(key) for key in fields} for row in rows],
                }
                cached[:] = [frame, clock()]
                return frame
            except HTTPException:
                raise
            except Exception:
                fail(503, "unavailable", "Read API is unavailable.")

    @app.post("/demo/ask")
    def ask(request: Request, body: Question):
        authorize(request)
        if not body.question.strip():
            fail(422, "invalid_question", "Enter a question.")
        if answer is None and not model_configured():
            fail(503, "unconfigured", "Agent model is not configured.")
        if not admission.acquire(blocking=False):
            fail(429, "busy", "The agent is busy. Try again shortly.")
        events = []
        try:
            if clock() - last_started[0] < 10:
                fail(429, "cooldown", "Wait before asking another question.")
            last_started[0] = clock()
            settings = backend.settings.model_copy(
                update={
                    "agent_max_turns": 4,
                    "agent_max_tool_calls": 8,
                    "agent_timeout_seconds": 30.0,
                    "agent_max_rows": 100,
                }
            )
            failure = None
            with span("rtdp.demo.agent_request") as trace:
                try:
                    execute = answer
                    if execute is None:
                        from rtdp.agent.runtime import answer_question

                        execute = answer_question
                    result = execute(
                        settings,
                        body.question.strip(),
                        client=backend,
                        on_event=lambda event, data: events.append(
                            {"event": event, "data": browser_value(data)}
                        ),
                    )
                    trace.set_attribute("complete", result.complete)
                    output = browser_value(result)
                    output["tool_events"] = events
                    return output
                except Exception as exc:
                    timeout = is_model_timeout(exc)
                    trace.set_attribute(
                        "error_category", "timeout" if timeout else "provider_error"
                    )
                    failure = (
                        504 if timeout else 502,
                        "timeout" if timeout else "provider_error",
                        "The model request timed out." if timeout else "The model request failed.",
                    )
            if failure is not None:
                fail(*failure)
        finally:
            admission.release()

    return app


if __name__ == "__main__":
    import gradio as gr
    import uvicorn

    backend = Backend()
    app = create_demo_app(backend)
    app = gr.mount_gradio_app(app, build_ui(backend), path="/")
    uvicorn.run(app, host="0.0.0.0", port=7860)
