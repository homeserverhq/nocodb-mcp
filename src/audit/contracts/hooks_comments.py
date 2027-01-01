"""Hook and comment lifecycle, projection and gate contracts."""

from __future__ import annotations

from ..expect import (
    aggregate_flag,
    as_dict,
    check_keys_subset,
    find_items,
    require,
)
from ..harness import Scenario, scenario
from ._helpers import (
    SIMPLE_FIELDS,
    check_aggregate_list,
    create_base,
    create_comment,
    create_hook,
    create_record,
    create_table,
)

TOOLS = [
    "list_all_hooks",
    "get_hook_by_id",
    "create_hook",
    "update_hook",
    "delete_hook_by_id",
    "list_all_comments",
    "create_comment",
    "update_comment",
    "delete_comment_by_id",
    "count_comments",
]


@scenario("hooks_comments", "hooks_and_comments_lifecycle", tools=TOOLS)
def hooks_and_comments_lifecycle(sc: Scenario) -> None:
    base_id = create_base(sc, "hooks-base")
    table_id = create_table(sc, base_id, "hooks", SIMPLE_FIELDS)
    record_id = create_record(sc, base_id, table_id, {"Name": "Comment target"},
                              "hooks-record")

    hook_id = create_hook(sc, table_id, "hook")
    sc.skip("external webhook delivery", "",
            "External webhook delivery to the public internet is not exercised: "
            "fixtures create hooks inactive against https://example.invalid/... "
            "and never fire them (Section 6.8 D8).")
    list_hooks = sc.call("list hooks include own", "list_all_hooks", {"tableId": table_id})
    require(any(str(h.get("id")) == hook_id for h in find_items(list_hooks)
                if isinstance(h, dict)),
            "created hook missing from list_all_hooks")
    check_aggregate_list(sc, "list hooks gate", "list_all_hooks", {"tableId": table_id})

    hook_default = as_dict(sc.call("get hook default", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id,
    }))
    hook_full = as_dict(sc.call("get hook full", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id, "include_all_fields": True,
    }))
    check_keys_subset(hook_default, hook_full, "get_hook_by_id")
    require(len(hook_default) < len(hook_full),
            "get_hook_by_id include_all_fields=True returned no additional fields")

    sc.call("update hook", "update_hook", {
        "tableId": table_id,
        "hookId": hook_id,
        "description": "Updated MCP audit webhook.",
    })
    hook_after = as_dict(sc.call("get hook after update", "get_hook_by_id", {
        "tableId": table_id, "hookId": hook_id, "include_all_fields": True,
    }))
    require(hook_after.get("description") == "Updated MCP audit webhook.",
            f"hook update not persisted: {hook_after.get('description')!r}")

    sc.call("delete hook", "delete_hook_by_id", {"hookId": hook_id})
    sc.expect_error("repeat delete hook fails", "delete_hook_by_id", {
        "hookId": hook_id,
    }, contains=("404", "not found", "not exist", "422", "hook"))

    comment_id = create_comment(sc, table_id, record_id, "MCP audit comment", "comment")
    list_comments_default = sc.call("list comments default", "list_all_comments", {
        "tableId": table_id, "recordId": record_id,
    })
    require(any(str(c.get("id")) == comment_id for c in find_items(list_comments_default)
                if isinstance(c, dict)),
            "created comment missing from list_all_comments")
    check_aggregate_list(sc, "list comments gate", "list_all_comments", {
        "tableId": table_id, "recordId": record_id,
    })

    sc.call("update comment", "update_comment", {
        "commentId": comment_id,
        "tableId": table_id,
        "comment": "Updated MCP audit comment",
    })
    list_comments_full = sc.call("list comments full after update", "list_all_comments", {
        "tableId": table_id, "recordId": record_id, "include_all_fields": True,
    })
    if aggregate_flag():
        require(any("Updated MCP audit comment" in str(c.get("comment", ""))
                    for c in find_items(list_comments_full) if isinstance(c, dict)),
                "updated comment text not reflected in full comment list")
    else:
        require(any(str(c.get("id")) == comment_id for c in find_items(list_comments_full)
                    if isinstance(c, dict)),
                "comment missing after update under aggregate gate")

    count_call = sc.call("count comments", "count_comments", {
        "tableId": table_id, "ids": [record_id],
    })
    count_data = as_dict(count_call)
    if "count" in count_data:
        require(int(count_data.get("count") or 0) >= 1,
                f"count_comments expected >=1, got {count_data}")
    else:
        require(bool(count_data), f"count_comments returned empty response: {count_data}")

    sc.call("delete comment", "delete_comment_by_id", {"commentId": comment_id})
    sc.expect_error("repeat delete comment fails", "delete_comment_by_id", {
        "commentId": comment_id,
    }, contains=("404", "not found", "not exist", "422", "comment"))
