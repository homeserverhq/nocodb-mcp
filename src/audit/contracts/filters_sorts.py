"""View filter and sort lifecycle, projection and gate contracts."""

from __future__ import annotations

import json

from ..expect import aggregate_flag, as_dict, check_list_projection, find_items, first_id, require
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    check_aggregate_list,
    create_base,
    create_table,
    decode_filter_nodes,
    decode_filter_root,
    field_ids,
    get_table_full,
)

TOOLS = [
    "list_all_filters",
    "create_filter",
    "create_filter_group",
    "replace_filters",
    "update_filter",
    "delete_filter_by_id",
    "list_all_sorts",
    "create_sort",
    "update_sort",
    "delete_sort_by_id",
]


@scenario("filters_sorts", "filters_and_sorts_lifecycle", tools=TOOLS)
def filters_and_sorts_lifecycle(sc: Scenario) -> None:
    base_id = create_base(sc, "filters-base")
    table_id = create_table(sc, base_id, "filters", BASE_FIELDS)
    table = get_table_full(sc, base_id, table_id)
    view_id = str((table.get("views") or [{}])[0].get("id") or "")
    require(bool(view_id), "fixture table has no default view")
    ids = field_ids(table)
    name_id = ids.get("Name")
    status_id = ids.get("Status")
    score_id = ids.get("Score")
    require(bool(name_id and status_id and score_id), "missing fixture fields")
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)
    sc.own_ref("field", f"{base_id}:{table_id}", *ids.values())
    sc.allow_ref("filter", f"{base_id}:{table_id}:{view_id}", "root")

    sc.call("create filter", "create_filter", {
        "projectId": base_id,
        "viewId": view_id,
        "field_id": status_id,
        "operator": "eq",
        "value": "Open",
    })
    filters_full = sc.call("list filters after create", "list_all_filters", {
        "projectId": base_id, "viewId": view_id, "include_all_fields": True,
    })
    nodes = decode_filter_nodes(filters_full)
    require(bool(nodes), "created filter not present in list_all_filters")
    filter_id = next((str(n.get("id")) for n in nodes if n.get("field_id")),
                     str(nodes[0].get("id")))
    sc.own_ref("filter", f"{base_id}:{table_id}:{view_id}", filter_id)

    flag = aggregate_flag()
    filters_default_call = sc.call("list filters default", "list_all_filters", {
        "projectId": base_id, "viewId": view_id,
    })
    filters_full_call = sc.call("list filters full", "list_all_filters", {
        "projectId": base_id, "viewId": view_id, "include_all_fields": True,
    })
    default_nodes = decode_filter_nodes(filters_default_call)
    full_nodes = decode_filter_nodes(filters_full_call)
    check_list_projection(default_nodes, full_nodes, flag, "list_all_filters")

    sc.call("update filter", "update_filter", {
        "projectId": base_id,
        "viewId": view_id,
        "id": filter_id,
        "value": "Closed",
    })
    nodes_after = decode_filter_nodes(sc.call("list filters after update", "list_all_filters", {
        "projectId": base_id, "viewId": view_id,
    }))
    require(any(str(n.get("value")) == "Closed" for n in nodes_after),
            "filter update value not reflected in list_all_filters")

    sc.call("create filter group", "create_filter_group", {
        "projectId": base_id,
        "viewId": view_id,
        "group_operator": "AND",
        "filters_json": json.dumps([
            {"field_id": status_id, "operator": "eq", "value": "Open"},
            {"field_id": score_id, "operator": "gte", "value": "1"},
        ]),
    })
    nodes_group = decode_filter_nodes(sc.call("list filters after group", "list_all_filters", {
        "projectId": base_id, "viewId": view_id,
    }))
    require(any(str(n.get("group_operator")) == "AND" for n in nodes_group),
            "filter group AND not present in list_all_filters")

    sc.call("replace filters", "replace_filters", {
        "projectId": base_id,
        "viewId": view_id,
        "filter_json": json.dumps({
            "group_operator": "OR",
            "filters": [{"field_id": status_id, "operator": "eq", "value": "Open"}],
        }),
    })
    root_after = decode_filter_root(sc.call("list filters after replace", "list_all_filters", {
        "projectId": base_id, "viewId": view_id, "include_all_fields": True,
    }))
    require("OR" in json.dumps(root_after),
            "replaced filter tree OR group not reflected")

    sc.call("delete filters root", "delete_filter_by_id", {
        "projectId": base_id, "viewId": view_id, "id": "root",
    })
    repeat_root = sc.call("delete filters root repeat", "delete_filter_by_id", {
        "projectId": base_id, "viewId": view_id, "id": "root",
    })
    require(not repeat_root.is_error,
            "repeat delete_filter_by_id(root) should be idempotent (no-op)")

    sort_call = sc.call("create sort", "create_sort", {
        "projectId": base_id,
        "viewId": view_id,
        "field_id": name_id,
        "direction": "asc",
    })
    sort_id = first_id(sort_call)
    sc.own_ref("sort", f"{base_id}:{table_id}:{view_id}", sort_id)

    list_default_sorts = sc.call("list sorts include own", "list_all_sorts", {
        "projectId": base_id, "viewId": view_id,
    })
    require(any(str(s.get("id")) == sort_id for s in find_items(list_default_sorts)
                if isinstance(s, dict)),
            "created sort missing from list_all_sorts")
    check_aggregate_list(sc, "list sorts gate", "list_all_sorts", {
        "projectId": base_id, "viewId": view_id,
    }, expect_expansion=False)
    if aggregate_flag():
        sc.skip("list_all_sorts expansion assertion", "",
                "NocoDB CE sort objects expose only id/field_id/direction in both "
                "default and full projections, so there are no additional fields "
                "to expand; the aggregate gate is still asserted by check_aggregate_list")

    sc.call("update sort", "update_sort", {
        "projectId": base_id,
        "viewId": view_id,
        "id": sort_id,
        "direction": "desc",
    })
    sorts_after = find_items(sc.call("list sorts after update", "list_all_sorts", {
        "projectId": base_id, "viewId": view_id,
    }))
    require(any(str(s.get("id")) == sort_id and s.get("direction") == "desc"
                for s in sorts_after if isinstance(s, dict)),
            "sort update direction not reflected")

    sc.call("delete sort", "delete_sort_by_id", {
        "projectId": base_id, "viewId": view_id, "id": sort_id,
    })
    sc.expect_error("repeat delete sort fails", "delete_sort_by_id", {
        "projectId": base_id, "viewId": view_id, "id": sort_id,
    }, contains=("404", "not found", "not exist", "422"))


@scenario("filters_sorts", "snapshot_filter_coverage_probe",
          tools=["create_filter"])
def snapshot_filter_coverage_probe(sc: Scenario) -> None:
    adapter = sc.run.adapter
    if adapter is None:
        return
    baseline_snapshot = adapter.snapshot()
    base_id = create_base(sc, "snapshot-probe-base")
    table_id = create_table(sc, base_id, "snapshot-probe", BASE_FIELDS)
    table = get_table_full(sc, base_id, table_id, "snapshot probe table metadata")
    ids = field_ids(table)
    view_id = str((table.get("views") or [{}])[0].get("id") or "")
    name_id = ids.get("Name")
    require(bool(view_id and name_id), "snapshot probe fixture missing view/field")
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)
    sc.own_ref("field", f"{base_id}:{table_id}", *ids.values())

    created = sc.call("snapshot probe create filter", "create_filter", {
        "projectId": base_id,
        "viewId": view_id,
        "field_id": name_id,
        "operator": "eq",
        "value": "Snapshot Probe",
    })
    nodes = decode_filter_nodes(created)
    filter_id = next((str(n.get("id")) for n in nodes if n.get("field_id")), "")
    require(bool(filter_id), "snapshot probe create_filter returned no filter id")
    sc.own_ref("filter", f"{base_id}:{table_id}:{view_id}", filter_id)

    raw_tree = adapter._get(
        f"/api/v3/meta/bases/{base_id}/views/{view_id}/filters"
    )
    walked_nodes = adapter._walk_filter_nodes(raw_tree)
    walked_ids = {str(node.get("id")) for node in walked_nodes}
    ok = filter_id in walked_ids
    sc._record(
        "live filter tree walk counts created filter", "", "PASS" if ok else "FAIL",
        f"nodes={len(walked_nodes)} ids={sorted(walked_ids)[:5]}",
    )
    require(ok, "filter tree traversal did not find the created filter")

    snapshot = adapter.snapshot()
    filter_ids = snapshot["resources"]["filters"]["ids"]
    matched = [key for key in filter_ids
               if str(key).endswith(f":{filter_id}")]
    ok = bool(matched)
    sc._record(
        "snapshot counts live filter", "", "PASS" if ok else "FAIL",
        f"filter_count={len(filter_ids)} matched={matched[:3]}",
    )
    require(ok, "snapshot() did not count the live created filter")

    original_before = adapter.snapshot_before
    if not original_before:
        adapter.snapshot_before = baseline_snapshot
    try:
        report = adapter.residue(sc.run.run_id)
    finally:
        adapter.snapshot_before = original_before
    diff = report.get("count_diffs", {}).get("filters")
    detected = bool(diff and diff.get("after", 0) > diff.get("before", 0))
    sc._record(
        "residue detects leaked fixture filter", "", "PASS" if detected else "FAIL",
        f"filters count_diff={diff}",
    )
    require(detected, "residue() did not detect the leaked fixture filter")
