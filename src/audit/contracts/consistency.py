"""Cross-tool consistency checks (counts, list vs get, updates reflected)."""

from __future__ import annotations

import json

from ..expect import as_dict, find_items, require
from ..harness import Scenario, scenario
from ._helpers import (
    SIMPLE_FIELDS,
    create_base,
    create_record,
    create_table,
    get_table_full,
)

TOOLS = [
    "create_record",
    "update_record",
    "list_all_records",
    "get_record_by_id",
    "delete_record_by_id",
    "count_records",
    "update_table",
    "get_table_by_id",
    "list_all_tables",
]


@scenario("consistency", "counts_list_get_consistency", tools=TOOLS)
def counts_list_get_consistency(sc: Scenario) -> None:
    base_id = create_base(sc, "consistency-base")
    table_id = create_table(sc, base_id, "consistency", SIMPLE_FIELDS)
    rec_a = create_record(sc, base_id, table_id, {"Name": "A"}, "rec-a")
    rec_b = create_record(sc, base_id, table_id, {"Name": "B"}, "rec-b")

    count_two = as_dict(sc.call("count two records", "count_records", {
        "projectId": base_id, "tableId": table_id,
    }))
    require(int(count_two.get("count", -1)) == 2,
            f"count_records expected 2, got {count_two}")
    listing = find_items(sc.call("list two records", "list_all_records", {
        "projectId": base_id, "tableId": table_id, "include_all_fields": True,
    }))
    ids = {str(r.get("id")) for r in listing if isinstance(r, dict)}
    require(rec_a in ids and rec_b in ids,
            f"list_all_records missing created records: {ids}")

    fetched = as_dict(sc.call("get record A", "get_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": rec_a,
        "include_all_fields": True,
    }))
    require((fetched.get("fields") or {}).get("Name") == "A",
            f"get_record_by_id returned wrong record: {fetched}")

    sc.call("rename record A", "update_record", {
        "projectId": base_id,
        "tableId": table_id,
        "recordId": rec_a,
        "fields_json": json.dumps({"Name": "A-renamed"}),
    })
    renamed_list = find_items(sc.call("list renamed record", "list_all_records", {
        "projectId": base_id, "tableId": table_id, "where": "(Name,eq,A-renamed)",
        "include_all_fields": True,
    }))
    require(any(str(r.get("id")) == rec_a for r in renamed_list if isinstance(r, dict)),
            "list_all_records where did not reflect renamed record")
    count_renamed = as_dict(sc.call("count renamed record", "count_records", {
        "projectId": base_id, "tableId": table_id, "where": "(Name,eq,A-renamed)",
    }))
    require(int(count_renamed.get("count", -1)) == 1,
            f"count_records filtered expected 1, got {count_renamed}")

    sc.call("delete record B", "delete_record_by_id", {
        "projectId": base_id, "tableId": table_id, "recordId": rec_b,
    })
    count_one = as_dict(sc.call("count one record", "count_records", {
        "projectId": base_id, "tableId": table_id,
    }))
    require(int(count_one.get("count", -1)) == 1,
            f"count after delete expected 1, got {count_one}")
    after_delete = find_items(sc.call("list after delete", "list_all_records", {
        "projectId": base_id, "tableId": table_id, "include_all_fields": True,
    }))
    require(not any(str(r.get("id")) == rec_b for r in after_delete
                    if isinstance(r, dict)),
            "deleted record still present in list_all_records")

    sc.call("update table description", "update_table", {
        "projectId": base_id,
        "tableId": table_id,
        "description": "Consistency updated description.",
    })
    table_after = get_table_full(sc, base_id, table_id, "get updated table")
    require(table_after.get("description") == "Consistency updated description.",
            f"table update not reflected: {table_after.get('description')!r}")
    tables = find_items(sc.call("list tables consistency", "list_all_tables", {
        "projectId": base_id,
    }))
    require(any(str(t.get("id")) == table_id for t in tables if isinstance(t, dict)),
            "updated table missing from list_all_tables")
