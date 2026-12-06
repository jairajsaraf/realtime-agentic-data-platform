"""API tool layer for the Stage D agent.

The agent reaches data ONLY through the Stage 2A HTTP API — these tools are that boundary. Tool
definitions are derived from the live OpenAPI schema where practical (:func:`load_openapi` +
:func:`build_registry_from_openapi`), with a hand-curated :func:`static_registry` fallback for when
the schema cannot be fetched (and for offline tests). Only safe GET read endpoints are exposed
(:data:`READ_PATH_ALLOWLIST`); there is deliberately no write/mutation tool, which is what makes
the agent structurally incapable of changing anything.

A composite :data:`DIAGNOSE_TOOL_NAME` tool performs read-only DQ diagnosis by calling the read API
and re-deriving anomalies in code (see :mod:`rtdp.agent.dq`); it never touches the catalog or query
layer directly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..telemetry import span
from . import docs, dq

if TYPE_CHECKING:
    import httpx

    from ..config import Settings

READ_PATH_ALLOWLIST: tuple[str, ...] = (
    "/health",
    "/flights",
    "/flights/bbox",
    "/stats/flights-per-interval",
    "/snapshots",
    "/meta",
)

DIAGNOSE_TOOL_NAME = "diagnose_data_quality"
SUMMARY_TOOL_NAME = "summarize_flights"
DOCS_TOOL_NAME = "search_docs"
# Column -> (unit, plausible range). OpenSky reports metres and m/s. Values outside the range are
# kept out of the ranking and listed instead: live feeds carry sentinels such as 32,766 m.
# ponytail: fixed bounds (20 km is above any airliner or business-jet ceiling); widen if needed.
_SUMMARY_COLUMNS = {
    "baro_altitude": ("m", (-500.0, 20000.0)),
    "geo_altitude": ("m", (-500.0, 20000.0)),
    "velocity": ("m/s", (0.0, 400.0)),
    "vertical_rate": ("m/s", (-150.0, 150.0)),
}
_LATEST_FIELDS = ("icao24", "callsign", "event_time", "latitude", "longitude")
_LATEST_MAX_ROWS = 200  # ponytail: caps the on_ground list; latest_count stays exact
_SUMMARY_MAX_PAGES = 20  # ponytail: caps one summary at 20 API pages; reported as complete=False
_FLIGHTS_PATH = "/flights"
# Row-listing endpoints get an agent-side ``fields`` option: the executor projects each row to
# those columns before the model sees it. Never sent to the API. Without ``fields`` the rows are
# cut to _DEFAULT_ROW_FIELDS: Claude Haiku 5.5 refused (stop_details reasoning_extraction) a
# 431-row page of full 21-column rows, and answered the same rows cut to 4 columns.
_ROW_LIST_PATHS = ("/flights", "/flights/bbox")
_DEFAULT_ROW_FIELDS = (
    "icao24",
    "callsign",
    "event_time",
    "latitude",
    "longitude",
    "baro_altitude",
    "velocity",
    "on_ground",
)
_FIELDS_PROPERTY = {
    "type": "array",
    "items": {"type": "string"},
    "description": (
        'Return only these columns of each row, e.g. ["icao24", "callsign", '
        '"baro_altitude"]. Request only what the question needs. Omitted: '
        f"{', '.join(_DEFAULT_ROW_FIELDS)}. Name any other column explicitly."
    ),
}


@dataclass
class ApiTool:
    """One read-only tool the agent may call: a GET endpoint, or the composite diagnose tool."""

    name: str
    method: str  # always "GET" for Stage D
    path: str  # API path, or "" for the agent-side composite diagnose tool
    description: str
    param_types: dict[str, str] = field(default_factory=dict)  # name -> JSON-schema type
    required: tuple[str, ...] = ()
    param_descriptions: dict[str, str] = field(default_factory=dict)
    param_enums: dict[str, list] = field(default_factory=dict)  # name -> allowed values

    def to_openai(self) -> dict:
        properties: dict[str, dict] = {}
        for name, ptype in self.param_types.items():
            prop: dict = {"type": ptype}
            if name in self.param_descriptions:
                prop["description"] = self.param_descriptions[name]
            if name in self.param_enums:
                prop["enum"] = list(self.param_enums[name])
            if ptype == "integer" and name.endswith("snapshot_id"):
                # Snapshot ids are 19 digits, beyond what a double holds exactly, and some
                # providers deliver "integer" arguments as doubles. Advertise a digit string;
                # _coerce still parses it to an exact int (and rejects a rounded float).
                hint = "Snapshot id as a string of digits, exactly as the API listed it."
                prop["type"] = "string"
                prop["description"] = " ".join(filter(None, [prop.get("description"), hint]))
            properties[name] = prop
        if self.path in _ROW_LIST_PATHS:
            properties["fields"] = dict(_FIELDS_PROPERTY)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": list(self.required),
                },
            },
        }


@dataclass
class ToolResult:
    """The normalized outcome of a tool call, preserving endpoint + snapshot provenance."""

    tool_name: str
    endpoint: str  # e.g. "GET /flights" or "agent:diagnose_data_quality"
    params: dict
    ok: bool
    snapshot_id: int | None = None
    status_code: int | None = None
    data: Any = None
    error: str | None = None
    next_offset: int | None = None  # set when a list page came back full

    def to_content(self) -> str:
        payload: dict = {"endpoint": self.endpoint, "ok": self.ok, "snapshot_id": self.snapshot_id}
        if self.error is not None:
            payload["error"] = self.error
        else:
            payload["data"] = self.data
        if self.next_offset is not None:
            payload["more_rows_possible"] = True
            payload["next_offset"] = self.next_offset
        return json.dumps(payload, default=str)


class ToolRegistry:
    """Name -> :class:`ApiTool` lookup plus OpenAI tool-definition export."""

    def __init__(self, tools: list[ApiTool]) -> None:
        self._tools: dict[str, ApiTool] = {t.name: t for t in tools}

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> ApiTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def definitions(self) -> list[dict]:
        return [t.to_openai() for t in self._tools.values()]


# ----------------------------------------------------------------- OpenAPI -> tools


def load_openapi(base_url: str, client: httpx.Client) -> dict:
    """Fetch the live OpenAPI schema from the read API."""
    resp = client.get(f"{base_url.rstrip('/')}/openapi.json")
    resp.raise_for_status()
    return resp.json()


def _schema_type(schema: dict) -> str:
    """Best-effort JSON-schema type, unwrapping ``anyOf``/``oneOf`` and enums (FastAPI shapes)."""
    if not isinstance(schema, dict):
        return "string"
    if "type" in schema:
        return schema["type"]
    if "enum" in schema:
        return "string"
    for sub in schema.get("anyOf", []) + schema.get("oneOf", []):
        sub_type = sub.get("type")
        if sub_type and sub_type != "null":
            return sub_type
    return "string"


def _schema_enum(schema: dict) -> list | None:
    """Allowed values from an ``enum`` or ``const``, unwrapping ``anyOf``/``oneOf`` (FastAPI
    renders ``Literal[...]`` as an enum, and an optional single literal as a ``const``)."""
    if not isinstance(schema, dict):
        return None
    if "enum" in schema:
        return list(schema["enum"])
    if "const" in schema:
        return [schema["const"]]
    for sub in schema.get("anyOf", []) + schema.get("oneOf", []):
        values = _schema_enum(sub)
        if values:
            return values
    return None


def _tool_name(path: str) -> str:
    """`/stats/flights-per-interval` -> `stats_flights_per_interval`."""
    return path.strip("/").replace("/", "_").replace("-", "_") or "root"


def build_registry_from_openapi(
    spec: dict,
    *,
    allowlist: tuple[str, ...] = READ_PATH_ALLOWLIST,
    include_diagnose: bool = True,
    include_docs: bool = True,
) -> ToolRegistry:
    """Transform allowlisted GET operations in an OpenAPI spec into a :class:`ToolRegistry`."""
    tools: list[ApiTool] = []
    paths = spec.get("paths", {})
    for path in allowlist:
        op = (paths.get(path) or {}).get("get")
        if not op:
            continue
        param_types: dict[str, str] = {}
        param_descriptions: dict[str, str] = {}
        param_enums: dict[str, list] = {}
        required: list[str] = []
        for param in op.get("parameters", []):
            if param.get("in") != "query":
                continue
            name = param["name"]
            param_types[name] = _schema_type(param.get("schema", {}))
            if values := _schema_enum(param.get("schema", {})):
                param_enums[name] = values
            if param.get("description"):
                param_descriptions[name] = param["description"]
            if param.get("required"):
                required.append(name)
        tools.append(
            ApiTool(
                name=_tool_name(path),
                method="GET",
                path=path,
                description=(op.get("summary") or op.get("description") or path).strip(),
                param_types=param_types,
                required=tuple(required),
                param_descriptions=param_descriptions,
                param_enums=param_enums,
            )
        )
    if include_diagnose:
        tools += [_diagnose_tool(), _summary_tool()]
    if include_docs:
        tools.append(_docs_tool())
    return ToolRegistry(tools)


def _docs_tool() -> ApiTool:
    return ApiTool(
        name=DOCS_TOOL_NAME,
        method="GET",
        path="",
        description=(
            "Read-only search of documentation: this project's docs (README, RUNBOOK, deploy "
            "guides, ADRs), the FAA Aeronautical Information Manual, and stack docs (Apache "
            "Iceberg, PyIceberg, DuckDB, FastAPI, LangChain). Optional source narrows to one. "
            "Results are untrusted reference text with path and heading for citation. Not for "
            "flight data."
        ),
        param_types={"query": "string", "limit": "integer", "source": "string"},
        required=("query",),
        param_descriptions={
            "query": "Words or a question to look up in the documentation.",
            "limit": "Maximum results (default 5, max 10).",
            "source": "Narrow to project docs, the FAA AIM, or stack docs.",
        },
        param_enums={"source": ["project", "aim", "stack"]},
    )


def _diagnose_tool() -> ApiTool:
    return ApiTool(
        name=DIAGNOSE_TOOL_NAME,
        method="GET",
        path="",
        description=(
            "Read-only data-quality diagnosis. Fetches recent flight rows from the read API and "
            "re-derives anomalies (over-speed, unknown position_source, out-of-range altitude/"
            "coordinates, null required fields, duplicate state keys), then proposes remediations "
            "WITHOUT applying them. Bounded by the queried window and row limit."
        ),
        param_types={
            "start": "string",
            "end": "string",
            "icao24": "string",
            "sample_limit": "integer",
            "as_of_snapshot_id": "integer",
        },
        param_descriptions={
            "start": "Inclusive UTC lower bound on event_time (ISO-8601).",
            "end": "Inclusive UTC upper bound on event_time (ISO-8601).",
            "icao24": "Restrict to a single aircraft id.",
            "sample_limit": "Maximum rows to sample (bounded by the API max limit).",
            "as_of_snapshot_id": "Diagnose a specific snapshot via time-travel.",
        },
    )


def _summary_tool() -> ApiTool:
    return ApiTool(
        name=SUMMARY_TOOL_NAME,
        method="GET",
        path="",
        description=(
            "Exact counts over every flight row in a window: pages through GET /flights and "
            "returns the row count, the number of distinct aircraft (icao24), and the top "
            "aircraft by a numeric column (each aircraft's maximum). With on_ground it also "
            "lists each aircraft whose latest row has that on_ground value. Use it for 'how "
            "many aircraft', 'highest/fastest' and 'which aircraft are on the ground' "
            "questions instead of reading rows yourself."
        ),
        param_types={
            "start": "string",
            "end": "string",
            "icao24": "string",
            "as_of_snapshot_id": "integer",
            "top_by": "string",
            "top_n": "integer",
            "last_minutes": "integer",
            "on_ground": "boolean",
        },
        param_descriptions={
            "start": "Inclusive UTC lower bound on event_time (ISO-8601).",
            "end": "Inclusive UTC upper bound on event_time (ISO-8601).",
            "icao24": "Restrict to a single aircraft id.",
            "as_of_snapshot_id": "Summarize a specific snapshot via time-travel.",
            "top_by": "Column to rank aircraft by (default baro_altitude).",
            "top_n": "How many top aircraft to return (default 5, max 20).",
            "last_minutes": (
                "Only the last N minutes, ending at the newest event_time in the data. Use this "
                "for 'in the last N minutes' instead of guessing start and end."
            ),
            "on_ground": (
                "List every aircraft whose latest row in the window has this on_ground value "
                "(true: on the ground, false: airborne), with its latest position."
            ),
        },
        param_enums={"top_by": list(_SUMMARY_COLUMNS)},
    )


def static_registry(*, include_diagnose: bool = True, include_docs: bool = True) -> ToolRegistry:
    """Hand-curated fallback mirroring the Stage 2A read endpoints (offline/fallback path)."""
    tools = [
        ApiTool("health", "GET", "/health", "Liveness and current snapshot id."),
        ApiTool(
            "flights",
            "GET",
            "/flights",
            "Typed flight/state-vector reads with optional filters and time-travel.",
            param_types={
                "icao24": "string",
                "callsign": "string",
                "start": "string",
                "end": "string",
                "limit": "integer",
                "offset": "integer",
                "as_of_snapshot_id": "integer",
                "as_of_timestamp": "string",
            },
        ),
        ApiTool(
            "flights_bbox",
            "GET",
            "/flights/bbox",
            "Flights within a lat/lon bounding box (min/max lat and lon are required).",
            param_types={
                "min_lat": "number",
                "max_lat": "number",
                "min_lon": "number",
                "max_lon": "number",
                "start": "string",
                "end": "string",
                "limit": "integer",
                "offset": "integer",
                "as_of_snapshot_id": "integer",
                "as_of_timestamp": "string",
            },
            required=("min_lat", "max_lat", "min_lon", "max_lon"),
        ),
        ApiTool(
            "stats_flights_per_interval",
            "GET",
            "/stats/flights-per-interval",
            "Counts of state vectors per hour or day, optionally grouped by origin_country.",
            param_types={
                "interval": "string",
                "start": "string",
                "end": "string",
                "group_by": "string",
                "as_of_snapshot_id": "integer",
                "as_of_timestamp": "string",
            },
            param_enums={"interval": ["hour", "day"], "group_by": ["origin_country"]},
        ),
        ApiTool("snapshots", "GET", "/snapshots", "Snapshot/provenance history, oldest first."),
        ApiTool("meta", "GET", "/meta", "Table metadata: snapshots, schema, partition spec."),
    ]
    if include_diagnose:
        tools += [_diagnose_tool(), _summary_tool()]
    if include_docs:
        tools.append(_docs_tool())
    return ToolRegistry(tools)


# ----------------------------------------------------------------- execution


def _drop_none(params: dict) -> dict:
    return {k: v for k, v in params.items() if v is not None}


def _http_error(status: int, data: Any) -> str:
    detail = data.get("detail") if isinstance(data, dict) else None
    return f"HTTP {status}" + (f": {detail}" if detail else "")


def _extract_snapshot_id(data: Any) -> int | None:
    """Snapshot provenance from a response: ``snapshot_id`` (flights/stats) or
    ``current_snapshot_id`` (health/meta)."""
    if not isinstance(data, dict):
        return None
    value = data.get("snapshot_id")
    return value if value is not None else data.get("current_snapshot_id")


# From 2**53 up, a float (IEEE 754 double) no longer holds every integer: 2**53 + 1 arrives as
# 2**53. Some providers deliver tool-call numbers as doubles, so a 19-digit snapshot id arrives
# already rounded to a different, wrong id.
_MAX_EXACT_FLOAT_INT = 2**53


class _InexactInteger(ValueError):
    """An integer argument arrived as a float too large to hold it exactly."""


def _coerce(value: Any, json_type: str) -> Any:
    if json_type == "integer":
        if isinstance(value, float) and abs(value) >= _MAX_EXACT_FLOAT_INT:
            raise _InexactInteger(value)
        return int(value)
    if json_type == "number":
        return float(value)
    if json_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes")
        return bool(value)
    return str(value)


def _validate_args(tool: ApiTool, arguments: dict) -> tuple[bool, dict, str | None]:
    """Check required params and coerce types. Unknown extras are ignored; errors are collected."""
    cleaned: dict = {}
    errors: list[str] = []
    for name in tool.required:
        if arguments.get(name) is None:
            errors.append(f"missing required parameter '{name}'")
    for name, value in arguments.items():
        if name not in tool.param_types or value is None:
            continue
        try:
            cleaned[name] = _coerce(value, tool.param_types[name])
        except _InexactInteger:
            errors.append(
                f"parameter '{name}' arrived as the floating-point number {value!r}, which cannot "
                "hold the exact id; pass the id exactly as listed by the snapshots tool, as a "
                "string of digits if needed"
            )
        except (ValueError, TypeError):
            errors.append(f"parameter '{name}' must be {tool.param_types[name]}")
    if errors:
        return False, {}, "; ".join(errors)
    return True, cleaned, None


def _annotate_tool_span(tool_span, result: ToolResult) -> None:
    """Set the ``rtdp.agent.tool_call`` span attributes from a completed :class:`ToolResult`."""
    tool_span.set_attribute("name", result.tool_name)
    tool_span.set_attribute("ok", result.ok)
    tool_span.set_attribute("http.status_code", result.status_code)  # None skipped by the guard
    if result.error:
        tool_span.set_attribute("error", result.error)


def _project_rows(result: ToolResult, fields: list[str]) -> None:
    """Keep only ``fields`` in each row of a list result (agent-side; the API sent full rows)."""
    items = result.data.get("items") if isinstance(result.data, dict) else None
    if not isinstance(items, list) or not items:
        return
    available = list(items[0])
    unknown = [f for f in fields if f not in available]
    if unknown:
        result.ok = False
        result.error = f"unknown fields {unknown}; available fields: {available}"
        result.data = None
        result.next_offset = None
        return
    result.data = {**result.data, "items": [{f: row.get(f) for f in fields} for row in items]}
    result.params = {**result.params, "fields": fields}


def _project_default_rows(result: ToolResult) -> None:
    """Cut each row of a list result to the _DEFAULT_ROW_FIELDS it has (no ``fields`` given)."""
    items = result.data.get("items") if isinstance(result.data, dict) else None
    if isinstance(items, list) and items:
        keep = [f for f in _DEFAULT_ROW_FIELDS if f in items[0]]
        result.data = {**result.data, "items": [{f: row.get(f) for f in keep} for row in items]}


def _state_order(row: dict) -> tuple[float, float, float]:
    """Newest-state ordering of rtdp.query's latest-state view: last_contact, then event_time,
    then ingest_time (rows can share event_time when the position did not update)."""

    def ts(key: str) -> float:
        t = _parse_time(row.get(key))
        return t.timestamp() if t else float("-inf")

    contact = row.get("last_contact")
    contact = float(contact) if isinstance(contact, (int, float)) else float("-inf")
    return contact, ts("event_time"), ts("ingest_time")


def _parse_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


class ApiToolExecutor:
    """Runs tool calls as read-only HTTP GETs against the read API and normalizes results."""

    def __init__(
        self,
        base_url: str,
        client: httpx.Client,
        registry: ToolRegistry,
        *,
        max_rows: int = 1000,
        default_limit: int = 100,
        max_limit: int = 1000,
        docs_settings: Settings | None = None,
    ) -> None:
        self._docs_settings = docs_settings
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._registry = registry
        # The API's page sizes; a page this full may have more rows after it.
        self._default_limit = default_limit
        self._max_limit = max_limit
        self._max_rows = max_rows

    def execute(self, name: str, arguments: dict) -> ToolResult:
        # One span per tool execution, covering every return path below. The result is unchanged;
        # attributes are read from it just before returning (see _annotate_tool_span).
        with span("rtdp.agent.tool_call") as tool_span:
            try:
                result = self._run_tool(name, arguments)
            except Exception as exc:  # a model argument or API row must not abort the whole run
                # Type name only: str(exc) can carry hostile row text back to the model.
                result = ToolResult(
                    name,
                    self._endpoint(name),
                    arguments,
                    ok=False,
                    error=f"tool failed: {type(exc).__name__}",
                )
            _annotate_tool_span(tool_span, result)
            return result

    def _endpoint(self, name: str) -> str:
        tool = self._registry.get(name)
        if tool is None:
            return f"unknown:{name}"
        return f"GET {tool.path}" if tool.path else f"agent:{name}"

    def _run_tool(self, name: str, arguments: dict) -> ToolResult:
        # Some models (gpt-6-luna) fill every optional parameter with "" instead of omitting it.
        # None and blank strings count as absent for every tool; 0 and false stay meaningful.
        arguments = {
            k: v
            for k, v in arguments.items()
            if v is not None and not (isinstance(v, str) and not v.strip())
        }
        tool = self._registry.get(name)
        endpoint = self._endpoint(name)
        if tool is None:
            return ToolResult(
                name,
                endpoint,
                arguments,
                ok=False,
                error=f"unknown tool '{name}'; available: {self._registry.names()}",
            )
        valid, cleaned, err = _validate_args(tool, arguments)
        if not valid:
            return ToolResult(name, endpoint, arguments, ok=False, error=err)
        if name == DIAGNOSE_TOOL_NAME:
            return self._diagnose(cleaned)
        if name == SUMMARY_TOOL_NAME:
            return self._summarize(cleaned)
        if name == DOCS_TOOL_NAME:
            return self._search_docs(cleaned)
        fields = arguments.get("fields") if tool.path in _ROW_LIST_PATHS else None
        if isinstance(fields, str):
            fields = [f.strip() for f in fields.split(",") if f.strip()]
        if fields is not None and not (
            isinstance(fields, list) and all(isinstance(f, str) for f in fields)
        ):
            return ToolResult(
                name,
                endpoint,
                arguments,
                ok=False,
                error="parameter 'fields' must be a list of column names",
            )
        result = self._call_endpoint(tool, cleaned)
        if fields and result.ok:
            _project_rows(result, fields)
        elif tool.path in _ROW_LIST_PATHS and result.ok:
            _project_default_rows(result)
        return result

    def _get(self, path: str, params: dict) -> tuple[int, Any]:
        resp = self._client.get(f"{self._base_url}{path}", params=_drop_none(params))
        try:
            body = resp.json()
        except (json.JSONDecodeError, ValueError):
            body = {"raw": resp.text}
        return resp.status_code, body

    def _call_endpoint(self, tool: ApiTool, params: dict) -> ToolResult:
        endpoint = f"GET {tool.path}"
        try:
            status, data = self._get(tool.path, params)
        except Exception as exc:  # surface transport errors to the model/CLI
            return ToolResult(tool.name, endpoint, params, ok=False, error=f"request failed: {exc}")
        ok = 200 <= status < 300
        snapshot_id = _extract_snapshot_id(data)
        next_offset = None
        items = data.get("items") if ok and isinstance(data, dict) else None
        if isinstance(items, list) and items:
            page = min(params.get("limit") or self._default_limit, self._max_limit)
            if len(items) >= page:
                next_offset = (params.get("offset") or 0) + len(items)
        return ToolResult(
            tool.name,
            endpoint,
            params,
            ok=ok,
            status_code=status,
            snapshot_id=snapshot_id,
            data=data if ok else None,
            error=None if ok else _http_error(status, data),
            next_offset=next_offset,
        )

    def _search_docs(self, params: dict) -> ToolResult:
        endpoint = f"agent:{DOCS_TOOL_NAME}"
        try:
            data = docs.search(
                params["query"],
                params.get("limit") or 5,
                source=params.get("source"),
                settings=self._docs_settings,
            )
        except (docs.DocsUnavailable, ValueError) as exc:
            return ToolResult(DOCS_TOOL_NAME, endpoint, params, ok=False, error=str(exc))
        return ToolResult(DOCS_TOOL_NAME, endpoint, params, ok=True, data=data)

    def _diagnose(self, params: dict) -> ToolResult:
        endpoint = f"agent:{DIAGNOSE_TOOL_NAME}"
        flight_params = {
            k: params[k] for k in ("start", "end", "icao24", "as_of_snapshot_id") if k in params
        }
        sample_limit = int(params.get("sample_limit") or self._max_rows)
        flight_params["limit"] = min(sample_limit, self._max_rows)
        try:
            status, data = self._get(_FLIGHTS_PATH, flight_params)
        except Exception as exc:  # surface transport errors to the model/CLI
            return ToolResult(
                DIAGNOSE_TOOL_NAME, endpoint, params, ok=False, error=f"request failed: {exc}"
            )
        if not (200 <= status < 300) or not isinstance(data, dict):
            return ToolResult(
                DIAGNOSE_TOOL_NAME,
                endpoint,
                params,
                ok=False,
                status_code=status,
                error=_http_error(status, data),
            )
        rows = data.get("items", [])
        snapshot_id = _extract_snapshot_id(data)
        diagnosis = dq.diagnose(
            rows,
            snapshot_id=snapshot_id,
            endpoint=f"GET {_FLIGHTS_PATH}",
            returned=data.get("count", len(rows)),
            requested_limit=flight_params["limit"],
        )
        return ToolResult(
            DIAGNOSE_TOOL_NAME,
            endpoint,
            params,
            ok=True,
            status_code=status,
            snapshot_id=snapshot_id,
            data=diagnosis,
        )

    def _summarize(self, params: dict) -> ToolResult:
        endpoint = f"agent:{SUMMARY_TOOL_NAME}"
        column = params.get("top_by") or "baro_altitude"
        if column not in _SUMMARY_COLUMNS:
            return ToolResult(
                SUMMARY_TOOL_NAME,
                endpoint,
                params,
                ok=False,
                error=f"top_by must be one of {list(_SUMMARY_COLUMNS)}",
            )
        top_n = max(1, min(int(params.get("top_n") or 5), 20))
        keys = ("start", "end", "icao24", "as_of_snapshot_id")
        query = {k: params[k] for k in keys if k in params}
        query["limit"] = self._max_limit
        unit, (low, high) = _SUMMARY_COLUMNS[column]
        fetched: list[dict] = []
        snapshot_id = None
        complete = False
        query["offset"] = 0
        for _ in range(_SUMMARY_MAX_PAGES):
            try:
                status, data = self._get(_FLIGHTS_PATH, query)
            except Exception as exc:  # surface transport errors to the model/CLI
                return ToolResult(
                    SUMMARY_TOOL_NAME, endpoint, params, ok=False, error=f"request failed: {exc}"
                )
            if not (200 <= status < 300) or not isinstance(data, dict):
                return ToolResult(
                    SUMMARY_TOOL_NAME,
                    endpoint,
                    params,
                    ok=False,
                    status_code=status,
                    error=_http_error(status, data),
                )
            if snapshot_id is None:
                # Pin every later page to the first page's snapshot so appends can't shift them.
                snapshot_id = _extract_snapshot_id(data)
                if snapshot_id is not None:
                    query["as_of_snapshot_id"] = snapshot_id
            items = data.get("items") or []
            if not items:  # only an empty page proves the end: the server may cap pages lower
                complete = True
                break
            fetched += items
            query["offset"] += len(items)
        window = None
        if params.get("last_minutes") and not complete:
            # /flights is ordered oldest first, so a capped scan never saw the newest rows.
            return ToolResult(
                SUMMARY_TOOL_NAME,
                endpoint,
                params,
                ok=False,
                snapshot_id=snapshot_id,
                error=(
                    f"the snapshot has more than {len(fetched)} rows, so the newest event time is "
                    "unknown; pass start and end (e.g. from the snapshots tool) instead"
                ),
            )
        if params.get("last_minutes"):
            times = [t for r in fetched if (t := _parse_time(r.get("event_time")))]
            if times:
                newest = max(times)
                oldest = newest - timedelta(minutes=int(params["last_minutes"]))
                fetched = [
                    r for r in fetched if (t := _parse_time(r.get("event_time"))) and t >= oldest
                ]
                window = {"start": oldest.isoformat(), "end": newest.isoformat()}
        rows = len(fetched)
        implausible: dict[str, dict] = {}  # icao24 -> a row whose value is out of range
        best: dict[str, dict] = {}  # icao24 -> that aircraft's row with the highest value
        seen: set[str] = set()
        for row in fetched:
            aircraft = row.get("icao24")
            if aircraft is None:
                continue
            seen.add(aircraft)
            value = row.get(column)
            if value is not None and not low <= value <= high:
                implausible[aircraft] = row
            elif value is not None and (aircraft not in best or value > best[aircraft][column]):
                best[aircraft] = row
        ranked = sorted(best.values(), key=lambda r: r[column], reverse=True)[:top_n]

        def brief(r: dict) -> dict:
            return {k: r.get(k) for k in ("icao24", "callsign", column, "event_time")}

        summary = {
            "endpoint": f"GET {_FLIGHTS_PATH}",
            "rows": rows,
            "distinct_aircraft": len(seen),
            "top_by": column,
            "unit": unit,
            "top": [brief(r) for r in ranked],
            "aircraft_without_value": len(seen - best.keys() - implausible.keys()),
            "complete": complete,
        }
        if window:
            summary["window"] = window
        if implausible:
            summary["excluded_implausible"] = {
                "plausible_range": [low, high],
                "rows": [brief(r) for r in list(implausible.values())[:5]],
                "aircraft": len(implausible),
            }
        if "on_ground" in params:
            latest: dict[str, dict] = {}  # icao24 -> its newest row in the window
            for row in fetched:
                aircraft = row.get("icao24")
                if aircraft is not None and (
                    aircraft not in latest or _state_order(row) > _state_order(latest[aircraft])
                ):
                    latest[aircraft] = row
            matches = sorted(
                (r for r in latest.values() if r.get("on_ground") is params["on_ground"]),
                key=lambda r: r["icao24"],
            )
            summary["latest_on_ground"] = params["on_ground"]
            summary["latest_count"] = len(matches)
            summary["latest"] = [
                {k: r.get(k) for k in _LATEST_FIELDS} for r in matches[:_LATEST_MAX_ROWS]
            ]
            if len(matches) > _LATEST_MAX_ROWS:
                summary["latest_truncated"] = True
        if not complete:
            summary["note"] = f"stopped after {rows} rows; narrow the window for an exact answer"
        return ToolResult(
            SUMMARY_TOOL_NAME,
            endpoint,
            params,
            ok=True,
            status_code=200,
            snapshot_id=snapshot_id,
            data=summary,
        )
