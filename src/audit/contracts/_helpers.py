"""Shared fixture helpers for audit contracts (not a contract module)."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

from ..expect import (
    aggregate_flag,
    as_dict,
    check_list_projection,
    find_items,
    first_id,
    require,
)
from ..harness import Scenario
from ..mcp_client import AuditError, decode_value

BASE_FIELDS = [
    {"title": "Name", "type": "SingleLineText", "description": "Display name"},
    {
        "title": "Status",
        "type": "SingleSelect",
        "description": "Workflow state",
        "options": {
            "choices": [
                {"title": "Open", "color": "#36BFFF"},
                {"title": "Closed", "color": "#FF0000"},
            ]
        },
    },
    {"title": "Score", "type": "SingleLineText", "description": "Score label"},
    {"title": "DueDate", "type": "DateTime", "description": "Due date"},
    {"title": "Notes", "type": "LongText", "description": "Long notes"},
]

SIMPLE_FIELDS = [
    {"title": "Name", "type": "SingleLineText", "description": "Display name"},
]


def create_base(sc: Scenario, suffix: str = "base", title: str | None = None) -> str:
    call = sc.call(
        f"create base {suffix}",
        "create_project",
        {
            "title": title or sc.fixture(suffix),
            "description": "MCP audit fixture base.",
            "iconColor": "#36BFFF",
        },
    )
    base_id = first_id(call)
    sc.own_ref("project", "", base_id)
    sc.cleanup("delete_project_by_id", {"projectId": base_id})
    return base_id


def create_table(
    sc: Scenario,
    base_id: str,
    suffix: str = "table",
    fields: list[dict[str, Any]] | None = None,
    title: str | None = None,
) -> str:
    args: dict[str, Any] = {
        "projectId": base_id,
        "title": title or sc.fixture(suffix),
        "description": "MCP audit fixture table.",
        "icon": "table",
    }
    if fields is not None:
        args["fields_json"] = json.dumps(fields)
    call = sc.call(f"create table {suffix}", "create_table", args)
    table_id = first_id(call)
    sc.own_ref("table", base_id, table_id)
    sc.cleanup("delete_table_by_id", {"projectId": base_id, "tableId": table_id})
    return table_id


def get_table_full(sc: Scenario, base_id: str, table_id: str,
                   label: str = "get table full") -> dict[str, Any]:
    call = sc.call(label, "get_table_by_id", {
        "projectId": base_id, "tableId": table_id, "include_all_fields": True,
    })
    return as_dict(call)


def field_ids(table: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for field in table.get("fields", []) or []:
        if isinstance(field, dict) and field.get("title") and field.get("id") is not None:
            result[str(field["title"])] = str(field["id"])
    return result


def default_view_id(table: dict[str, Any]) -> str:
    views = table.get("views") or []
    if not views or not isinstance(views[0], dict):
        raise AuditError("table fixture has no views")
    return str(views[0].get("id"))


def create_field(
    sc: Scenario,
    base_id: str,
    table_id: str,
    suffix: str,
    title: str,
    field_type: str = "SingleLineText",
    description: str = "MCP audit fixture field.",
    options: dict[str, Any] | None = None,
) -> str:
    args: dict[str, Any] = {
        "projectId": base_id,
        "tableId": table_id,
        "title": title,
        "type": field_type,
        "description": description,
    }
    if options is not None:
        args["options_json"] = json.dumps(options)
    call = sc.call(f"create field {suffix}", "create_field", args)
    field_id = first_id(call)
    sc.own_ref("field", f"{base_id}:{table_id}", field_id)
    if field_type == "LinkToAnotherRecord" and options and options.get("related_table_id"):
        sc.register_link_field(
            base_id, table_id, title, str(options["related_table_id"]), field_id
        )
    sc.cleanup("delete_field_by_id", {
        "projectId": base_id, "fieldId": field_id,
    })
    return field_id


def create_record(sc: Scenario, base_id: str, table_id: str,
                  fields: dict[str, Any], suffix: str = "record") -> str:
    call = sc.call(
        f"create record {suffix}",
        "create_record",
        {
            "projectId": base_id,
            "tableId": table_id,
            "fields_json": json.dumps(fields),
        },
    )
    record_id = first_id(call)
    sc.own_ref("record", f"{base_id}:{table_id}", record_id)
    sc.cleanup("delete_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": record_id,
    })
    return record_id


def create_view(sc: Scenario, table_id: str, suffix: str = "view",
                title: str | None = None, view_type: str = "grid") -> str:
    call = sc.call(
        f"create view {suffix}",
        "create_view",
        {"tableId": table_id, "title": title or sc.fixture(suffix), "type": view_type},
    )
    view_id = first_id(call)
    base_id = sc.run.table_base.get(table_id, "")
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)
    sc.cleanup("delete_view_by_id", {"viewId": view_id})
    return view_id


def create_document(
    sc: Scenario,
    base_id: str,
    suffix: str = "doc",
    title: str | None = None,
    parent_id: str | None = None,
    content: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> str:
    args: dict[str, Any] = {
        "projectId": base_id,
        "title": title or sc.fixture(suffix),
    }
    if content is not None:
        args["content_json"] = json.dumps(content)
    if meta is not None:
        args["meta_json"] = json.dumps(meta)
    if parent_id:
        args["parentId"] = parent_id
    call = sc.call(f"create document {suffix}", "create_document", args)
    doc_id = first_id(call)
    sc.own_ref("document", base_id, doc_id)
    sc.cleanup("delete_document_by_id", {"projectId": base_id, "docId": doc_id})
    return doc_id


def create_hook(sc: Scenario, table_id: str, suffix: str = "hook") -> str:
    call = sc.call(
        f"create hook {suffix}",
        "create_hook",
        {
            "tableId": table_id,
            "title": sc.fixture(suffix),
            "description": "Inactive audit webhook.",
            "operation": "insert",
            "type": "url",
            "notification_json": json.dumps({
                "type": "URL",
                "payload": {"method": "POST", "path": "https://example.invalid/audit-hook"},
            }),
            "active": False,
        },
    )
    hook_id = first_id(call)
    base_id = sc.run.table_base.get(table_id, "")
    sc.own_ref("hook", f"{base_id}:{table_id}", hook_id)
    sc.cleanup("delete_hook_by_id", {"hookId": hook_id})
    return hook_id


def create_comment(sc: Scenario, table_id: str, record_id: str,
                   text: str, suffix: str = "comment") -> str:
    call = sc.call(
        f"create comment {suffix}",
        "create_comment",
        {"tableId": table_id, "recordId": record_id, "comment": text},
    )
    comment_id = first_id(call)
    base_id = sc.run.table_base.get(table_id, "")
    sc.own_ref("comment", f"{base_id}:{table_id}:{record_id}", comment_id)
    sc.cleanup("delete_comment_by_id", {"commentId": comment_id})
    return comment_id


def upload_attachment(sc: Scenario, base_id: str, table_id: str,
                      record_id: str, field_id: str,
                      suffix: str = "attachment") -> Any:
    payload = base64.b64encode(b"hello audit attachment").decode("ascii")
    return sc.call(
        f"upload attachment {suffix}",
        "upload_attachment",
        {
            "projectId": base_id,
            "tableId": table_id,
            "recordId": record_id,
            "fieldId": field_id,
            "filename": f"{sc.fixture(suffix)}.txt",
            "contentType": "text/plain",
            "fileBase64": payload,
        },
    )


def flatten_record(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "id" in item:
        out["id"] = item["id"]
    if "id_fields" in item:
        out["id_fields"] = item["id_fields"]
    fields = item.get("fields")
    if isinstance(fields, dict):
        for key, value in fields.items():
            out[f"field:{key}"] = value
    else:
        out["fields"] = fields
    return out


def check_aggregate_list(
    sc: Scenario,
    label: str,
    tool: str,
    args: dict[str, Any] | None = None,
    item_normalizer: Any = None,
    expect_expansion: bool = True,
) -> None:
    base_args = dict(args or {})
    flag = aggregate_flag()
    default_call = sc.call(f"{label} default", tool, base_args)
    full_args = dict(base_args)
    full_args["include_all_fields"] = True
    full_call = sc.call(f"{label} full", tool, full_args)
    default_items = find_items(default_call)
    full_items = find_items(full_call)
    if item_normalizer is not None:
        default_items = [item_normalizer(item) for item in default_items]
        full_items = [item_normalizer(item) for item in full_items]
    check_list_projection(default_items, full_items, flag, label, expect_expansion)


def decode_filter_nodes(call: Any) -> list[dict[str, Any]]:
    data = as_dict(call)
    raw = decode_value(data.get("filters", data))
    nodes: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("id") is not None and (node.get("field_id") or "filters" in node):
                nodes.append(node)
            for child in node.get("filters", []) if isinstance(node.get("filters"), list) else []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(raw)
    return nodes


def decode_filter_root(call: Any) -> Any:
    data = as_dict(call)
    return decode_value(data.get("filters", data))


def wait_for_job(sc: Scenario, base_id: str, job_id: str,
                 timeout: float = 45.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        call = sc.run.client.call("list_jobs", {"projectId": base_id})
        sc.run.tools_called.add("list_jobs")
        if not call.is_error:
            try:
                jobs = find_items(call)
            except AuditError:
                jobs = []
            for job in jobs:
                if isinstance(job, dict) and str(job.get("id")) == str(job_id):
                    last = job
                    if job.get("status") in ("completed", "failed", "error"):
                        return job
        time.sleep(0.3)
    return last


def projection_flag_extra(sc: Scenario, label: str, default_obj: dict[str, Any],
                          full_obj: dict[str, Any], created_obj: dict[str, Any],
                          updated_obj: dict[str, Any] | None = None) -> None:
    flag = aggregate_flag()
    default_keys = set(default_obj)
    with sc_require_projection(flag, created_obj, default_keys,
                              f"{label} create response"):
        pass
    if updated_obj is not None:
        with sc_require_projection(flag, updated_obj, default_keys,
                                  f"{label} update response"):
            pass


class sc_require_projection:
    def __init__(self, flag: bool, obj: dict[str, Any], default_keys: set[str],
                 label: str):
        self.flag = flag
        self.obj = obj
        self.default_keys = default_keys
        self.label = label

    def __enter__(self) -> None:
        extra = set(self.obj) - self.default_keys
        if self.flag:
            require(bool(extra), f"{self.label} was not expanded with ALLOW_ALL_AGGREGATE=true")
        else:
            require(
                not extra,
                f"ALLOW_ALL_AGGREGATE=false but {self.label} leaked fields {sorted(extra)}",
            )

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False
