"""Project (NocoDB base) CRUD, projection and aggregate-gate contracts."""

from __future__ import annotations

from ..expect import as_dict, aggregate_flag, check_keys_subset, find_items, require
from ..harness import Scenario, scenario
from ._helpers import check_aggregate_list

TOOLS = [
    "create_project",
    "get_project_by_id",
    "list_all_projects",
    "update_project",
    "delete_project_by_id",
]


def _check_create_update_gate(flag: bool, created: dict, updated: dict,
                              default_keys: set[str], label: str) -> None:
    created_extra = set(created) - default_keys
    updated_extra = set(updated) - default_keys
    if flag:
        require(bool(created_extra),
                f"{label} create response was not expanded with ALLOW_ALL_AGGREGATE=true")
        require(bool(updated_extra),
                f"{label} update response was not expanded with ALLOW_ALL_AGGREGATE=true")
    else:
        require(not created_extra,
                f"ALLOW_ALL_AGGREGATE=false but {label} create response leaked fields {sorted(created_extra)}")
        require(not updated_extra,
                f"ALLOW_ALL_AGGREGATE=false but {label} update response leaked fields {sorted(updated_extra)}")


@scenario("projects", "project_crud_projection", tools=TOOLS)
def project_crud_projection(sc: Scenario) -> None:
    flag = aggregate_flag()
    created_call = sc.call("create project", "create_project", {
        "title": sc.fixture("project"),
        "description": "MCP audit fixture project.",
        "iconColor": "#36BFFF",
    })
    created = as_dict(created_call)
    project_id = str(created.get("id") or "")
    require(bool(project_id), "create_project returned no id")
    sc.own_ref("project", "", project_id)
    sc.cleanup("delete_project_by_id", {"projectId": project_id})

    default_call = sc.call("get project default", "get_project_by_id", {
        "projectId": project_id,
    })
    default = as_dict(default_call)
    full_call = sc.call("get project full", "get_project_by_id", {
        "projectId": project_id, "include_all_fields": True,
    })
    full = as_dict(full_call)
    check_keys_subset(default, full, "get_project_by_id")
    require(len(default) < len(full),
            "get_project_by_id include_all_fields=True returned no additional fields")
    require(bool(created), "create_project response is empty")

    update_call = sc.call("update project", "update_project", {
        "projectId": project_id,
        "description": "Updated MCP audit fixture project.",
        "iconColor": "#00AAFF",
    })
    updated = as_dict(update_call)
    require(bool(updated), "update_project response is empty")
    _check_create_update_gate(flag, created, updated, set(default), "project")

    full_after = as_dict(sc.call("get project after update", "get_project_by_id", {
        "projectId": project_id, "include_all_fields": True,
    }))
    require(full_after.get("description") == "Updated MCP audit fixture project.",
            f"project update not persisted: {full_after.get('description')!r}")

    list_call = sc.call("list projects include own", "list_all_projects", {})
    ids = {str(item.get("id")) for item in find_items(list_call) if isinstance(item, dict)}
    require(project_id in ids, "created project missing from list_all_projects")

    check_aggregate_list(sc, "list projects gate", "list_all_projects")

    sc.call("delete project", "delete_project_by_id", {"projectId": project_id})
    sc.expect_error("deleted project get fails", "get_project_by_id", {
        "projectId": project_id,
    }, contains=("404", "not found", "not exist", "422", "base"))

    list_after = sc.call("list projects after delete", "list_all_projects", {})
    ids_after = {str(item.get("id")) for item in find_items(list_after) if isinstance(item, dict)}
    require(project_id not in ids_after,
            "deleted project still present in list_all_projects")
