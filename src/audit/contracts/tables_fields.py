"""Table and field CRUD, options, projection and gate contracts."""

from __future__ import annotations

import json

from ..expect import as_dict, check_keys_subset, find_items, require
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    check_aggregate_list,
    create_base,
    create_field,
    create_table,
    field_ids,
    get_table_full,
)

TOOLS = [
    "create_table",
    "get_table_by_id",
    "list_all_tables",
    "update_table",
    "delete_table_by_id",
    "create_field",
    "get_field_by_id",
    "update_field",
    "delete_field_by_id",
    "add_field_options",
    "remove_field_options",
]


@scenario("schema_tables", "tables_and_fields_crud", tools=TOOLS)
def tables_and_fields_crud(sc: Scenario) -> None:
    base_id = create_base(sc, "tables-base")
    table_id = create_table(sc, base_id, "tables", BASE_FIELDS)

    default_table = as_dict(sc.call("get table default", "get_table_by_id", {
        "projectId": base_id, "tableId": table_id,
    }))
    full_table = as_dict(sc.call("get table full", "get_table_by_id", {
        "projectId": base_id, "tableId": table_id, "include_all_fields": True,
    }))
    check_keys_subset(default_table, full_table, "get_table_by_id")
    require(len(default_table) < len(full_table),
            "get_table_by_id include_all_fields=True returned no additional fields")
    require(bool(full_table.get("fields")),
            "get_table_by_id full response has no fields")

    list_default = sc.call("list tables include own", "list_all_tables", {
        "projectId": base_id,
    })
    require(any(str(t.get("id")) == table_id for t in find_items(list_default)
                if isinstance(t, dict)),
            "created table missing from list_all_tables")
    check_aggregate_list(sc, "list tables gate", "list_all_tables", {"projectId": base_id})

    sc.call("update table", "update_table", {
        "projectId": base_id,
        "tableId": table_id,
        "description": "Updated MCP audit fixture table.",
        "icon": "grid",
    })
    updated_table = as_dict(sc.call("get table after update", "get_table_by_id", {
        "projectId": base_id, "tableId": table_id, "include_all_fields": True,
    }))
    require(updated_table.get("description") == "Updated MCP audit fixture table.",
            f"table update not persisted: {updated_table.get('description')!r}")

    ids = field_ids(full_table)
    status_id = ids.get("Status")
    require(bool(status_id), "fixture table has no Status field")
    sc.own_ref("field", f"{base_id}:{table_id}", *ids.values())

    temp_field = create_field(sc, base_id, table_id, "temp-field", "TempField")
    field_default = as_dict(sc.call("get field default", "get_field_by_id", {
        "projectId": base_id, "fieldId": temp_field,
    }))
    field_full = as_dict(sc.call("get field full", "get_field_by_id", {
        "projectId": base_id, "fieldId": temp_field, "include_all_fields": True,
    }))
    check_keys_subset(field_default, field_full, "get_field_by_id")
    require(len(field_default) < len(field_full),
            "get_field_by_id include_all_fields=True returned no additional fields")

    sc.call("update field", "update_field", {
        "projectId": base_id,
        "fieldId": temp_field,
        "description": "Updated MCP audit fixture field.",
    })
    field_after = as_dict(sc.call("get field after update", "get_field_by_id", {
        "projectId": base_id, "fieldId": temp_field, "include_all_fields": True,
    }))
    require(field_after.get("description") == "Updated MCP audit fixture field.",
            f"field update not persisted: {field_after.get('description')!r}")

    sc.call("delete field", "delete_field_by_id", {
        "projectId": base_id, "fieldId": temp_field,
    })
    sc.expect_error("deleted field get fails", "get_field_by_id", {
        "projectId": base_id, "fieldId": temp_field,
    }, contains=("404", "not found", "not exist", "422", "field"))

    sc.call("add field options", "add_field_options", {
        "projectId": base_id,
        "fieldId": status_id,
        "choices_json": json.dumps([{"title": "Pending", "color": "#FFAA00"}]),
    })
    options_after_add = as_dict(sc.call("get field options after add", "get_field_by_id", {
        "projectId": base_id, "fieldId": status_id, "include_all_fields": True,
    }))
    require("Pending" in json.dumps(options_after_add),
            "added choice Pending not present in field options")

    sc.call("remove field options", "remove_field_options", {
        "projectId": base_id,
        "fieldId": status_id,
        "choices_json": json.dumps([{"title": "Pending"}]),
    })
    options_after_remove = as_dict(sc.call("get field options after remove", "get_field_by_id", {
        "projectId": base_id, "fieldId": status_id, "include_all_fields": True,
    }))
    require("Pending" not in json.dumps(options_after_remove),
            "removed choice Pending still present in field options")
