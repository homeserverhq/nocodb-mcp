"""Single-record GET projection and create/update response gate contracts."""

from __future__ import annotations

from ..expect import (
    aggregate_flag,
    as_dict,
    check_keys_subset,
    require,
)
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    create_base,
    create_document,
    create_field,
    create_hook,
    create_record,
    create_table,
    create_view,
    default_view_id,
    field_ids,
    flatten_record,
    get_table_full,
)

TOOLS = [
    "get_project_by_id",
    "get_table_by_id",
    "get_field_by_id",
    "get_record_by_id",
    "get_view_by_id",
    "get_shared_project",
    "get_hook_by_id",
    "get_document_by_id",
    "create_field",
    "update_field",
    "create_view",
    "update_view",
    "create_hook",
    "update_hook",
    "create_shared_project",
    "create_document",
]


def _projection_pair(sc: Scenario, label: str, tool: str, args: dict) -> tuple[dict, dict]:
    default = as_dict(sc.call(f"{label} default", tool, args))
    full = as_dict(sc.call(f"{label} full", tool, {**args, "include_all_fields": True}))
    check_keys_subset(default, full, tool)
    require(len(default) < len(full),
            f"{tool} include_all_fields=True returned no additional fields")
    return default, full


def _check_create_update_gate(flag: bool, created: dict, updated: dict,
                              default_keys: set[str], label: str) -> None:
    c_extra = set(created) - default_keys
    u_extra = set(updated) - default_keys
    if flag:
        require(bool(c_extra),
                f"{label} create response was not expanded with ALLOW_ALL_AGGREGATE=true")
        require(bool(u_extra),
                f"{label} update response was not expanded with ALLOW_ALL_AGGREGATE=true")
    else:
        require(not c_extra,
                f"ALLOW_ALL_AGGREGATE=false but {label} create leaked fields {sorted(c_extra)}")
        require(not u_extra,
                f"ALLOW_ALL_AGGREGATE=false but {label} update leaked fields {sorted(u_extra)}")


@scenario("projection", "single_get_projection_and_write_gate", tools=TOOLS)
def single_get_projection_and_write_gate(sc: Scenario) -> None:
    flag = aggregate_flag()
    base_id = create_base(sc, "projection-base")
    table_id = create_table(sc, base_id, "projection", BASE_FIELDS)
    table = get_table_full(sc, base_id, table_id)
    ids = field_ids(table)
    view_id = default_view_id(table)
    record_id = create_record(sc, base_id, table_id, {
        "Name": "Projection Record", "Status": "Open", "Score": 7,
        "DueDate": "2026-06-22T15:00:00-04:00", "Notes": "Projection notes",
    }, "projection-record")
    doc_id = create_document(sc, base_id, "projection-doc")
    hook_id = create_hook(sc, table_id, "projection-hook")
    sc.call("create shared project for projection", "create_shared_project", {
        "projectId": base_id, "roles": "viewer",
    })

    _projection_pair(sc, "project", "get_project_by_id", {"projectId": base_id})
    _projection_pair(sc, "table", "get_table_by_id", {
        "projectId": base_id, "tableId": table_id,
    })

    created_field = as_dict(sc.call("create projection field", "create_field", {
        "projectId": base_id,
        "tableId": table_id,
        "title": "ProjectionField",
        "type": "SingleLineText",
        "description": "Projection fixture field.",
    }))
    field_id = str(created_field.get("id") or "")
    require(bool(field_id), "create_field returned no id")
    sc.own(field_id)
    sc.cleanup("delete_field_by_id", {
        "projectId": base_id, "fieldId": field_id,
    })
    field_default, _ = _projection_pair(sc, "field", "get_field_by_id", {
        "projectId": base_id, "fieldId": field_id,
    })
    updated_field = as_dict(sc.call("update projection field", "update_field", {
        "projectId": base_id, "fieldId": field_id,
        "description": "Updated projection fixture field.",
    }))
    _check_create_update_gate(flag, created_field, updated_field,
                              set(field_default), "field")

    record_default = as_dict(sc.call("record projection default", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": record_id,
    }))
    record_full = as_dict(sc.call("record projection full", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": record_id,
        "include_all_fields": True,
    }))
    check_keys_subset(flatten_record(record_default), flatten_record(record_full),
                      "get_record_by_id")
    require(len(flatten_record(record_default)) < len(flatten_record(record_full)),
            "get_record_by_id include_all_fields=True returned no additional fields")

    _projection_pair(sc, "view", "get_view_by_id", {
        "tableId": table_id, "viewId": view_id,
    })
    _projection_pair(sc, "hook", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id,
    })
    _projection_pair(sc, "document", "get_document_by_id", {
        "projectId": base_id, "docId": doc_id,
    })
    _projection_pair(sc, "shared project", "get_shared_project", {
        "projectId": base_id,
    })

    created_view = as_dict(sc.call("create projection view", "create_view", {
        "tableId": table_id,
        "title": sc.fixture("projection-view"),
        "type": "grid",
    }))
    view_id_new = str(created_view.get("id") or "")
    require(bool(view_id_new), "create_view returned no id")
    sc.own(view_id_new)
    sc.cleanup("delete_view_by_id", {"viewId": view_id_new})
    view_default, _ = _projection_pair(sc, "new view", "get_view_by_id", {
        "tableId": table_id, "viewId": view_id_new,
    })
    updated_view = as_dict(sc.call("update projection view", "update_view", {
        "viewId": view_id_new,
        "viewType": "grid",
        "title": sc.fixture("projection-view-updated"),
    }))
    _check_create_update_gate(flag, created_view, updated_view,
                              set(view_default), "view")

    created_hook = as_dict(sc.call("create projection hook", "create_hook", {
        "tableId": table_id,
        "title": sc.fixture("projection-created-hook"),
        "description": "Projection hook.",
        "operation": "insert",
        "type": "url",
        "notification_json": '{"type":"URL","payload":{"method":"POST","path":"https://example.invalid/h"}}',
        "active": False,
    }))
    hook_id_new = str(created_hook.get("id") or "")
    require(bool(hook_id_new), "create_hook returned no id")
    sc.own(hook_id_new)
    sc.cleanup("delete_hook_by_id", {"hookId": hook_id_new})
    hook_default, _ = _projection_pair(sc, "new hook", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id_new,
    })
    updated_hook = as_dict(sc.call("update projection hook", "update_hook", {
        "tableId": table_id, "hookId": hook_id_new,
        "description": "Updated projection hook.",
    }))
    _check_create_update_gate(flag, created_hook, updated_hook,
                              set(hook_default), "hook")
