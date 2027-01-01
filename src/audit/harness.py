"""Scenario registration, result collection, safety guards and cleanup."""

from __future__ import annotations

import json
import re
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .mcp_client import AuditClient, AuditError, ToolCall

REGISTRY: list["ScenarioDef"] = []

MUTATING_PREFIXES = (
    "delete_", "update_", "remove_", "bulk_", "set_", "merge_", "reassign_",
    "dismiss_", "empty_", "restore_", "tag_", "untag_", "add_", "share_",
    "scan_", "run_", "create_", "upload_", "copy_", "link_", "unlink_",
    "replace_", "duplicate_", "reorder_", "export_", "hide_", "show_",
    "unshare_", "upsert_",
)

TARGET_KEY_KINDS = {
    "projectId": "project",
    "baseId": "project",
    "workspaceId": "workspace",
    "tableId": "table",
    "table_id": "table",
    "related_table_id": "table",
    "relatedTableId": "table",
    "fieldId": "field",
    "field_id": "field",
    "linkFieldId": "field",
    "fk_column_id": "field",
    "display_field_id": "field",
    "viewId": "view",
    "view_id": "view",
    "recordId": "record",
    "record_id": "record",
    "relatedRecordIds": "record",
    "docId": "document",
    "hookId": "hook",
    "commentId": "comment",
    "parent_comment_id": "comment",
    "parentId": "document",
    "parent_id": "filter",
    "columnId": "column",
}
GENERIC_TARGET_KEYS = {"id", "ids"}
RECORD_FIELD_PAYLOAD_KEYS = {"fields_json", "records_json"}
RECORD_PAYLOAD_TOOLS = {"create_record", "update_record", "upsert_records"}
NON_ID_VALUE_KEYS = {
    "value", "operator", "sub_operator", "group_operator", "timezone",
    "title", "description", "comment", "search", "where", "whereTz", "sort",
    "name", "password", "custom_url_path", "roles", "iconColor", "icon",
    "type", "filename", "contentType", "fileBase64", "text", "direction",
    "order_by", "exportAs", "operation", "event", "fieldsToMergeOn",
}
UNRESOLVED_CONTAINER = "\x00unresolved"

SNAPSHOT_RESOURCE_KINDS = {
    "workspaces": "workspace",
    "bases": "project",
    "tables": "table",
    "fields": "field",
    "records": "record",
    "views": "view",
    "columns": "column",
    "filters": "filter",
    "sorts": "sort",
    "hooks": "hook",
    "comments": "comment",
    "documents": "document",
    "shared_views": "shared_view",
    "shared_projects": "shared_project",
}
SNAPSHOT_KEY_ARITY = {
    "workspaces": 1,
    "bases": 1,
    "tables": 2,
    "fields": 3,
    "records": 3,
    "views": 3,
    "columns": 4,
    "filters": 4,
    "sorts": 4,
    "hooks": 3,
    "comments": 4,
    "documents": 2,
    "shared_views": 3,
    "shared_projects": 2,
}


def mutating_tool_names(tools: list[dict[str, Any]]) -> set[str]:
    """Tool names whose live metadata declares readOnlyHint=False."""
    names: set[str] = set()
    for tool in tools:
        name = str(tool.get("name") or "")
        annotations = tool.get("annotations") or {}
        if name and annotations.get("readOnlyHint") is False:
            names.add(name)
    return names


def id_shape_tag(value: Any) -> str:
    """Classify an observed backend identifier so guard detection is derived
    from live/backend ID shapes instead of a hardcoded prefix regex."""
    text = str(value).strip()
    if not text:
        return ""
    if text.isdigit():
        return "digits"
    if text.isalnum():
        if text.islower():
            return f"lower_alnum:{len(text)}"
        if text.isupper():
            return f"upper_alnum:{len(text)}"
        return f"alnum:{len(text)}"
    if re.fullmatch(r"[0-9a-fA-F-]{32,}", text):
        return f"uuid:{len(text)}"
    return ""


def parse_snapshot_ref(resource: str, key: Any) -> tuple[str, str, str] | None:
    """Parse a composite snapshot key into (kind, container, id)."""
    kind = SNAPSHOT_RESOURCE_KINDS.get(resource)
    arity = SNAPSHOT_KEY_ARITY.get(resource)
    if not kind or not arity:
        return None
    parts = str(key).split(":")
    if len(parts) != arity or any(part == "" for part in parts):
        return None
    if arity == 1:
        return (kind, "", parts[0])
    container = ":".join(parts[:-1])
    return (kind, container, parts[-1])


def _parse_json_payload(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return json.loads(stripped)
            except (ValueError, TypeError):
                return None
    return None


@dataclass
class ScenarioDef:
    domain: str
    name: str
    tools: tuple[str, ...]
    fn: Callable[["Scenario"], None]


def scenario(domain: str, name: str, tools: list[str] | tuple[str, ...]):
    def decorator(fn: Callable[["Scenario"], None]):
        REGISTRY.append(ScenarioDef(domain, name, tuple(tools), fn))
        return fn

    return decorator


@dataclass
class Result:
    domain: str
    scenario: str
    label: str
    tool: str
    status: str
    detail: str = ""
    elapsed: float = 0.0
    args: dict[str, Any] = field(default_factory=dict)


class Run:
    def __init__(self, clients: dict[str, AuditClient], adapter: Any,
                 domains: set[str] | None = None,
                 run_id: str | None = None):
        self.clients = clients
        self.adapter = adapter
        self.domains = domains
        self.run_id = run_id or uuid.uuid4().hex[:8]
        self._mutating_tools: set[str] | None = None
        self.results: list[Result] = []
        self.failures = 0
        self.skips = 0
        self.tools_called: set[str] = set()
        self.declared_tools: set[str] = set()
        self.skipped_tools: dict[str, str] = {}
        self.owned_refs: set[tuple[str, str, str]] = set()
        self.allowed_refs: set[tuple[str, str, str]] = set()
        self.forbidden_refs: set[tuple[str, str, str]] = set()
        self.id_shapes: dict[str, set[str]] = {}
        self.table_base: dict[str, str] = {}
        self.view_parent: dict[str, tuple[str, str]] = {}
        self.field_parent: dict[str, tuple[str, str]] = {}
        self.hook_parent: dict[str, tuple[str, str]] = {}
        self.comment_parent: dict[str, str] = {}
        self.doc_parent: dict[str, str] = {}
        self.column_parent: dict[str, tuple[str, str, str]] = {}
        self.link_fields: dict[str, str] = {}
        self.table_links: dict[str, dict[str, str]] = {}
        self.tenant_opted_out: bool = False
        self.warnings: list[str] = []
        self.tenant: dict[str, Any] = {}
        self.workspace_id: str = ""

    @property
    def client(self) -> AuditClient:
        return self.clients["primary"]

    def is_mutating_tool(self, tool: str) -> bool:
        if self._mutating_tools is None:
            try:
                self._mutating_tools = mutating_tool_names(self.client.tools())
            except Exception:
                self._mutating_tools = set()
        return tool in self._mutating_tools or tool.startswith(MUTATING_PREFIXES)

    def observe_shape(self, kind: str, value: Any) -> None:
        if kind == "filter" and str(value) == "root":
            return
        tag = id_shape_tag(value)
        if tag:
            self.id_shapes.setdefault(kind, set()).add(tag)

    def observe_shapes(self, resource_shapes: dict[str, Any]) -> None:
        for resource, shapes in (resource_shapes or {}).items():
            kind = SNAPSHOT_RESOURCE_KINDS.get(resource)
            if not kind:
                continue
            for shape in shapes or []:
                if shape:
                    self.id_shapes.setdefault(kind, set()).add(str(shape))

    def _register_parent(self, kind: str, container: str, rid: str) -> None:
        if not container or not rid:
            return
        if kind == "table":
            self.table_base[rid] = container
        elif kind in ("view", "field", "hook"):
            parts = container.split(":")
            if len(parts) == 2:
                pair = (parts[0], parts[1])
                if kind == "view":
                    self.view_parent[rid] = pair
                elif kind == "field":
                    self.field_parent[rid] = pair
                else:
                    self.hook_parent[rid] = pair
        elif kind == "comment":
            self.comment_parent[rid] = container
        elif kind == "document":
            self.doc_parent[rid] = container
        elif kind == "column":
            parts = container.split(":")
            if len(parts) == 3:
                self.column_parent[rid] = (parts[0], parts[1], parts[2])

    def _add_ref(self, target: set[tuple[str, str, str]], kind: str,
                 container: str, values: tuple[Any, ...]) -> str:
        first = ""
        for value in values:
            text = str(value).strip()
            if not text:
                continue
            if first == "":
                first = text
            target.add((kind, container, text))
            self.observe_shape(kind, text)
            self._register_parent(kind, container, text)
        return first

    def own_ref(self, kind: str, container: str, *values: Any) -> str:
        return self._add_ref(self.owned_refs, kind, container, values)

    def allow_ref(self, kind: str, container: str, *values: Any) -> None:
        self._add_ref(self.allowed_refs, kind, container, values)

    def forbid_ref(self, kind: str, container: str, *values: Any) -> None:
        self._add_ref(self.forbidden_refs, kind, container, values)

    def register_link_field(self, base_id: str, table_id: str, title: str,
                            related_table_id: str, field_id: str = "") -> None:
        table_container = f"{base_id}:{table_id}"
        related_container = f"{base_id}:{related_table_id}"
        if title:
            self.table_links.setdefault(table_container, {})[
                str(title)
            ] = related_container
        if field_id:
            self.link_fields[str(field_id)] = related_container
            self.table_links.setdefault(table_container, {})[
                str(field_id)
            ] = related_container

    @staticmethod
    def _link_field_related_table_id(field_obj: dict[str, Any]) -> str:
        containers: list[dict[str, Any]] = [field_obj]
        for key in ("options", "meta", "relation", "relation_options"):
            value = field_obj.get(key)
            if isinstance(value, dict):
                containers.append(value)
        for container in containers:
            for key in (
                "related_table_id", "relatedTableId", "related_model_id",
                "relatedModelId", "fk_related_model_id", "fkRelatedModelId",
                "related_table",
            ):
                value = container.get(key)
                if isinstance(value, (str, int)) and not isinstance(value, bool):
                    text = str(value).strip()
                    if text:
                        return text
        return ""

    def register_link_fields_from_table(self, base_id: str, table_id: str,
                                        table: dict[str, Any]) -> int:
        fields = table.get("fields") if isinstance(table, dict) else None
        count = 0
        for field_obj in fields or []:
            if not isinstance(field_obj, dict):
                continue
            related_table_id = self._link_field_related_table_id(field_obj)
            if not related_table_id:
                continue
            title = str(field_obj.get("title") or "").strip()
            field_id = str(field_obj.get("id") or "").strip()
            if not (title or field_id):
                continue
            self.register_link_field(
                base_id, table_id, title, related_table_id, field_id
            )
            count += 1
        return count

    def is_id_like(self, kind: str, value: Any) -> bool:
        text = str(value).strip()
        if not text:
            return False
        tag = id_shape_tag(text)
        if tag and tag in self.id_shapes.get(kind, set()):
            return True
        return any(
            ref[0] == kind and ref[2] == text
            for ref in (self.owned_refs | self.allowed_refs | self.forbidden_refs)
        )

    def id_like_kinds(self, value: Any) -> set[str]:
        text = str(value).strip()
        if not text:
            return set()
        tag = id_shape_tag(text)
        kinds = {
            kind for kind, shapes in self.id_shapes.items()
            if tag and tag in shapes
        }
        for kind, _container, rid in (
            self.owned_refs | self.allowed_refs | self.forbidden_refs
        ):
            if rid == text:
                kinds.add(kind)
        return kinds

    def record(self, domain: str, scenario_name: str, label: str,
               tool: str, status: str, detail: str = "", elapsed: float = 0.0,
               args: dict[str, Any] | None = None) -> None:
        self.results.append(Result(
            domain=domain, scenario=scenario_name, label=label, tool=tool,
            status=status, detail=detail, elapsed=elapsed, args=args or {},
        ))
        if status == "FAIL":
            self.failures += 1
        elif status == "SKIP":
            self.skips += 1

    def scenarios(self) -> list[ScenarioDef]:
        selected = [
            sc for sc in REGISTRY
            if self.domains is None or sc.domain in self.domains
        ]
        order: dict[str, int] = {}
        for index, sc in enumerate(REGISTRY):
            order.setdefault(sc.domain, index)
        selected.sort(key=lambda sc: (order.get(sc.domain, 0), sc.name))
        return selected

    def run(self) -> None:
        for definition in self.scenarios():
            self.declared_tools.update(definition.tools)
            scenario = Scenario(self, definition)
            try:
                with scenario:
                    definition.fn(scenario)
            except Exception as exc:
                self.record(
                    definition.domain, definition.name, "scenario aborted",
                    "", "FAIL",
                    f"{type(exc).__name__}: {exc}\n"
                    f"{traceback.format_exc(limit=4)}",
                )


class Scenario:
    def __init__(self, run: Run, definition: ScenarioDef):
        self.run = run
        self.definition = definition
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", f"{definition.domain}-{definition.name}")
        self.prefix = f"MCPAudit-{run.run_id}-{safe}"
        self.cleanups: list[tuple[str, dict[str, Any]]] = []
        self.cleanup_fns: list[Callable[[], Any]] = []
        self.failed = False

    def __enter__(self) -> "Scenario":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._run_cleanups()
        return False

    def _record(self, label: str, tool: str, status: str,
                detail: str = "", elapsed: float = 0.0,
                args: dict[str, Any] | None = None) -> None:
        if status == "FAIL":
            self.failed = True
        self.run.record(
            self.definition.domain, self.definition.name, label, tool,
            status, detail, elapsed, args,
        )

    def fixture(self, suffix: str = "") -> str:
        value = f"{self.prefix}-{suffix}" if suffix else self.prefix
        return value[:200]

    def own_ref(self, kind: str, container: str, *values: Any) -> str:
        return self.run.own_ref(kind, container, *values)

    def allow_ref(self, kind: str, container: str, *values: Any) -> None:
        self.run.allow_ref(kind, container, *values)

    def register_link_field(self, base_id: str, table_id: str, title: str,
                            related_table_id: str, field_id: str = "") -> None:
        self.run.register_link_field(
            base_id, table_id, title, related_table_id, field_id
        )

    def register_link_fields_from_table(self, base_id: str, table_id: str,
                                        table: dict[str, Any]) -> int:
        return self.run.register_link_fields_from_table(base_id, table_id, table)

    def cleanup(self, tool: str, args: dict[str, Any]) -> None:
        self.cleanups.append((tool, args))

    def cleanup_fn(self, fn: Callable[[], Any]) -> None:
        self.cleanup_fns.append(fn)

    def _run_cleanups(self) -> None:
        for fn in reversed(self.cleanup_fns):
            try:
                fn()
            except Exception as exc:
                self._record("cleanup failed", "", "FAIL", f"{type(exc).__name__}: {exc}")
        for tool, args in reversed(self.cleanups):
            try:
                call = self.run.client.call(tool, args)
                self.run.tools_called.add(tool)
                if call.is_error:
                    benign = any(
                        needle in call.error.lower()
                        for needle in (
                            "404", "not found", "not exist", "does not exist",
                            "already deleted", "already removed", "no such",
                            "not present",
                        )
                    )
                    if not benign:
                        self._record(f"cleanup {tool}", tool, "FAIL", call.error,
                                     call.elapsed, args)
                else:
                    self._record(f"cleanup {tool}", tool, "PASS", "", call.elapsed, args)
            except Exception as exc:
                self._record(f"cleanup {tool}", tool, "FAIL",
                             f"{type(exc).__name__}: {exc}", 0.0, args)

    @staticmethod
    def _is_target_key(key: str) -> bool:
        return (
            key in TARGET_KEY_KINDS
            or key in GENERIC_TARGET_KEYS
            or key.endswith("Id")
            or key.endswith("_id")
            or key.endswith("Ids")
            or key.endswith("_ids")
        )

    def _target_kind(self, key: str, tool: str) -> str | None:
        kind = TARGET_KEY_KINDS.get(key)
        if kind:
            return kind
        if key in GENERIC_TARGET_KEYS or self._is_target_key(key):
            lowered = tool.lower()
            if "filter" in lowered:
                return "filter"
            if "sort" in lowered:
                return "sort"
            if "comment" in lowered:
                return "comment"
            if "hook" in lowered:
                return "hook"
            if "document" in lowered:
                return "document"
            if "job" in lowered:
                return "job"
            return "unknown"
        return None

    def _context(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        explicit_project = str(
            args.get("projectId") or args.get("baseId") or ""
        ).strip()
        explicit_table = str(
            args.get("tableId") or args.get("table_id") or ""
        ).strip()
        view = str(args.get("viewId") or args.get("view_id") or "").strip()
        record = str(args.get("recordId") or "").strip()
        if explicit_table and not explicit_project:
            explicit_project = self.run.table_base.get(explicit_table, "")
        view_base, view_table = self.run.view_parent.get(view, ("", ""))
        project = explicit_project or view_base
        table = explicit_table or view_table
        link_field = str(args.get("linkFieldId") or "").strip()
        link_related = self.run.link_fields.get(link_field, "") if link_field else ""
        return {
            "tool": tool,
            "project": project,
            "explicit_project": explicit_project,
            "table": table,
            "explicit_table": explicit_table,
            "view": view,
            "view_base": view_base,
            "view_table": view_table,
            "record": record,
            "link_related": link_related,
        }

    def _resolve_container(self, kind: str, rid: str, ctx: dict[str, Any],
                           override: str | None = None) -> str | None:
        if override == UNRESOLVED_CONTAINER:
            return None
        if override is not None:
            return override
        project = ctx["project"]
        table = ctx["table"]
        view = ctx["view"]
        record = ctx["record"]
        if kind in ("project", "workspace", "user"):
            return ""
        if kind == "table":
            base = project or self.run.table_base.get(rid, "")
            return base if base else None
        if kind == "field":
            base, tbl = project, table
            if not (base and tbl):
                parent = self.run.field_parent.get(rid)
                if parent:
                    base, tbl = parent
            if not (base and tbl) and ctx["view_table"]:
                base, tbl = ctx["view_base"], ctx["view_table"]
            return f"{base}:{tbl}" if base and tbl else None
        if kind == "record":
            base, tbl = project, table
            if not (base and tbl) and ctx["link_related"]:
                return ctx["link_related"]
            return f"{base}:{tbl}" if base and tbl else None
        if kind == "view":
            parent = self.run.view_parent.get(rid)
            if parent:
                return f"{parent[0]}:{parent[1]}"
            base, tbl = project, table
            if not (base and tbl) and ctx["view_table"]:
                base, tbl = ctx["view_base"], ctx["view_table"]
            return f"{base}:{tbl}" if base and tbl else None
        if kind in ("filter", "sort"):
            base, tbl = ctx["view_base"], ctx["view_table"]
            if not (base and tbl):
                base, tbl = project, table
            return f"{base}:{tbl}:{view}" if base and tbl and view else None
        if kind == "column":
            parent = self.run.column_parent.get(rid)
            if parent:
                return ":".join(parent)
            base, tbl = ctx["view_base"], ctx["view_table"]
            if not (base and tbl):
                base, tbl = project, table
            return f"{base}:{tbl}:{view}" if base and tbl and view else None
        if kind == "hook":
            parent = self.run.hook_parent.get(rid)
            if parent:
                return f"{parent[0]}:{parent[1]}"
            base = project or self.run.table_base.get(table, "")
            return f"{base}:{table}" if base and table else None
        if kind == "comment":
            parent = self.run.comment_parent.get(rid)
            if parent:
                return parent
            base = project or self.run.table_base.get(table, "")
            return f"{base}:{table}:{record}" if base and table and record else None
        if kind == "document":
            parent = self.run.doc_parent.get(rid)
            if parent:
                return parent
            return project or None
        if kind == "shared_view":
            parent = self.run.view_parent.get(rid)
            if parent:
                return f"{parent[0]}:{parent[1]}"
            return None
        if kind == "shared_project":
            return project or None
        if kind == "job":
            return project or None
        return None

    def _collect_value_targets(self, value: Any, targets: list[tuple[str, str | None, str]],
                               *, kind: str, override: str | None = None) -> None:
        if isinstance(value, str):
            if value:
                targets.append((kind, override, value))
        elif isinstance(value, bool):
            return
        elif isinstance(value, (int, float)):
            targets.append((kind, override, str(value)))
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                self._collect_value_targets(item, targets, kind=kind, override=override)
        elif isinstance(value, dict):
            for key, item in value.items():
                if self._is_target_key(str(key)):
                    self._collect_value_targets(item, targets, kind=kind,
                                                override=override)

    def _collect_link_targets(self, value: Any,
                              targets: list[tuple[str, str | None, str]],
                              container: str) -> None:
        if isinstance(value, str):
            if value:
                targets.append(("record", container, value))
        elif isinstance(value, bool):
            return
        elif isinstance(value, (int, float)):
            targets.append(("record", container, str(value)))
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                self._collect_link_targets(item, targets, container)
        elif isinstance(value, dict):
            for key, item in value.items():
                if self._is_target_key(str(key)):
                    self._collect_value_targets(
                        item, targets, kind="record", override=container
                    )

    def _collect_json_targets(self, value: Any,
                              targets: list[tuple[str, str | None, str]],
                              *, ctx: dict[str, Any],
                              record_payload: bool = False,
                              record_container: str = "",
                              table_links: dict[str, str] | None = None) -> None:
        parsed = _parse_json_payload(value)
        if parsed is not None:
            self._collect_json_targets(
                parsed, targets, ctx=ctx, record_payload=record_payload,
                record_container=record_container, table_links=table_links,
            )
            return
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            text = str(value)
            for kind in sorted(self.run.id_like_kinds(text)):
                targets.append((kind, None, text))
            return
        if isinstance(value, str):
            if not value:
                return
            for kind in sorted(self.run.id_like_kinds(value)):
                targets.append((kind, None, value))
            return
        if isinstance(value, (list, tuple, set)):
            for item in value:
                self._collect_json_targets(
                    item, targets, ctx=ctx, record_payload=record_payload,
                    record_container=record_container, table_links=table_links,
                )
            return
        if isinstance(value, dict):
            for key, item in value.items():
                key_text = str(key)
                if record_payload:
                    link_container = ""
                    if table_links and key_text in table_links:
                        link_container = table_links[key_text]
                    elif key_text in self.run.link_fields:
                        link_container = self.run.link_fields[key_text]
                    if link_container:
                        self._collect_link_targets(item, targets, link_container)
                        continue
                kind = self._target_kind(key_text, ctx["tool"])
                if kind:
                    override = None
                    if key_text == "relatedRecordIds":
                        override = ctx["link_related"] or UNRESOLVED_CONTAINER
                    self._collect_value_targets(
                        item, targets, kind=kind, override=override
                    )
                    continue
                if not record_payload and key_text in NON_ID_VALUE_KEYS:
                    continue
                self._collect_json_targets(
                    item, targets, ctx=ctx, record_payload=record_payload,
                    record_container=record_container, table_links=table_links,
                )

    def _collect_targets(self, tool: str, args: dict[str, Any],
                         ctx: dict[str, Any]) -> list[tuple[str, str | None, str]]:
        targets: list[tuple[str, str | None, str]] = []
        record_container = (
            f"{ctx['project']}:{ctx['table']}"
            if ctx["project"] and ctx["table"] else ""
        )
        table_links = self.run.table_links.get(record_container, {})
        for key, value in args.items():
            key_text = str(key)
            kind = self._target_kind(key_text, tool)
            if kind:
                override = None
                if key_text == "relatedRecordIds":
                    override = ctx["link_related"] or UNRESOLVED_CONTAINER
                self._collect_value_targets(
                    value, targets, kind=kind, override=override
                )
            elif key_text.endswith("_json"):
                is_record_payload = (
                    key_text in RECORD_FIELD_PAYLOAD_KEYS
                    and tool in RECORD_PAYLOAD_TOOLS
                )
                self._collect_json_targets(
                    value, targets, ctx=ctx,
                    record_payload=is_record_payload,
                    record_container=record_container if is_record_payload else "",
                    table_links=table_links if is_record_payload else None,
                )
        return targets

    def _guard(self, tool: str, args: dict[str, Any]) -> None:
        if not self.run.is_mutating_tool(tool):
            return
        ctx = self._context(tool, args)
        for kind, override, target in self._collect_targets(tool, args, ctx):
            if not target:
                continue
            if kind == "unknown":
                raise AuditError(
                    f"{tool}: refusing to mutate unrecognised target {target!r}; "
                    f"its resource type is not mapped to an ownership container."
                )
            container = self._resolve_container(kind, target, ctx, override)
            if container is None:
                raise AuditError(
                    f"{tool}: refusing to mutate {kind} {target!r}; its parent "
                    f"container is unknown to this audit run."
                )
            ref = (kind, container, target)
            if ref in self.run.owned_refs or ref in self.run.allowed_refs:
                continue
            raise AuditError(
                f"{tool}: refusing to mutate {kind} {target!r} in "
                f"{container!r}; it was not created by this audit run and is "
                f"not allowlisted."
            )

    def _call_client(self, account: str) -> AuditClient:
        client = self.run.clients.get(account)
        if client is None:
            raise AuditError(f"no client for account {account!r}")
        return client

    def _register_metadata_links(self, tool: str, args: dict[str, Any],
                                 call: ToolCall) -> None:
        if tool not in ("get_table_by_id", "create_table"):
            return
        data = call.data if isinstance(call.data, dict) else {}
        base_id = str(args.get("projectId") or args.get("baseId") or "").strip()
        table_id = str(
            args.get("tableId") or args.get("table_id") or data.get("id") or ""
        ).strip()
        if base_id and table_id:
            self.register_link_fields_from_table(base_id, table_id, data)

    def call(self, label: str, tool: str, args: dict[str, Any] | None = None,
             required: bool = True, account: str = "primary") -> ToolCall:
        args = args or {}
        self._guard(tool, args)
        call = self._call_client(account).call(tool, args)
        self.run.tools_called.add(tool)
        if not call.is_error:
            self._register_metadata_links(tool, args, call)
        if call.is_error:
            if required:
                self._record(label, tool, "FAIL", call.error, call.elapsed, args)
                raise AuditError(f"{tool}: {call.error}")
            self._record(label, tool, "FAIL", call.error, call.elapsed, args)
        else:
            self._record(label, tool, "PASS", "", call.elapsed, args)
        return call

    def call_any(self, label: str, tool: str,
                 args: dict[str, Any] | None = None,
                 account: str = "primary") -> ToolCall:
        return self.call(label, tool, args, required=False, account=account)

    def expect_error(self, label: str, tool: str,
                     args: dict[str, Any] | None = None,
                     contains: tuple[str, ...] = ("404", "not found",
                                                  "does not exist", "bad request",
                                                  "400", "422", "must be", "Validation"),
                     account: str = "primary") -> ToolCall:
        args = args or {}
        self._guard(tool, args)
        call = self._call_client(account).call(tool, args)
        self.run.tools_called.add(tool)
        lowered = call.error.lower()
        needles = tuple(needle.lower() for needle in contains)
        ok = call.is_error and any(needle in lowered for needle in needles)
        self._record(
            label, tool, "PASS" if ok else "FAIL",
            "" if ok else f"expected error containing {contains}, got is_error={call.is_error} text={call.error[:500]}",
            call.elapsed, args,
        )
        return call

    def skip(self, label: str, tool: str, reason: str) -> None:
        if tool:
            self.run.skipped_tools[tool] = reason
        self._record(label, tool, "SKIP", reason)
