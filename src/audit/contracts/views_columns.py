"""View and view-column lifecycle, projection and gate contracts."""

from __future__ import annotations

from ..expect import as_dict, check_keys_subset, find_items, first_id, require
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    check_aggregate_list,
    create_base,
    create_table,
    create_view,
    field_ids,
    get_table_full,
)

TOOLS = [
    "list_all_views",
    "get_view_by_id",
    "create_view",
    "update_view",
    "delete_view_by_id",
    "list_view_columns",
    "add_view_column",
    "update_view_column",
    "show_all_view_columns",
    "hide_all_view_columns",
]


@scenario("views", "views_and_columns_lifecycle", tools=TOOLS)
def views_and_columns_lifecycle(sc: Scenario) -> None:
    base_id = create_base(sc, "views-base")
    table_id = create_table(sc, base_id, "views", BASE_FIELDS)
    table = get_table_full(sc, base_id, table_id)
    ids = field_ids(table)
    name_id = ids.get("Name")
    require(bool(name_id), "fixture table has no Name field")
    default_view = str((table.get("views") or [{}])[0].get("id") or "")
    require(bool(default_view), "fixture table has no default view")
    sc.own_ref("view", f"{base_id}:{table_id}", default_view)
    sc.own_ref("field", f"{base_id}:{table_id}", *ids.values())

    list_views = sc.call("list views include own", "list_all_views", {"tableId": table_id})
    require(any(str(v.get("id")) == default_view for v in find_items(list_views)
                if isinstance(v, dict)),
            "default view missing from list_all_views")
    check_aggregate_list(sc, "list views gate", "list_all_views", {"tableId": table_id})

    view_default = as_dict(sc.call("get view default", "get_view_by_id", {
        "tableId": table_id, "viewId": default_view,
    }))
    view_full = as_dict(sc.call("get view full", "get_view_by_id", {
        "tableId": table_id, "viewId": default_view, "include_all_fields": True,
    }))
    check_keys_subset(view_default, view_full, "get_view_by_id")
    require(len(view_default) < len(view_full),
            "get_view_by_id include_all_fields=True returned no additional fields")

    extra_view = create_view(sc, table_id, "extra")
    sc.call("update view", "update_view", {
        "viewId": extra_view,
        "viewType": "grid",
        "title": sc.fixture("extra-updated"),
        "description": "Updated MCP audit view description.",
    })
    extra_after = as_dict(sc.call("get view after update", "get_view_by_id", {
        "tableId": table_id, "viewId": extra_view, "include_all_fields": True,
    }))
    require(extra_after.get("title") == sc.fixture("extra-updated"),
            f"view update title not persisted: {extra_after.get('title')!r}")

    column_call = sc.call("add view column", "add_view_column", {
        "viewId": default_view,
        "fk_column_id": name_id,
        "show": True,
        "order": 1,
    })
    require(as_dict(column_call) is not None, "add_view_column response is empty")
    column_id = first_id(column_call)
    sc.own_ref("column", f"{base_id}:{table_id}:{default_view}", column_id)

    columns_default = sc.call("list columns default", "list_view_columns", {
        "viewId": default_view,
    })
    columns_full = sc.call("list columns full", "list_view_columns", {
        "viewId": default_view, "include_all_fields": True,
    })
    full_items = find_items(columns_full)
    require(bool(full_items), "list_view_columns returned no columns")
    column = next((c for c in full_items
                   if isinstance(c, dict) and str(c.get("id")) == column_id), None)
    require(column is not None, "added view column not present in list_view_columns")
    check_aggregate_list(sc, "list columns gate", "list_view_columns", {
        "viewId": default_view,
    })

    sc.call("update view column", "update_view_column", {
        "viewId": default_view,
        "columnId": column_id,
        "show": False,
    })
    sc.call("hide all view columns", "hide_all_view_columns", {"viewId": default_view})
    sc.call("show all view columns", "show_all_view_columns", {"viewId": default_view})

    sc.call("delete view", "delete_view_by_id", {"viewId": extra_view})
    sc.expect_error("repeat delete view fails", "delete_view_by_id", {
        "viewId": extra_view,
    }, contains=("404", "not found", "not exist", "422", "view"))
    sc.expect_error("deleted view get fails", "get_view_by_id", {
        "tableId": table_id, "viewId": extra_view,
    }, contains=("not found", "does not exist", "404"))
