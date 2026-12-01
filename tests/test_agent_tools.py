"""Unit tests for the API tool layer (offline: httpx.MockTransport, captured OpenAPI fixture)."""

from __future__ import annotations

import json

import httpx
import pytest

from rtdp.agent.tools import (
    DIAGNOSE_TOOL_NAME,
    SUMMARY_TOOL_NAME,
    ApiToolExecutor,
    build_registry_from_openapi,
    static_registry,
)

# Minimal captured OpenAPI shape (FastAPI-style: anyOf for optionals, required flags).
OPENAPI = {
    "paths": {
        "/health": {"get": {"summary": "Health", "parameters": []}},
        "/flights": {
            "get": {
                "summary": "Typed flight reads",
                "parameters": [
                    {
                        "name": "icao24",
                        "in": "query",
                        "required": False,
                        "schema": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        "description": "aircraft id",
                    },
                    {
                        "name": "limit",
                        "in": "query",
                        "required": False,
                        "schema": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    },
                ],
            }
        },
        "/flights/bbox": {
            "get": {
                "summary": "Bounding box",
                "parameters": [
                    {"name": n, "in": "query", "required": True, "schema": {"type": "number"}}
                    for n in ("min_lat", "max_lat", "min_lon", "max_lon")
                ],
            }
        },
    }
}


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _noop_executor() -> ApiToolExecutor:
    return ApiToolExecutor(
        "http://test", _client(lambda r: httpx.Response(200)), static_registry()
    )


# ---------------------------------------------------------------- tool definitions
def test_build_registry_from_openapi_names_and_params():
    registry = build_registry_from_openapi(OPENAPI)
    assert set(registry.names()) == {
        "health", "flights", "flights_bbox", DIAGNOSE_TOOL_NAME, SUMMARY_TOOL_NAME,
    }

    flights = registry.get("flights")
    assert flights.path == "/flights"
    assert flights.param_types["icao24"] == "string"  # anyOf unwrapped
    assert flights.param_types["limit"] == "integer"
    assert flights.required == ()

    bbox = registry.get("flights_bbox")
    assert bbox.required == ("min_lat", "max_lat", "min_lon", "max_lon")


def test_tool_to_openai_definition_shape():
    registry = build_registry_from_openapi(OPENAPI)
    definition = registry.get("flights_bbox").to_openai()
    assert definition["type"] == "function"
    fn = definition["function"]
    assert fn["name"] == "flights_bbox"
    assert set(fn["parameters"]["required"]) == {"min_lat", "max_lat", "min_lon", "max_lon"}


def test_snapshot_ids_are_advertised_as_digit_strings():
    # A 19-digit id sent as a JSON number can reach us as a rounded double; a string cannot.
    registry = static_registry()
    advertised = 0
    for definition in registry.definitions():
        props = definition["function"]["parameters"]["properties"]
        if "as_of_snapshot_id" in props:
            advertised += 1
            assert props["as_of_snapshot_id"]["type"] == "string"
            assert "digits" in props["as_of_snapshot_id"]["description"]
    assert advertised == 5  # flights, flights_bbox, stats, diagnose, summarize
    assert registry.get("flights").param_types["as_of_snapshot_id"] == "integer"  # parsed exactly


def _stats_props(registry):
    return registry.get("stats_flights_per_interval").to_openai()["function"]["parameters"][
        "properties"
    ]


def test_enum_values_reach_the_tool_definitions():
    # The model guessed interval="15m" and group_by="icao24" when only the type was advertised.
    # Shapes as FastAPI renders Literal["hour", "day"] and Optional[Literal["origin_country"]].
    spec = {"paths": {"/stats/flights-per-interval": {"get": {"parameters": [
        {"name": "interval", "in": "query",
         "schema": {"enum": ["hour", "day"], "type": "string", "default": "hour"}},
        {"name": "group_by", "in": "query", "schema": {"anyOf": [
            {"const": "origin_country", "type": "string"}, {"type": "null"}]}},
        {"name": "start", "in": "query",
         "schema": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
    ]}}}}
    for registry in (build_registry_from_openapi(spec), static_registry()):
        props = _stats_props(registry)
        assert props["interval"]["enum"] == ["hour", "day"]
        assert props["group_by"]["enum"] == ["origin_country"]
        assert "enum" not in props["start"]


def test_static_registry_mirrors_endpoints():
    registry = static_registry()
    assert set(registry.names()) == {
        "health",
        "flights",
        "flights_bbox",
        "stats_flights_per_interval",
        "snapshots",
        "meta",
        DIAGNOSE_TOOL_NAME,
        SUMMARY_TOOL_NAME,
    }


# ---------------------------------------------------------------- execution
def test_execute_endpoint_preserves_snapshot_provenance():
    def handler(request):
        assert request.url.path == "/flights"
        return httpx.Response(
            200, json={"snapshot_id": 42, "count": 1, "items": [{"icao24": "abc"}]}
        )

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("flights", {"icao24": "abc"})
    assert result.ok is True
    assert result.endpoint == "GET /flights"
    assert result.snapshot_id == 42
    assert result.data["items"][0]["icao24"] == "abc"


def test_execute_health_uses_current_snapshot_id_for_provenance():
    # /health returns current_snapshot_id (not snapshot_id); provenance must still be captured.
    def handler(request):
        return httpx.Response(200, json={"status": "ok", "current_snapshot_id": 99})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("health", {})
    assert result.ok is True
    assert result.snapshot_id == 99


def test_execute_meta_uses_current_snapshot_id_for_provenance():
    def handler(request):
        return httpx.Response(
            200,
            json={"table_identifier": "bronze.x", "current_snapshot_id": 7, "snapshot_count": 3},
        )

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("meta", {})
    assert result.ok is True
    assert result.snapshot_id == 7


def test_execute_prefers_snapshot_id_over_current_when_both_present():
    def handler(request):
        return httpx.Response(
            200, json={"snapshot_id": 42, "current_snapshot_id": 1, "count": 0, "items": []}
        )

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("flights", {})
    assert result.snapshot_id == 42  # flights/stats snapshot_id wins over current_snapshot_id


def test_execute_coerces_argument_types():
    seen: dict = {}

    def handler(request):
        seen["limit"] = request.url.params.get("limit")
        return httpx.Response(200, json={"snapshot_id": 1, "count": 0, "items": []})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    # limit declared integer; passed as a string -> coerced and forwarded as "5".
    result = executor.execute("flights", {"limit": "5"})
    assert result.ok is True
    assert seen["limit"] == "5"


# A real 19-digit snapshot id; as a float it rounds to 7583312095669220352 (a different id).
_BIG_ID = 7583312095669219978


@pytest.mark.parametrize("value", [float(_BIG_ID), float(2**53 + 1)])  # the latter equals 2**53
def test_execute_rejects_an_id_that_arrived_as_an_inexact_float(value):
    calls: list = []
    executor = ApiToolExecutor(
        "http://test", _client(lambda r: calls.append(r) or httpx.Response(200)), static_registry()
    )
    result = executor.execute("flights", {"as_of_snapshot_id": value})
    assert result.ok is False
    assert "as_of_snapshot_id" in result.error and "string of digits" in result.error
    assert calls == []  # never sent: the rounded id would silently query the wrong snapshot


@pytest.mark.parametrize("value", [_BIG_ID, str(_BIG_ID)])
def test_execute_forwards_a_large_id_exactly(value):
    seen: dict = {}

    def handler(request):
        seen["id"] = request.url.params.get("as_of_snapshot_id")
        return httpx.Response(200, json={"snapshot_id": _BIG_ID, "count": 0, "items": []})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("flights", {"as_of_snapshot_id": value})
    assert result.ok is True
    assert seen["id"] == str(_BIG_ID)


def test_execute_still_accepts_small_whole_floats():
    seen: dict = {}

    def handler(request):
        seen["limit"] = request.url.params.get("limit")
        return httpx.Response(200, json={"snapshot_id": 1, "count": 0, "items": []})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    assert executor.execute("flights", {"limit": 5.0}).ok is True
    assert seen["limit"] == "5"


def test_execute_unknown_tool_is_error():
    executor = _noop_executor()
    result = executor.execute("delete_everything", {})
    assert result.ok is False
    assert "unknown tool" in result.error


def test_execute_missing_required_param_is_error():
    executor = _noop_executor()
    result = executor.execute("flights_bbox", {"min_lat": 0})
    assert result.ok is False
    assert "missing required parameter" in result.error


def test_execute_http_error_surfaced():
    def handler(request):
        return httpx.Response(404, json={"detail": "snapshot not found"})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("flights", {"as_of_snapshot_id": 999})
    assert result.ok is False
    assert "HTTP 404" in result.error
    assert "snapshot not found" in result.error


def test_execute_transport_error_surfaced():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("flights", {})
    assert result.ok is False
    assert "request failed" in result.error


def test_diagnose_tool_runs_dq_over_api_rows():
    calls: list[str] = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "snapshot_id": 7,
                "count": 2,
                "items": [{"icao24": "ok", "velocity": 100}, {"icao24": "fast", "velocity": 2200}],
            },
        )

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute(DIAGNOSE_TOOL_NAME, {})
    assert result.ok is True
    assert result.endpoint == f"agent:{DIAGNOSE_TOOL_NAME}"
    assert result.snapshot_id == 7
    assert result.data["ok"] is False
    assert any(f["kind"] == "over_speed" for f in result.data["findings"])
    assert result.data["proposals"]
    # The diagnose tool only reads the flights endpoint — no write/other endpoints touched.
    assert calls == ["/flights"]


@pytest.mark.parametrize(
    ("args", "rows", "next_offset"),
    [
        ({}, 100, 100),  # API default page full
        ({}, 99, None),  # short page: nothing more
        ({"limit": 5, "offset": 10}, 5, 15),
        ({"limit": 5000}, 1000, 1000),  # API clamps to its max
    ],
)
def test_full_page_is_flagged_for_the_model(args, rows, next_offset):
    def handler(request):
        items = [{"icao24": f"a{i}"} for i in range(rows)]
        return httpx.Response(200, json={"snapshot_id": 1, "count": rows, "items": items})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    result = executor.execute("flights", args)
    assert result.next_offset == next_offset
    content = json.loads(result.to_content())
    assert content.get("more_rows_possible") is (True if next_offset is not None else None)
    assert content.get("next_offset") == next_offset


def _rows_handler(seen, rows=3):
    def handler(request):
        seen.append(dict(request.url.params))
        items = [
            {"icao24": f"a{i}", "callsign": f"C{i}", "latitude": 50.0, "baro_altitude": 1000.0 * i}
            for i in range(rows)
        ]
        return httpx.Response(200, json={"snapshot_id": 1, "count": rows, "items": items})

    return handler


def test_fields_projects_rows_agent_side_and_is_never_sent_to_the_api():
    seen = []
    executor = ApiToolExecutor("http://test", _client(_rows_handler(seen)), static_registry())
    result = executor.execute("flights", {"limit": 3, "fields": ["icao24", "baro_altitude"]})
    assert result.ok is True
    assert "fields" not in seen[0]
    assert result.data["items"] == [
        {"icao24": "a0", "baro_altitude": 0.0},
        {"icao24": "a1", "baro_altitude": 1000.0},
        {"icao24": "a2", "baro_altitude": 2000.0},
    ]
    assert result.next_offset == 3  # projection keeps the full-page signal
    content = json.loads(result.to_content())
    assert content["data"]["items"][0] == {"icao24": "a0", "baro_altitude": 0.0}


def test_fields_accepts_a_comma_string_and_rejects_unknown_columns():
    executor = ApiToolExecutor("http://test", _client(_rows_handler([])), static_registry())
    assert list(executor.execute("flights", {"fields": "icao24, callsign"}).data["items"][0]) == [
        "icao24",
        "callsign",
    ]
    bad = executor.execute("flights", {"fields": ["nope"]})
    assert bad.ok is False and "available fields" in bad.error
    mixed = executor.execute("flights", {"fields": ["icao24", "altitude"]})
    assert mixed.ok is False and "'altitude'" in mixed.error and mixed.data is None
    for wrong in (42, {"a": 1}, ["icao24", 7]):
        result = executor.execute("flights", {"fields": wrong})
        assert result.ok is False and "must be a list" in result.error


def test_rows_without_fields_are_cut_to_the_default_columns():
    def handler(request):
        row = {"icao24": "a0", "callsign": "C0", "baro_altitude": 1.0, "ingest_batch_id": "b",
               "squawk": "1000", "source_name": "opensky_live"}
        return httpx.Response(200, json={"snapshot_id": 1, "count": 1, "items": [row]})

    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    for tool in ("flights", "flights_bbox"):
        args = {} if tool == "flights" else {
            "min_lat": 0, "max_lat": 1, "min_lon": 0, "max_lon": 1}
        result = executor.execute(tool, args)
        assert result.ok is True, result.error
        assert result.data["items"] == [{"icao24": "a0", "callsign": "C0", "baro_altitude": 1.0}]
    explicit = executor.execute("flights", {"fields": ["squawk"]})
    assert explicit.data["items"] == [{"squawk": "1000"}]


def test_only_row_listing_tools_advertise_fields():
    defs = {d["function"]["name"]: d["function"]["parameters"]["properties"]
            for d in static_registry().definitions()}
    assert defs["flights"]["fields"]["type"] == "array"
    assert defs["flights_bbox"]["fields"]["type"] == "array"
    assert "fields" not in defs["snapshots"] and "fields" not in defs["stats_flights_per_interval"]


def _paged_flights(rows, snapshot_id=7):
    """A /flights stub that pages ``rows`` by limit/offset and records each request."""
    calls = []

    def handler(request):
        params = dict(request.url.params)
        calls.append(params)
        offset, limit = int(params["offset"]), int(params["limit"])
        items = rows[offset : offset + limit]
        return httpx.Response(
            200, json={"snapshot_id": snapshot_id, "count": len(items), "items": items}
        )

    return handler, calls


def test_summarize_flights_counts_exactly_across_pages():
    rows = [
        {"icao24": f"a{i % 25}", "callsign": f"C{i % 25}", "baro_altitude": float(i % 25),
         "event_time": "t"}
        for i in range(60)
    ]
    rows.append({"icao24": "zz", "callsign": None, "baro_altitude": None, "event_time": "t"})
    handler, calls = _paged_flights(rows)
    executor = ApiToolExecutor(
        "http://test", _client(handler), static_registry(), default_limit=10, max_limit=20
    )
    result = executor.execute(SUMMARY_TOOL_NAME, {"start": "s", "top_n": 2})
    assert result.ok is True and result.snapshot_id == 7
    data = result.data
    assert (data["rows"], data["distinct_aircraft"], data["complete"]) == (61, 26, True)
    assert [t["icao24"] for t in data["top"]] == ["a24", "a23"]
    assert data["top"][0]["baro_altitude"] == 24.0
    assert data["aircraft_without_value"] == 1
    assert [c["offset"] for c in calls] == ["0", "20", "40", "60", "61"]
    assert "as_of_snapshot_id" not in calls[0]
    assert all(c["as_of_snapshot_id"] == "7" for c in calls[1:])  # later pages pinned


def test_summarize_flights_reports_a_capped_scan_as_incomplete(monkeypatch):
    import rtdp.agent.tools as tools

    monkeypatch.setattr(tools, "_SUMMARY_MAX_PAGES", 2)
    handler, _ = _paged_flights([{"icao24": f"x{i}", "baro_altitude": 1.0} for i in range(50)])
    executor = ApiToolExecutor("http://test", _client(handler), static_registry(), max_limit=10)
    data = executor.execute(SUMMARY_TOOL_NAME, {}).data
    assert (data["rows"], data["complete"]) == (20, False) and "narrow the window" in data["note"]


def test_summarize_flights_rejects_an_unknown_column():
    executor = ApiToolExecutor("http://test", _client(_paged_flights([])[0]), static_registry())
    result = executor.execute(SUMMARY_TOOL_NAME, {"top_by": "latitude"})
    assert result.ok is False and "top_by" in result.error


def test_summarize_flights_handles_a_server_page_cap_below_the_agent_limit():
    rows = [{"icao24": f"x{i}", "baro_altitude": float(i)} for i in range(25)]
    inner, calls = _paged_flights(rows)

    def server_caps_at_10(request):
        url = request.url.copy_set_param("limit", min(int(request.url.params["limit"]), 10))
        return inner(httpx.Request("GET", url))

    executor = ApiToolExecutor(
        "http://test", _client(server_caps_at_10), static_registry(), max_limit=1000
    )
    data = executor.execute(SUMMARY_TOOL_NAME, {}).data
    assert (data["rows"], data["distinct_aircraft"], data["complete"]) == (25, 25, True)
    assert data["top"][0]["icao24"] == "x24"
    assert [c["offset"] for c in calls] == ["0", "10", "20", "25"]


def test_summarize_flights_keeps_implausible_values_out_of_the_ranking():
    rows = [
        {"icao24": "real", "callsign": "R1", "baro_altitude": 13716.0},
        {"icao24": "glitch", "callsign": "G1", "baro_altitude": 32766.0},
        {"icao24": "low", "callsign": "L1", "baro_altitude": 9000.0},
    ]
    executor = ApiToolExecutor("http://test", _client(_paged_flights(rows)[0]), static_registry())
    data = executor.execute(SUMMARY_TOOL_NAME, {}).data
    assert data["unit"] == "m"
    assert [t["icao24"] for t in data["top"]] == ["real", "low"]
    excluded = data["excluded_implausible"]
    assert excluded["aircraft"] == 1 and excluded["rows"][0]["baro_altitude"] == 32766.0
    assert data["distinct_aircraft"] == 3 and data["aircraft_without_value"] == 0


def test_summarize_flights_last_minutes_anchors_on_the_newest_event_time():
    rows = [
        {"icao24": "old", "baro_altitude": 12000.0, "event_time": "2026-12-01T09:00:00Z"},
        {"icao24": "new1", "baro_altitude": 9000.0, "event_time": "2026-12-01T10:20:00Z"},
        {"icao24": "new2", "baro_altitude": 8000.0, "event_time": "2026-12-01T10:30:00Z"},
    ]
    handler, calls = _paged_flights(rows)
    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    data = executor.execute(SUMMARY_TOOL_NAME, {"last_minutes": 15}).data
    assert (data["rows"], data["distinct_aircraft"]) == (2, 2)
    assert data["top"][0]["icao24"] == "new1"  # "old" is higher but outside the window
    assert data["window"] == {
        "start": "2026-12-01T10:15:00+00:00",
        "end": "2026-12-01T10:30:00+00:00",
    }
    assert "start" not in calls[0] and "last_minutes" not in calls[0]


def test_summarize_flights_last_minutes_refuses_a_capped_scan(monkeypatch):
    import rtdp.agent.tools as tools

    monkeypatch.setattr(tools, "_SUMMARY_MAX_PAGES", 1)
    rows = [{"icao24": f"x{i}", "event_time": "2026-12-01T10:00:00Z"} for i in range(20)]
    executor = ApiToolExecutor(
        "http://test", _client(_paged_flights(rows)[0]), static_registry(), max_limit=10
    )
    result = executor.execute(SUMMARY_TOOL_NAME, {"last_minutes": 15})
    assert result.ok is False and "pass start and end" in result.error


def test_summarize_flights_lists_each_aircrafts_latest_row_by_on_ground():
    rows = [
        {"icao24": "g1", "callsign": "G1", "on_ground": False, "latitude": 1.0, "longitude": 1.0,
         "event_time": "2026-12-01T10:00:00Z"},
        {"icao24": "g1", "callsign": "G1", "on_ground": True, "latitude": 2.0, "longitude": 2.0,
         "event_time": "2026-12-01T10:05:00Z"},
        {"icao24": "g2", "on_ground": True, "event_time": "2026-12-01T10:00:00Z"},
        {"icao24": "g2", "on_ground": False, "event_time": "2026-12-01T10:05:00Z"},
        {"icao24": "a1", "on_ground": False, "event_time": "2026-12-01T10:05:00Z"},
    ]
    handler, calls = _paged_flights(rows)
    executor = ApiToolExecutor("http://test", _client(handler), static_registry())
    data = executor.execute(SUMMARY_TOOL_NAME, {"on_ground": "true"}).data
    assert data["latest_count"] == 1
    assert data["latest"] == [{"icao24": "g1", "callsign": "G1", "latitude": 2.0,
                               "longitude": 2.0, "event_time": "2026-12-01T10:05:00Z"}]
    airborne = executor.execute(SUMMARY_TOOL_NAME, {"on_ground": False}).data
    assert [r["icao24"] for r in airborne["latest"]] == ["a1", "g2"]
    assert "on_ground" not in calls[0]
    assert "latest" not in executor.execute(SUMMARY_TOOL_NAME, {}).data


def test_summarize_flights_on_ground_picks_the_latest_state_by_last_contact():
    same_time = "2026-12-01T10:05:00Z"
    rows = [  # same event_time (no position update); the later last_contact has landed
        {"icao24": "g1", "on_ground": True, "last_contact": 200, "event_time": same_time},
        {"icao24": "g1", "on_ground": False, "last_contact": 100, "event_time": same_time},
        {"icao24": "g2", "on_ground": False, "last_contact": 100, "event_time": same_time,
         "ingest_time": "2026-12-01T10:06:00Z"},
        {"icao24": "g2", "on_ground": True, "last_contact": 100, "event_time": same_time,
         "ingest_time": "2026-12-01T10:07:00Z"},
        {"icao24": "x1", "on_ground": True},  # no times at all: still counted once
    ]
    executor = ApiToolExecutor("http://test", _client(_paged_flights(rows)[0]), static_registry())
    data = executor.execute(SUMMARY_TOOL_NAME, {"on_ground": True}).data
    assert [r["icao24"] for r in data["latest"]] == ["g1", "g2", "x1"]
    assert data["latest_count"] == 3


def test_summarize_flights_on_ground_caps_the_list_but_not_the_count(monkeypatch):
    import rtdp.agent.tools as tools

    monkeypatch.setattr(tools, "_LATEST_MAX_ROWS", 2)
    rows = [{"icao24": f"g{i}", "on_ground": True, "last_contact": i} for i in range(5)]
    executor = ApiToolExecutor("http://test", _client(_paged_flights(rows)[0]), static_registry())
    data = executor.execute(SUMMARY_TOOL_NAME, {"on_ground": True}).data
    assert (data["latest_count"], len(data["latest"]), data["latest_truncated"]) == (5, 2, True)
