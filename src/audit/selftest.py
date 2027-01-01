"""Tiny self-test for audit transport/decoding/expectation helpers."""

from __future__ import annotations

import datetime as dt
import json

from toon_mcp import json_to_toon

from .backend import NocoDBAdapter
from .expect import is_date_only, is_iso_datetime
from .harness import Run, Scenario, ScenarioDef
from .mcp_client import AuditError, ToolCall, _parse_sse, decode_value
from .runner import _residue


def check_toon() -> None:
    payload = [{"id": "abc", "name": "fixture"}]
    encoded = json_to_toon(payload)
    decoded = decode_value(encoded)
    assert decoded == payload, decoded


def check_sse() -> None:
    body = (
        'event: message\n'
        'data: {"jsonrpc":"2.0","id":2,"result":{"ok":true}}\n\n'
        'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
    )
    messages = _parse_sse(body)
    assert len(messages) == 2
    assert messages[0]["result"]["ok"] is True


def check_pagination_shape() -> None:
    envelope = {"items": [], "page": 1, "per_page": 50, "total": 0, "total_pages": 0}
    for key in ("items", "page", "per_page", "total", "total_pages"):
        assert key in envelope
    assert envelope["page"] == 1 and envelope["per_page"] > 0


def check_dates() -> None:
    assert is_iso_datetime("2026-06-22T15:00:00-04:00")
    assert is_iso_datetime("2026-06-22T15:00:00Z")
    assert not is_iso_datetime("2026-06-22T15:00:00")
    assert not is_iso_datetime("2026-06-22 15:00:00")
    assert is_date_only("2026-06-22")
    assert not is_date_only("2026-06-22T15:00:00Z")
    parsed = dt.date.fromisoformat("2026-06-22")
    assert parsed.year == 2026


class _StubClient:
    def __init__(self, tools: list[dict]):
        self._tools = tools
        self.call_count = 0

    def tools(self) -> list[dict]:
        return self._tools

    def call(self, name: str, arguments: dict | None = None) -> ToolCall:
        self.call_count += 1
        return ToolCall(name, arguments or {},
                        {"content": [{"type": "text", "text": "{}"}]}, 0.0)


def check_filter_walk() -> None:
    raw_dict = {
        "list": {
            "id": "root",
            "group_operator": "AND",
            "filters": [
                {"id": "f1", "field_id": "fld1", "operator": "eq", "value": "X"},
            ],
        }
    }
    ids = {str(n.get("id")) for n in NocoDBAdapter._walk_filter_nodes(raw_dict)}
    assert ids == {"root", "f1"}, ids
    raw_list = {
        "list": [
            {"id": "root", "group_operator": "OR", "filters": [
                {"id": "f2", "field_id": "fld2"},
            ]},
        ]
    }
    ids_list = {str(n.get("id")) for n in NocoDBAdapter._walk_filter_nodes(raw_list)}
    assert ids_list == {"root", "f2"}, ids_list


def _scenario_with_stub() -> tuple[Scenario, _StubClient, Run]:
    tools = [
        {"name": "upsert_records", "annotations": {"readOnlyHint": False}},
        {"name": "create_filter_group", "annotations": {"readOnlyHint": False}},
        {"name": "replace_filters", "annotations": {"readOnlyHint": False}},
        {"name": "update_record", "annotations": {"readOnlyHint": False}},
        {"name": "frobnicate_widget", "annotations": {"readOnlyHint": False}},
        {"name": "get_record_by_id", "annotations": {"readOnlyHint": True}},
    ]
    stub = _StubClient(tools)
    run = Run({"primary": stub}, None)
    definition = ScenarioDef("t", "t", (), lambda sc: None)
    scenario = Scenario(run, definition)
    run.own("proj-own", "table-own", "view-own", "rec-own", "field-own")
    return scenario, stub, run


def check_guard() -> None:
    scenario, stub, run = _scenario_with_stub()
    scenario.call("readonly foreign allowed", "get_record_by_id", {
        "projectId": "FOREIGN-PROJECT", "tableId": "FOREIGN-TABLE",
        "recordId": "FOREIGN-RECORD",
    })
    assert stub.call_count == 1

    refusal_cases = [
        ("frobnicate_widget", {"projectId": "FOREIGN-PROJECT"}),
        ("upsert_records", {
            "projectId": "FOREIGN-PROJECT", "tableId": "FOREIGN-TABLE",
            "fieldsToMergeOn": ["Name"],
            "records_json": [json.dumps({"Name": "X"})],
        }),
        ("create_filter_group", {
            "projectId": "proj-own", "viewId": "view-own",
            "group_operator": "AND",
            "filters_json": json.dumps([
                {"field_id": "FOREIGN-FIELD", "operator": "eq", "value": "X"},
            ]),
        }),
        ("replace_filters", {
            "projectId": "proj-own", "viewId": "view-own",
            "filter_json": json.dumps({
                "group_operator": "OR",
                "filters": [{"field_id": "FOREIGN-FIELD", "operator": "eq"}],
            }),
        }),
        ("update_record", {
            "projectId": "proj-own", "tableId": "table-own",
            "recordId": "rec-own",
            "fields_json": json.dumps({"Linked": ["FOREIGN-RECORD"]}),
        }),
    ]
    for tool, args in refusal_cases:
        before = stub.call_count
        try:
            scenario.call("refusal", tool, args)
        except AuditError:
            pass
        else:
            raise AssertionError(f"{tool}: foreign target was not refused")
        assert stub.call_count == before, f"{tool}: underlying call was made"

    run.forbidden_ids.add("PRE-EXISTING-RECORD")
    before = stub.call_count
    try:
        scenario.call("forbidden id refusal", "update_record", {
            "projectId": "proj-own", "tableId": "table-own",
            "recordId": "rec-own",
            "fields_json": json.dumps({"Linked": "PRE-EXISTING-RECORD"}),
        })
    except AuditError:
        pass
    else:
        raise AssertionError("pre-existing foreign id was not refused")
    assert stub.call_count == before

    scenario._guard("create_filter_group", {
        "projectId": "proj-own", "viewId": "view-own",
        "filters_json": json.dumps([
            {"field_id": "field-own", "operator": "eq", "value": "X"},
        ]),
    })
    scenario._guard("update_record", {
        "projectId": "proj-own", "tableId": "table-own",
        "recordId": "rec-own",
        "fields_json": json.dumps({"Linked": ["rec-own"]}),
    })


def _resources(filter_ids: set[str]) -> dict:
    resources = NocoDBAdapter._empty_resources()
    resources["filters"]["ids"] = set(filter_ids)
    resources["filters"]["count"] = len(filter_ids)
    return resources


def check_residue_reporting() -> None:
    adapter = object.__new__(NocoDBAdapter)
    adapter.workspace_id = ""
    adapter.api_key = ""
    adapter.base_url = ""

    adapter.snapshot_before = {
        "resources": _resources({"vw:root", "vw:f1"}), "errors": {},
    }
    adapter.snapshot = lambda: {
        "resources": _resources({"vw:root", "vw:f1", "vw:f2"}), "errors": {},
    }
    report = adapter.residue("runselftest")
    assert report["count_diffs"].get("filters") == {"before": 2, "after": 3}, report
    assert "filters" in report["missing_pre_existing"]
    assert report["missing_pre_existing"]["filters"] == []

    adapter.snapshot_before = {
        "resources": _resources({"vw:root"}), "errors": {},
    }
    adapter.snapshot = lambda: {
        "resources": _resources({"vw:root"}), "errors": {},
    }
    clean = adapter.residue("runselftest")
    resource_types = set(NocoDBAdapter.RESOURCE_TYPES)
    assert set(clean["count_diffs"]) == resource_types, clean["count_diffs"]
    assert all(diff["before"] == diff["after"]
               for diff in clean["count_diffs"].values())
    assert set(clean["missing_pre_existing"]) == resource_types
    assert all(not missing
               for missing in clean["missing_pre_existing"].values())

    class _FakeAdapter:
        def residue(self, run_id: str) -> dict:
            return {
                "prefix": "MCPAudit-x-",
                "counts": {"filters": 0},
                "examples": {},
                "errors": {"filters": "backend timeout"},
                "count_diffs": {"filters": {"before": 1, "after": 1}},
                "missing_pre_existing": {"filters": []},
                "side_effects": {},
            }

    run = Run({}, None)
    _residue(run, _FakeAdapter())
    by_label = {(r.label, r.status): r for r in run.results}
    assert ("filters snapshot fetch failed", "FAIL") in by_label, by_label
    assert ("filters count unchanged", "PASS") in by_label, by_label
    assert ("filters pre-existing records preserved", "PASS") in by_label, by_label


def main() -> int:
    check_toon()
    check_sse()
    check_pagination_shape()
    check_dates()
    check_filter_walk()
    check_guard()
    check_residue_reporting()
    print("audit selftest: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
