"""Schema/metadata-only contract checks (Section 6.8 A/D9)."""

from __future__ import annotations

import re
from typing import Any

from ..harness import Scenario, scenario

DATETIME_HINT = "ISO 8601 format (2026-06-22T15:00:00-04:00)."

DATE_PARAMS = {
    ("create_record", "fields_json"): DATETIME_HINT,
    ("update_record", "fields_json"): DATETIME_HINT,
    ("upsert_records", "records_json"): DATETIME_HINT,
}

PAGINATION_PAGE_TOOLS = ("list_all_records", "list_all_linked_records")

TARGET_KEYS = {
    "projectId", "tableId", "fieldId", "viewId", "recordId", "id",
    "commentId", "hookId", "columnId", "docId",
}

DESTRUCTIVE_EXTRA = {
    "remove_field_options", "replace_filters", "unlink_records",
    "hide_all_view_columns", "unshare_document",
}

IDEMPOTENT_DELETE_ALLOWLIST = {
    "delete_shared_view", "delete_shared_project", "remove_field_options",
}


def _prop(tool: dict[str, Any], name: str) -> dict[str, Any]:
    return ((tool.get("inputSchema") or {}).get("properties") or {}).get(name) or {}


def _is_destructive(name: str) -> bool:
    return name.startswith(("delete_", "remove_")) or name in DESTRUCTIVE_EXTRA


def _schema_checks(sc: Scenario) -> None:
    tools = sc.run.client.tools()
    by_name = {str(t.get("name")): t for t in tools}
    names = sorted(by_name)

    def check(label: str, ok: bool, detail: str = "") -> None:
        sc._record(label, "", "PASS" if ok else "FAIL", detail)

    check("tool count is 84", len(tools) == 84, f"found {len(tools)}")
    check("tool names unique", len(names) == len(tools), "duplicate names found")
    check("tool names snake_case", all(re.fullmatch(r"[a-z][a-z0-9_]*", n) for n in names),
          f"invalid: {[n for n in names if not re.fullmatch(r'[a-z][a-z0-9_]*', n)]}")
    check("all tools have descriptions", all(str(t.get("description") or "").strip() for t in tools),
          f"missing: {[n for n, t in by_name.items() if not str(t.get('description') or '').strip()]}")
    check("all input schemas are objects",
          all((t.get("inputSchema") or {}).get("type") == "object" for t in tools), "")

    missing_param_desc: list[str] = []
    for name, tool in by_name.items():
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for prop, spec in props.items():
            if not str(spec.get("description") or "").strip():
                missing_param_desc.append(f"{name}.{prop}")
    check("all parameters have schema descriptions", not missing_param_desc,
          f"missing: {missing_param_desc[:20]}")

    missing_ann: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        required = ("title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
        missing = [k for k in required if k not in ann or ann[k] is None]
        if missing:
            missing_ann.append(f"{name}:{missing}")
        elif not isinstance(ann.get("title"), str) or not ann["title"].strip():
            missing_ann.append(f"{name}:empty-title")
    check("all annotations have five fields", not missing_ann, f"issues: {missing_ann[:20]}")

    bad_titles: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        expected = name.replace("_", " ").title()
        if ann.get("title") != expected:
            bad_titles.append(f"{name}:{ann.get('title')!r}!={expected!r}")
    check("annotation titles are formal function names", not bad_titles,
          f"bad: {bad_titles}")

    conflicts: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        if name.startswith("create_") and ann.get("idempotentHint") is True:
            conflicts.append(f"{name}:create-idempotent")
        if _is_destructive(name) and ann.get("destructiveHint") is not True:
            conflicts.append(f"{name}:destructive")
        if not _is_destructive(name) and ann.get("destructiveHint") is True:
            conflicts.append(f"{name}:destructive-false-positive")
        if name.startswith("delete_") and "idempotentHint" in ann:
            if name in IDEMPOTENT_DELETE_ALLOWLIST:
                if ann.get("idempotentHint") is not True:
                    conflicts.append(f"{name}:delete-idempotent-allowlist")
            elif ann.get("idempotentHint") is not False:
                conflicts.append(f"{name}:delete-idempotent")
        if name.startswith("remove_") and name not in IDEMPOTENT_DELETE_ALLOWLIST and ann.get("idempotentHint") is not False:
            conflicts.append(f"{name}:remove-idempotent")
        if name.startswith(("get_", "list_", "check_", "count_", "search_")) and ann.get("readOnlyHint") is not True:
            conflicts.append(f"{name}:readonly")
        if name.startswith(("create_", "update_", "delete_", "remove_", "add_", "replace_",
                            "link_", "unlink_", "upload_", "duplicate_", "reorder_",
                            "share_", "unshare_", "export_", "show_", "hide_")) and ann.get("readOnlyHint") is True:
            conflicts.append(f"{name}:mutation-readonly")
    check("annotation safety hints consistent", not conflicts, f"conflicts: {conflicts}")

    bad_dates: list[str] = []
    for (tool_name, param), hint in DATE_PARAMS.items():
        desc = str(_prop(by_name.get(tool_name, {}), param).get("description") or "")
        if hint not in desc:
            bad_dates.append(f"{tool_name}.{param}")
    check("canonical datetime hints on schema", not bad_dates,
          f"bad: {bad_dates}")

    bad_pagination: list[str] = []
    for name in PAGINATION_PAGE_TOOLS:
        props = (by_name.get(name, {}).get("inputSchema") or {}).get("properties") or {}
        page = props.get("page") or {}
        if page.get("type") != "integer" or page.get("default") != 1:
            bad_pagination.append(f"{name}.page")
        size = props.get("pageSize") or {}
        if size.get("type") != "integer" or not isinstance(size.get("default"), int):
            bad_pagination.append(f"{name}.pageSize")
    project_props = (by_name.get("list_all_projects", {}).get("inputSchema") or {}).get("properties") or {}
    for key in ("limit", "offset"):
        spec = project_props.get(key) or {}
        if spec.get("type") != "integer" or spec.get("default") != 0:
            bad_pagination.append(f"list_all_projects.{key}")
    check("pagination fields present with integer defaults", not bad_pagination,
          f"bad: {bad_pagination}")

    exact_doc = "Default False (common fields only). Set True for all fields."
    bad_gate: list[str] = []
    bad_doc: list[str] = []
    for name, tool in by_name.items():
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        if name.startswith("list_"):
            spec = props.get("include_all_fields") or {}
            if not spec:
                bad_gate.append(f"{name}:missing-param")
                continue
            if spec.get("type") != "boolean" or spec.get("default") is not False:
                bad_gate.append(f"{name}:param")
        elif "include_all_fields" in props:
            if name.startswith(("create_", "update_", "delete_", "remove_", "upload_")):
                continue
            spec = props["include_all_fields"]
            if spec.get("type") != "boolean" or spec.get("default") is not False:
                bad_gate.append(f"{name}:param")
        spec = props.get("include_all_fields")
        if spec:
            desc = str(spec.get("description") or "").strip()
            if desc != exact_doc:
                bad_doc.append(f"{name}:{desc!r}")
    check("aggregate list include_all_fields present with boolean default", not bad_gate,
          f"bad: {bad_gate}")
    check("include_all_fields schema description is exact", not bad_doc,
          f"non-exact: {bad_doc}")

    exposed: list[str] = []
    for name, tool in by_name.items():
        if name.startswith(("create_", "update_", "delete_", "remove_")):
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            if "include_all_fields" in props:
                exposed.append(name)
    check("create/update/delete/remove do not expose include_all_fields", not exposed,
          f"exposed: {exposed}")

    update_missing_id: list[str] = []
    for name, tool in by_name.items():
        if not name.startswith("update_"):
            continue
        required = (tool.get("inputSchema") or {}).get("required") or []
        if not set(required) & TARGET_KEYS:
            update_missing_id.append(name)
    check("update tools require target id", not update_missing_id,
          f"missing id: {update_missing_id}")


@scenario("schema", "metadata_contract", tools=[])
def metadata_contract(sc: Scenario) -> None:
    _schema_checks(sc)
