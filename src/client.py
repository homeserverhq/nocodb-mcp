import asyncio
import base64
import datetime as dt
import json
import os
import re
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx


class NocoDBError(Exception):
    """Raised when NocoDB returns an error response."""


# Common field sets for fixed-shape metadata resources.
COMMON_FIELDS: dict[str, set[str]] = {
    "workspace": {"id", "title", "org_id"},
    "base": {"id", "title", "fk_workspace_id", "workspace_id"},
    "table": {"id", "title", "base_id", "display_field_id"},
    "field": {"id", "title", "type"},
    "filter": {"id", "field_id", "operator", "value", "parent_id", "group_operator"},
    "sort": {"id", "field_id", "direction", "order_by", "enabled"},
    "view": {"id", "title", "type", "fk_model_id"},
    "view_column": {"id", "title", "fk_column_id", "show", "order"},
    "hook": {"id", "title", "operation", "active", "type", "fk_model_id"},
    "comment": {"id", "row_id", "created_by", "parent_comment_id", "fk_model_id"},
    "shared_view": {"id", "title", "view_id", "uuid", "fk_view_id"},
    "shared_base": {"uuid", "roles", "url"},
    "document": {"id", "title", "parent_id", "order", "version", "has_children"},
    "document_search": {"id", "title", "parent_id", "match", "snippet"},
    "job": {"id", "job", "status", "base_id", "fk_user_id"},
}


def _clean_params(params: Optional[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (params or {}).items():
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            out[key] = "true" if value else "false"
        elif isinstance(value, (dict, list)):
            out[key] = json.dumps(value)
        else:
            out[key] = value
    return out


def _filter_fields(data: Any, common_set: set[str]) -> Any:
    """Post-response filtering for fixed-shape resources."""
    if isinstance(data, list):
        return [_filter_fields(item, common_set) for item in data]
    if isinstance(data, dict):
        if isinstance(data.get("list"), list):
            result = dict(data)
            result["list"] = [_filter_fields(item, common_set) for item in data["list"]]
            return result
        if isinstance(data.get("records"), list):
            result = dict(data)
            result["records"] = [_filter_fields(item, common_set) for item in data["records"]]
            return result
        return {k: v for k, v in data.items() if k in common_set}
    return data


def _filter_filter_tree(data: Any) -> Any:
    """Keep the filter tree shape while reducing node metadata."""
    if isinstance(data, list):
        return [_filter_filter_tree(item) for item in data]
    if not isinstance(data, dict):
        return data
    if "filters" in data and isinstance(data["filters"], list):
        out = {k: data.get(k) for k in ("id", "group_operator", "parent_id") if k in data}
        out["filters"] = [_filter_filter_tree(item) for item in data["filters"]]
        return out
    common = COMMON_FIELDS["filter"]
    return {k: v for k, v in data.items() if k in common}


_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)


def _normalize_datetime(value: str) -> str:
    """Validate ISO 8601 datetime with explicit UTC offset and convert to UTC storage form.

    Non-datetime strings are left untouched so ordinary record text is not rejected.
    """
    if not isinstance(value, str):
        return value
    if _ISO_DATETIME_RE.match(value):
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        parsed = parsed.astimezone(dt.timezone.utc)
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", value):
        raise ValueError(
            f"Invalid datetime: {value}. Timezone offset is required. "
            "Must use format: 2026-06-22T15:00:00-04:00"
        )
    return value


def _normalize_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _normalize_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_payload(v) for v in value]
    if isinstance(value, str):
        return _normalize_datetime(value)
    return value


def _denormalize_datetime(value: str) -> str:
    # NocoDB uses "YYYY-MM-DD HH:MM:SS[.fff](+HH:MM|Z)" in JSON responses.
    m = re.match(
        r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(\.\d+)?(\+00:00|\+[0-2]\d:[0-5]\d|-[0-2]\d:[0-5]\d|Z)?$",
        value,
    )
    if not m:
        return value
    date_part, time_part, frac, offset = m.groups()
    frac = frac or ""
    if not offset or offset == "Z":
        offset = "+00:00"
    return f"{date_part}T{time_part}{frac}{offset}"


def _denormalize_response(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _denormalize_response(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_denormalize_response(v) for v in data]
    if isinstance(data, str):
        return _denormalize_datetime(data)
    return data


def _validate_origin(url: str, name: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{name} must be a valid http:// or https:// origin, got '{url}'")


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"


_URL_KEYS = {"url", "signedUrl", "shareUrl", "downloadUrl", "href", "link"}
_PATH_KEYS = {"path", "signedPath"}
_ANCHORED_PATH_PREFIXES = ("download/", "dltemp/")


def _is_attachment_object(data: dict[str, Any]) -> bool:
    keys = set(data)
    return bool(keys & {"path", "signedPath"}) and bool(
        keys & {"mimetype", "size", "signedUrl", "title"}
    )


def _rewrite_url_string(
    value: str,
    base_origin: str,
    public_url: str,
    key: str,
    *,
    record_fields: bool = False,
    attachment: bool = False,
) -> str:
    if record_fields and not attachment:
        return value
    if key not in _URL_KEYS and key not in _PATH_KEYS:
        return value
    if value == base_origin:
        return public_url
    if value.startswith(base_origin + "/"):
        return public_url + value[len(base_origin):]
    if value.startswith(_ANCHORED_PATH_PREFIXES):
        return public_url + "/" + value.lstrip("/")
    return value


def _rewrite_public_urls(
    data: Any,
    base_url: str,
    public_url: str,
    key: str = "",
    *,
    record_fields: bool = False,
    attachment: bool = False,
) -> Any:
    if isinstance(data, dict):
        is_attachment = _is_attachment_object(data)
        result: dict[str, Any] = {}
        for child_key, child_value in data.items():
            child_record_fields = record_fields or (
                str(child_key) == "fields"
                and isinstance(child_value, dict)
                and not is_attachment
            )
            result[child_key] = _rewrite_public_urls(
                child_value,
                base_url,
                public_url,
                str(child_key),
                record_fields=child_record_fields,
                attachment=is_attachment,
            )
        return result
    if isinstance(data, list):
        return [
            _rewrite_public_urls(
                item,
                base_url,
                public_url,
                key,
                record_fields=record_fields,
                attachment=attachment,
            )
            for item in data
        ]
    if isinstance(data, str):
        return _rewrite_url_string(
            data,
            _origin(base_url),
            public_url,
            key,
            record_fields=record_fields,
            attachment=attachment,
        )
    return data


# Record fields are table-defined; types excluded from the compact common view.
_COMPLEX_FIELD_TYPES = {
    "ID", "LongText", "Attachment", "JSON", "Links", "LinkToAnotherRecord",
    "Lookup", "Rollup", "Button", "Formula", "CreatedTime", "LastModifiedTime",
    "CreatedBy", "LastModifiedBy", "Barcode", "QrCode", "GeoData", "Geometry",
    "DateTime", "Time", "AutoNumber", "User",
}


def _pick_record_field_names(table: dict[str, Any]) -> set[str]:
    fields = table.get("fields") or []
    display_id = table.get("display_field_id")
    names: list[str] = []
    for f in fields:
        if f.get("id") == display_id and f.get("title"):
            names.append(f["title"])
            break
    for f in fields:
        title = f.get("title")
        if not title or title in names:
            continue
        if f.get("id") == display_id:
            continue
        if f.get("type") in _COMPLEX_FIELD_TYPES:
            continue
        if title in {"Id", "CreatedAt", "UpdatedAt", "CreatedBy", "LastModifiedBy"}:
            continue
        names.append(title)
        if len(names) >= 5:
            break
    return set(names)


def _filter_record(record: Any, fields: set[str]) -> Any:
    if not isinstance(record, dict):
        return record
    out: dict[str, Any] = {}
    if "id" in record:
        out["id"] = record["id"]
    if "id_fields" in record:
        out["id_fields"] = record["id_fields"]
    if isinstance(record.get("fields"), dict):
        out["fields"] = {k: v for k, v in record["fields"].items() if k in fields}
    return out


def _filter_record_response(data: Any, fields: set[str]) -> Any:
    if isinstance(data, list):
        return [_filter_record(item, fields) for item in data]
    if isinstance(data, dict):
        if isinstance(data.get("records"), list):
            result = dict(data)
            result["records"] = [_filter_record(r, fields) for r in data["records"]]
            return result
        if "fields" in data or "id" in data:
            return _filter_record(data, fields)
    return data


class NocoDBClient:
    """Client for the NocoDB CE API with per-request bearer token passthrough."""

    def __init__(self, base_url: Optional[str] = None, public_url: Optional[str] = None):
        base = (base_url or os.getenv("NOCODB_BASE_URL", "")).strip().rstrip("/")
        if not base:
            raise ValueError(
                "NocoDB URL required. Set NOCODB_BASE_URL env var or pass base_url."
            )
        public = (public_url or os.getenv("NOCODB_PUBLIC_URL", "")).strip().rstrip("/") or base
        _validate_origin(base, "NOCODB_BASE_URL")
        _validate_origin(public, "NOCODB_PUBLIC_URL")
        self.base_url = base
        self.public_url = public

    def _finalize(self, data: Any) -> Any:
        """Normalize timestamps and rewrite client-facing URLs to the public origin."""
        return _rewrite_public_urls(
            _denormalize_response(data), self.base_url, self.public_url
        )

    def _get_headers(self, api_key: Optional[str] = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    async def request(
        self,
        method: str,
        path: str,
        api_key: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._get_headers(api_key)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 400:
                message = response.text[:2000]
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        if body.get("error"):
                            message = f"{body.get('error')}: {body.get('message', '')}".strip()
                            if body.get("errors"):
                                message += " " + json.dumps(body["errors"])
                        elif body.get("msg"):
                            message = str(body["msg"])
                            if body.get("errors"):
                                message += " " + json.dumps(body["errors"])
                except Exception:
                    pass
                raise NocoDBError(f"NocoDB API {response.status_code}: {message}")
            if response.status_code == 204 or not response.content:
                return {}
            if response.headers.get("content-type", "").startswith("application/json"):
                return response.json()
            return {"text": response.text}

    async def request_bytes(
        self,
        method: str,
        path: str,
        api_key: Optional[str] = None,
        **kwargs: Any,
    ) -> tuple[bytes, str, dict[str, str]]:
        url = f"{self.base_url}{path}"
        headers = self._get_headers(api_key)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 400:
                raise NocoDBError(f"NocoDB API {response.status_code}: {response.text[:2000]}")
            return response.content, response.headers.get("content-type", "application/octet-stream"), dict(response.headers)

    async def get(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("GET", path, api_key, **kwargs)

    async def post(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("POST", path, api_key, **kwargs)

    async def patch(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("PATCH", path, api_key, **kwargs)

    async def put(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("PUT", path, api_key, **kwargs)

    async def delete(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, api_key, **kwargs)

    # ------------------------------------------------------------------
    # System / workspaces
    # ------------------------------------------------------------------
    async def resolve_workspace_id(self, workspaceId: Optional[str], api_key: Optional[str] = None) -> str:
        if workspaceId:
            return workspaceId
        data = await self.get("/api/v3/meta/workspaces", api_key)
        workspaces = data.get("list", []) if isinstance(data, dict) else []
        if not workspaces:
            raise NocoDBError("No NocoDB workspace is available for this user")
        first = workspaces[0]
        if not isinstance(first, dict) or not first.get("id"):
            raise NocoDBError("NocoDB returned a workspace without an id")
        return str(first["id"])

    async def check_server_status(self, api_key: Optional[str] = None) -> Any:
        data = await self.get("/api/v1/health", api_key)
        return self._finalize(data)

    async def list_all_workspaces(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get("/api/v3/meta/workspaces", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["workspace"])
        return self._finalize(data)

    # ------------------------------------------------------------------
    # Bases (CE v2 endpoints support description + meta icon color)
    # ------------------------------------------------------------------
    async def list_all_bases(self, workspaceId: Optional[str] = None, api_key: Optional[str] = None, include_all_fields: bool = False, limit: int = 0, offset: int = 0) -> Any:
        workspaceId = await self.resolve_workspace_id(workspaceId, api_key)
        params = {}
        if limit:
            params["limit"] = limit
        if offset:
            params["offset"] = offset
        data = await self.get(f"/api/v2/meta/workspaces/{workspaceId}/bases", api_key, params=params or None)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["base"])
        return self._finalize(data)

    async def get_base_by_id(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/bases/{baseId}", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["base"])
        return self._finalize(data)

    async def create_base(self, workspaceId: Optional[str], title: str, description: str, iconColor: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        workspaceId = await self.resolve_workspace_id(workspaceId, api_key)
        payload = {"title": title, "description": description, "meta": {"icon_color": iconColor}, "fk_workspace_id": workspaceId}
        data = await self.post("/api/v2/meta/bases", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["base"])
        return self._finalize(data)

    async def update_base(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("title"):
            payload["title"] = fields["title"]
        if fields.get("description"):
            payload["description"] = fields["description"]
        if fields.get("iconColor"):
            payload["meta"] = {"icon_color": fields["iconColor"]}
        await self.patch(f"/api/v2/meta/bases/{baseId}", api_key, json=payload)
        data = await self.get(f"/api/v2/meta/bases/{baseId}", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["base"])
        return self._finalize(data)

    async def delete_base_by_id(self, baseId: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/api/v2/meta/bases/{baseId}", api_key)

    # ------------------------------------------------------------------
    # Tables (CE v3)
    # ------------------------------------------------------------------
    async def list_all_tables(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False, includeM2M: bool = False) -> Any:
        params = {"includeM2M": includeM2M} if includeM2M else None
        data = await self.get(f"/api/v3/meta/bases/{baseId}/tables", api_key, params=params)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["table"])
        return self._finalize(data)

    async def get_table_by_id(self, baseId: str, tableId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v3/meta/bases/{baseId}/tables/{tableId}", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["table"])
        return self._finalize(data)

    async def _get_table_raw(self, baseId: str, tableId: str, api_key: Optional[str] = None) -> dict[str, Any]:
        return await self.get(f"/api/v3/meta/bases/{baseId}/tables/{tableId}", api_key)

    async def create_table(self, baseId: str, title: str, description: str, icon: str, fields_json: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        payload: dict[str, Any] = {"title": title, "description": description, "meta": {"icon": icon}}
        if fields_json:
            parsed = json.loads(fields_json)
            if not isinstance(parsed, list):
                raise ValueError("fields_json must be a JSON array of field objects")
            payload["fields"] = parsed
        data = await self.post(f"/api/v3/meta/bases/{baseId}/tables", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["table"])
        return self._finalize(data)

    async def update_table(self, baseId: str, tableId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        for key in ("title", "description", "display_field_id"):
            if fields.get(key):
                payload[key] = fields[key]
        if fields.get("icon"):
            payload["meta"] = {"icon": fields["icon"]}
        data = await self.patch(f"/api/v3/meta/bases/{baseId}/tables/{tableId}", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["table"])
        return self._finalize(data)

    async def delete_table_by_id(self, baseId: str, tableId: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/api/v3/meta/bases/{baseId}/tables/{tableId}", api_key)

    # ------------------------------------------------------------------
    # Fields (CE v3)
    # ------------------------------------------------------------------
    async def create_field(self, baseId: str, tableId: str, title: str, type: str, description: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {"title": title, "type": type, "description": description}
        if fields.get("default_value"):
            payload["default_value"] = fields["default_value"]
        if fields.get("unique") is not None:
            payload["unique"] = fields["unique"]
        if fields.get("options_json"):
            parsed = json.loads(fields["options_json"])
            if not isinstance(parsed, dict):
                raise ValueError("options_json must be a JSON object")
            payload["options"] = parsed
        payload = _normalize_payload(payload)
        data = await self.post(f"/api/v3/meta/bases/{baseId}/tables/{tableId}/fields", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["field"])
        return self._finalize(data)

    async def get_field_by_id(self, baseId: str, fieldId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v3/meta/bases/{baseId}/fields/{fieldId}", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["field"])
        return self._finalize(data)

    async def update_field(self, baseId: str, fieldId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("title"):
            payload["title"] = fields["title"]
        if fields.get("description"):
            payload["description"] = fields["description"]
        if fields.get("default_value"):
            payload["default_value"] = fields["default_value"]
        if fields.get("unique") is not None:
            payload["unique"] = fields["unique"]
        if fields.get("options_json"):
            parsed = json.loads(fields["options_json"])
            if not isinstance(parsed, dict):
                raise ValueError("options_json must be a JSON object")
            payload["options"] = parsed
        data = await self.patch(f"/api/v3/meta/bases/{baseId}/fields/{fieldId}", api_key, json=_normalize_payload(payload))
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["field"])
        return self._finalize(data)

    async def delete_field_by_id(self, baseId: str, fieldId: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/api/v3/meta/bases/{baseId}/fields/{fieldId}", api_key)

    async def add_field_options(self, baseId: str, fieldId: str, choices_json: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        choices = json.loads(choices_json)
        if not isinstance(choices, list):
            raise ValueError("choices_json must be a JSON array")
        data = await self.post(f"/api/v3/meta/bases/{baseId}/fields/{fieldId}/options", api_key, json={"choices": choices})
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["field"])
        return self._finalize(data)

    async def remove_field_options(self, baseId: str, fieldId: str, choices_json: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        choices = json.loads(choices_json)
        if not isinstance(choices, list):
            raise ValueError("choices_json must be a JSON array")
        data = await self.delete(f"/api/v3/meta/bases/{baseId}/fields/{fieldId}/options", api_key, json={"choices": choices})
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["field"])
        return self._finalize(data)

    # ------------------------------------------------------------------
    # Filters (CE v3)
    # ------------------------------------------------------------------
    async def list_all_filters(self, baseId: str, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v3/meta/bases/{baseId}/views/{viewId}/filters", api_key)
        if isinstance(data, dict) and "list" in data:
            data = data["list"]
        if not include_all_fields:
            data = _filter_filter_tree(data)
        return self._finalize(data)

    async def create_filter(self, baseId: str, viewId: str, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"/api/v3/meta/bases/{baseId}/views/{viewId}/filters", api_key, json=payload)
        if not include_all_fields:
            data = _filter_filter_tree(data)
        return self._finalize(data)

    async def replace_filters(self, baseId: str, viewId: str, filter_obj: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.put(f"/api/v3/meta/bases/{baseId}/views/{viewId}/filters", api_key, json=filter_obj)
        if not include_all_fields:
            data = _filter_filter_tree(data)
        return self._finalize(data)

    async def update_filter(self, baseId: str, viewId: str, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        tree = await self.get(f"/api/v3/meta/bases/{baseId}/views/{viewId}/filters", api_key)
        if isinstance(tree, dict) and "list" in tree:
            tree = tree["list"]
        filter_id = str(payload.get("id"))

        def find(node: Any) -> Optional[dict[str, Any]]:
            if isinstance(node, dict):
                if str(node.get("id")) == filter_id:
                    return node
                for child in node.get("filters", []) if isinstance(node.get("filters"), list) else []:
                    found = find(child)
                    if found:
                        return found
            return None

        node = find(tree)
        if node is None:
            raise NocoDBError(f"Filter '{filter_id}' not found")
        if "filters" in node:
            merged: dict[str, Any] = {
                "id": filter_id,
                "group_operator": payload.get("group_operator") or node.get("group_operator"),
                "filters": payload.get("filters", node.get("filters", [])),
            }
            if payload.get("parent_id") or node.get("parent_id"):
                merged["parent_id"] = payload.get("parent_id") or node.get("parent_id")
        else:
            merged = {"id": filter_id}
            for key in ("field_id", "operator", "sub_operator", "value", "parent_id", "timezone"):
                if key in payload:
                    merged[key] = payload[key]
                elif key in node:
                    merged[key] = node[key]
        data = await self.patch(f"/api/v3/meta/bases/{baseId}/views/{viewId}/filters", api_key, json=merged)
        if not include_all_fields:
            data = _filter_filter_tree(data)
        return self._finalize(data)

    async def delete_filter_by_id(self, baseId: str, viewId: str, filterId: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/api/v3/meta/bases/{baseId}/views/{viewId}/filters", api_key, json={"id": filterId})

    # ------------------------------------------------------------------
    # Sorts (CE v3)
    # ------------------------------------------------------------------
    async def list_all_sorts(self, baseId: str, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v3/meta/bases/{baseId}/views/{viewId}/sorts", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["sort"])
        return self._finalize(data)

    async def create_sort(self, baseId: str, viewId: str, field_id: str, api_key: Optional[str] = None, include_all_fields: bool = False, direction: str = "asc", order_by: str = "alphabetical") -> Any:
        payload = {"field_id": field_id, "direction": direction, "order_by": order_by}
        data = await self.post(f"/api/v3/meta/bases/{baseId}/views/{viewId}/sorts", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["sort"])
        return self._finalize(data)

    async def update_sort(self, baseId: str, viewId: str, sortId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {"id": sortId}
        for key in ("field_id", "direction", "order_by"):
            if fields.get(key):
                payload[key] = fields[key]
        if fields.get("enabled") is not None:
            payload["enabled"] = fields["enabled"]
        data = await self.patch(f"/api/v3/meta/bases/{baseId}/views/{viewId}/sorts", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["sort"])
        return self._finalize(data)

    async def delete_sort_by_id(self, baseId: str, viewId: str, sortId: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/api/v3/meta/bases/{baseId}/views/{viewId}/sorts", api_key, json={"id": sortId})

    # ------------------------------------------------------------------
    # Records (CE v3)
    # ------------------------------------------------------------------
    async def list_all_records(self, baseId: str, tableId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **query: Any) -> Any:
        data = await self.get(f"/api/v3/data/{baseId}/{tableId}/records", api_key, params=_clean_params(query) or None)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    async def get_record_by_id(self, baseId: str, tableId: str, recordId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **query: Any) -> Any:
        data = await self.get(f"/api/v3/data/{baseId}/{tableId}/records/{recordId}", api_key, params=_clean_params(query) or None)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    async def create_record(self, baseId: str, tableId: str, fields_json: str, api_key: Optional[str] = None, include_all_fields: bool = False, **query: Any) -> Any:
        fields = json.loads(fields_json)
        if not isinstance(fields, dict):
            raise ValueError("fields_json must be a JSON object")
        payload = _normalize_payload({"fields": fields})
        data = await self.post(f"/api/v3/data/{baseId}/{tableId}/records", api_key, json=payload, params=_clean_params(query) or None)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    async def update_record(self, baseId: str, tableId: str, recordId: str, fields_json: str, api_key: Optional[str] = None, include_all_fields: bool = False, expected_json: str = "", **query: Any) -> Any:
        fields = json.loads(fields_json)
        if not isinstance(fields, dict):
            raise ValueError("fields_json must be a JSON object")
        payload: dict[str, Any] = {"id": recordId, "fields": fields}
        if expected_json:
            expected = json.loads(expected_json)
            if not isinstance(expected, dict):
                raise ValueError("expected_json must be a JSON object")
            payload["expected"] = expected
        payload = _normalize_payload(payload)
        data = await self.patch(f"/api/v3/data/{baseId}/{tableId}/records", api_key, json=payload, params=_clean_params(query) or None)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    async def delete_record_by_id(self, baseId: str, tableId: str, recordId: str, api_key: Optional[str] = None, **query: Any) -> Any:
        data = await self.delete(f"/api/v3/data/{baseId}/{tableId}/records", api_key, json={"id": recordId}, params=_clean_params(query) or None)
        return self._finalize(data)

    async def upsert_records(self, baseId: str, tableId: str, fieldsToMergeOn: list[str], records_json: list[str], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        records = []
        for item in records_json:
            parsed = json.loads(item)
            if not isinstance(parsed, dict):
                raise ValueError("Each records_json item must be a JSON object of field values")
            records.append({"fields": parsed})
        payload = _normalize_payload({"fieldsToMergeOn": fieldsToMergeOn, "records": records})
        data = await self.post(f"/api/v3/data/{baseId}/{tableId}/records/upsert", api_key, json=payload)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    async def count_records(self, baseId: str, tableId: str, api_key: Optional[str] = None, **query: Any) -> Any:
        data = await self.get(f"/api/v3/data/{baseId}/{tableId}/count", api_key, params=_clean_params(query) or None)
        return self._finalize(data)

    async def list_all_linked_records(self, baseId: str, tableId: str, linkFieldId: str, recordId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **query: Any) -> Any:
        data = await self.get(f"/api/v3/data/{baseId}/{tableId}/links/{linkFieldId}/{recordId}", api_key, params=_clean_params(query) or None)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    async def link_records(self, baseId: str, tableId: str, linkFieldId: str, recordId: str, relatedRecordIds: list[str], api_key: Optional[str] = None, include_all_fields: bool = False, **query: Any) -> Any:
        body = [{"id": x} for x in relatedRecordIds]
        data = await self.post(f"/api/v3/data/{baseId}/{tableId}/links/{linkFieldId}/{recordId}", api_key, json=body, params=_clean_params(query) or None)
        return self._finalize(data)

    async def unlink_records(self, baseId: str, tableId: str, linkFieldId: str, recordId: str, relatedRecordIds: list[str], api_key: Optional[str] = None, **query: Any) -> Any:
        body = [{"id": x} for x in relatedRecordIds]
        data = await self.delete(f"/api/v3/data/{baseId}/{tableId}/links/{linkFieldId}/{recordId}", api_key, json=body, params=_clean_params(query) or None)
        return self._finalize(data)

    async def upload_attachment(self, baseId: str, tableId: str, recordId: str, fieldId: str, filename: str, contentType: str, fileBase64: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        payload = {"filename": filename, "contentType": contentType, "file": fileBase64}
        data = await self.post(f"/api/v3/data/{baseId}/{tableId}/records/{recordId}/fields/{fieldId}/upload", api_key, json=payload)
        if not include_all_fields:
            table = await self._get_table_raw(baseId, tableId, api_key)
            data = _filter_record_response(data, _pick_record_field_names(table))
        return self._finalize(data)

    # ------------------------------------------------------------------
    # CE v2 Views
    # ------------------------------------------------------------------
    async def list_all_views(self, tableId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/tables/{tableId}/views", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["view"])
        return self._finalize(data)

    async def get_view_by_id(self, tableId: str, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/tables/{tableId}/views", api_key)
        views = data.get("list", []) if isinstance(data, dict) else []
        found = next((v for v in views if str(v.get("id")) == str(viewId)), None)
        if not found:
            raise NocoDBError(f"View '{viewId}' not found")
        if not include_all_fields:
            found = _filter_fields(found, COMMON_FIELDS["view"])
        return self._finalize(found)

    async def create_view(self, tableId: str, title: str, type: str, description: str = "", api_key: Optional[str] = None, include_all_fields: bool = False, **options: Any) -> Any:
        endpoint = {"grid": "grids", "gallery": "galleries", "form": "forms", "kanban": "kanbans", "map": "maps", "calendar": "calendars"}.get(type.lower())
        if not endpoint:
            raise ValueError("view type must be one of: grid, gallery, form, kanban, map, calendar")
        payload: dict[str, Any] = {"title": title}
        if description:
            payload["description"] = description
        for key, value in options.items():
            if value is not None and value != "":
                payload[key] = value
        data = await self.post(f"/api/v2/meta/tables/{tableId}/{endpoint}", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["view"])
        return self._finalize(data)

    async def update_view(self, viewId: str, viewType: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("title"):
            payload["title"] = fields["title"]
        if fields.get("description"):
            payload["description"] = fields["description"]
        if fields.get("lock_type"):
            payload["lock_type"] = fields["lock_type"]
        if fields.get("order") is not None:
            payload["order"] = fields["order"]
        if fields.get("show_system_fields") is not None:
            payload["show_system_fields"] = fields["show_system_fields"]
        if fields.get("options_json"):
            opts = json.loads(fields["options_json"])
            if not isinstance(opts, dict):
                raise ValueError("options_json must be a JSON object")
            payload.update(opts)
        data = await self.patch(f"/api/v2/meta/views/{viewId}", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["view"])
        return self._finalize(data)

    async def delete_view_by_id(self, viewId: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/api/v2/meta/views/{viewId}", api_key)

    async def list_view_columns(self, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/views/{viewId}/columns", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["view_column"])
        return self._finalize(data)

    async def add_view_column(self, viewId: str, fk_column_id: str, api_key: Optional[str] = None, include_all_fields: bool = False, show: bool = True, order: int = 0) -> Any:
        data = await self.post(f"/api/v2/meta/views/{viewId}/columns", api_key, json={"fk_column_id": fk_column_id, "show": show, "order": order})
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["view_column"])
        return self._finalize(data)

    async def update_view_column(self, viewId: str, columnId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        for key in ("show", "order", "width", "group_by", "group_by_order", "group_by_sort", "group_by_enabled", "help", "label", "description"):
            if fields.get(key) is not None and fields.get(key) != "":
                payload[key] = fields[key]
        data = await self.patch(f"/api/v2/meta/views/{viewId}/columns/{columnId}", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["view_column"])
        return self._finalize(data)

    async def show_all_view_columns(self, viewId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.post(f"/api/v2/meta/views/{viewId}/show-all", api_key, json={}))

    async def hide_all_view_columns(self, viewId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.post(f"/api/v2/meta/views/{viewId}/hide-all", api_key, json={}))

    # ------------------------------------------------------------------
    # Row colors (CE v1)
    # ------------------------------------------------------------------
    async def get_view_row_color(self, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v1/db/meta/views/{viewId}/row-color", api_key)
        return self._finalize(data)

    async def delete_view_row_color(self, viewId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.delete(f"/api/v1/db/meta/views/{viewId}/row-color", api_key))

    async def set_view_row_color_select(self, viewId: str, fk_column_id: str, is_set_as_background: bool, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.post(f"/api/v1/db/meta/views/{viewId}/row-color-select", api_key, json={"fk_column_id": fk_column_id, "is_set_as_background": is_set_as_background}))

    async def create_view_row_color_condition(self, viewId: str, color: str, is_set_as_background: bool, nc_order: int, filter_json: str, api_key: Optional[str] = None, **fields: Any) -> Any:
        payload: dict[str, Any] = {"color": color, "is_set_as_background": is_set_as_background, "nc_order": nc_order, "filter": json.loads(filter_json)}
        for key in ("type", "fk_target_column_id"):
            if fields.get(key):
                payload[key] = fields[key]
        return self._finalize(await self.post(f"/api/v1/db/meta/views/{viewId}/row-color-conditions", api_key, json=payload))

    async def update_view_row_color_condition(self, viewId: str, conditionId: str, color: str, is_set_as_background: bool, nc_order: int, api_key: Optional[str] = None, **fields: Any) -> Any:
        payload: dict[str, Any] = {"color": color, "is_set_as_background": is_set_as_background, "nc_order": nc_order}
        for key in ("type", "fk_target_column_id"):
            if fields.get(key):
                payload[key] = fields[key]
        return self._finalize(await self.patch(f"/api/v1/db/meta/views/{viewId}/row-color-conditions/{conditionId}", api_key, json=payload))

    async def delete_view_row_color_condition(self, viewId: str, conditionId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.delete(f"/api/v1/db/meta/views/{viewId}/row-color-conditions/{conditionId}", api_key))

    # ------------------------------------------------------------------
    # Shared views/base links (CE v2)
    # ------------------------------------------------------------------
    async def list_shared_views(self, tableId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/tables/{tableId}/share", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["shared_view"])
        return self._finalize(data)

    async def create_shared_view(self, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("password"):
            payload["password"] = fields["password"]
        if fields.get("custom_url_path"):
            payload["custom_url_path"] = fields["custom_url_path"]
        data = await self.post(f"/api/v2/meta/views/{viewId}/share", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["shared_view"])
        return self._finalize(data)

    async def update_shared_view(self, viewId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("password"):
            payload["password"] = fields["password"]
        if fields.get("custom_url_path"):
            payload["custom_url_path"] = fields["custom_url_path"]
        if fields.get("meta_json"):
            payload["meta"] = json.loads(fields["meta_json"])
        data = await self.patch(f"/api/v2/meta/views/{viewId}/share", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["shared_view"])
        return self._finalize(data)

    async def delete_shared_view(self, viewId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.delete(f"/api/v2/meta/views/{viewId}/share", api_key))

    async def get_shared_base(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/bases/{baseId}/shared", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["shared_base"])
        return self._finalize(data)

    async def create_shared_base(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("roles"):
            payload["roles"] = fields["roles"]
        data = await self.post(f"/api/v2/meta/bases/{baseId}/shared", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["shared_base"])
        return self._finalize(data)

    async def update_shared_base(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {}
        if fields.get("roles"):
            payload["roles"] = fields["roles"]
        if fields.get("custom_url_path"):
            payload["custom_url_path"] = fields["custom_url_path"]
        data = await self.patch(f"/api/v2/meta/bases/{baseId}/shared", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["shared_base"])
        return self._finalize(data)

    async def delete_shared_base(self, baseId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.delete(f"/api/v2/meta/bases/{baseId}/shared", api_key))

    # ------------------------------------------------------------------
    # Hooks (CE v2, v3 hook payload shape)
    # ------------------------------------------------------------------
    async def list_all_hooks(self, tableId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/tables/{tableId}/hooks", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["hook"])
        return self._finalize(data)

    async def get_hook_by_id(self, tableId: str, hookId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"/api/v2/meta/tables/{tableId}/hooks", api_key)
        hooks = data.get("list", []) if isinstance(data, dict) else []
        found = next((h for h in hooks if str(h.get("id")) == str(hookId)), None)
        if not found:
            raise NocoDBError(f"Hook '{hookId}' not found")
        if not include_all_fields:
            found = _filter_fields(found, COMMON_FIELDS["hook"])
        return self._finalize(found)

    async def create_hook(self, tableId: str, title: str, description: str, operation: str, type: str, notification_json: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        notification = json.loads(notification_json)
        if not isinstance(notification, dict):
            raise ValueError("notification_json must be a JSON object")
        payload: dict[str, Any] = {"title": title, "description": description, "operation": [operation], "type": type, "notification": notification, "version": "v3"}
        if fields.get("active") is not None:
            payload["active"] = fields["active"]
        if fields.get("event"):
            payload["event"] = fields["event"]
        if fields.get("trigger_field") is not None:
            payload["trigger_field"] = fields["trigger_field"]
        data = await self.post(f"/api/v2/meta/tables/{tableId}/hooks", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["hook"])
        return self._finalize(data)

    async def update_hook(self, tableId: str, hookId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        listing = await self.get(f"/api/v2/meta/tables/{tableId}/hooks", api_key)
        hooks = listing.get("list", []) if isinstance(listing, dict) else []
        existing = next((h for h in hooks if str(h.get("id")) == str(hookId)), None)
        if not existing:
            raise NocoDBError(f"Hook '{hookId}' not found")
        ops = existing.get("operation")
        if isinstance(ops, str):
            ops = [ops]
        payload: dict[str, Any] = {
            "version": "v3",
            "title": fields.get("title") or existing.get("title") or "",
            "description": fields.get("description") if fields.get("description") else (existing.get("description") or ""),
            "operation": [fields["operation"]] if fields.get("operation") else (ops or []),
            "type": fields.get("type") or existing.get("type") or "url",
            "event": fields.get("event") or existing.get("event") or "after",
            "active": fields.get("active") if fields.get("active") is not None else existing.get("active"),
            "trigger_field": bool(existing.get("trigger_field") or False),
        }
        if fields.get("notification_json"):
            payload["notification"] = json.loads(fields["notification_json"])
        else:
            payload["notification"] = existing.get("notification")
        data = await self.patch(f"/api/v2/meta/hooks/{hookId}", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["hook"])
        return self._finalize(data)

    async def delete_hook_by_id(self, hookId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.delete(f"/api/v2/meta/hooks/{hookId}", api_key))

    # ------------------------------------------------------------------
    # Comments (CE v2)
    # ------------------------------------------------------------------
    async def list_all_comments(self, tableId: str, recordId: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get("/api/v2/meta/comments", api_key, params={"fk_model_id": tableId, "row_id": recordId})
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["comment"])
        return self._finalize(data)

    async def create_comment(self, tableId: str, recordId: str, comment: str, api_key: Optional[str] = None, include_all_fields: bool = False, **fields: Any) -> Any:
        payload: dict[str, Any] = {"fk_model_id": tableId, "row_id": recordId, "comment": comment}
        for key in ("parent_comment_id", "fk_column_id"):
            if fields.get(key):
                payload[key] = fields[key]
        data = await self.post("/api/v2/meta/comments", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["comment"])
        return self._finalize(data)

    async def update_comment(self, commentId: str, tableId: str, comment: str, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.patch(f"/api/v2/meta/comment/{commentId}", api_key, json={"fk_model_id": tableId, "comment": comment})
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["comment"])
        return self._finalize(data)

    async def delete_comment_by_id(self, commentId: str, api_key: Optional[str] = None) -> Any:
        return self._finalize(await self.delete(f"/api/v2/meta/comment/{commentId}", api_key))

    async def count_comments(self, tableId: str, api_key: Optional[str] = None, ids: Optional[list[str]] = None) -> Any:
        params: dict[str, Any] = {"fk_model_id": tableId}
        if ids:
            params["ids"] = ids
        data = await self.get("/api/v2/meta/comments/count", api_key, params=params)
        return self._finalize(data)

    # ------------------------------------------------------------------
    # Attachment download (CE v2)
    # ------------------------------------------------------------------
    async def get_attachment_download_url(self, tableId: str, fieldId: str, recordId: str, urlOrPath: str, api_key: Optional[str] = None) -> Any:
        # The CE v2 endpoint resolves an attachment object to a signed URL or path.
        # Accept either the raw backend path or an already-public URL from a prior response.
        backend_path = urlOrPath
        for prefix in (self.public_url, self.base_url):
            if prefix and backend_path.startswith(prefix + "/"):
                backend_path = backend_path[len(prefix) + 1:]
                break
        data = await self.get(
            f"/api/v2/downloadAttachment/{tableId}/{fieldId}/{recordId}",
            api_key,
            params={"urlOrPath": backend_path},
        )
        return self._finalize(data)

    # ------------------------------------------------------------------
    # Documents (CE core Documents via internal UI operations API)
    # ------------------------------------------------------------------
    async def _internal_get_documents(self, workspaceId: Optional[str], projectId: str, operation: str, api_key: Optional[str] = None, **params: Any) -> Any:
        resolved_workspace = await self.resolve_workspace_id(workspaceId, api_key)
        query = {"operation": operation}
        query.update(params)
        data = await self.get(
            f"/api/v2/internal/{resolved_workspace}/{projectId}",
            api_key,
            params=_clean_params(query) or {"operation": operation},
        )
        return data

    async def _internal_post_documents(self, workspaceId: Optional[str], projectId: str, operation: str, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        resolved_workspace = await self.resolve_workspace_id(workspaceId, api_key)
        return await self.post(
            f"/api/v2/internal/{resolved_workspace}/{projectId}",
            api_key,
            params={"operation": operation},
            json=payload,
        )

    async def list_all_documents(self, projectId: str, workspaceId: Optional[str] = None, include_all_fields: bool = False, parentId: str = "", api_key: Optional[str] = None) -> Any:
        if parentId:
            parent_value = "null" if parentId.lower() == "root" else parentId
            data = await self._internal_get_documents(workspaceId, projectId, "documentList", api_key, parent_id=parent_value)
        else:
            data = await self._internal_get_documents(workspaceId, projectId, "documentListAll", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document"])
        return self._finalize(data)

    async def get_document_by_id(self, projectId: str, docId: str, workspaceId: Optional[str] = None, include_all_fields: bool = False, api_key: Optional[str] = None) -> Any:
        data = await self._internal_get_documents(workspaceId, projectId, "documentGet", api_key, docId=docId)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document"])
        return self._finalize(data)

    async def create_document(self, projectId: str, title: str, workspaceId: Optional[str] = None, content_json: str = "", meta_json: str = "", parentId: str = "", api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        payload: dict[str, Any] = {"title": title}
        if content_json:
            content = json.loads(content_json)
            if not isinstance(content, dict):
                raise ValueError("content_json must be a JSON object (ProseMirror document node)")
            payload["content"] = content
        if meta_json:
            meta = json.loads(meta_json)
            if not isinstance(meta, dict):
                raise ValueError("meta_json must be a JSON object")
            payload["meta"] = meta
        if parentId:
            payload["parent_id"] = None if parentId.lower() == "root" else parentId
        data = await self._internal_post_documents(workspaceId, projectId, "documentCreate", payload, api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document"])
        return self._finalize(data)

    async def update_document(self, projectId: str, docId: str, version: int, workspaceId: Optional[str] = None, title: str = "", content_json: str = "", meta_json: str = "", api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        payload: dict[str, Any] = {"docId": docId, "version": version}
        if title:
            payload["title"] = title
        if content_json:
            content = json.loads(content_json)
            if not isinstance(content, dict):
                raise ValueError("content_json must be a JSON object (ProseMirror document node)")
            payload["content"] = content
        if meta_json:
            meta = json.loads(meta_json)
            if not isinstance(meta, dict):
                raise ValueError("meta_json must be a JSON object")
            payload["meta"] = meta
        data = await self._internal_post_documents(workspaceId, projectId, "documentUpdate", payload, api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document"])
        return self._finalize(data)

    async def delete_document_by_id(self, projectId: str, docId: str, workspaceId: Optional[str] = None, api_key: Optional[str] = None) -> Any:
        result = await self._internal_post_documents(workspaceId, projectId, "documentDelete", {"docId": docId}, api_key)
        out: dict[str, Any] = {"deleted": True, "id": docId}
        if isinstance(result, dict) and result.get("permanent") is not None:
            out["permanent"] = bool(result["permanent"])
        return out

    async def duplicate_document(self, projectId: str, docId: str, workspaceId: Optional[str] = None, title: str = "", api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        payload: dict[str, Any] = {"docId": docId}
        if title:
            payload["title"] = title
        data = await self._internal_post_documents(workspaceId, projectId, "documentDuplicate", payload, api_key)
        if not include_all_fields and isinstance(data, dict) and isinstance(data.get("docs"), list):
            data = dict(data)
            data["docs"] = _filter_fields(data["docs"], COMMON_FIELDS["document"])
        return self._finalize(data)

    async def reorder_document(self, projectId: str, docId: str, workspaceId: Optional[str] = None, order: Optional[float] = None, parentId: str = "", api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        payload: dict[str, Any] = {"docId": docId}
        if order is not None:
            payload["order"] = order
        if parentId:
            payload["parent_id"] = None if parentId.lower() == "root" else parentId
        if order is None and not parentId:
            raise ValueError("At least one of order or parentId must be provided")
        data = await self._internal_post_documents(workspaceId, projectId, "documentReorder", payload, api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document"])
        return self._finalize(data)

    async def search_documents(self, projectId: str, search: str, workspaceId: Optional[str] = None, include_all_fields: bool = False, api_key: Optional[str] = None) -> Any:
        data = await self._internal_get_documents(workspaceId, projectId, "documentSearch", api_key, search=search)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document_search"])
        return self._finalize(data)

    async def share_document(self, projectId: str, docId: str, workspaceId: Optional[str] = None, api_key: Optional[str] = None) -> Any:
        data = await self._internal_post_documents(workspaceId, projectId, "documentShare", {"docId": docId}, api_key)
        return self._finalize(data)

    async def update_document_share(self, projectId: str, docId: str, include_subtree: bool, workspaceId: Optional[str] = None, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self._internal_post_documents(workspaceId, projectId, "documentShareUpdate", {"docId": docId, "include_subtree": include_subtree}, api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["document"])
        return self._finalize(data)

    async def unshare_document(self, projectId: str, docId: str, workspaceId: Optional[str] = None, api_key: Optional[str] = None) -> Any:
        data = await self._internal_post_documents(workspaceId, projectId, "documentUnshare", {"docId": docId}, api_key)
        return self._finalize(data)

    # ------------------------------------------------------------------
    # Exports / jobs (CE v2, async)
    # ------------------------------------------------------------------
    async def export_view(self, viewId: str, exportAs: str, api_key: Optional[str] = None, **options: Any) -> Any:
        payload = {k: v for k, v in options.items() if v is not None and v != ""}
        data = await self.post(f"/api/v2/export/{viewId}/{exportAs}", api_key, json=payload)
        return self._finalize(data)

    async def list_jobs(self, baseId: str, api_key: Optional[str] = None, include_all_fields: bool = False, **conditions: Any) -> Any:
        payload = {k: v for k, v in conditions.items() if v}
        data = await self.post(f"/api/v2/jobs/{baseId}", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["job"])
        return self._finalize(data)

    # ------------------------------------------------------------------
    # Duplication (CE v2, async)
    # ------------------------------------------------------------------
    async def duplicate_base(self, baseId: str, title: str, description: str, iconColor: str, api_key: Optional[str] = None, **options: Any) -> Any:
        payload: dict[str, Any] = {"base": {"title": title, "description": description, "meta": {"icon_color": iconColor}}}
        opts = {k: v for k, v in options.items() if v is not None}
        if opts:
            payload["options"] = opts
        data = await self.post(f"/api/v2/meta/duplicate/{baseId}", api_key, json=payload)
        return self._finalize(data)

    async def duplicate_table(self, baseId: str, tableId: str, title: str, api_key: Optional[str] = None, **options: Any) -> Any:
        payload: dict[str, Any] = {"title": title}
        opts = {k: v for k, v in options.items() if v is not None}
        if opts:
            payload["options"] = opts
        data = await self.post(f"/api/v2/meta/duplicate/{baseId}/table/{tableId}", api_key, json=payload)
        return self._finalize(data)

    async def duplicate_field(self, baseId: str, fieldId: str, api_key: Optional[str] = None, **options: Any) -> Any:
        payload: dict[str, Any] = {}
        opts = {k: v for k, v in options.items() if v is not None}
        if opts:
            payload["options"] = opts
        data = await self.post(f"/api/v2/meta/duplicate/{baseId}/column/{fieldId}", api_key, json=payload)
        return self._finalize(data)
