"""Document lifecycle, search, sharing, reorder and projection contracts."""

from __future__ import annotations

import json

from ..expect import (
    as_dict,
    check_keys_subset,
    find_items,
    require,
)
from ..harness import Scenario, scenario
from ._helpers import (
    check_aggregate_list,
    create_base,
    create_document,
)

TOOLS = [
    "list_all_documents",
    "get_document_by_id",
    "create_document",
    "update_document",
    "delete_document_by_id",
    "duplicate_document",
    "reorder_document",
    "search_documents",
    "share_document",
    "update_document_share",
    "unshare_document",
]

DOC_CONTENT = {
    "type": "doc",
    "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Hello MCP docs"}]}],
}
UPDATED_CONTENT = {
    "type": "doc",
    "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Updated MCP docs"}]}],
}


@scenario("documents", "documents_lifecycle", tools=TOOLS)
def documents_lifecycle(sc: Scenario) -> None:
    base_id = create_base(sc, "docs-base")
    root_id = create_document(sc, base_id, "root", content=DOC_CONTENT,
                              meta={"icon": "file-text"})
    child_id = create_document(sc, base_id, "child", parent_id=root_id,
                               content=DOC_CONTENT)

    all_docs = find_items(sc.call("list documents all", "list_all_documents", {
        "projectId": base_id, "include_all_fields": True,
    }))
    all_ids = {str(d.get("id")) for d in all_docs if isinstance(d, dict)}
    require(root_id in all_ids and child_id in all_ids,
            "list_all_documents did not include created documents")
    root_level = find_items(sc.call("list documents root", "list_all_documents", {
        "projectId": base_id, "parentId": "root", "include_all_fields": True,
    }))
    require(any(str(d.get("id")) == root_id for d in root_level if isinstance(d, dict)),
            "list_all_documents parentId=root did not include root document")
    children = find_items(sc.call("list documents children", "list_all_documents", {
        "projectId": base_id, "parentId": root_id, "include_all_fields": True,
    }))
    require(any(str(d.get("id")) == child_id for d in children if isinstance(d, dict)),
            "list_all_documents parentId=root_id did not include child document")

    check_aggregate_list(sc, "list documents gate", "list_all_documents", {
        "projectId": base_id,
    })

    doc_default = as_dict(sc.call("get document default", "get_document_by_id", {
        "projectId": base_id, "docId": root_id,
    }))
    doc_full = as_dict(sc.call("get document full", "get_document_by_id", {
        "projectId": base_id, "docId": root_id, "include_all_fields": True,
    }))
    check_keys_subset(doc_default, doc_full, "get_document_by_id")
    require(len(doc_default) < len(doc_full),
            "get_document_by_id include_all_fields=True returned no additional fields")
    require(doc_full.get("title") == sc.fixture("root"),
            f"get_document_by_id title mismatch: {doc_full.get('title')!r}")
    version = int(doc_full.get("version", 1))

    sc.call("update document", "update_document", {
        "projectId": base_id,
        "docId": root_id,
        "version": version,
        "title": sc.fixture("updated-root"),
        "content_json": json.dumps(UPDATED_CONTENT),
        "meta_json": json.dumps({"icon": "star"}),
    })
    doc_updated = as_dict(sc.call("get document after update", "get_document_by_id", {
        "projectId": base_id, "docId": root_id, "include_all_fields": True,
    }))
    require(doc_updated.get("title") == sc.fixture("updated-root"),
            f"document update title not persisted: {doc_updated.get('title')!r}")
    require("Updated MCP docs" in json.dumps(doc_updated),
            "document update content not persisted")

    search_default = sc.call("search documents default", "search_documents", {
        "projectId": base_id, "search": sc.fixture("updated-root"),
    })
    search_full = sc.call("search documents full", "search_documents", {
        "projectId": base_id, "search": sc.fixture("updated-root"),
        "include_all_fields": True,
    })
    require(any(str(d.get("id")) == root_id for d in find_items(search_full)
                if isinstance(d, dict)),
            "search_documents did not find updated root document")
    search_default_items = find_items(search_default)
    search_full_items = find_items(search_full)
    require(bool(search_default_items) and bool(search_full_items),
            "search_documents returned no items")
    check_keys_subset(search_default_items[0], search_full_items[0], "search_documents")

    dup_call = sc.call("duplicate document", "duplicate_document", {
        "projectId": base_id, "docId": root_id,
        "title": sc.fixture("duplicated-doc"),
    })
    dup_data = as_dict(dup_call)
    docs = dup_data.get("docs") or []
    require(bool(docs) and isinstance(docs[0], dict) and docs[0].get("id") is not None,
            f"duplicate_document returned no docs: {dup_data}")
    dup_id = str(docs[0]["id"])
    sc.own_ref("document", base_id, dup_id)
    sc.cleanup("delete_document_by_id", {"projectId": base_id, "docId": dup_id})

    reordered = as_dict(sc.call("reorder document order", "reorder_document", {
        "projectId": base_id, "docId": dup_id, "order": 5.0,
    }))
    require(float(reordered.get("order", -1)) == 5.0,
            f"reorder_document order not reflected: {reordered.get('order')!r}")
    moved = as_dict(sc.call("reorder document move", "reorder_document", {
        "projectId": base_id,
        "docId": child_id,
        "parentId": dup_id,
        "order": 1.0,
    }))
    require(str(moved.get("parent_id")) == dup_id,
            f"reorder_document parent not reflected: {moved.get('parent_id')!r}")

    shared = as_dict(sc.call("share document", "share_document", {
        "projectId": base_id, "docId": root_id,
    }))
    require(bool(shared.get("uuid")), f"share_document returned no uuid: {shared}")
    sc.call("update document share", "update_document_share", {
        "projectId": base_id, "docId": root_id, "include_subtree": True,
    })
    sc.call("unshare document", "unshare_document", {
        "projectId": base_id, "docId": root_id,
    })

    sc.call("delete child document", "delete_document_by_id", {
        "projectId": base_id, "docId": child_id,
    })
    sc.call("delete duplicate document", "delete_document_by_id", {
        "projectId": base_id, "docId": dup_id,
    })
    sc.call("delete root document", "delete_document_by_id", {
        "projectId": base_id, "docId": root_id,
    })
    remaining = find_items(sc.call("list documents after delete", "list_all_documents", {
        "projectId": base_id, "include_all_fields": True,
    }))
    remaining_ids = {str(d.get("id")) for d in remaining if isinstance(d, dict)}
    require(not ({root_id, child_id, dup_id} & remaining_ids),
            f"deleted documents still listed: {sorted({root_id, child_id, dup_id} & remaining_ids)}")
    sc.expect_error("repeat delete document fails", "delete_document_by_id", {
        "projectId": base_id, "docId": root_id,
    }, contains=("404", "not found", "not exist", "422"))
