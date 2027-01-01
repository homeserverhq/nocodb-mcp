"""Shared view and shared project contracts, including PUBLIC_URL rewriting."""

from __future__ import annotations

from ..expect import (
    as_dict,
    check_keys_subset,
    find_items,
    internal_origin,
    public_origin,
    require,
)
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    check_aggregate_list,
    create_base,
    create_table,
    get_table_full,
)

TOOLS = [
    "list_shared_views",
    "create_shared_view",
    "update_shared_view",
    "delete_shared_view",
    "get_shared_project",
    "create_shared_project",
    "update_shared_project",
    "delete_shared_project",
]


@scenario("sharing", "shared_views_and_projects", tools=TOOLS)
def shared_views_and_projects(sc: Scenario) -> None:
    base_id = create_base(sc, "sharing-base")
    table_id = create_table(sc, base_id, "sharing", BASE_FIELDS)
    table = get_table_full(sc, base_id, table_id)
    view_id = str((table.get("views") or [{}])[0].get("id") or "")
    require(bool(view_id), "fixture table has no default view")
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)

    created_view = as_dict(sc.call("create shared view", "create_shared_view", {
        "viewId": view_id,
    }))
    require(bool(created_view.get("uuid")),
            f"create_shared_view returned no uuid: {created_view}")
    sc.call("update shared view", "update_shared_view", {
        "viewId": view_id,
        "password": "mcp-audit-share-pass",
    })
    check_aggregate_list(sc, "list shared views gate", "list_shared_views", {
        "tableId": table_id,
    })
    sc.call("delete shared view", "delete_shared_view", {"viewId": view_id})
    repeat_view = sc.call("delete shared view repeat", "delete_shared_view", {
        "viewId": view_id,
    })
    require(not repeat_view.is_error,
            "repeat delete_shared_view should succeed (idempotent hint True)")

    expected_origin = public_origin()
    internal = internal_origin()
    require(bool(expected_origin), "NOCODB_PUBLIC_URL or NOCODB_BASE_URL must be set")

    created_project = as_dict(sc.call("create shared project", "create_shared_project", {
        "projectId": base_id, "roles": "viewer",
    }))
    url = str(created_project.get("url") or "")
    require(bool(url) and url.startswith(expected_origin),
            f"create_shared_project url {url!r} does not start with public origin {expected_origin!r}")
    if internal and internal != expected_origin:
        require(internal not in url,
                f"create_shared_project url leaks internal origin: {url!r}")

    shared_default = as_dict(sc.call("get shared project default", "get_shared_project", {
        "projectId": base_id,
    }))
    shared_full = as_dict(sc.call("get shared project full", "get_shared_project", {
        "projectId": base_id, "include_all_fields": True,
    }))
    check_keys_subset(shared_default, shared_full, "get_shared_project")
    require(len(shared_default) < len(shared_full),
            "get_shared_project include_all_fields=True returned no additional fields")
    full_url = str(shared_full.get("url") or "")
    require(bool(full_url) and full_url.startswith(expected_origin),
            f"get_shared_project url {full_url!r} does not start with public origin {expected_origin!r}")
    default_url = str(shared_default.get("url") or "")
    require(bool(default_url) and default_url.startswith(expected_origin),
            f"get_shared_project default url {default_url!r} does not start with public origin")

    sc.call("update shared project", "update_shared_project", {
        "projectId": base_id,
        "roles": "viewer",
    })
    sc.call("delete shared project", "delete_shared_project", {"projectId": base_id})
    repeat_project = sc.call("delete shared project repeat", "delete_shared_project", {
        "projectId": base_id,
    })
    require(not repeat_project.is_error,
            "repeat delete_shared_project should succeed (idempotent hint True)")
