"""Datetime, date-only and returned timestamp-shape contracts (Section 3I)."""

from __future__ import annotations

from ..expect import as_dict, is_date_only, is_iso_datetime, require
from ..harness import Scenario, scenario
from ._helpers import (
    BASE_FIELDS,
    create_base,
    create_field,
    create_record,
    create_table,
)

TOOLS = [
    "create_record",
    "update_record",
    "get_record_by_id",
    "create_field",
]


@scenario("dates", "datetime_date_only_classes", tools=TOOLS)
def datetime_date_only_classes(sc: Scenario) -> None:
    base_id = create_base(sc, "dates-base")
    table_id = create_table(sc, base_id, "dates", BASE_FIELDS)
    date_field = create_field(sc, base_id, table_id, "date-only", "DateOnly",
                              field_type="Date")

    rec_id = create_record(sc, base_id, table_id, {
        "Name": "Offset datetime",
        "DueDate": "2026-06-22T15:00:00-04:00",
    }, "offset-record")
    full = as_dict(sc.call("get offset record", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": rec_id,
        "include_all_fields": True,
    }))
    fields = full.get("fields") or {}
    for key in ("CreatedAt", "UpdatedAt"):
        require(fields.get(key) is None or is_iso_datetime(str(fields.get(key))),
                f"{key} is not ISO 8601 with offset: {fields.get(key)!r}")
    due = fields.get("DueDate")
    require(is_iso_datetime(str(due)),
            f"DueDate returned non-ISO timestamp: {due!r}")
    require(str(due).startswith("2026-06-22T19:00:00"),
            f"DueDate did not normalize -04:00 to UTC 19:00: {due!r}")

    z_id = create_record(sc, base_id, table_id, {
        "Name": "Z datetime",
        "DueDate": "2026-06-22T15:00:00Z",
    }, "z-record")
    z_full = as_dict(sc.call("get z record", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": z_id,
        "include_all_fields": True,
    }))
    z_due = (z_full.get("fields") or {}).get("DueDate")
    require(is_iso_datetime(str(z_due)) and str(z_due).startswith("2026-06-22T15:00:00"),
            f"Z datetime did not round-trip: {z_due!r}")

    sc.expect_error("reject naive create datetime", "create_record", {
        "projectId": base_id,
        "tableId": table_id,
        "fields_json": '{"Name":"Bad","DueDate":"2026-06-22T15:00:00"}',
    }, contains=("Timezone offset is required", "Invalid datetime", "ISO 8601"))
    sc.expect_error("reject space-separated create datetime", "create_record", {
        "projectId": base_id,
        "tableId": table_id,
        "fields_json": '{"Name":"Bad","DueDate":"2026-06-22 15:00:00"}',
    }, contains=("Timezone offset is required", "Invalid datetime", "ISO 8601"))
    sc.expect_error("reject naive update datetime", "update_record", {
        "projectId": base_id,
        "tableId": table_id,
        "recordId": rec_id,
        "fields_json": '{"DueDate":"2026-06-23T10:00:00"}',
    }, contains=("Timezone offset is required", "Invalid datetime", "ISO 8601"))
    sc.call("update record with offset datetime", "update_record", {
        "projectId": base_id,
        "tableId": table_id,
        "recordId": rec_id,
        "fields_json": '{"DueDate":"2026-06-23T10:00:00+02:00"}',
    })
    updated = as_dict(sc.call("get updated offset record", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": rec_id,
        "include_all_fields": True,
    }))
    updated_due = (updated.get("fields") or {}).get("DueDate")
    require(is_iso_datetime(str(updated_due))
            and str(updated_due).startswith("2026-06-23T08:00:00"),
            f"updated DueDate did not normalize offset: {updated_due!r}")

    date_id = create_record(sc, base_id, table_id, {
        "Name": "Date only",
        "DateOnly": "2026-06-22",
    }, "date-only-record")
    date_full = as_dict(sc.call("get date-only record", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": date_id,
        "include_all_fields": True,
    }))
    date_value = (date_full.get("fields") or {}).get("DateOnly")
    require(date_value is not None and str(date_value).startswith("2026-06-22"),
            f"date-only value did not round-trip: {date_value!r}")
    if isinstance(date_value, str):
        require(is_date_only(date_value) or is_iso_datetime(date_value),
                f"date-only value returned unexpected shape: {date_value!r}")

    sc.skip("duration class not applicable", "",
            "NocoDB CE exposes no ISO 8601 duration field class; no duration parameter exists on the MCP tools.")
