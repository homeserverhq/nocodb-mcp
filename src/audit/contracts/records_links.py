"""Record, link, attachment and pagination contracts."""

from __future__ import annotations

import json

from ..expect import (
    aggregate_flag,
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
    SIMPLE_FIELDS,
    check_aggregate_list,
    create_base,
    create_field,
    create_record,
    create_table,
    field_ids,
    flatten_record,
    get_table_full,
    upload_attachment,
)

TOOLS = [
    "list_all_records",
    "get_record_by_id",
    "create_record",
    "update_record",
    "delete_record_by_id",
    "upsert_records",
    "count_records",
    "list_all_linked_records",
    "link_records",
    "unlink_records",
    "upload_attachment",
    "get_attachment_download_url",
]


def _record_by_name(call, name: str) -> dict:
    for item in find_items(call):
        if isinstance(item, dict) and (item.get("fields") or {}).get("Name") == name:
            return item
    return {}


@scenario("records", "records_links_attachments", tools=TOOLS)
def records_links_attachments(sc: Scenario) -> None:
    base_id = create_base(sc, "records-base")
    main_table = create_table(sc, base_id, "records", BASE_FIELDS)
    related_fields = SIMPLE_FIELDS + [
        {"title": f"Extra{i}", "type": "SingleLineText", "description": f"Extra field {i}"}
        for i in range(1, 9)
    ]
    related_table = create_table(sc, base_id, "related", related_fields)
    attach_field = create_field(sc, base_id, main_table, "attachment-field",
                                "Attachment", field_type="Attachment")
    create_field(sc, base_id, main_table, "record-path-field", "path",
                 field_type="SingleLineText")
    create_field(sc, base_id, main_table, "record-url-field", "url",
                 field_type="SingleLineText")
    link_field = create_field(
        sc, base_id, main_table, "link-field", "Linked",
        field_type="LinkToAnotherRecord",
        options={"relation_type": "mm", "related_table_id": related_table},
    )

    table_meta = get_table_full(sc, base_id, main_table)
    ids = field_ids(table_meta)

    related_fields_value = {"Name": "Project Alpha"}
    for i in range(1, 9):
        related_fields_value[f"Extra{i}"] = f"value-{i}"
    related_id = create_record(sc, base_id, related_table, related_fields_value,
                               "related-record")
    record_id = create_record(sc, base_id, main_table, {
        "Name": "Alpha", "Status": "Open", "Score": 5,
        "DueDate": "2026-06-22T15:00:00-04:00", "Notes": "First record",
        "path": "/local/file.txt", "url": "/local/url.txt",
    }, "main-record")

    default_record = as_dict(sc.call("get record default", "get_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": record_id,
    }))
    full_record = as_dict(sc.call("get record full", "get_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": record_id,
        "include_all_fields": True,
    }))
    check_keys_subset(flatten_record(default_record), flatten_record(full_record),
                      "get_record_by_id")
    require(len(flatten_record(default_record)) < len(flatten_record(full_record)),
            "get_record_by_id include_all_fields=True returned no additional fields")
    require((full_record.get("fields") or {}).get("Name") == "Alpha",
            "get_record_by_id full response missing Name value")
    require((full_record.get("fields") or {}).get("Notes") == "First record",
            "get_record_by_id full response missing Notes value")
    require((full_record.get("fields") or {}).get("path") == "/local/file.txt",
            "record field named path was rewritten: "
            f"{(full_record.get('fields') or {}).get('path')!r}")
    require((full_record.get("fields") or {}).get("url") == "/local/url.txt",
            "record field named url was rewritten: "
            f"{(full_record.get('fields') or {}).get('url')!r}")
    default_path = (default_record.get("fields") or {}).get("path")
    if default_path is not None:
        require(default_path == "/local/file.txt",
                f"default projection rewrote record field path: {default_path!r}")

    list_call = sc.call("list records include own", "list_all_records", {
        "projectId": base_id, "tableId": main_table,
    })
    require(any(str(r.get("id")) == record_id for r in find_items(list_call)
                if isinstance(r, dict)),
            "created record missing from list_all_records")
    check_aggregate_list(sc, "list records gate", "list_all_records", {
        "projectId": base_id, "tableId": main_table,
    }, item_normalizer=flatten_record)

    sc.expect_error("reject page 0", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "page": 0,
    }, contains=("page must be >= 1", "page"))
    sc.expect_error("reject pageSize 0", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "pageSize": 0,
    }, contains=("pageSize must be between 1 and 1000", "pageSize"))
    sc.expect_error("reject huge pageSize", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "pageSize": 5000,
    }, contains=("pageSize must be between 1 and 1000", "pageSize"))
    paged = sc.call("list records paged", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "page": 1, "pageSize": 1,
    })
    require(len(find_items(paged)) <= 1, "pageSize=1 returned more than one record")

    filtered = sc.call("list records where", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "where": "(Status,eq,Open)",
        "include_all_fields": True,
    })
    require(any(str(r.get("id")) == record_id for r in find_items(filtered)
                if isinstance(r, dict)),
            "where filter did not include matching record")

    sc.call("update record", "update_record", {
        "projectId": base_id,
        "tableId": main_table,
        "recordId": record_id,
        "fields_json": json.dumps({"Status": "Closed", "Score": 8}),
        "expected_json": json.dumps({"Name": "Alpha"}),
    })
    updated = as_dict(sc.call("get record after update", "get_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": record_id,
        "include_all_fields": True,
    }))
    fields = updated.get("fields") or {}
    require(fields.get("Status") == "Closed" and fields.get("Score") == 8,
            f"record update not persisted: {fields}")
    filtered_closed = sc.call("list records where closed", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "where": "(Status,eq,Open)",
        "include_all_fields": True,
    })
    require(not any(str(r.get("id")) == record_id for r in find_items(filtered_closed)
                    if isinstance(r, dict)),
            "where(Status,eq,Open) still includes Closed record")

    upsert = sc.call("upsert records", "upsert_records", {
        "projectId": base_id,
        "tableId": main_table,
        "fieldsToMergeOn": ["Name"],
        "records_json": [
            json.dumps({"Name": "Alpha", "Score": 9}),
            json.dumps({"Name": "Beta", "Status": "Open", "Score": 2}),
        ],
    })
    require(len(find_items(upsert)) == 2,
            f"upsert_records returned {len(find_items(upsert))} records, expected 2")
    all_records = sc.call("list records after upsert", "list_all_records", {
        "projectId": base_id, "tableId": main_table, "include_all_fields": True,
    })
    beta = _record_by_name(all_records, "Beta")
    beta_id = str(beta.get("id") or "")
    alpha = _record_by_name(all_records, "Alpha")
    require(bool(beta_id), "upsert did not create Beta record")
    require((alpha.get("fields") or {}).get("Score") == 9,
            f"upsert did not update Alpha Score: {alpha.get('fields')}")
    if beta_id:
        sc.own(beta_id)
        sc.cleanup("delete_record_by_id", {
            "projectId": base_id, "tableId": main_table, "recordId": beta_id,
        })

    count_all = as_dict(sc.call("count records all", "count_records", {
        "projectId": base_id, "tableId": main_table,
    }))
    require(int(count_all.get("count", -1)) >= 2,
            f"count_records expected >=2, got {count_all}")
    count_alpha = as_dict(sc.call("count records filtered", "count_records", {
        "projectId": base_id, "tableId": main_table, "where": "(Name,eq,Alpha)",
    }))
    require(int(count_alpha.get("count", -1)) == 1,
            f"count_records filtered expected 1, got {count_alpha}")

    temp_id = create_record(sc, base_id, main_table, {"Name": "Temp"}, "temp-record")
    sc.call("delete record", "delete_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": temp_id,
    })
    sc.expect_error("deleted record get fails", "get_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": temp_id,
    }, contains=("404", "not found", "not exist", "422", "record"))
    sc.expect_error("repeat delete record fails", "delete_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": temp_id,
    }, contains=("404", "not found", "not exist", "422", "record"))

    sc.call("link records", "link_records", {
        "projectId": base_id,
        "tableId": main_table,
        "linkFieldId": link_field,
        "recordId": record_id,
        "relatedRecordIds": [related_id],
    })
    linked_default = sc.call("list linked default", "list_all_linked_records", {
        "projectId": base_id,
        "tableId": main_table,
        "linkFieldId": link_field,
        "recordId": record_id,
    })
    require(any(str(r.get("id")) == related_id for r in find_items(linked_default)
                if isinstance(r, dict)),
            "linked record missing from list_all_linked_records")
    check_aggregate_list(sc, "list linked gate", "list_all_linked_records", {
        "projectId": base_id,
        "tableId": main_table,
        "linkFieldId": link_field,
        "recordId": record_id,
    }, item_normalizer=flatten_record, expect_expansion=False)
    if aggregate_flag():
        sc.skip("list_all_linked_records expansion assertion", "",
                "NocoDB CE linked-records endpoint returns only the display field "
                "in both default and full projections, so there are no additional "
                "fields to expand; the aggregate gate is still asserted by "
                "check_aggregate_list")

    sc.call("unlink records", "unlink_records", {
        "projectId": base_id,
        "tableId": main_table,
        "linkFieldId": link_field,
        "recordId": record_id,
        "relatedRecordIds": [related_id],
    })
    repeat_unlink = sc.call("unlink records repeat", "unlink_records", {
        "projectId": base_id,
        "tableId": main_table,
        "linkFieldId": link_field,
        "recordId": record_id,
        "relatedRecordIds": [related_id],
    })
    require(not repeat_unlink.is_error,
            "repeat unlink_records should succeed (idempotent hint True)")

    upload_attachment(sc, base_id, main_table, record_id, attach_field)
    with_attachment = as_dict(sc.call("get record with attachment", "get_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": record_id,
        "include_all_fields": True,
    }))
    atts = (with_attachment.get("fields") or {}).get("Attachment") or []
    require(isinstance(atts, list) and bool(atts),
            f"attachment missing from record: {attachments_repr(atts)}")
    attachment = atts[0]
    path_value = attachment.get("path") or attachment.get("signedPath") or ""
    expected_origin = public_origin()
    require(isinstance(path_value, str) and bool(expected_origin)
            and path_value.startswith(expected_origin),
            f"attachment path {path_value!r} does not start with public origin {expected_origin!r}")
    internal = internal_origin()
    if internal and expected_origin != internal:
        require(internal not in path_value,
                f"attachment path leaks internal origin: {path_value!r}")

    download = as_dict(sc.call("attachment download url", "get_attachment_download_url", {
        "tableId": main_table,
        "fieldId": attach_field,
        "recordId": record_id,
        "urlOrPath": path_value,
    }))
    dl_path = str(download.get("path") or download.get("url") or "")
    require(bool(dl_path) and dl_path.startswith(expected_origin),
            f"download path {dl_path!r} does not start with public origin {expected_origin!r}")


def attachments_repr(atts) -> str:
    return json.dumps(atts)[:300]
