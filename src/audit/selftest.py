"""Tiny self-test for audit transport/decoding/expectation helpers."""

from __future__ import annotations

import datetime as dt
import json
import os

from toon_mcp import json_to_toon

from .backend import NocoDBAdapter
from .expect import is_date_only, is_iso_datetime
from .harness import Run, Scenario, ScenarioDef, parse_snapshot_ref
from .mcp_client import AuditError, ToolCall, _parse_sse, decode_value
from .runner import _residue, record_tenant_status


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


def check_snapshot_ref_scoping() -> None:
    base = "base00000000001"
    table_a = "tabl00000000001"
    table_b = "tabl00000000002"
    view = "view00000000001"
    assert parse_snapshot_ref("bases", base) == ("project", "", base)
    assert parse_snapshot_ref("tables", f"{base}:{table_a}") == (
        "table", base, table_a)
    ref_a = parse_snapshot_ref("records", f"{base}:{table_a}:1")
    ref_b = parse_snapshot_ref("records", f"{base}:{table_b}:1")
    assert ref_a == ("record", f"{base}:{table_a}", "1"), ref_a
    assert ref_b == ("record", f"{base}:{table_b}", "1"), ref_b
    assert ref_a != ref_b
    assert parse_snapshot_ref("filters", f"{base}:{table_a}:{view}:root") == (
        "filter", f"{base}:{table_a}:{view}", "root")
    assert parse_snapshot_ref("records", "bad") is None


def _scenario_with_stub() -> tuple[Scenario, _StubClient, Run, dict[str, str]]:
    tools = [
        {"name": "upsert_records", "annotations": {"readOnlyHint": False}},
        {"name": "create_record", "annotations": {"readOnlyHint": False}},
        {"name": "update_record", "annotations": {"readOnlyHint": False}},
        {"name": "create_filter_group", "annotations": {"readOnlyHint": False}},
        {"name": "replace_filters", "annotations": {"readOnlyHint": False}},
        {"name": "delete_filter_by_id", "annotations": {"readOnlyHint": False}},
        {"name": "update_view", "annotations": {"readOnlyHint": False}},
        {"name": "frobnicate_widget", "annotations": {"readOnlyHint": False}},
        {"name": "get_record_by_id", "annotations": {"readOnlyHint": True}},
    ]
    stub = _StubClient(tools)
    run = Run({"primary": stub}, None)
    definition = ScenarioDef("t", "t", (), lambda sc: None)
    scenario = Scenario(run, definition)
    ids = {
        "base": "base00000000001",
        "table_a": "tabl00000000001",
        "table_b": "tabl00000000002",
        "view_a": "view00000000001",
        "view_b": "view00000000002",
        "field_a": "fld000000000001",
        "field_b": "fld000000000002",
        "foreign_view": "view00000000009",
        "foreign_table": "tabl00000000009",
    }
    base = ids["base"]
    scenario.own_ref("project", "", base)
    scenario.own_ref("table", base, ids["table_a"])
    scenario.own_ref("table", base, ids["table_b"])
    scenario.own_ref("view", f"{base}:{ids['table_a']}", ids["view_a"])
    scenario.own_ref("view", f"{base}:{ids['table_a']}", ids["view_b"])
    scenario.own_ref("field", f"{base}:{ids['table_a']}", ids["field_a"])
    scenario.own_ref("record", f"{base}:{ids['table_a']}", "1")
    scenario.own_ref("record", f"{base}:{ids['table_b']}", "2")
    run.register_link_field(
        base, ids["table_a"], "Linked", ids["table_b"],
        field_id=ids["field_a"],
    )
    run.forbid_ref("record", f"{base}:{ids['table_b']}", "1")
    scenario.allow_ref("filter", f"{base}:{ids['table_a']}:{ids['view_a']}", "root")
    return scenario, stub, run, ids


def check_guard() -> None:
    scenario, stub, run, ids = _scenario_with_stub()
    base = ids["base"]
    table_a = ids["table_a"]
    table_b = ids["table_b"]
    view_a = ids["view_a"]
    view_b = ids["view_b"]
    field_a = ids["field_a"]
    field_b = ids["field_b"]

    assert run.is_id_like("record", "1")
    assert run.is_id_like("record", "3")
    assert not run.is_id_like("record", "rec-own")
    assert run.is_id_like("table", table_a)
    assert run.is_id_like("view", view_a)
    assert run.is_id_like("field", field_a)

    scenario.call("readonly foreign allowed", "get_record_by_id", {
        "projectId": "FOREIGN-PROJECT", "tableId": "FOREIGN-TABLE",
        "recordId": "FOREIGN-RECORD",
    })
    assert stub.call_count == 1

    refusal_cases = [
        ("frobnicate_widget", {"projectId": "FOREIGN-PROJECT"}),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({"Linked": ["1"]}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({"Linked": [{"id": "1"}]}),
        }),
        ("create_record", {
            "projectId": base, "tableId": table_a,
            "fields_json": json.dumps({"Name": "Y", "Linked": ["1"]}),
        }),
        ("upsert_records", {
            "projectId": base, "tableId": table_a,
            "fieldsToMergeOn": ["Name"],
            "records_json": [json.dumps({"Name": "X", "Linked": ["1"]})],
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({"Linked": "1"}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({field_a: ["1"]}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({field_a: [1]}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({field_a: [{"id": "1"}]}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({field_a: "1"}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({field_a: 1}),
        }),
        ("create_record", {
            "projectId": base, "tableId": table_a,
            "fields_json": json.dumps({"Name": "Y", field_a: ["1"]}),
        }),
        ("upsert_records", {
            "projectId": base, "tableId": table_a,
            "fieldsToMergeOn": ["Name"],
            "records_json": [json.dumps({"Name": "X", field_a: ["1"]})],
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({"Notes": "3"}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_a, "recordId": "1",
            "fields_json": json.dumps({"Notes": 3}),
        }),
        ("update_record", {
            "projectId": base, "tableId": table_b, "recordId": "1",
            "fields_json": json.dumps({"Name": "collides with table A"}),
        }),
        ("create_filter_group", {
            "projectId": base, "viewId": view_a,
            "group_operator": "AND",
            "filters_json": json.dumps([
                {"field_id": field_b, "operator": "eq", "value": "X"},
            ]),
        }),
        ("replace_filters", {
            "projectId": base, "viewId": view_a,
            "filter_json": json.dumps({
                "group_operator": "OR",
                "filters": [{"field_id": field_b, "operator": "eq"}],
            }),
        }),
        ("update_view", {"viewId": ids["foreign_view"]}),
        ("delete_filter_by_id", {
            "projectId": base, "viewId": view_b, "id": "root",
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

    scenario._guard("create_filter_group", {
        "projectId": base, "viewId": view_a,
        "group_operator": "AND",
        "filters_json": json.dumps([
            {"field_id": field_a, "operator": "eq", "value": "X"},
        ]),
    })
    scenario._guard("update_record", {
        "projectId": base, "tableId": table_a, "recordId": "1",
        "fields_json": json.dumps({"Name": "Owned", "Linked": ["2"]}),
    })
    scenario._guard("create_record", {
        "projectId": base, "tableId": table_a,
        "fields_json": json.dumps({"Name": "Y", "Linked": ["2"]}),
    })
    scenario._guard("upsert_records", {
        "projectId": base, "tableId": table_a,
        "fieldsToMergeOn": ["Name"],
        "records_json": [json.dumps({"Name": "X", "Linked": ["2"]})],
    })
    scenario._guard("update_record", {
        "projectId": base, "tableId": table_a, "recordId": "1",
        "fields_json": json.dumps({field_a: ["2"]}),
    })
    scenario._guard("create_record", {
        "projectId": base, "tableId": table_a,
        "fields_json": json.dumps({"Name": "Y", field_a: [2]}),
    })
    scenario._guard("upsert_records", {
        "projectId": base, "tableId": table_a,
        "fieldsToMergeOn": ["Name"],
        "records_json": [json.dumps({"Name": "X", field_a: ["2"]})],
    })
    scenario._guard("delete_filter_by_id", {
        "projectId": base, "viewId": view_a, "id": "root",
    })


def check_link_field_metadata() -> None:
    stub = _StubClient([
        {"name": "update_record", "annotations": {"readOnlyHint": False}},
    ])
    run = Run({"primary": stub}, None)
    scenario = Scenario(run, ScenarioDef("t", "t", (), lambda sc: None))
    base = "base00000000001"
    table_a = "tabl00000000001"
    table_b = "tabl00000000009"
    link_id = "fld000000000009"
    scenario.own_ref("record", f"{base}:{table_a}", "1")
    run.forbid_ref("record", f"{base}:{table_b}", "1")
    run.observe_shape("record", "1")
    metadata = {
        "fields": [
            {"id": "fld000000000001", "title": "Name", "type": "SingleLineText"},
            {
                "id": link_id, "title": "MetaLinked",
                "type": "LinkToAnotherRecord",
                "options": {
                    "relation_type": "mm", "related_table_id": table_b,
                },
            },
        ],
    }
    count = scenario.register_link_fields_from_table(base, table_a, metadata)
    assert count == 1, count
    container = f"{base}:{table_a}"
    related = f"{base}:{table_b}"
    assert run.table_links[container]["MetaLinked"] == related
    assert run.table_links[container][link_id] == related
    assert run.link_fields[link_id] == related
    for fields_value in ({"MetaLinked": ["1"]}, {link_id: ["1"]}, {link_id: [1]}):
        before = stub.call_count
        try:
            scenario.call("refusal", "update_record", {
                "projectId": base, "tableId": table_a, "recordId": "1",
                "fields_json": json.dumps(fields_value),
            })
        except AuditError:
            pass
        else:
            raise AssertionError(
                f"metadata link field payload was not refused: {fields_value}"
            )
        assert stub.call_count == before, fields_value

    meta_link_id = "fld000000000010"
    meta_run = Run({"primary": stub}, None)
    meta_scenario = Scenario(meta_run, ScenarioDef("t", "t", (), lambda sc: None))
    meta_scenario.register_link_fields_from_table(base, table_a, {
        "fields": [{
            "id": meta_link_id, "title": "MetaRelation",
            "type": "LinkToAnotherRecord",
            "meta": {"bt": "mm", "fk_related_model_id": table_b},
        }],
    })
    assert meta_run.link_fields[meta_link_id] == related
    assert meta_run.table_links[container]["MetaRelation"] == related


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None,
                 text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or json.dumps(self._payload)

    def json(self) -> dict:
        return self._payload


def check_tenant_admin_precheck() -> None:
    adapter = _tenant_adapter()
    calls: list[tuple[str, str]] = []

    def fake_jwt(method: str, path: str, token: str = "", **kwargs):
        calls.append((method, path))
        if path.endswith("/auth/user/signin"):
            return _FakeResponse(
                400, {"message": "Invalid credentials"}, '{"message":"Invalid credentials"}'
            )
        raise AssertionError(f"unexpected tenant call after failed admin login: {method} {path}")

    adapter._jwt = fake_jwt
    adapter._setup_tenant = lambda run_id: NocoDBAdapter._setup_tenant(
        adapter, run_id
    )
    env_names = (
        "NOCODB_ADMIN_EMAIL", "NOCODB_ADMIN_PASSWORD",
        "AUDIT_SECOND_USER", "AUDIT_SECOND_PASSWORD", "AUDIT_TENANT",
    )
    saved = {name: os.environ.get(name) for name in env_names}
    try:
        os.environ["NOCODB_ADMIN_EMAIL"] = "wrong@example.test"
        os.environ["NOCODB_ADMIN_PASSWORD"] = "wrong-password"
        os.environ["AUDIT_TENANT"] = "true"
        os.environ.pop("AUDIT_SECOND_USER", None)
        os.environ.pop("AUDIT_SECOND_PASSWORD", None)
        adapter.preflight("selftest", full=False)
        assert "admin login failed before tenant signup" in adapter.tenant_failure, (
            adapter.tenant_failure)
        assert adapter.tenant is None, adapter.tenant
        assert calls == [("POST", "/api/v1/auth/user/signin")], calls
        assert adapter.teardown_tenant() == []
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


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


def _tenant_adapter() -> NocoDBAdapter:
    adapter = object.__new__(NocoDBAdapter)
    adapter.base_url = "http://example.invalid"
    adapter.api_key = ""
    adapter.workspace_id = ""
    adapter.profile = {}
    adapter.own_user_id = ""
    adapter.snapshot_before = {}
    adapter.tenant = None
    adapter.tenant_api_key = ""
    adapter.tenant_failure = ""
    adapter.tenant_opted_out = False

    def fake_get(path: str, params: dict | None = None) -> dict:
        if path.endswith("/auth/user/me"):
            return {"id": "user-own", "roles": "super"}
        if path.endswith("/meta/workspaces"):
            return {"list": [{"id": "ws-own"}]}
        return {}

    adapter._get = fake_get

    def fail_setup(run_id: str) -> None:
        raise AuditError("no disposable tenant credentials configured")

    adapter._setup_tenant = fail_setup
    return adapter


def check_tenant_fail_closed() -> None:
    saved = os.environ.get("AUDIT_TENANT")
    try:
        os.environ["AUDIT_TENANT"] = "true"
        adapter = _tenant_adapter()
        adapter.preflight("selftest", full=False)
        assert "no disposable tenant credentials" in adapter.tenant_failure, (
            adapter.tenant_failure)
        assert adapter.tenant_opted_out is False
        run = Run({}, adapter)
        record_tenant_status(run, adapter)
        assert any(r.status == "FAIL" and "disposable tenant setup"
                   in r.label for r in run.results), run.results

        os.environ["AUDIT_TENANT"] = "false"
        opted_out = _tenant_adapter()
        opted_out.preflight("selftest", full=False)
        assert opted_out.tenant_failure == "", opted_out.tenant_failure
        assert opted_out.tenant_opted_out is True
    finally:
        if saved is None:
            os.environ.pop("AUDIT_TENANT", None)
        else:
            os.environ["AUDIT_TENANT"] = saved


def main() -> int:
    check_toon()
    check_sse()
    check_pagination_shape()
    check_dates()
    check_filter_walk()
    check_snapshot_ref_scoping()
    check_guard()
    check_link_field_metadata()
    check_residue_reporting()
    check_tenant_fail_closed()
    check_tenant_admin_precheck()
    print("audit selftest: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
