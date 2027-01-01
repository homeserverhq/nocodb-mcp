"""Cross-tenant isolation contract using a disposable second user."""

from __future__ import annotations

from ..expect import find_items, require
from ..harness import Scenario, scenario
from ._helpers import create_base

TOOLS = [
    "list_all_workspaces",
    "list_all_projects",
    "get_project_by_id",
    "update_project",
    "delete_project_by_id",
]


@scenario("isolation", "disposable_tenant_isolation", tools=TOOLS)
def disposable_tenant_isolation(sc: Scenario) -> None:
    base_id = create_base(sc, "isolation-base")

    primary_ws_call = sc.call("primary workspaces", "list_all_workspaces", {})
    primary_ws_ids = {
        str(w.get("id")) for w in find_items(primary_ws_call) if isinstance(w, dict)
    }
    require(bool(primary_ws_ids), "primary account has no workspace")
    workspace_id = sorted(primary_ws_ids)[0]

    if "tenant" not in sc.run.clients:
        if getattr(sc.run, "tenant_opted_out", False):
            sc.skip("second-user isolation", "",
                    "explicit operator opt-out (--no-tenant / AUDIT_TENANT=false)")
            return
        failure = ""
        if sc.run.adapter is not None:
            failure = getattr(sc.run.adapter, "tenant_failure", "")
        sc._record(
            "second-user isolation", "", "FAIL",
            failure or ("no disposable tenant configured; set "
                        "NOCODB_ADMIN_EMAIL/NOCODB_ADMIN_PASSWORD or "
                        "AUDIT_SECOND_USER/AUDIT_SECOND_PASSWORD, or opt out "
                        "explicitly with --no-tenant / AUDIT_TENANT=false"),
        )
        return

    tenant_ws_call = sc.call("tenant workspaces", "list_all_workspaces", {},
                             account="tenant")
    tenant_ws_ids = {
        str(w.get("id")) for w in find_items(tenant_ws_call) if isinstance(w, dict)
    }
    require(not (tenant_ws_ids & primary_ws_ids),
            f"tenant can see primary workspace(s): {sorted(tenant_ws_ids & primary_ws_ids)}")

    tenant_projects = find_items(sc.call("tenant lists primary workspace projects",
                                         "list_all_projects",
                                         {"workspaceId": workspace_id},
                                         account="tenant"))
    require(not any(str(b.get("id")) == base_id for b in tenant_projects
                    if isinstance(b, dict)),
            "tenant can list another tenant's project")

    sc.expect_error("tenant cannot read primary project", "get_project_by_id",
                    {"projectId": base_id}, account="tenant",
                    contains=("404", "not found", "not exist", "403", "forbidden",
                              "permission", "access", "base"))
    sc.expect_error("tenant cannot update primary project", "update_project",
                    {"projectId": base_id, "description": "unauthorized"},
                    account="tenant",
                    contains=("404", "not found", "not exist", "403", "forbidden",
                              "permission", "access", "base"))
    sc.expect_error("tenant cannot delete primary project", "delete_project_by_id",
                    {"projectId": base_id}, account="tenant",
                    contains=("404", "not found", "not exist", "403", "forbidden",
                              "permission", "access", "base"))
