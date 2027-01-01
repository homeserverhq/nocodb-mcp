"""End-to-end test harness for NocoDB MCP Server.

Streamable HTTP JSON-RPC test client. Every registered tool is exercised.
Tests use MCP tools only. A dedicated test base is created and removed.
"""

import asyncio
import base64
import json
import os
import sys
import time
import uuid
from typing import Any, Optional

import httpx
from toon_mcp import toon_to_json

MCP_SERVER_PORT = os.environ.get("MCP_SERVER_PORT", "9428")
MCP_HOST = os.environ.get("MCP_HOST", "localhost")
MCP_URL = os.environ.get("MCP_URL", f"http://{MCP_HOST}:{MCP_SERVER_PORT}/mcp")
API_KEY = os.environ.get("API_KEY", "")
NOCODB_BASE_URL = os.environ.get("NOCODB_BASE_URL", "")
NOCODB_PUBLIC_URL = os.environ.get("NOCODB_PUBLIC_URL", "")
PUBLIC_ORIGIN = (NOCODB_PUBLIC_URL or NOCODB_BASE_URL).rstrip("/")
ALLOW_ALL_AGGREGATE = os.environ.get("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
MCP_HEADERS = {"Authorization": f"Bearer {API_KEY}"}

rid = uuid.uuid4().hex[:8]
results: list[dict[str, Any]] = []
store: dict[str, Any] = {}
invoked: set[str] = set()
created_base_ids: set[str] = set()


class MCPSession:
    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.base_headers = {**headers, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self.client = httpx.AsyncClient(timeout=120.0)
        self._request_id = 0

    async def __aenter__(self):
        await self._initialize()
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        messages: list[dict] = []
        buf: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                buf.append(line[6:])
            elif line.startswith("data:"):
                buf.append(line[5:])
            elif line == "" and buf:
                try:
                    messages.append(json.loads("".join(buf)))
                except json.JSONDecodeError:
                    pass
                buf = []
        if buf:
            try:
                messages.append(json.loads("".join(buf)))
            except json.JSONDecodeError:
                pass
        return messages

    async def _send_notification(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.base_headers, json=payload)
        if response.status_code not in (200, 202):
            response.raise_for_status()

    async def _send(self, method: str, params: dict | None = None) -> dict:
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.base_headers, json=payload)
        if response.status_code == 202:
            return {}
        response.raise_for_status()
        if "text/event-stream" in response.headers.get("content-type", ""):
            messages = self._parse_sse(response.text)
            data = messages[0] if messages else {}
        else:
            data = response.json()
        if isinstance(data, list):
            data = data[0]
        if isinstance(data, dict) and "error" in data:
            raise Exception(f"JSON-RPC error: {data['error']}")
        return data.get("result", {})

    async def _initialize(self) -> dict:
        result = await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "nocodb-test-runner", "version": "1.0"},
        })
        await self._send_notification("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict]:
        result = await self._send("tools/list")
        return result.get("tools", result)

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        params = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return await self._send("tools/call", params)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def is_error(result: dict[str, Any]) -> Optional[str]:
    if "error" in result:
        err = result["error"]
        return err.get("message", str(err))
    if result.get("isError"):
        texts = [c["text"] for c in result.get("content", []) if c.get("type") == "text"]
        txt = "\n".join(texts)
        if txt.startswith("Error calling tool"):
            return txt.split(":", 1)[1].strip() if ":" in txt else txt
        return txt
    return None


def extract_content(result: dict[str, Any]) -> Any:
    if result.get("isError"):
        return {}
    for c in result.get("content", []):
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                return c.get("text")
    return result.get("_meta", {})


def _decode_toon(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return toon_to_json(value)
        except Exception:
            return value
    return value


def decode_items(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return data if isinstance(data, list) else []
    for key in ("items", "records", "results", "jobs"):
        if key in data:
            val = _decode_toon(data[key])
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for inner in ("list", "records", "items"):
                    if isinstance(val.get(inner), list):
                        return val[inner]
    if isinstance(data.get("list"), list):
        return data["list"]
    return []


def decode_filter_tree(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict) and "filters" in data:
        root = _decode_toon(data["filters"])
    else:
        root = data
    out: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("id") is not None and node.get("field_id"):
                out.append(node)
            for child in node.get("filters", []) if isinstance(node.get("filters"), list) else []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(root)
    return out

def pick_id(data: Any) -> Optional[str]:
    if isinstance(data, dict):
        val = data.get("id")
        if val is not None:
            return str(val)
        recs = data.get("records")
        if isinstance(recs, list) and recs:
            return str(recs[0].get("id"))
    return None


def make_name(base: str) -> str:
    return f"t{rid}-{base}"


def is_artifact(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    name = name.strip()
    if not name.startswith("t"):
        return False
    dash = name.find("-", 1)
    if dash < 2 or dash > 9:
        return False
    return all(c in "0123456789abcdef" for c in name[1:dash])


async def run_test(
    session: MCPSession,
    label: str,
    tool: str,
    params: Optional[dict[str, Any]] = None,
    check=None,
) -> Any:
    params = params or {}
    invoked.add(tool)
    try:
        result = await session.call_tool(tool, params)
    except Exception as exc:
        reason = f"Transport exception: {exc}"
        results.append({"label": label, "tool": tool, "status": "FAILED", "reason": reason})
        log(f"  FAIL {label}: {reason[:200]}")
        return None
    err = is_error(result)
    if err:
        results.append({"label": label, "tool": tool, "status": "FAILED", "reason": err})
        log(f"  FAIL {label}: {err[:200]}")
        return None
    data = extract_content(result)
    if check is not None:
        try:
            ok = check(data)
        except Exception as exc:
            ok = False
            err = f"Assertion raised: {exc}"
        if not ok:
            reason = err or "Response assertion failed"
            results.append({"label": label, "tool": tool, "status": "FAILED", "reason": reason})
            log(f"  FAIL {label}: {reason[:200]}")
            return data
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": data})
    log(f"  PASS {label}")
    return data


async def run_verify_delete(session: MCPSession, label: str, get_tool: str, params: dict[str, Any]) -> None:
    invoked.add(get_tool)
    result = await session.call_tool(get_tool, params)
    err = is_error(result)
    if err and "not found" in err.lower():
        results.append({"label": label, "tool": get_tool, "status": "PASSED", "data": {"verified": "deleted"}})
        log(f"  PASS {label}")
        return
    reason = err or f"{get_tool} still returned data after delete"
    results.append({"label": label, "tool": get_tool, "status": "FAILED", "reason": reason})
    log(f"  FAIL {label}: {reason[:200]}")


async def wait_for_job(session: MCPSession, base_id: str, job_id: str, timeout: float = 25.0) -> dict[str, Any]:
    """Poll list_jobs via MCP until the requested job completes."""
    invoked.add("list_jobs")
    last: dict[str, Any] = {}
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = await session.call_tool("list_jobs", {"projectId": base_id})
        if not is_error(result):
            data = extract_content(result)
            jobs = decode_items(data)
            if isinstance(jobs, list):
                for job in jobs:
                    if str(job.get("id")) == str(job_id):
                        last = job
                        if job.get("status") in ("completed", "failed", "error"):
                            return job
        await asyncio.sleep(0.5)
    return last


async def cleanup_bases(session: MCPSession, workspace_id: str, extra_ids: Optional[set[str]] = None) -> None:
    """Delete the current run's test bases and any stale test-artifact bases."""
    invoked.add("list_all_projects")
    invoked.add("delete_project_by_id")
    result = await session.call_tool("list_all_projects", {"workspaceId": workspace_id, "include_all_fields": True})
    if is_error(result):
        log(f"Cleanup list bases failed: {is_error(result)}")
        return
    bases = decode_items(extract_content(result))
    ids: set[str] = set(extra_ids or set())
    for base in bases:
        if is_artifact(base.get("title")) and base.get("id"):
            ids.add(str(base["id"]))
    for base_id in ids:
        res = await session.call_tool("delete_project_by_id", {"projectId": base_id})
        if is_error(res):
            log(f"Cleanup delete base {base_id} failed: {is_error(res)}")
        else:
            log(f"  cleaned base {base_id}")


async def main() -> None:
    print("# Test Report — NocoDB MCP Server")
    print(f"\n**Date**: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}")
    print(f"**Server**: {MCP_URL}")
    print(f"**Run ID**: {rid}\n")

    workspace_id = ""
    base_id: Optional[str] = None
    extra_view_ids: list[str] = []

    async with MCPSession(MCP_URL, MCP_HEADERS) as session:
        try:
            log("=== Phase 0: Session Init & Tool Discovery ===")
            tools = await session.list_tools()
            discovered = {t["name"] for t in tools}
            print(f"**Discovered**: {len(discovered)} tools")
            if len(discovered) == 84:
                results.append({"label": "A0 tool_count", "tool": "tools/list", "status": "PASSED", "data": {"tools": 84}})
            else:
                results.append({"label": "A0 tool_count", "tool": "tools/list", "status": "FAILED", "reason": f"Expected 84 tools, found {len(discovered)}"})

            log("=== Phase 1: Status and Workspace Discovery ===")
            await run_test(session, "A1 check_server_status", "check_server_status")
            ws = await run_test(session, "A2 list_all_workspaces", "list_all_workspaces")
            ws_items = decode_items(ws)
            if ws_items:
                workspace_id = str(ws_items[0]["id"])
                store["workspaceId"] = workspace_id
            await run_test(session, "A3 list_all_projects", "list_all_projects")

            # Pre-run sweep removes artifacts left by an interrupted previous run.
            log("=== Pre-run Stale Artifact Sweep ===")
            await cleanup_bases(session, workspace_id)

            log("=== Phase 2: Base and Table Metadata ===")
            base = await run_test(session, "B1 create_project", "create_project", {
                "title": make_name("NocoDB-MCP-Test"),
                "description": "Temporary base created by the NocoDB MCP test suite.",
                "iconColor": "#36BFFF",
            })
            base_id = pick_id(base)
            if base_id:
                created_base_ids.add(base_id)
            store["projectId"] = base_id or "0"
            bid = base_id or "0"

            fields_main = [
                {"title": "Name", "type": "SingleLineText", "description": "Display name"},
                {"title": "Status", "type": "SingleSelect", "description": "Workflow state", "options": {"choices": [
                    {"title": "Open", "color": "#36BFFF"},
                    {"title": "Closed", "color": "#FF0000"},
                ]}},
                {"title": "Score", "type": "Number", "description": "Numeric score"},
                {"title": "DueDate", "type": "DateTime", "description": "Due date"},
                {"title": "Notes", "type": "LongText", "description": "Long notes"},
            ]
            main_table = await run_test(session, "B2 create_table", "create_table", {
                "projectId": bid,
                "title": make_name("Tasks"),
                "description": "Main MCP test table.",
                "icon": "table",
                "fields_json": json.dumps(fields_main),
            })
            tid = pick_id(main_table) or "0"
            store["tableId"] = tid

            related_table = await run_test(session, "B3 create_table related", "create_table", {
                "projectId": bid,
                "title": make_name("Projects"),
                "description": "Related MCP test table.",
                "icon": "table",
                "fields_json": json.dumps([{"title": "Name", "type": "SingleLineText", "description": "Project name"}]),
            })
            rel_tid = pick_id(related_table) or "0"
            store["relatedTableId"] = rel_tid

            base_common = await run_test(session, "B4 get_project_by_id", "get_project_by_id", {"projectId": bid})
            await run_test(session, "B5 get_project_by_id full", "get_project_by_id", {"projectId": bid, "include_all_fields": True},
                           check=lambda d: isinstance(d, dict) and d.get("description") == "Temporary base created by the NocoDB MCP test suite.")
            await run_test(session, "B6 update_project", "update_project", {
                "projectId": bid,
                "description": "Updated temporary base description.",
                "iconColor": "#00AAFF",
            })
            await run_test(session, "B7 list_all_tables", "list_all_tables", {"projectId": bid, "include_all_fields": True})
            await run_test(session, "B8 get_table_by_id", "get_table_by_id", {"projectId": bid, "tableId": tid, "include_all_fields": True})
            await run_test(session, "B9 get_table_by_id related", "get_table_by_id", {"projectId": bid, "tableId": rel_tid, "include_all_fields": True})
            await run_test(session, "B10 update_table", "update_table", {
                "projectId": bid, "tableId": rel_tid,
                "description": "Updated related table description.",
                "icon": "grid",
            })

            table_full = await run_test(session, "B11 get_table_by_id fields", "get_table_by_id", {"projectId": bid, "tableId": tid, "include_all_fields": True})
            fields_by_title: dict[str, dict[str, Any]] = {}
            if isinstance(table_full, dict):
                for f in table_full.get("fields", []):
                    fields_by_title[f.get("title")] = f
            name_fid = str(fields_by_title.get("Name", {}).get("id", "0"))
            status_fid = str(fields_by_title.get("Status", {}).get("id", "0"))
            score_fid = str(fields_by_title.get("Score", {}).get("id", "0"))
            default_view_id = None
            if isinstance(table_full, dict) and table_full.get("views"):
                default_view_id = str(table_full["views"][0]["id"])
            store.update(nameFieldId=name_fid, statusFieldId=status_fid, scoreFieldId=score_fid, viewId=default_view_id or "0")
            vid = default_view_id or "0"

            log("=== Phase 3: Fields ===")
            await run_test(session, "C1 create_field attachment", "create_field", {
                "projectId": bid, "tableId": tid, "title": "Attachment", "type": "Attachment",
                "description": "Attachment field for upload/download tests.",
            })
            disposable = await run_test(session, "C2 create_field disposable", "create_field", {
                "projectId": bid, "tableId": tid, "title": "Disposable", "type": "SingleLineText",
                "description": "Field deleted during tests.",
            })
            disposable_fid = pick_id(disposable) or "0"
            await run_test(session, "C3 create_field link", "create_field", {
                "projectId": bid, "tableId": tid, "title": "LinkedProjects", "type": "LinkToAnotherRecord",
                "description": "Link to related projects table.",
                "options_json": json.dumps({"relation_type": "mm", "related_table_id": rel_tid}),
            })
            await run_test(session, "C4 get_field_by_id", "get_field_by_id", {"projectId": bid, "fieldId": status_fid, "include_all_fields": True})
            await run_test(session, "C5 update_field", "update_field", {
                "projectId": bid, "fieldId": status_fid, "description": "Updated workflow state description."
            })
            await run_test(session, "C6 add_field_options", "add_field_options", {
                "projectId": bid, "fieldId": status_fid,
                "choices_json": json.dumps([{"title": "Pending", "color": "#FFAA00"}]),
            })
            await run_test(session, "C7 remove_field_options", "remove_field_options", {
                "projectId": bid, "fieldId": status_fid,
                "choices_json": json.dumps([{"title": "Pending"}]),
            })
            await run_test(session, "C8 delete_field_by_id", "delete_field_by_id", {
                "projectId": bid, "fieldId": disposable_fid,
            })
            await run_verify_delete(session, "C8V verify field deleted", "get_field_by_id", {"projectId": bid, "fieldId": disposable_fid})

            table_after_fields = await run_test(session, "C9 get_table_by_id after fields", "get_table_by_id", {"projectId": bid, "tableId": tid, "include_all_fields": True})
            fields_by_title = {f.get("title"): f for f in (table_after_fields.get("fields", []) if isinstance(table_after_fields, dict) else [])}
            link_fid = str(fields_by_title.get("LinkedProjects", {}).get("id", "0"))
            attach_fid = str(fields_by_title.get("Attachment", {}).get("id", "0"))
            store.update(linkFieldId=link_fid, attachmentFieldId=attach_fid)

            log("=== Phase 4: Views, View Columns, Shared Views, Shared Bases, Filters, Sorts ===")
            await run_test(session, "D1 list_all_views", "list_all_views", {"tableId": tid, "include_all_fields": True})
            await run_test(session, "D2 get_view_by_id", "get_view_by_id", {"tableId": tid, "viewId": vid, "include_all_fields": True})
            extra_view = await run_test(session, "D3 create_view", "create_view", {"tableId": tid, "title": make_name("ExtraView"), "type": "grid"})
            extra_vid = pick_id(extra_view) or "0"
            extra_view_ids.append(extra_vid)
            await run_test(session, "D4 update_view", "update_view", {"viewId": extra_vid, "viewType": "grid", "title": make_name("ExtraViewUpdated")})
            await run_test(session, "D5 list_view_columns", "list_view_columns", {"viewId": vid, "include_all_fields": True})
            await run_test(session, "D6 add_view_column", "add_view_column", {"viewId": vid, "fk_column_id": name_fid, "show": True, "order": 1})
            vc = await run_test(session, "D7 list_view_columns after add", "list_view_columns", {"viewId": vid, "include_all_fields": True})
            vc_items = decode_items(vc)
            name_col = next((c for c in vc_items if str(c.get("fk_column_id")) == str(name_fid)), None)
            vc_id = str((name_col or {}).get("id", "0"))
            await run_test(session, "D8 update_view_column", "update_view_column", {"viewId": vid, "columnId": vc_id, "show": True, "width": 240})
            await run_test(session, "D9 hide_all_view_columns", "hide_all_view_columns", {"viewId": vid})
            await run_test(session, "D10 show_all_view_columns", "show_all_view_columns", {"viewId": vid})
            await run_test(session, "D11 create_shared_view", "create_shared_view", {"viewId": vid})
            await run_test(session, "D12 list_shared_views", "list_shared_views", {"tableId": tid, "include_all_fields": True})
            await run_test(session, "D13 update_shared_view", "update_shared_view", {"viewId": vid, "password": "mcp-test-password"})
            await run_test(session, "D14 delete_shared_view", "delete_shared_view", {"viewId": vid})
            await run_test(session, "D15 create_shared_project", "create_shared_project", {"projectId": bid})
            await run_test(session, "D16 get_shared_project", "get_shared_project", {"projectId": bid, "include_all_fields": True},
                           check=lambda d: isinstance(d, dict) and isinstance(d.get("url"), str) and bool(PUBLIC_ORIGIN) and d["url"].startswith(PUBLIC_ORIGIN))
            await run_test(session, "D17 update_shared_project", "update_shared_project", {"projectId": bid, "roles": "viewer"})
            await run_test(session, "D18 delete_shared_project", "delete_shared_project", {"projectId": bid})

            await run_test(session, "E1 create_filter", "create_filter", {
                "projectId": bid, "viewId": vid, "field_id": status_fid, "operator": "eq", "value": "Open",
            })
            filters_list = await run_test(session, "E2 list_all_filters", "list_all_filters", {"projectId": bid, "viewId": vid, "include_all_fields": True})
            filter_nodes = decode_filter_tree(filters_list)
            filter_id = str(filter_nodes[0].get("id")) if filter_nodes else "0"
            await run_test(session, "E3 update_filter", "update_filter", {
                "projectId": bid, "viewId": vid, "id": filter_id, "value": "Closed",
            })
            group = await run_test(session, "E4 create_filter_group", "create_filter_group", {
                "projectId": bid, "viewId": vid, "group_operator": "AND",
                "filters_json": json.dumps([
                    {"field_id": status_fid, "operator": "eq", "value": "Open"},
                    {"field_id": score_fid, "operator": "gte", "value": "1"},
                ]),
            })
            await run_test(session, "E5 list_all_filters after group", "list_all_filters", {"projectId": bid, "viewId": vid, "include_all_fields": True})
            await run_test(session, "E6 replace_filters", "replace_filters", {
                "projectId": bid, "viewId": vid,
                "filter_json": json.dumps({"group_operator": "OR", "filters": [
                    {"field_id": status_fid, "operator": "eq", "value": "Open"},
                ]}),
            })
            await run_test(session, "E7 delete_filter_by_id", "delete_filter_by_id", {"projectId": bid, "viewId": vid, "id": "root"})

            sort = await run_test(session, "F1 create_sort", "create_sort", {"projectId": bid, "viewId": vid, "field_id": name_fid, "direction": "asc"})
            sort_id = pick_id(sort) or "0"
            await run_test(session, "F2 list_all_sorts", "list_all_sorts", {"projectId": bid, "viewId": vid, "include_all_fields": True})
            await run_test(session, "F3 update_sort", "update_sort", {"projectId": bid, "viewId": vid, "id": sort_id, "direction": "desc"})
            await run_test(session, "F4 delete_sort_by_id", "delete_sort_by_id", {"projectId": bid, "viewId": vid, "id": sort_id})

            log("=== Phase 5: Records, Links, Attachments ===")
            rec1 = await run_test(session, "G1 create_record main", "create_record", {
                "projectId": bid, "tableId": tid,
                "fields_json": json.dumps({"Name": "One", "Status": "Open", "Score": 5, "DueDate": "2026-06-22T15:00:00-04:00", "Notes": "First record"}),
            }, check=lambda d: bool(pick_id(d)))
            rid1 = pick_id(rec1) or "0"
            store["recordId"] = rid1
            rec2 = await run_test(session, "G2 create_record related", "create_record", {
                "projectId": bid, "tableId": rel_tid,
                "fields_json": json.dumps({"Name": "Project Alpha"}),
            })
            rid2 = pick_id(rec2) or "0"
            store["relatedRecordId"] = rid2
            await run_test(session, "G3 list_all_records", "list_all_records", {"projectId": bid, "tableId": tid, "include_all_fields": False})
            await run_test(session, "G4 list_all_records full", "list_all_records", {"projectId": bid, "tableId": tid, "include_all_fields": True},
                           check=lambda d: any(r.get("fields", {}).get("Name") == "One" for r in decode_items(d)))
            await run_test(session, "G5 list_all_records where", "list_all_records", {
                "projectId": bid, "tableId": tid, "where": "(Status,eq,Open)", "include_all_fields": True,
            }, check=lambda d: len(decode_items(d)) >= 1)
            await run_test(session, "G6 get_record_by_id", "get_record_by_id", {"projectId": bid, "tableId": tid, "recordId": rid1, "include_all_fields": True},
                           check=lambda d: d.get("fields", {}).get("Name") == "One")
            await run_test(session, "G7 count_records", "count_records", {"projectId": bid, "tableId": tid}, check=lambda d: d.get("count", 0) >= 1)
            await run_test(session, "G8 update_record", "update_record", {
                "projectId": bid, "tableId": tid, "recordId": rid1,
                "fields_json": json.dumps({"Status": "Closed", "Score": 8}),
                "expected_json": json.dumps({"Name": "One"}),
            }, check=lambda d: bool(d.get("records")))
            upsert = await run_test(session, "G9 upsert_records", "upsert_records", {
                "projectId": bid, "tableId": tid, "fieldsToMergeOn": ["Name"],
                "records_json": [
                    json.dumps({"Name": "One", "Score": 9}),
                    json.dumps({"Name": "Two", "Status": "Open", "Score": 2}),
                ],
            }, check=lambda d: len(d.get("records", [])) == 2)
            new_ids = [str(r.get("id")) for r in (upsert.get("records", []) if isinstance(upsert, dict) else [])]
            # The second upserted record is the new one; find by Name from the list for later deletion.
            all_recs = await session.call_tool("list_all_records", {"projectId": bid, "tableId": tid, "include_all_fields": True})
            invoked.add("list_all_records")
            rec_items = decode_items(extract_content(all_recs)) if not is_error(all_recs) else []
            new_rec_id = next((str(r.get("id")) for r in rec_items if r.get("fields", {}).get("Name") == "Two"), "0")

            await run_test(session, "G10 link_records", "link_records", {
                "projectId": bid, "tableId": tid, "linkFieldId": link_fid, "recordId": rid1, "relatedRecordIds": [rid2],
            })
            await run_test(session, "G11 list_all_linked_records", "list_all_linked_records", {
                "projectId": bid, "tableId": tid, "linkFieldId": link_fid, "recordId": rid1, "include_all_fields": True,
            }, check=lambda d: len(decode_items(d)) >= 1)
            await run_test(session, "G12 unlink_records", "unlink_records", {
                "projectId": bid, "tableId": tid, "linkFieldId": link_fid, "recordId": rid1, "relatedRecordIds": [rid2],
            })
            await run_test(session, "G13 upload_attachment", "upload_attachment", {
                "projectId": bid, "tableId": tid, "recordId": rid1, "fieldId": attach_fid,
                "filename": "hello.txt", "contentType": "text/plain",
                "fileBase64": base64.b64encode(b"hello world").decode("ascii"),
            })
            full_rec = await run_test(session, "G14 get_record_by_id attachment", "get_record_by_id", {
                "projectId": bid, "tableId": tid, "recordId": rid1, "include_all_fields": True,
            })
            attachment_url = None
            attachment_obj = None
            if isinstance(full_rec, dict):
                atts = full_rec.get("fields", {}).get("Attachment") or []
                if atts and isinstance(atts, list):
                    attachment_obj = atts[0]
                    attachment_url = atts[0].get("url") or atts[0].get("path")
            path_value = attachment_obj.get("path") if isinstance(attachment_obj, dict) else None
            if isinstance(path_value, str) and PUBLIC_ORIGIN and path_value.startswith(PUBLIC_ORIGIN):
                results.append({"label": "G14b attachment public url", "tool": "get_record_by_id", "status": "PASSED", "data": {"path_prefix": PUBLIC_ORIGIN}})
                log("  PASS G14b attachment public url")
            else:
                reason = f"attachment path {path_value!r} does not start with public origin {PUBLIC_ORIGIN!r}"
                results.append({"label": "G14b attachment public url", "tool": "get_record_by_id", "status": "FAILED", "reason": reason})
                log(f"  FAIL G14b attachment public url: {reason[:200]}")
            if attachment_url:
                await run_test(session, "G15 get_attachment_download_url", "get_attachment_download_url", {
                    "tableId": tid, "fieldId": attach_fid, "recordId": rid1, "urlOrPath": attachment_url,
                }, check=lambda d: isinstance(d, dict) and bool(d.get("url") or d.get("path")) and bool(PUBLIC_ORIGIN) and str(d.get("url") or d.get("path")).startswith(PUBLIC_ORIGIN))
            else:
                await run_test(session, "G15 get_attachment_download_url", "get_attachment_download_url", {
                    "tableId": tid, "fieldId": attach_fid, "recordId": rid1, "urlOrPath": "missing",
                })
            await run_test(session, "G16 delete_record_by_id", "delete_record_by_id", {
                "projectId": bid, "tableId": tid, "recordId": new_rec_id,
            })
            await run_verify_delete(session, "G17 verify deleted record", "get_record_by_id", {"projectId": bid, "tableId": tid, "recordId": new_rec_id})

            log("=== Phase 6: Hooks and Comments ===")
            hook = await run_test(session, "H1 create_hook", "create_hook", {
                "tableId": tid, "title": make_name("Hook"), "description": "Inactive test webhook.",
                "operation": "insert", "type": "url",
                "notification_json": json.dumps({"type": "URL", "payload": {"method": "POST", "path": "https://example.invalid/hook"}}),
                "active": False,
            })
            hook_id = pick_id(hook) or "0"
            await run_test(session, "H2 list_all_hooks", "list_all_hooks", {"tableId": tid, "include_all_fields": True})
            await run_test(session, "H3 get_hook_by_id", "get_hook_by_id", {"tableId": tid, "hookId": hook_id, "include_all_fields": True})
            await run_test(session, "H4 update_hook", "update_hook", {"tableId": tid, "hookId": hook_id, "description": "Updated inactive test webhook."})
            await run_test(session, "H5 delete_hook_by_id", "delete_hook_by_id", {"hookId": hook_id})

            comment = await run_test(session, "I1 create_comment", "create_comment", {"tableId": tid, "recordId": rid1, "comment": "MCP test comment"})
            comment_id = pick_id(comment) or "0"
            comment_check = (lambda d: any("MCP test comment" in str(c.get("comment", "")) for c in decode_items(d))) if ALLOW_ALL_AGGREGATE else (lambda d: any(str(c.get("id")) == comment_id for c in decode_items(d)))
            await run_test(session, "I2 list_all_comments", "list_all_comments", {"tableId": tid, "recordId": rid1, "include_all_fields": True},
                           check=comment_check)
            await run_test(session, "I3 update_comment", "update_comment", {"commentId": comment_id, "tableId": tid, "comment": "Updated MCP test comment"})
            await run_test(session, "I4 count_comments", "count_comments", {"tableId": tid, "ids": [rid1]})
            await run_test(session, "I5 delete_comment_by_id", "delete_comment_by_id", {"commentId": comment_id})

            log("=== Phase 6b: Documents ===")
            doc_content = json.dumps({"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Hello MCP docs"}]}]})
            await run_test(session, "O1 list_all_documents", "list_all_documents", {"projectId": bid, "include_all_fields": True})
            root_doc = await run_test(session, "O2 create_document root", "create_document", {
                "projectId": bid, "title": make_name("RootDoc"), "content_json": doc_content,
                "meta_json": json.dumps({"icon": "file-text"}),
            })
            root_doc_id = pick_id(root_doc) or "0"
            child_doc = await run_test(session, "O3 create_document child", "create_document", {
                "projectId": bid, "title": make_name("ChildDoc"), "content_json": doc_content, "parentId": root_doc_id,
            })
            child_doc_id = pick_id(child_doc) or "0"
            await run_test(session, "O4 list_all_documents after create", "list_all_documents", {"projectId": bid, "include_all_fields": True},
                           check=lambda d: any(str(x.get("id")) == root_doc_id for x in decode_items(d)))
            await run_test(session, "O5 list_all_documents root level", "list_all_documents", {"projectId": bid, "parentId": "root", "include_all_fields": True},
                           check=lambda d: any(str(x.get("id")) == root_doc_id for x in decode_items(d)))
            await run_test(session, "O6 list_all_documents children", "list_all_documents", {"projectId": bid, "parentId": root_doc_id, "include_all_fields": True},
                           check=lambda d: any(str(x.get("id")) == child_doc_id for x in decode_items(d)))
            root_full = await run_test(session, "O7 get_document_by_id", "get_document_by_id", {"projectId": bid, "docId": root_doc_id, "include_all_fields": True},
                                       check=lambda d: isinstance(d, dict) and d.get("title") == make_name("RootDoc"))
            root_version = int(root_full.get("version", 1)) if isinstance(root_full, dict) else 1
            updated_content = json.dumps({"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Updated MCP docs"}]}]})
            updated_doc = await run_test(session, "O8 update_document", "update_document", {
                "projectId": bid, "docId": root_doc_id, "version": root_version,
                "title": make_name("UpdatedRootDoc"), "content_json": updated_content,
                "meta_json": json.dumps({"icon": "star"}),
            }, check=lambda d: isinstance(d, dict) and d.get("title") == make_name("UpdatedRootDoc"))
            await run_test(session, "O9 search_documents", "search_documents", {"projectId": bid, "search": make_name("UpdatedRootDoc"), "include_all_fields": True},
                           check=lambda d: any(str(x.get("id")) == root_doc_id for x in decode_items(d)))
            dup_doc = await run_test(session, "O10 duplicate_document", "duplicate_document", {
                "projectId": bid, "docId": root_doc_id, "title": make_name("DuplicatedDoc"),
            })
            dup_doc_items = dup_doc.get("docs", []) if isinstance(dup_doc, dict) else []
            dup_doc_id = str(dup_doc_items[0].get("id")) if dup_doc_items else "0"
            await run_test(session, "O11 reorder_document order", "reorder_document", {"projectId": bid, "docId": dup_doc_id, "order": 5.0},
                           check=lambda d: isinstance(d, dict) and float(d.get("order", -1)) == 5.0)
            await run_test(session, "O12 reorder_document move", "reorder_document", {"projectId": bid, "docId": child_doc_id, "parentId": dup_doc_id, "order": 1.0},
                           check=lambda d: isinstance(d, dict) and str(d.get("parent_id")) == dup_doc_id)
            await run_test(session, "O13 share_document", "share_document", {"projectId": bid, "docId": root_doc_id},
                           check=lambda d: isinstance(d, dict) and bool(d.get("uuid")))
            await run_test(session, "O14 update_document_share", "update_document_share", {"projectId": bid, "docId": root_doc_id, "include_subtree": True})
            await run_test(session, "O15 unshare_document", "unshare_document", {"projectId": bid, "docId": root_doc_id})
            await run_test(session, "O16 delete_document_by_id child", "delete_document_by_id", {"projectId": bid, "docId": child_doc_id})
            await run_test(session, "O17 delete_document_by_id duplicate", "delete_document_by_id", {"projectId": bid, "docId": dup_doc_id})
            await run_test(session, "O18 delete_document_by_id root", "delete_document_by_id", {"projectId": bid, "docId": root_doc_id})
            await run_test(session, "O19 list_all_documents after delete", "list_all_documents", {"projectId": bid, "include_all_fields": True},
                           check=lambda d: not any(str(x.get("id")) in {root_doc_id, child_doc_id, dup_doc_id} for x in decode_items(d)))

            log("=== Phase 7: Exports, Jobs, Duplication ===")
            export = await run_test(session, "J1 export_view", "export_view", {"viewId": vid, "exportAs": "json"})
            export_job_id = pick_id(export) or "0"
            jobs = await run_test(session, "J2 list_jobs", "list_jobs", {"projectId": bid})
            jobs_list = decode_items(jobs)
            if not any(str(j.get("id")) == export_job_id for j in jobs_list):
                results.append({"label": "J2b export job visible", "tool": "list_jobs", "status": "FAILED", "reason": "Export job not returned by list_jobs"})

            dup_table = await run_test(session, "K1 duplicate_table", "duplicate_table", {
                "projectId": bid, "tableId": tid, "title": make_name("DuplicatedTable"), "excludeData": True, "excludeViews": True, "excludeHooks": True,
            })
            dup_table_job = pick_id(dup_table)
            if dup_table_job:
                job = await wait_for_job(session, bid, dup_table_job)
                invoked.add("list_jobs")
                if job.get("status") == "completed":
                    results.append({"label": "K1b duplicate_table job completed", "tool": "list_jobs", "status": "PASSED", "data": job})
                else:
                    results.append({"label": "K1b duplicate_table job completed", "tool": "list_jobs", "status": "FAILED", "reason": f"Job did not complete: {job}"})

            tables = await run_test(session, "K2 list_all_tables after duplicate", "list_all_tables", {"projectId": bid, "include_all_fields": True})
            dup_tid = None
            for t in decode_items(tables):
                if t.get("title") == make_name("DuplicatedTable"):
                    dup_tid = str(t.get("id"))
                    break
            if dup_tid:
                await run_test(session, "K3 delete duplicated table", "delete_table_by_id", {"projectId": bid, "tableId": dup_tid})
            else:
                results.append({"label": "K3 delete duplicated table", "tool": "delete_table_by_id", "status": "FAILED", "reason": "Duplicated table was not found"})

            dup_field_src = await run_test(session, "L1 create_field for duplicate", "create_field", {
                "projectId": bid, "tableId": rel_tid, "title": "DupSource", "type": "SingleLineText", "description": "Field to duplicate.",
            })
            dup_field_id = pick_id(dup_field_src) or "0"
            dup_field_job_res = await run_test(session, "L2 duplicate_field", "duplicate_field", {"projectId": bid, "fieldId": dup_field_id, "excludeData": True})
            dup_field_job = pick_id(dup_field_job_res)
            if dup_field_job:
                job = await wait_for_job(session, bid, dup_field_job)
                invoked.add("list_jobs")
                if job.get("status") == "completed":
                    results.append({"label": "L2b duplicate_field job completed", "tool": "list_jobs", "status": "PASSED", "data": job})
                else:
                    results.append({"label": "L2b duplicate_field job completed", "tool": "list_jobs", "status": "FAILED", "reason": f"Job did not complete: {job}"})

            dup_base = await run_test(session, "M1 duplicate_project", "duplicate_project", {
                "projectId": bid, "title": make_name("DuplicatedBase"), "description": "Temporary duplicated base.",
                "iconColor": "#AA00FF", "excludeData": True, "excludeViews": True, "excludeHooks": True,
            })
            dup_base_job = pick_id(dup_base)
            duplicate_project_id = None
            if dup_base_job:
                job = await wait_for_job(session, bid, dup_base_job)
                invoked.add("list_jobs")
                if job.get("status") == "completed":
                    results.append({"label": "M1b duplicate_project job completed", "tool": "list_jobs", "status": "PASSED", "data": job})
                    result_obj = job.get("result") or {}
                    if isinstance(result_obj, dict):
                        duplicate_project_id = str(result_obj.get("id") or "") or None
                else:
                    results.append({"label": "M1b duplicate_project job completed", "tool": "list_jobs", "status": "FAILED", "reason": f"Job did not complete: {job}"})
            if not duplicate_project_id:
                invoked.add("list_all_projects")
                bases_after = await session.call_tool("list_all_projects", {"workspaceId": workspace_id})
                if not is_error(bases_after):
                    for b in decode_items(extract_content(bases_after)):
                        if b.get("title") == make_name("DuplicatedBase") and b.get("id"):
                            duplicate_project_id = str(b["id"])
                            break
            if duplicate_project_id:
                created_base_ids.add(duplicate_project_id)
                await run_test(session, "M2 get duplicated base", "get_project_by_id", {"projectId": duplicate_project_id})
                await run_test(session, "M3 delete duplicated base", "delete_project_by_id", {"projectId": duplicate_project_id})
                created_base_ids.discard(duplicate_project_id)

            log("=== Phase 8: Cleanup ===")
            # Cleanup in explicit dependency order before deleting the base.
            await run_test(session, "N1 delete extra view", "delete_view_by_id", {"viewId": extra_vid})
            if vid:
                # Shared links should already be deleted; delete view defaults with the table/base cleanup.
                pass
            await run_test(session, "N2 delete main table", "delete_table_by_id", {"projectId": bid, "tableId": tid})
            await run_test(session, "N3 delete related table", "delete_table_by_id", {"projectId": bid, "tableId": rel_tid})
            if base_id:
                await run_test(session, "N4 delete base", "delete_project_by_id", {"projectId": base_id})
                created_base_ids.discard(base_id)
                await run_verify_delete(session, "N5 verify base deleted", "get_project_by_id", {"projectId": base_id})

            log("=== Phase 9: Leak Detection ===")
            invoked.add("list_all_projects")
            bases_res = await session.call_tool("list_all_projects", {"workspaceId": workspace_id, "include_all_fields": True})
            leaks = 0
            if not is_error(bases_res):
                for b in decode_items(extract_content(bases_res)):
                    if is_artifact(b.get("title")):
                        leaks += 1
                        results.append({"label": f"LEAK base {b.get('id')}", "tool": "delete_project_by_id", "status": "FAILED", "reason": "Test base remained after cleanup"})
                        invoked.add("delete_project_by_id")
                        await session.call_tool("delete_project_by_id", {"projectId": str(b.get("id"))})
            if leaks == 0:
                results.append({"label": "LEAK no base leaks", "tool": "leak_detection", "status": "PASSED", "data": {"leaks": 0}})
                log("  PASS LEAK no base leaks")

        finally:
            # Best-effort cleanup even if the suite raised unexpectedly.
            for extra in list(created_base_ids):
                try:
                    res = await session.call_tool("delete_project_by_id", {"projectId": extra})
                    if not is_error(res):
                        log(f"  finally cleaned base {extra}")
                except Exception:
                    pass

        missing = discovered - invoked
        for tool in sorted(missing):
            results.append({"label": f"MISSING coverage for {tool}", "tool": tool, "status": "FAILED", "reason": "Tool was never exercised by the test harness"})

    passed = sum(1 for r in results if r["status"] == "PASSED")
    failed = sum(1 for r in results if r["status"] == "FAILED")
    print("\n## Summary\n")
    print("| Status | Count |\n|--------|-------|")
    print(f"| PASSED | {passed} |")
    print(f"| FAILED | {failed} |")
    if passed:
        print(f"\n## PASSED ({passed})\n")
        for r in results:
            if r["status"] == "PASSED":
                print(f"- `{r['tool']}` — {r['label']}")
    if failed:
        print(f"\n## FAILED ({failed})\n")
        for r in results:
            if r["status"] == "FAILED":
                print(f"### {r['label']}\n- **Error**: {r['reason']}\n")
    print("## Iteration History\n")
    print("| Iteration | Passed | Failed | Fixes Applied |\n|-----------|--------|--------|---------------|")
    print(f"| current | {passed} | {failed} | Current run |")
    print(f"\n---\n**Total tests:** {len(results)} | **PASSED:** {passed} | **FAILED:** {failed}")
    print("\n**ALL TESTS PASS**" if failed == 0 else "\n**TESTS FAILING**")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
