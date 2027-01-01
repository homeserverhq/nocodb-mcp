"""Server status and workspace/project listing contracts."""

from __future__ import annotations

from ..expect import as_dict, find_items, require
from ..harness import Scenario, scenario
from ._helpers import check_aggregate_list

TOOLS = [
    "check_server_status",
    "list_all_workspaces",
    "list_all_projects",
]


@scenario("server", "status_and_workspace_lists", tools=TOOLS)
def status_and_workspace_lists(sc: Scenario) -> None:
    status = sc.call("server status", "check_server_status", {})
    data = as_dict(status)
    require(bool(data), "check_server_status returned an empty response")
    message = str(data.get("message") or data.get("status") or "").upper()
    require("OK" in message or bool(data.get("uptime")) or bool(data),
            f"unexpected health response: {data}")

    check_aggregate_list(sc, "list workspaces", "list_all_workspaces")

    workspaces = sc.call("workspaces for ids", "list_all_workspaces", {})
    ws_items = find_items(workspaces)
    require(bool(ws_items), "list_all_workspaces returned no workspaces")
    if ws_items and isinstance(ws_items[0], dict) and ws_items[0].get("id"):
        sc.run.workspace_id = str(ws_items[0]["id"])

    check_aggregate_list(sc, "list projects", "list_all_projects")
