"""Record, link, attachment and pagination contracts."""

from __future__ import annotations

import json

from ..expect import (
    aggregate_flag,
    as_dict,
    check_keys_subset,
    find_items,
    first_id,
    internal_origin,
    public_origin,
    require,
)
from ..harness import Scenario, scenario
from ..mcp_client import AuditError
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
        "Name": "Alpha", "Status": "Open", "Score": "initial",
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
        "fields_json": json.dumps({"Status": "Closed", "Score": "updated"}),
        "expected_json": json.dumps({"Name": "Alpha"}),
    })
    updated = as_dict(sc.call("get record after update", "get_record_by_id", {
        "projectId": base_id, "tableId": main_table, "recordId": record_id,
        "include_all_fields": True,
    }))
    fields = updated.get("fields") or {}
    require(fields.get("Status") == "Closed" and fields.get("Score") == "updated",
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
            json.dumps({"Name": "Alpha", "Score": "upsert-updated"}),
            json.dumps({"Name": "Beta", "Status": "Open", "Score": "beta"}),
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
    require((alpha.get("fields") or {}).get("Score") == "upsert-updated",
            f"upsert did not update Alpha Score: {alpha.get('fields')}")
    if beta_id:
        sc.own_ref("record", f"{base_id}:{main_table}", beta_id)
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


@scenario("records", "owned_target_guard_scoping_probe", tools=[
    "create_record", "update_record", "upsert_records", "get_table_by_id",
    "list_all_linked_records",
])
def owned_target_guard_scoping_probe(sc: Scenario) -> None:
    base_id = create_base(sc, "guard-base")
    target_table = create_table(sc, base_id, "guard-target", SIMPLE_FIELDS)
    foreign_table = create_table(sc, base_id, "guard-foreign", SIMPLE_FIELDS)
    link_field = create_field(
        sc, base_id, target_table, "guard-link", "Linked",
        field_type="LinkToAnotherRecord",
        options={"relation_type": "mm", "related_table_id": foreign_table},
    )
    table_meta = get_table_full(sc, base_id, target_table, "guard table metadata")
    target_view = str((table_meta.get("views") or [{}])[0].get("id") or "")
    target_ids = field_ids(table_meta)
    require(bool(target_view and target_ids), "guard probe fixture missing view/fields")
    sc.own_ref("view", f"{base_id}:{target_table}", target_view)
    sc.own_ref("field", f"{base_id}:{target_table}", *target_ids.values())
    target_container = f"{base_id}:{target_table}"
    related_container = f"{base_id}:{foreign_table}"
    sc.run.table_links.pop(target_container, None)
    sc.run.link_fields.pop(link_field, None)
    registered_links = sc.register_link_fields_from_table(
        base_id, target_table, table_meta
    )
    links_map = sc.run.table_links.get(target_container, {})
    metadata_links_ok = (
        registered_links >= 1
        and links_map.get("Linked") == related_container
        and links_map.get(link_field) == related_container
        and sc.run.link_fields.get(link_field) == related_container
    )
    sc._record(
        "link field schema populated from live table metadata", "",
        "PASS" if metadata_links_ok else "FAIL",
        f"registered={registered_links} title={links_map.get('Linked')} "
        f"field_id={links_map.get(link_field)} "
        f"link_fields={sc.run.link_fields.get(link_field)}",
    )
    require(metadata_links_ok,
            "live table metadata did not populate title and field-ID link mappings")

    owned_target_id = create_record(
        sc, base_id, target_table, {"Name": "Guarded Owner"}, "guard-owner"
    )
    foreign_call = sc.call("guard create unowned foreign record", "create_record", {
        "projectId": base_id,
        "tableId": foreign_table,
        "fields_json": json.dumps({"Name": "Foreign one"}),
    })
    foreign_id = first_id(foreign_call)
    require(bool(foreign_id), "guard probe foreign record returned no id")
    owned_related_id = create_record(
        sc, base_id, foreign_table, {"Name": "Owned related"}, "guard-related"
    )
    third_call = sc.call("guard create unowned third record", "create_record", {
        "projectId": base_id,
        "tableId": foreign_table,
        "fields_json": json.dumps({"Name": "Foreign three"}),
    })
    foreign_third_id = first_id(third_call)
    require(bool(foreign_third_id), "guard probe third record returned no id")

    collision_ok = (
        foreign_id == owned_target_id
        and foreign_id.isdigit()
        and foreign_third_id.isdigit()
        and owned_related_id.isdigit()
        and sc.run.is_id_like("record", owned_target_id)
        and sc.run.is_id_like("record", owned_related_id)
    )
    sc._record(
        "live record id collision observed", "", "PASS" if collision_ok else "FAIL",
        f"owned_target={owned_target_id} foreign={foreign_id} "
        f"owned_related={owned_related_id} third={foreign_third_id} "
        f"shapes={sorted(sc.run.id_shapes.get('record', set()))}",
    )
    require(collision_ok,
            "guard probe did not observe colliding numeric per-table record IDs")

    live_ids = {
        "project": base_id,
        "table": target_table,
        "field": link_field,
        "view": target_view,
        "record": owned_target_id,
    }
    shapes_ok = all(sc.run.is_id_like(kind, value)
                    for kind, value in live_ids.items())
    shape_detail = "; ".join(
        f"{kind}={value}:{sorted(sc.run.id_shapes.get(kind, set()))}"
        for kind, value in live_ids.items()
    )
    sc._record(
        "live identifier formats derived from backend", "",
        "PASS" if shapes_ok else "FAIL", shape_detail,
    )
    require(shapes_ok, "guard probe did not recognise live NocoDB ID shapes")

    primary = sc.run.clients["primary"]
    original_call = primary.call
    counter = {"calls": 0}

    def counting_call(name: str, arguments: dict | None = None):
        counter["calls"] += 1
        return original_call(name, arguments)

    refusal_cases = [
        ("update_record list", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Linked": [foreign_id]}),
        }),
        ("update_record object", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Linked": [{"id": foreign_id}]}),
        }),
        ("create_record list", "create_record", {
            "projectId": base_id, "tableId": target_table,
            "fields_json": json.dumps({"Name": "Y", "Linked": [foreign_id]}),
        }),
        ("upsert_records list", "upsert_records", {
            "projectId": base_id, "tableId": target_table,
            "fieldsToMergeOn": ["Name"],
            "records_json": [json.dumps({"Name": "X", "Linked": [foreign_id]})],
        }),
        ("update_record scalar link", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Linked": foreign_id}),
        }),
        ("update_record scalar non-target key", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Notes": foreign_third_id}),
        }),
    ]
    refusal_failures: list[str] = []
    primary.call = counting_call
    try:
        for label, tool, args in refusal_cases:
            before = counter["calls"]
            try:
                sc._guard(tool, args)
            except AuditError:
                if counter["calls"] != before:
                    refusal_failures.append(f"{label}: underlying call made")
            else:
                refusal_failures.append(f"{label}: was not refused")
                if counter["calls"] != before:
                    refusal_failures.append(f"{label}: underlying call made")
    finally:
        primary.call = original_call
    refusal_ok = not refusal_failures
    sc._record(
        "guard refuses foreign record collisions with zero calls", "",
        "PASS" if refusal_ok else "FAIL",
        f"cases={len(refusal_cases)} failures={refusal_failures}",
    )
    require(refusal_ok,
            f"owned-target guard allowed foreign colliding record id: {refusal_failures}")

    foreign_id_int = int(foreign_id)
    foreign_third_int = int(foreign_third_id)
    field_id_refusal_cases = [
        ("update_record field-id list str", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({link_field: [foreign_id]}),
        }),
        ("update_record field-id list int", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({link_field: [foreign_id_int]}),
        }),
        ("update_record field-id object", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({link_field: [{"id": foreign_id}]}),
        }),
        ("update_record field-id scalar", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({link_field: foreign_id}),
        }),
        ("update_record field-id int scalar", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({link_field: foreign_id_int}),
        }),
        ("create_record field-id list", "create_record", {
            "projectId": base_id, "tableId": target_table,
            "fields_json": json.dumps({"Name": "New", link_field: [foreign_id]}),
        }),
        ("create_record field-id int list", "create_record", {
            "projectId": base_id, "tableId": target_table,
            "fields_json": json.dumps({"Name": "New", link_field: [foreign_id_int]}),
        }),
        ("upsert_records field-id list", "upsert_records", {
            "projectId": base_id, "tableId": target_table,
            "fieldsToMergeOn": ["Name"],
            "records_json": [
                json.dumps({"Name": "Owner", link_field: [foreign_id]}),
            ],
        }),
        ("update_record numeric scalar non-target key", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Notes": foreign_third_int}),
        }),
    ]
    field_id_refusal_failures: list[str] = []
    primary.call = counting_call
    try:
        for label, tool, args in field_id_refusal_cases:
            before = counter["calls"]
            try:
                sc._guard(tool, args)
            except AuditError:
                if counter["calls"] != before:
                    field_id_refusal_failures.append(f"{label}: underlying call made")
            else:
                field_id_refusal_failures.append(f"{label}: was not refused")
                if counter["calls"] != before:
                    field_id_refusal_failures.append(f"{label}: underlying call made")
    finally:
        primary.call = original_call
    field_id_refusal_ok = not field_id_refusal_failures
    sc._record(
        "guard refuses field-ID-keyed link payloads with zero calls", "",
        "PASS" if field_id_refusal_ok else "FAIL",
        f"cases={len(field_id_refusal_cases)} "
        f"failures={field_id_refusal_failures}",
    )
    require(
        field_id_refusal_ok,
        "owned-target guard allowed field-ID-keyed foreign colliding record id: "
        f"{field_id_refusal_failures}",
    )

    allowed_cases = [
        ("update_record owned related list", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Linked": [owned_related_id]}),
        }),
        ("create_record owned related list", "create_record", {
            "projectId": base_id, "tableId": target_table,
            "fields_json": json.dumps({"Name": "Y", "Linked": [owned_related_id]}),
        }),
        ("upsert_records owned related list", "upsert_records", {
            "projectId": base_id, "tableId": target_table,
            "fieldsToMergeOn": ["Name"],
            "records_json": [json.dumps({"Name": "X", "Linked": [owned_related_id]})],
        }),
        ("update_record field-id owned related list", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({link_field: [owned_related_id]}),
        }),
        ("create_record field-id owned related int list", "create_record", {
            "projectId": base_id, "tableId": target_table,
            "fields_json": json.dumps({
                "Name": "Y", link_field: [int(owned_related_id)],
            }),
        }),
        ("upsert_records field-id owned related list", "upsert_records", {
            "projectId": base_id, "tableId": target_table,
            "fieldsToMergeOn": ["Name"],
            "records_json": [
                json.dumps({"Name": "X", link_field: [owned_related_id]}),
            ],
        }),
        ("update_record owned scalar fields", "update_record", {
            "projectId": base_id, "tableId": target_table,
            "recordId": owned_target_id,
            "fields_json": json.dumps({"Name": "Still owned"}),
        }),
    ]
    allow_failures: list[str] = []
    for label, tool, args in allowed_cases:
        try:
            sc._guard(tool, args)
        except AuditError as exc:
            allow_failures.append(f"{label}: {exc}")
    allow_ok = not allow_failures
    sc._record(
        "guard allows owned and related targets", "",
        "PASS" if allow_ok else "FAIL",
        f"cases={len(allowed_cases)} failures={allow_failures}",
    )
    require(allow_ok, f"owned-target guard rejected owned targets: {allow_failures}")

    sc.call("guard execute field-ID-keyed owned link", "update_record", {
        "projectId": base_id, "tableId": target_table,
        "recordId": owned_target_id,
        "fields_json": json.dumps({link_field: [owned_related_id]}),
    })
    linked_call = sc.call("guard list linked after field-ID link",
                          "list_all_linked_records", {
                              "projectId": base_id,
                              "tableId": target_table,
                              "linkFieldId": link_field,
                              "recordId": owned_target_id,
                          })
    linked_ids = {
        str(item.get("id")) for item in find_items(linked_call)
        if isinstance(item, dict)
    }
    foreign_not_linked = (
        owned_related_id in linked_ids and foreign_id not in linked_ids
    )
    sc._record(
        "guard allowed field-ID-keyed link does not link foreign record", "",
        "PASS" if foreign_not_linked else "FAIL",
        f"owned_related={owned_related_id} foreign={foreign_id} "
        f"linked={sorted(linked_ids)}",
    )
    require(
        foreign_not_linked,
        "field-ID-keyed allowed link attached the foreign record: "
        f"{sorted(linked_ids)}",
    )
