"""Single-record GET projection and create/update response gate contracts."""

from __future__ import annotations

import base64
import json
from typing import Any

from ..expect import (
    aggregate_flag,
    as_dict,
    check_keys_subset,
    find_items,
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
    decode_filter_root,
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
        "Name": "Projection Record", "Status": "Open", "Score": "high",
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
    sc.own_ref("field", f"{base_id}:{table_id}", field_id)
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
    sc.own_ref("view", f"{base_id}:{table_id}", view_id_new)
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
    sc.own_ref("hook", f"{base_id}:{table_id}", hook_id_new)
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


WRITE_GATE_TOOLS = [
    "create_table",
    "update_table",
    "create_field",
    "update_field",
    "add_field_options",
    "remove_field_options",
    "create_filter",
    "create_filter_group",
    "replace_filters",
    "update_filter",
    "create_sort",
    "update_sort",
    "create_record",
    "update_record",
    "upsert_records",
    "upload_attachment",
    "add_view_column",
    "update_view_column",
    "create_shared_view",
    "update_shared_view",
    "create_shared_project",
    "update_shared_project",
    "create_hook",
    "update_hook",
    "create_comment",
    "update_comment",
    "create_document",
    "update_document",
    "duplicate_document",
    "reorder_document",
    "update_document_share",
]


def _unwrap(call: Any) -> dict[str, Any]:
    data = as_dict(call)
    if isinstance(data, dict):
        for key in ("records", "list", "items", "results", "docs"):
            value = data.get(key)
            if isinstance(value, list) and value and isinstance(value[0], dict):
                return value[0]
    return data if isinstance(data, dict) else {}


def _filter_node(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        if data.get("field_id") is not None:
            return data
        for key in ("filters", "list"):
            child = data.get(key)
            if isinstance(child, (dict, list)):
                found = _filter_node(child)
                if found:
                    return found
    elif isinstance(data, list):
        for item in data:
            found = _filter_node(item)
            if found:
                return found
    return data if isinstance(data, dict) else {}


def _key_set(obj: Any) -> set[str]:
    keys: set[str] = set()
    if not isinstance(obj, dict):
        return keys
    for key, value in obj.items():
        key_text = str(key)
        keys.add(key_text)
        if key_text == "fields" and isinstance(value, dict):
            for field_key in value:
                keys.add(f"fields.{field_key}")
        elif isinstance(value, dict):
            keys.update(f"{key_text}.{nested}" for nested in value)
            nested_fields = value.get("fields")
            if isinstance(nested_fields, dict):
                keys.update(
                    f"{key_text}.fields.{field_key}" for field_key in nested_fields
                )
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            keys.update(
                f"{key_text}[].{nested}" for nested in _key_set(value[0])
            )
    return keys


def _check_gate(sc: Scenario, flag: bool, label: str, created: dict[str, Any],
                updated: dict[str, Any] | None,
                default: dict[str, Any], full: dict[str, Any],
                *, gated_full: bool = False,
                created_can_expand: bool = True,
                updated_can_expand: bool = True) -> None:
    default_keys = _key_set(default)
    full_keys = _key_set(full)
    require(default_keys <= full_keys,
            f"{label}: full projection missing default keys "
            f"{sorted(default_keys - full_keys)}")
    created_keys = _key_set(created)
    updated_keys = _key_set(updated) if updated is not None else set()

    def check_no_extra(obj_keys: set[str], action: str) -> None:
        extra = obj_keys - default_keys
        require(not extra,
                f"ALLOW_ALL_AGGREGATE=false but {label} {action} response leaked "
                f"fields {sorted(extra)}")

    if not flag:
        if gated_full:
            require(default_keys == full_keys,
                    f"{label}: ALLOW_ALL_AGGREGATE=false but include_all_fields leaked "
                    f"fields {sorted(full_keys - default_keys)}")
        check_no_extra(created_keys, "create")
        if updated is not None:
            check_no_extra(updated_keys, "update")
        return

    if not (full_keys - default_keys):
        sc.skip(f"{label} expansion assertion", "",
                f"{label}: default and full projections are identical on this "
                "backend (no additional fields exist); create/update responses "
                "were still asserted to match the default projection")
        check_no_extra(created_keys, "create")
        if updated is not None:
            check_no_extra(updated_keys, "update")
        return

    for action, obj_keys, can_expand in (
        ("create", created_keys, created_can_expand),
        ("update", updated_keys, updated is not None and updated_can_expand),
    ):
        if action == "update" and updated is None:
            continue
        if can_expand:
            require(bool(obj_keys - default_keys),
                    f"{label} {action} response was not expanded with "
                    "ALLOW_ALL_AGGREGATE=true")
        else:
            sc.skip(f"{label} {action} expansion assertion", "",
                    f"{label}: backend {action} response shape exposes no additional "
                    "fields beyond the default projection; response was still "
                    "asserted to match the default projection")
            require(not (obj_keys - default_keys),
                    f"{label} {action} response had fields beyond the default "
                    f"projection: {sorted(obj_keys - default_keys)}")


@scenario("projection", "write_gate_all_create_update", tools=WRITE_GATE_TOOLS)
def write_gate_all_create_update(sc: Scenario) -> None:
    flag = aggregate_flag()
    base_id = create_base(sc, "writegate-base")

    created_table = as_dict(sc.call("create writegate table", "create_table", {
        "projectId": base_id,
        "title": sc.fixture("writegate-table"),
        "description": "Write-gate fixture table.",
        "icon": "table",
        "fields_json": json.dumps(BASE_FIELDS),
    }))
    table_id = str(created_table.get("id") or "")
    require(bool(table_id), "create_table returned no id")
    sc.own_ref("table", base_id, table_id)
    sc.cleanup("delete_table_by_id", {"projectId": base_id, "tableId": table_id})
    table_default = as_dict(sc.call("writegate table default", "get_table_by_id", {
        "projectId": base_id, "tableId": table_id,
    }))
    table_full = as_dict(sc.call("writegate table full", "get_table_by_id", {
        "projectId": base_id, "tableId": table_id, "include_all_fields": True,
    }))
    check_keys_subset(table_default, table_full, "get_table_by_id")
    updated_table = as_dict(sc.call("update writegate table", "update_table", {
        "projectId": base_id,
        "tableId": table_id,
        "description": "Updated write-gate fixture table.",
    }))
    _check_gate(sc, flag, "table", created_table, updated_table, table_default, table_full)

    table = get_table_full(sc, base_id, table_id, "writegate table metadata")
    ids = field_ids(table)
    status_id = ids.get("Status")
    name_id = ids.get("Name")
    require(bool(status_id and name_id), "fixture table missing Status/Name fields")
    view_id = default_view_id(table)
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)
    sc.own_ref("field", f"{base_id}:{table_id}", *ids.values())

    created_field = as_dict(sc.call("create writegate field", "create_field", {
        "projectId": base_id,
        "tableId": table_id,
        "title": "WriteGateField",
        "type": "SingleLineText",
        "description": "Write-gate fixture field.",
    }))
    field_id = str(created_field.get("id") or "")
    require(bool(field_id), "create_field returned no id")
    sc.own_ref("field", f"{base_id}:{table_id}", field_id)
    sc.cleanup("delete_field_by_id", {"projectId": base_id, "fieldId": field_id})
    field_default = as_dict(sc.call("writegate field default", "get_field_by_id", {
        "projectId": base_id, "fieldId": field_id,
    }))
    field_full = as_dict(sc.call("writegate field full", "get_field_by_id", {
        "projectId": base_id, "fieldId": field_id, "include_all_fields": True,
    }))
    check_keys_subset(field_default, field_full, "get_field_by_id")
    updated_field = as_dict(sc.call("update writegate field", "update_field", {
        "projectId": base_id, "fieldId": field_id,
        "description": "Updated write-gate fixture field.",
    }))
    _check_gate(sc, flag, "field", created_field, updated_field,
                field_default, field_full)

    attach_field = create_field(
        sc, base_id, table_id, "writegate-attachment", "Attachment",
        field_type="Attachment",
    )

    status_default = as_dict(sc.call("writegate status default", "get_field_by_id", {
        "projectId": base_id, "fieldId": status_id,
    }))
    status_full = as_dict(sc.call("writegate status full", "get_field_by_id", {
        "projectId": base_id, "fieldId": status_id, "include_all_fields": True,
    }))
    added_option = as_dict(sc.call("writegate add option", "add_field_options", {
        "projectId": base_id,
        "fieldId": status_id,
        "choices_json": json.dumps([{"title": "Pending", "color": "#FFAA00"}]),
    }))
    removed_option = as_dict(sc.call("writegate remove option", "remove_field_options", {
        "projectId": base_id,
        "fieldId": status_id,
        "choices_json": json.dumps([{"title": "Pending"}]),
    }))
    _check_gate(sc, flag, "field_options", added_option, removed_option,
                status_default, status_full)

    created_record = _unwrap(sc.call("create writegate record", "create_record", {
        "projectId": base_id,
        "tableId": table_id,
        "fields_json": json.dumps({
            "Name": "WriteGate Record",
            "Status": "Open",
            "Score": "medium",
            "Notes": "Write-gate record notes",
        }),
    }))
    record_id = str(created_record.get("id") or "")
    require(bool(record_id), "create_record returned no id")
    sc.own_ref("record", f"{base_id}:{table_id}", record_id)
    sc.cleanup("delete_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": record_id,
    })
    record_default = as_dict(sc.call("writegate record default", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": record_id,
    }))
    record_full = as_dict(sc.call("writegate record full", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": record_id,
        "include_all_fields": True,
    }))
    check_keys_subset(record_default, record_full, "get_record_by_id")
    updated_record = _unwrap(sc.call("update writegate record", "update_record", {
        "projectId": base_id,
        "tableId": table_id,
        "recordId": record_id,
        "fields_json": json.dumps({"Score": "low"}),
    }))
    _check_gate(sc, flag, "record", created_record, updated_record,
                record_default, record_full)

    upsert_record = _unwrap(sc.call("writegate upsert records", "upsert_records", {
        "projectId": base_id,
        "tableId": table_id,
        "fieldsToMergeOn": ["Name"],
        "records_json": [json.dumps({"Name": "WriteGate Record", "Score": "updated"})],
    }))
    require(bool(str(upsert_record.get("id") or "")),
            "upsert_records returned no record id")
    _check_gate(sc, flag, "upsert_records", upsert_record, None,
                record_default, record_full)

    uploaded_record = _unwrap(sc.call("writegate upload attachment",
                                      "upload_attachment", {
                                          "projectId": base_id,
                                          "tableId": table_id,
                                          "recordId": record_id,
                                          "fieldId": attach_field,
                                          "filename": f"{sc.fixture('writegate-attach')}.txt",
                                          "contentType": "text/plain",
                                          "fileBase64": base64.b64encode(
                                              b"write-gate attachment"
                                          ).decode("ascii"),
                                      }))
    require(bool(str(uploaded_record.get("id") or "")),
            "upload_attachment returned no record id")
    _check_gate(sc, flag, "upload_attachment", uploaded_record, None,
                record_default, record_full)

    added_column = as_dict(sc.call("writegate add column", "add_view_column", {
        "viewId": view_id,
        "fk_column_id": field_id,
        "show": True,
        "order": 5,
    }))
    columns_default = find_items(sc.call("writegate columns default",
                                         "list_view_columns", {"viewId": view_id}))
    columns_full = find_items(sc.call("writegate columns full",
                                      "list_view_columns", {
                                          "viewId": view_id,
                                          "include_all_fields": True,
                                      }))
    added_column_id = str(added_column.get("id") or "")
    require(bool(added_column_id), "add_view_column returned no id")
    sc.own_ref("column", f"{base_id}:{table_id}:{view_id}", added_column_id)
    column_default_obj = next(
        (c for c in columns_default if isinstance(c, dict)
         and str(c.get("id")) == added_column_id), {})
    column_full_obj = next(
        (c for c in columns_full if isinstance(c, dict)
         and str(c.get("id")) == added_column_id), {})
    require(bool(column_default_obj and column_full_obj),
            "added view column missing from list_view_columns")
    _check_gate(sc, flag, "view_column", added_column, None,
                column_default_obj, column_full_obj, gated_full=True)
    sc.skip("view_column update projection gate", "",
            "NocoDB CE PATCH view-column (update_view_column) returns a scalar "
            "success count without projection fields; the update call is "
            "exercised and its persisted effect is checked in the views contract")
    sc.call("writegate update column", "update_view_column", {
        "viewId": view_id, "columnId": added_column_id, "show": True,
    })

    created_comment = as_dict(sc.call("writegate create comment", "create_comment", {
        "tableId": table_id,
        "recordId": record_id,
        "comment": "WriteGate comment",
    }))
    comment_id = str(created_comment.get("id") or "")
    require(bool(comment_id), "create_comment returned no id")
    sc.own_ref("comment", f"{base_id}:{table_id}:{record_id}", comment_id)
    sc.cleanup("delete_comment_by_id", {"commentId": comment_id})
    comments_default = find_items(sc.call("writegate comments default",
                                          "list_all_comments", {
                                              "tableId": table_id,
                                              "recordId": record_id,
                                          }))
    comments_full = find_items(sc.call("writegate comments full",
                                       "list_all_comments", {
                                           "tableId": table_id,
                                           "recordId": record_id,
                                           "include_all_fields": True,
                                       }))
    comment_default_obj = next(
        (c for c in comments_default if isinstance(c, dict)
         and str(c.get("id")) == comment_id), {})
    comment_full_obj = next(
        (c for c in comments_full if isinstance(c, dict)
         and str(c.get("id")) == comment_id), {})
    require(bool(comment_default_obj and comment_full_obj),
            "created comment missing from list_all_comments")
    updated_comment = as_dict(sc.call("writegate update comment", "update_comment", {
        "commentId": comment_id, "tableId": table_id,
        "comment": "WriteGate comment updated",
    }))
    _check_gate(sc, flag, "comment", created_comment, updated_comment,
                comment_default_obj, comment_full_obj, gated_full=True)
    sc.call("writegate delete comment", "delete_comment_by_id", {
        "commentId": comment_id,
    })

    created_filter = sc.call("writegate create filter", "create_filter", {
        "projectId": base_id,
        "viewId": view_id,
        "field_id": name_id,
        "operator": "eq",
        "value": "WriteGate Record",
    })
    filter_node = _filter_node(as_dict(created_filter))
    filter_id = str(filter_node.get("id") or "")
    require(bool(filter_id), "create_filter returned no filter id")
    sc.own_ref("filter", f"{base_id}:{table_id}:{view_id}", filter_id)
    filters_default = decode_filter_root(sc.call(
        "writegate filters default", "list_all_filters", {
            "projectId": base_id, "viewId": view_id,
        }))
    filters_full = decode_filter_root(sc.call(
        "writegate filters full", "list_all_filters", {
            "projectId": base_id, "viewId": view_id, "include_all_fields": True,
        }))
    filter_default_obj = _filter_node(filters_default)
    filter_full_obj = _filter_node(filters_full)
    require(bool(filter_default_obj and filter_full_obj),
            "filters missing from list_all_filters")
    updated_filter = sc.call("writegate update filter", "update_filter", {
        "projectId": base_id,
        "viewId": view_id,
        "id": filter_id,
        "value": "WriteGate Updated",
    })
    _check_gate(sc, flag, "filter", filter_node,
                _filter_node(as_dict(updated_filter)),
                filter_default_obj, filter_full_obj, gated_full=True)
    group_call = sc.call("writegate create filter group", "create_filter_group", {
        "projectId": base_id,
        "viewId": view_id,
        "group_operator": "AND",
        "filters_json": json.dumps([
            {"field_id": status_id, "operator": "eq", "value": "Open"},
            {"field_id": name_id, "operator": "eq", "value": "WriteGate Record"},
        ]),
    })
    _check_gate(sc, flag, "filter_group", _filter_node(as_dict(group_call)), None,
                filter_default_obj, filter_full_obj, gated_full=True)
    replaced = sc.call("writegate replace filters", "replace_filters", {
        "projectId": base_id,
        "viewId": view_id,
        "filter_json": json.dumps({
            "group_operator": "OR",
            "filters": [{"field_id": status_id, "operator": "eq", "value": "Open"}],
        }),
    })
    _check_gate(sc, flag, "replace_filters", _filter_node(as_dict(replaced)), None,
                filter_default_obj, filter_full_obj, gated_full=True)

    created_sort = as_dict(sc.call("writegate create sort", "create_sort", {
        "projectId": base_id,
        "viewId": view_id,
        "field_id": name_id,
        "direction": "asc",
    }))
    sort_id = str(created_sort.get("id") or "")
    require(bool(sort_id), "create_sort returned no id")
    sc.own_ref("sort", f"{base_id}:{table_id}:{view_id}", sort_id)
    sorts_default = find_items(sc.call("writegate sorts default", "list_all_sorts", {
        "projectId": base_id, "viewId": view_id,
    }))
    sorts_full = find_items(sc.call("writegate sorts full", "list_all_sorts", {
        "projectId": base_id, "viewId": view_id, "include_all_fields": True,
    }))
    sort_default_obj = next(
        (s for s in sorts_default if isinstance(s, dict)
         and str(s.get("id")) == sort_id), {})
    sort_full_obj = next(
        (s for s in sorts_full if isinstance(s, dict)
         and str(s.get("id")) == sort_id), {})
    require(bool(sort_default_obj and sort_full_obj),
            "created sort missing from list_all_sorts")
    updated_sort = as_dict(sc.call("writegate update sort", "update_sort", {
        "projectId": base_id,
        "viewId": view_id,
        "id": sort_id,
        "direction": "desc",
    }))
    _check_gate(sc, flag, "sort", created_sort, updated_sort,
                sort_default_obj, sort_full_obj, gated_full=True)
    sc.call("writegate delete sort", "delete_sort_by_id", {
        "projectId": base_id, "viewId": view_id, "id": sort_id,
    })

    created_shared_view = as_dict(sc.call("writegate create shared view",
                                          "create_shared_view", {
                                              "viewId": view_id,
                                          }))
    require(bool(created_shared_view.get("uuid")),
            "create_shared_view returned no uuid")
    shared_views_default = find_items(sc.call("writegate shared views default",
                                              "list_shared_views", {
                                                  "tableId": table_id,
                                              }))
    shared_views_full = find_items(sc.call("writegate shared views full",
                                           "list_shared_views", {
                                               "tableId": table_id,
                                               "include_all_fields": True,
                                           }))
    shared_view_default_obj = next(
        (v for v in shared_views_default if isinstance(v, dict)
         and str(v.get("uuid")) == str(created_shared_view.get("uuid"))), {})
    shared_view_full_obj = next(
        (v for v in shared_views_full if isinstance(v, dict)
         and str(v.get("uuid")) == str(created_shared_view.get("uuid"))), {})
    require(bool(shared_view_default_obj and shared_view_full_obj),
            "shared view missing from list_shared_views")
    updated_shared_view = as_dict(sc.call("writegate update shared view",
                                          "update_shared_view", {
                                              "viewId": view_id,
                                              "password": "writegate-pass",
                                          }))
    _check_gate(sc, flag, "shared_view", created_shared_view, updated_shared_view,
                shared_view_default_obj, shared_view_full_obj, gated_full=True)
    sc.call("writegate delete shared view", "delete_shared_view", {
        "viewId": view_id,
    })

    created_shared_project = as_dict(sc.call("writegate create shared project",
                                             "create_shared_project", {
                                                 "projectId": base_id,
                                                 "roles": "viewer",
                                             }))
    shared_project_default = as_dict(sc.call("writegate shared project default",
                                             "get_shared_project", {
                                                 "projectId": base_id,
                                             }))
    shared_project_full = as_dict(sc.call("writegate shared project full",
                                          "get_shared_project", {
                                              "projectId": base_id,
                                              "include_all_fields": True,
                                          }))
    updated_shared_project = as_dict(sc.call("writegate update shared project",
                                             "update_shared_project", {
                                                 "projectId": base_id,
                                                 "roles": "viewer",
                                             }))
    _check_gate(sc, flag, "shared_project", created_shared_project,
                updated_shared_project, shared_project_default,
                shared_project_full, created_can_expand=False)
    sc.call("writegate delete shared project", "delete_shared_project", {
        "projectId": base_id,
    })

    created_hook = as_dict(sc.call("writegate create hook", "create_hook", {
        "tableId": table_id,
        "title": sc.fixture("writegate-hook"),
        "description": "Write-gate inactive hook.",
        "operation": "insert",
        "type": "url",
        "notification_json": json.dumps({
            "type": "URL",
            "payload": {"method": "POST", "path": "https://example.invalid/h"},
        }),
        "active": False,
    }))
    hook_id = str(created_hook.get("id") or "")
    require(bool(hook_id), "create_hook returned no id")
    sc.own_ref("hook", f"{base_id}:{table_id}", hook_id)
    sc.cleanup("delete_hook_by_id", {"hookId": hook_id})
    hook_default = as_dict(sc.call("writegate hook default", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id,
    }))
    hook_full = as_dict(sc.call("writegate hook full", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id, "include_all_fields": True,
    }))
    updated_hook = as_dict(sc.call("writegate update hook", "update_hook", {
        "tableId": table_id,
        "hookId": hook_id,
        "description": "Updated write-gate inactive hook.",
    }))
    _check_gate(sc, flag, "hook", created_hook, updated_hook,
                hook_default, hook_full)

    created_document = as_dict(sc.call("writegate create document",
                                       "create_document", {
                                           "projectId": base_id,
                                           "title": sc.fixture("writegate-doc"),
                                       }))
    doc_id = str(created_document.get("id") or "")
    require(bool(doc_id), "create_document returned no id")
    sc.own_ref("document", base_id, doc_id)
    sc.cleanup("delete_document_by_id", {"projectId": base_id, "docId": doc_id})
    doc_default = as_dict(sc.call("writegate document default", "get_document_by_id", {
        "projectId": base_id, "docId": doc_id,
    }))
    doc_full = as_dict(sc.call("writegate document full", "get_document_by_id", {
        "projectId": base_id, "docId": doc_id, "include_all_fields": True,
    }))
    check_keys_subset(doc_default, doc_full, "get_document_by_id")
    version = int(doc_full.get("version", 1))
    updated_document = as_dict(sc.call("writegate update document", "update_document", {
        "projectId": base_id,
        "docId": doc_id,
        "version": version,
        "title": sc.fixture("writegate-doc-updated"),
    }))
    _check_gate(sc, flag, "document", created_document, updated_document,
                doc_default, doc_full)
    duplicated_document = _unwrap(sc.call("writegate duplicate document",
                                          "duplicate_document", {
                                              "projectId": base_id,
                                              "docId": doc_id,
                                              "title": sc.fixture("writegate-dup"),
                                          }))
    dup_id = str(duplicated_document.get("id") or "")
    require(bool(dup_id), "duplicate_document returned no id")
    sc.own_ref("document", base_id, dup_id)
    sc.cleanup("delete_document_by_id", {"projectId": base_id, "docId": dup_id})
    _check_gate(sc, flag, "duplicate_document", duplicated_document, None,
                doc_default, doc_full)
    reordered_document = as_dict(sc.call("writegate reorder document",
                                         "reorder_document", {
                                             "projectId": base_id,
                                             "docId": doc_id,
                                             "order": 7.0,
                                         }))
    _check_gate(sc, flag, "reorder_document", reordered_document, None,
                doc_default, doc_full)
    sc.call("writegate share document", "share_document", {
        "projectId": base_id, "docId": doc_id,
    })
    shared_document = as_dict(sc.call("writegate update document share",
                                      "update_document_share", {
                                          "projectId": base_id,
                                          "docId": doc_id,
                                          "include_subtree": True,
                                      }))
    _check_gate(sc, flag, "update_document_share", shared_document, None,
                doc_default, doc_full)
    sc.call("writegate unshare document", "unshare_document", {
        "projectId": base_id, "docId": doc_id,
    })
