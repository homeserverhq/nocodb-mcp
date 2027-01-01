"""Error behavior and repeat idempotence probe contracts."""

from __future__ import annotations

import json
import uuid

from ..expect import as_dict, first_id, require
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    SIMPLE_FIELDS,
    create_base,
    create_comment,
    create_document,
    create_field,
    create_hook,
    create_record,
    create_table,
    create_view,
    decode_filter_nodes,
    get_table_full,
    field_ids,
)

TOOLS = [
    "get_project_by_id",
    "get_table_by_id",
    "get_field_by_id",
    "get_record_by_id",
    "get_view_by_id",
    "get_document_by_id",
    "get_hook_by_id",
    "get_shared_project",
    "delete_project_by_id",
    "delete_table_by_id",
    "delete_field_by_id",
    "remove_field_options",
    "delete_filter_by_id",
    "delete_sort_by_id",
    "delete_record_by_id",
    "delete_view_by_id",
    "delete_shared_view",
    "delete_shared_project",
    "delete_hook_by_id",
    "delete_comment_by_id",
    "delete_document_by_id",
    "unlink_records",
]

NOT_FOUND = ("404", "not found", "not exist", "422", "400", "does not exist", "invalid")


@scenario("errors", "not_found_and_repeat_idempotence", tools=TOOLS)
def not_found_and_repeat_idempotence(sc: Scenario) -> None:
    missing = str(uuid.uuid4())
    sc.expect_error("missing project", "get_project_by_id", {
        "projectId": missing,
    }, contains=NOT_FOUND)
    sc.expect_error("missing table", "get_table_by_id", {
        "projectId": missing, "tableId": missing,
    }, contains=NOT_FOUND)
    sc.expect_error("missing field", "get_field_by_id", {
        "projectId": missing, "fieldId": missing,
    }, contains=NOT_FOUND)
    sc.expect_error("missing record", "get_record_by_id", {
        "projectId": missing, "tableId": missing, "recordId": "999999",
    }, contains=NOT_FOUND)
    sc.expect_error("missing view", "get_view_by_id", {
        "tableId": missing, "viewId": missing,
    }, contains=("not found", "404", "422", "does not exist"))
    sc.expect_error("missing document", "get_document_by_id", {
        "projectId": missing, "docId": missing,
    }, contains=NOT_FOUND)
    sc.expect_error("missing hook", "get_hook_by_id", {
        "tableId": missing, "hookId": missing,
    }, contains=NOT_FOUND)
    sc.expect_error("missing shared project", "get_shared_project", {
        "projectId": missing,
    }, contains=NOT_FOUND)

    base_id = create_base(sc, "errors-base")
    table_id = create_table(sc, base_id, "errors-table", BASE_FIELDS)
    table = get_table_full(sc, base_id, table_id)
    ids = field_ids(table)
    view_id = str((table.get("views") or [{}])[0].get("id") or "")
    require(bool(view_id), "fixture table has no default view")
    sc.own_ref("view", f"{base_id}:{table_id}", view_id)
    sc.own_ref("field", f"{base_id}:{table_id}", *ids.values())

    # delete_field_by_id: repeat returns error (422)
    probe_field = create_field(sc, base_id, table_id, "probe-field", "ProbeField")
    sc.call("delete field first", "delete_field_by_id", {
        "projectId": base_id, "fieldId": probe_field,
    })
    sc.expect_error("delete field repeat", "delete_field_by_id", {
        "projectId": base_id, "fieldId": probe_field,
    }, contains=NOT_FOUND)

    # remove_field_options: removing a non-last choice repeats as a no-op, but
    # removing the last remaining choice fails 400 validation both times
    # (idempotentHint=False).
    opt_field = create_field(
        sc, base_id, table_id, "probe-options", "ProbeOptions",
        field_type="SingleSelect",
        options={"choices": [
            {"title": "Alpha", "color": "#36BFFF"},
            {"title": "Beta", "color": "#FF0000"},
        ]},
    )
    choices = [{"title": "Alpha"}]
    first_option = sc.call("remove field option first", "remove_field_options", {
        "projectId": base_id, "fieldId": opt_field,
        "choices_json": json.dumps(choices),
    })
    second_option = sc.call("remove field option repeat", "remove_field_options", {
        "projectId": base_id, "fieldId": opt_field,
        "choices_json": json.dumps(choices),
    })
    require(not first_option.is_error and not second_option.is_error,
            "remove_field_options repeat should succeed/no-op while another choice remains")
    last_choice = [{"title": "Beta"}]
    sc.expect_error("remove last field option fails", "remove_field_options", {
        "projectId": base_id, "fieldId": opt_field,
        "choices_json": json.dumps(last_choice),
    }, contains=("400", "At least one option", "option"))
    sc.expect_error("remove last field option repeat fails", "remove_field_options", {
        "projectId": base_id, "fieldId": opt_field,
        "choices_json": json.dumps(last_choice),
    }, contains=("400", "At least one option", "option"))

    # delete_record_by_id: repeat 404
    temp_record = create_record(sc, base_id, table_id, {"Name": "Probe record"},
                                "probe-record")
    sc.call("delete record first", "delete_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": temp_record,
    })
    sc.expect_error("delete record repeat", "delete_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": temp_record,
    }, contains=NOT_FOUND)

    # delete_view_by_id: repeat 404
    probe_view = create_view(sc, table_id, "probe-view")
    sc.call("delete view first", "delete_view_by_id", {"viewId": probe_view})
    sc.expect_error("delete view repeat", "delete_view_by_id", {
        "viewId": probe_view,
    }, contains=NOT_FOUND)

    # delete_filter_by_id: repeat returns error (idempotentHint=False)
    sc.call("create probe filter", "create_filter", {
        "projectId": base_id, "viewId": view_id,
        "field_id": ids.get("Status"), "operator": "eq", "value": "Open",
    })
    nodes = decode_filter_nodes(sc.call("list probe filters", "list_all_filters", {
        "projectId": base_id, "viewId": view_id,
    }))
    require(bool(nodes), "probe filter missing")
    filter_id = next((str(n.get("id")) for n in nodes if n.get("field_id")), str(nodes[0].get("id")))
    sc.own_ref("filter", f"{base_id}:{table_id}:{view_id}", filter_id)
    sc.call("delete filter first", "delete_filter_by_id", {
        "projectId": base_id, "viewId": view_id, "id": filter_id,
    })
    sc.expect_error("delete filter repeat", "delete_filter_by_id", {
        "projectId": base_id, "viewId": view_id, "id": filter_id,
    }, contains=("400", "404", "not found", "not exist", "filter"))

    # delete_sort_by_id: repeat 404
    sort_call = sc.call("create probe sort", "create_sort", {
        "projectId": base_id, "viewId": view_id,
        "field_id": ids.get("Name"), "direction": "asc",
    })
    sort_id = first_id(sort_call)
    sc.own_ref("sort", f"{base_id}:{table_id}:{view_id}", sort_id)
    sc.call("delete sort first", "delete_sort_by_id", {
        "projectId": base_id, "viewId": view_id, "id": sort_id,
    })
    sc.expect_error("delete sort repeat", "delete_sort_by_id", {
        "projectId": base_id, "viewId": view_id, "id": sort_id,
    }, contains=NOT_FOUND)

    # delete_hook_by_id: repeat 404
    hook_id = create_hook(sc, table_id, "probe-hook")
    sc.call("delete hook first", "delete_hook_by_id", {"hookId": hook_id})
    sc.expect_error("delete hook repeat", "delete_hook_by_id", {
        "hookId": hook_id,
    }, contains=NOT_FOUND)

    # delete_comment_by_id: repeat 404
    comment_record = create_record(sc, base_id, table_id, {"Name": "Comment record"},
                                   "probe-comment-record")
    comment_id = create_comment(sc, table_id, comment_record, "Probe comment",
                                "probe-comment")
    sc.call("delete comment first", "delete_comment_by_id", {
        "commentId": comment_id,
    })
    sc.expect_error("delete comment repeat", "delete_comment_by_id", {
        "commentId": comment_id,
    }, contains=NOT_FOUND)

    # delete_document_by_id: repeat 404
    doc_id = create_document(sc, base_id, "probe-doc")
    sc.call("delete document first", "delete_document_by_id", {
        "projectId": base_id, "docId": doc_id,
    })
    sc.expect_error("delete document repeat", "delete_document_by_id", {
        "projectId": base_id, "docId": doc_id,
    }, contains=NOT_FOUND)

    # delete_shared_view: repeat succeeds
    sc.call("create probe shared view", "create_shared_view", {
        "viewId": view_id,
    })
    first_shared = sc.call("delete shared view first", "delete_shared_view", {
        "viewId": view_id,
    })
    second_shared = sc.call("delete shared view repeat", "delete_shared_view", {
        "viewId": view_id,
    })
    require(not first_shared.is_error and not second_shared.is_error,
            "delete_shared_view repeat should succeed/no-op")

    # delete_shared_project: repeat succeeds
    sc.call("create probe shared project", "create_shared_project", {
        "projectId": base_id,
    })
    first_shared_base = sc.call("delete shared project first", "delete_shared_project", {
        "projectId": base_id,
    })
    second_shared_base = sc.call("delete shared project repeat", "delete_shared_project", {
        "projectId": base_id,
    })
    require(not first_shared_base.is_error and not second_shared_base.is_error,
            "delete_shared_project repeat should succeed/no-op")

    # unlink_records: repeat succeeds
    related_table = create_table(sc, base_id, "probe-related", SIMPLE_FIELDS)
    link_field = create_field(
        sc, base_id, table_id, "probe-link", "ProbeLink",
        field_type="LinkToAnotherRecord",
        options={"relation_type": "mm", "related_table_id": related_table},
    )
    source_record = create_record(sc, base_id, table_id, {"Name": "Link source"},
                                  "link-source")
    target_record = create_record(sc, base_id, related_table, {"Name": "Link target"},
                                  "link-target")
    sc.call("link probe records", "link_records", {
        "projectId": base_id, "tableId": table_id,
        "linkFieldId": link_field, "recordId": source_record,
        "relatedRecordIds": [target_record],
    })
    first_unlink = sc.call("unlink probe records first", "unlink_records", {
        "projectId": base_id, "tableId": table_id,
        "linkFieldId": link_field, "recordId": source_record,
        "relatedRecordIds": [target_record],
    })
    second_unlink = sc.call("unlink probe records repeat", "unlink_records", {
        "projectId": base_id, "tableId": table_id,
        "linkFieldId": link_field, "recordId": source_record,
        "relatedRecordIds": [target_record],
    })
    require(not first_unlink.is_error and not second_unlink.is_error,
            "unlink_records repeat should succeed/no-op")

    # delete_table_by_id: repeat 422
    probe_table = create_table(sc, base_id, "probe-table", SIMPLE_FIELDS)
    sc.call("delete table first", "delete_table_by_id", {
        "projectId": base_id, "tableId": probe_table,
    })
    sc.expect_error("delete table repeat", "delete_table_by_id", {
        "projectId": base_id, "tableId": probe_table,
    }, contains=NOT_FOUND)

    # delete_project_by_id: repeat 404
    probe_base = create_base(sc, "probe-project")
    sc.call("delete project first", "delete_project_by_id", {
        "projectId": probe_base,
    })
    sc.expect_error("delete project repeat", "delete_project_by_id", {
        "projectId": probe_base,
    }, contains=NOT_FOUND)
