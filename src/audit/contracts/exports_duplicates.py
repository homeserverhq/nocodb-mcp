"""Export, async job listing and duplication contracts."""

from __future__ import annotations

from ..expect import as_dict, find_items, first_id, require
from ..harness import Scenario, scenario
from ._helpers import (
    SIMPLE_FIELDS,
    check_aggregate_list,
    create_base,
    create_table,
    field_ids,
    get_table_full,
    wait_for_job,
)

TOOLS = [
    "export_view",
    "list_jobs",
    "duplicate_project",
    "duplicate_table",
    "duplicate_field",
    "delete_project_by_id",
    "delete_table_by_id",
]


@scenario("exports", "exports_jobs_duplicates", tools=TOOLS)
def exports_jobs_duplicates(sc: Scenario) -> None:
    base_id = create_base(sc, "exports-base")
    table_id = create_table(sc, base_id, "exports", SIMPLE_FIELDS)
    table = get_table_full(sc, base_id, table_id)
    view_id = str((table.get("views") or [{}])[0].get("id") or "")
    name_id = field_ids(table).get("Name")
    require(bool(view_id and name_id), "fixture table missing view or Name field")
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)
    sc.own_ref("field", f"{base_id}:{table_id}", name_id)

    export_call = sc.call("export view", "export_view", {
        "viewId": view_id, "exportAs": "json",
    })
    export_job_id = first_id(export_call)
    sc.own_ref("job", base_id, export_job_id)

    jobs_default = sc.call("list jobs default", "list_jobs", {"projectId": base_id})
    require(any(str(j.get("id")) == export_job_id for j in find_items(jobs_default)
                if isinstance(j, dict)),
            "export job missing from list_jobs")
    check_aggregate_list(sc, "list jobs gate", "list_jobs", {"projectId": base_id})

    dup_table_call = sc.call("duplicate table", "duplicate_table", {
        "projectId": base_id,
        "tableId": table_id,
        "title": sc.fixture("dup-table"),
        "excludeData": True,
        "excludeViews": True,
        "excludeHooks": True,
    })
    dup_table_job = first_id(dup_table_call)
    sc.own_ref("job", base_id, dup_table_job)
    job = wait_for_job(sc, base_id, dup_table_job)
    require(job.get("status") == "completed",
            f"duplicate_table job did not complete: {job}")
    tables = find_items(sc.call("list tables after duplicate",
                                "list_all_tables", {
                                    "projectId": base_id, "include_all_fields": True,
                                }))
    dup_table = next((t for t in tables if isinstance(t, dict)
                      and t.get("title") == sc.fixture("dup-table")), None)
    require(dup_table is not None, "duplicated table not found after job completion")
    dup_table_id = str(dup_table.get("id"))
    sc.own_ref("table", base_id, dup_table_id)
    sc.call("delete duplicated table", "delete_table_by_id", {
        "projectId": base_id, "tableId": dup_table_id,
    })

    fields_before = len(table.get("fields") or [])
    dup_field_call = sc.call("duplicate field", "duplicate_field", {
        "projectId": base_id,
        "fieldId": name_id,
        "excludeData": True,
    })
    dup_field_job = first_id(dup_field_call)
    sc.own_ref("job", base_id, dup_field_job)
    field_job = wait_for_job(sc, base_id, dup_field_job)
    require(field_job.get("status") == "completed",
            f"duplicate_field job did not complete: {field_job}")
    table_after_field = get_table_full(sc, base_id, table_id,
                                       "get table after field duplicate")
    require(len(table_after_field.get("fields") or []) > fields_before,
            "duplicate_field did not add a field to the table")

    dup_base_call = sc.call("duplicate project", "duplicate_project", {
        "projectId": base_id,
        "title": sc.fixture("dup-base"),
        "description": "Duplicated MCP audit base.",
        "iconColor": "#AA00FF",
        "excludeData": True,
        "excludeViews": True,
        "excludeHooks": True,
    })
    dup_base_job = first_id(dup_base_call)
    sc.own_ref("job", base_id, dup_base_job)
    base_job = wait_for_job(sc, base_id, dup_base_job)
    require(base_job.get("status") == "completed",
            f"duplicate_project job did not complete: {base_job}")
    projects = find_items(sc.call("list projects after duplicate",
                                  "list_all_projects", {"include_all_fields": True}))
    dup_base = next((b for b in projects if isinstance(b, dict)
                     and b.get("title") == sc.fixture("dup-base")), None)
    require(dup_base is not None, "duplicated project not found after job completion")
    dup_base_id = str(dup_base.get("id"))
    sc.own_ref("project", "", dup_base_id)
    fetched = as_dict(sc.call("get duplicated project", "get_project_by_id", {
        "projectId": dup_base_id,
    }))
    require(str(fetched.get("title")) == sc.fixture("dup-base"),
            f"duplicated project title mismatch: {fetched.get('title')!r}")
    sc.call("delete duplicated project", "delete_project_by_id", {
        "projectId": dup_base_id,
    })
    projects_after = find_items(sc.call("list projects after delete duplicate",
                                        "list_all_projects", {"include_all_fields": True}))
    require(not any(str(b.get("id")) == dup_base_id for b in projects_after
                    if isinstance(b, dict)),
            "duplicated project still listed after delete")
