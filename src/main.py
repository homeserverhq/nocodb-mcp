import json
import os
import sys
from contextvars import ContextVar
from typing import Any, Optional

from fastmcp import FastMCP, Context
from mcp.types import ToolAnnotations
from toon_mcp import json_to_toon

from .client import NocoDBClient

_current_user_token: ContextVar[Optional[str]] = ContextVar("current_user_token", default=None)


class AuthMiddleware:
    """ASGI middleware extracting the Bearer token into a ContextVar."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token_handle = None
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode()
            if auth_header.startswith("Bearer "):
                token_handle = _current_user_token.set(auth_header[7:])
        try:
            await self.app(scope, receive, send)
        finally:
            if token_handle is not None:
                _current_user_token.reset(token_handle)


mcp = FastMCP("NocoDB-mcp-server")
_client: Optional[NocoDBClient] = None
ALLOW_ALL_AGGREGATE = os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
IS_STATEFUL = os.getenv("IS_STATEFUL", "false").lower() in ("true", "1", "yes")


def get_client() -> NocoDBClient:
    global _client
    if _client is None:
        _client = NocoDBClient()
    return _client


def get_user_token() -> Optional[str]:
    return _current_user_token.get()


def _parse_json_object(value: str, name: str, allow_empty: bool = True) -> dict[str, Any]:
    if not value:
        if allow_empty:
            return {}
        raise ValueError(f"{name} is required")
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError(f"{name} must be a JSON object")
    return parsed


def _parse_json_array(value: str, name: str, allow_empty: bool = True) -> list[Any]:
    if not value:
        if allow_empty:
            return []
        raise ValueError(f"{name} is required")
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        raise ValueError(f"{name} must be a JSON array")
    return parsed


def _toon_collection(data: Any) -> Any:
    if isinstance(data, dict):
        if isinstance(data.get("list"), list):
            out = {k: v for k, v in data.items() if k != "list"}
            out["items"] = json_to_toon(data["list"])
            return out
        if isinstance(data.get("records"), list):
            out = {k: v for k, v in data.items() if k != "records"}
            out["records"] = json_to_toon(data["records"])
            return out
    return {"items": json_to_toon(data)}


def _toon_filters(data: Any) -> Any:
    return {"filters": json_to_toon(data)}


# =============================================================================
# System & Workspaces
# =============================================================================

@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Check Server Status", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def check_server_status(ctx: Context = None) -> dict[str, Any]:
    """Check that the NocoDB backend is reachable and healthy."""
    return await get_client().check_server_status(get_user_token())


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="List All Workspaces", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_workspaces(include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List all NocoDB workspaces visible to the authenticated user.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_workspaces(get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


# =============================================================================
# Projects
# =============================================================================

@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="List All Projects", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_projects(workspaceId: str = "", limit: int = 0, offset: int = 0, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List all projects in a workspace.

    Args:
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        limit: Maximum number of projects to return. Defaults to 0, meaning the API default. Must be between 0 and 1000.
        offset: Number of projects to skip. Defaults to 0. Must be >= 0.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    if limit < 0 or limit > 1000:
        raise ValueError("limit must be between 0 and 1000")
    if offset < 0:
        raise ValueError("offset must be >= 0")
    data = await get_client().list_all_bases(workspaceId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False, limit=limit, offset=offset)
    return _toon_collection(data)


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Get Project By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_project_by_id(projectId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a single project by ID.

    Args:
        projectId: The unique ID of the project.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_base_by_id(projectId, get_user_token(), include_all_fields=include_all_fields)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Project", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_project(title: str, description: str, iconColor: str, workspaceId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a new project in a workspace.

    Args:
        title: Title of the new project.
        description: Description of the project. Required and persisted by NocoDB.
        iconColor: Hex color for the project icon, for example #36BFFF.
        workspaceId: Optional workspace ID that will own the project. Omit to use the first available workspace.
    """
    data = await get_client().create_base(workspaceId, title, description, iconColor, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Project", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_project(projectId: str, title: str = "", description: str = "", iconColor: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update an existing project.

    Args:
        projectId: The unique ID of the project.
        title: New project title. Omit to leave unchanged.
        description: New project description. Omit to leave unchanged.
        iconColor: New hex icon color, for example #36BFFF. Omit to leave unchanged.
    """
    return await get_client().update_base(projectId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, title=title, description=description, iconColor=iconColor)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Project By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_project_by_id(projectId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a project by its ID.

    Args:
        projectId: The unique ID of the project to delete.
    """
    await get_client().delete_base_by_id(projectId, get_user_token())
    return {"deleted": True, "id": projectId}


# =============================================================================
# Tables
# =============================================================================

@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="List All Tables", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_tables(projectId: str, includeM2M: bool = False, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List all tables in a project.

    Args:
        projectId: The unique ID of the project.
        includeM2M: Include many-to-many junction tables. Defaults to False.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_tables(projectId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False, includeM2M=includeM2M)
    return _toon_collection(data)


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Get Table By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_table_by_id(projectId: str, tableId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a table by ID, including its fields and views when include_all_fields is True.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_table_by_id(projectId, tableId, get_user_token(), include_all_fields=include_all_fields)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Table", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_table(projectId: str, title: str, description: str, icon: str, fields_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a table in a project.

    Args:
        projectId: The unique ID of the project.
        title: Title of the table.
        description: Description of the table.
        icon: Icon prefix for the table, for example table or grid.
        fields_json: JSON array of field definitions applied inline at creation. Omit to let NocoDB create default fields.
            Example: [{"title":"Name","type":"SingleLineText","description":"Display name"},{"title":"Status","type":"SingleSelect","description":"State","options":{"choices":[{"title":"Open","color":"#36BFFF"}]}}]
    """
    data = await get_client().create_table(projectId, title, description, icon, fields_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Table", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_table(projectId: str, tableId: str, title: str = "", description: str = "", display_field_id: str = "", icon: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update an existing table.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        title: New table title. Omit to leave unchanged.
        description: New table description. Omit to leave unchanged.
        display_field_id: ID of the field to use as the display field. Omit to leave unchanged.
        icon: New icon prefix. Omit to leave unchanged.
    """
    return await get_client().update_table(projectId, tableId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, title=title, description=description, display_field_id=display_field_id, icon=icon)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Table By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_table_by_id(projectId: str, tableId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a table by ID.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table to delete.
    """
    await get_client().delete_table_by_id(projectId, tableId, get_user_token())
    return {"deleted": True, "id": tableId}


# =============================================================================
# Fields
# =============================================================================

@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Field", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_field(projectId: str, tableId: str, title: str, type: str, description: str, default_value: str = "", unique: bool = False, options_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a field in a table.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        title: Field title.
        type: NocoDB field type, for example SingleLineText, Number, SingleSelect, MultiSelect, DateTime, Attachment, LinkToAnotherRecord.
        description: Description of the field.
        default_value: Default value for supported field types. Omit for none.
        unique: Whether the field must be unique. Defaults to False.
        options_json: JSON object of type-specific options. Example for SingleSelect: {"choices":[{"title":"Open","color":"#36BFFF"}]}. Example for LinkToAnotherRecord: {"relation_type":"mm","related_table_id":"tbl123"}.
    """
    fields: dict[str, Any] = {"default_value": default_value, "unique": unique, "options_json": options_json}
    data = await get_client().create_field(projectId, tableId, title, type, description, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, **fields)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Get Field By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_field_by_id(projectId: str, fieldId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a field by ID.

    Args:
        projectId: The unique ID of the project.
        fieldId: The unique ID of the field.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_field_by_id(projectId, fieldId, get_user_token(), include_all_fields=include_all_fields)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Field", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_field(projectId: str, fieldId: str, title: str = "", description: str = "", default_value: str = "", unique: bool = None, options_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update an existing field.

    Args:
        projectId: The unique ID of the project.
        fieldId: The unique ID of the field.
        title: New field title. Omit to leave unchanged.
        description: New field description. Omit to leave unchanged.
        default_value: New default value. Omit to leave unchanged.
        unique: New unique constraint setting. Omit to leave unchanged.
        options_json: JSON object of type-specific options to merge. Example: {"choices":[{"title":"Open","color":"#36BFFF"}]}.
    """
    return await get_client().update_field(projectId, fieldId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, title=title, description=description, default_value=default_value, unique=unique, options_json=options_json)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Field By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_field_by_id(projectId: str, fieldId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a field by ID.

    Args:
        projectId: The unique ID of the project.
        fieldId: The unique ID of the field to delete.
    """
    await get_client().delete_field_by_id(projectId, fieldId, get_user_token())
    return {"deleted": True, "id": fieldId}


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Add Field Options", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def add_field_options(projectId: str, fieldId: str, choices_json: str, ctx: Context = None) -> dict[str, Any]:
    """Add choices to a SingleSelect or MultiSelect field.

    Args:
        projectId: The unique ID of the project.
        fieldId: The unique ID of the field.
        choices_json: JSON array of choice objects. Example: [{"title":"In Progress","color":"#36BFFF"}]. Each choice requires title and color.
    """
    _parse_json_array(choices_json, "choices_json", allow_empty=False)
    return await get_client().add_field_options(projectId, fieldId, choices_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Remove Field Options", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def remove_field_options(projectId: str, fieldId: str, choices_json: str, ctx: Context = None) -> dict[str, Any]:
    """Remove choices from a SingleSelect or MultiSelect field.

    Args:
        projectId: The unique ID of the project.
        fieldId: The unique ID of the field.
        choices_json: JSON array of choice objects to remove. Example: [{"title":"In Progress"}].
    """
    _parse_json_array(choices_json, "choices_json", allow_empty=False)
    return await get_client().remove_field_options(projectId, fieldId, choices_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


# =============================================================================
# Filters
# =============================================================================

@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="List All Filters", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_filters(projectId: str, viewId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List filters configured on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_filters(projectId, viewId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_filters(data)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Filter", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_filter(projectId: str, viewId: str, field_id: str, operator: str, parent_id: str = "", sub_operator: str = "", value: str = "", timezone: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a single filter condition on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        field_id: ID of the field being filtered.
        operator: Comparison operator, for example eq, neq, like, gt, gte, lt, lte, in, blank, checked.
        parent_id: Parent filter group ID. Defaults to root when empty.
        sub_operator: Secondary operator for date filters, for example exactDate or today.
        value: Value to compare against.
        timezone: IANA timezone for date evaluation, for example Asia/Kolkata.
    """
    payload: dict[str, Any] = {"field_id": field_id, "operator": operator}
    for key, val in (("parent_id", parent_id), ("sub_operator", sub_operator), ("value", value), ("timezone", timezone)):
        if val != "":
            payload[key] = val
    return await get_client().create_filter(projectId, viewId, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Create Filter Group", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_filter_group(projectId: str, viewId: str, group_operator: str, filters_json: str, parent_id: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a filter group on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        group_operator: Logical operator, either AND or OR.
        filters_json: JSON array of filter conditions or nested groups.
            Example: [{"field_id":"fld1","operator":"eq","value":"Open"},{"field_id":"fld2","operator":"gte","value":"5"}]
        parent_id: Parent filter group ID. Defaults to root when empty.
    """
    payload: dict[str, Any] = {"group_operator": group_operator, "filters": _parse_json_array(filters_json, "filters_json", allow_empty=False)}
    if parent_id:
        payload["parent_id"] = parent_id
    return await get_client().create_filter(projectId, viewId, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Replace Filters", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def replace_filters(projectId: str, viewId: str, filter_json: str, ctx: Context = None) -> dict[str, Any]:
    """Replace the entire filter tree on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        filter_json: JSON object containing a filter group or a single filter.
            Example group: {"group_operator":"AND","filters":[{"field_id":"fld1","operator":"eq","value":"Open"}]}
    """
    payload = _parse_json_object(filter_json, "filter_json", allow_empty=False)
    return await get_client().replace_filters(projectId, viewId, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Filter", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_filter(projectId: str, viewId: str, id: str, field_id: str = "", operator: str = "", sub_operator: str = "", value: str = "", parent_id: str = "", timezone: str = "", group_operator: str = "", filters_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a filter condition or filter group.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        id: Filter or filter-group ID.
        field_id: New field ID. Omit to leave unchanged.
        operator: New comparison operator. Omit to leave unchanged.
        sub_operator: New sub-operator. Omit to leave unchanged.
        value: New comparison value. Omit to leave unchanged.
        parent_id: New parent group ID. Omit to leave unchanged.
        timezone: New IANA timezone. Omit to leave unchanged.
        group_operator: New group logical operator, AND or OR. Omit to leave unchanged.
        filters_json: JSON array of child filters for a filter group. Omit to leave unchanged. Example: [{"field_id":"fld1","operator":"eq","value":"Open"}]
    """
    payload: dict[str, Any] = {"id": id}
    for key, val in (("field_id", field_id), ("operator", operator), ("sub_operator", sub_operator), ("value", value), ("parent_id", parent_id), ("timezone", timezone), ("group_operator", group_operator)):
        if val != "":
            payload[key] = val
    if filters_json:
        payload["filters"] = _parse_json_array(filters_json, "filters_json")
    return await get_client().update_filter(projectId, viewId, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Delete Filter By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_filter_by_id(projectId: str, viewId: str, id: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a filter or filter group by ID.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        id: Filter or filter-group ID, or root to delete all filters on the view.
    """
    await get_client().delete_filter_by_id(projectId, viewId, id, get_user_token())
    return {"deleted": True, "id": id}


# =============================================================================
# Sorts
# =============================================================================

@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="List All Sorts", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_sorts(projectId: str, viewId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List sorts configured on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_sorts(projectId, viewId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Sort", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_sort(projectId: str, viewId: str, field_id: str, direction: str = "asc", order_by: str = "alphabetical", ctx: Context = None) -> dict[str, Any]:
    """Create a sort on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        field_id: ID of the field to sort by.
        direction: Sort direction, asc or desc. Defaults to asc.
        order_by: SingleSelect ordering mode, alphabetical or option_order. Defaults to alphabetical.
    """
    return await get_client().create_sort(projectId, viewId, field_id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, direction=direction, order_by=order_by)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Sort", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_sort(projectId: str, viewId: str, id: str, field_id: str = "", direction: str = "", order_by: str = "", enabled: bool = None, ctx: Context = None) -> dict[str, Any]:
    """Update a sort on a view.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        id: Sort ID.
        field_id: New field ID. Omit to leave unchanged.
        direction: New direction, asc or desc. Omit to leave unchanged.
        order_by: New SingleSelect ordering mode, alphabetical or option_order. Omit to leave unchanged.
        enabled: Whether the sort is enabled. Omit to leave unchanged.
    """
    return await get_client().update_sort(projectId, viewId, id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, field_id=field_id, direction=direction, order_by=order_by, enabled=enabled)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Delete Sort By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_sort_by_id(projectId: str, viewId: str, id: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a sort by ID.

    Args:
        projectId: The unique ID of the project.
        viewId: The unique ID of the view.
        id: Sort ID to delete.
    """
    await get_client().delete_sort_by_id(projectId, viewId, id, get_user_token())
    return {"deleted": True, "id": id}


# =============================================================================
# Records & Links
# =============================================================================

@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="List All Records", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_records(projectId: str, tableId: str, viewId: str = "", where: str = "", whereTz: str = "", sort: str = "", page: int = 1, pageSize: int = 50, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List and filter records from a table.

    Returns the backend record envelope keyed by ``records`` (with
    ``nestedNext`` when more pages are available). Pagination bounds are
    page >= 1 and 1 <= pageSize <= 1000.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        viewId: Optional view ID whose filters, sorts and columns apply.
        where: NocoDB filter expression. Example: (Status,eq,Open)~and(Score,gte,5)
        whereTz: IANA timezone used for date filters, for example Asia/Kolkata.
        sort: JSON array string of sort objects. Example: [{"field":"Score","direction":"desc"}]
        page: Page number starting at 1. Defaults to 1. Must be >= 1.
        pageSize: Records per page, between 1 and 1000. Defaults to 50.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    if page < 1:
        raise ValueError("page must be >= 1")
    if pageSize < 1 or pageSize > 1000:
        raise ValueError("pageSize must be between 1 and 1000")
    query = {"viewId": viewId, "where": where, "whereTz": whereTz, "sort": sort, "page": page, "pageSize": pageSize}
    data = await get_client().list_all_records(projectId, tableId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False, **query)
    return _toon_collection(data)


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Get Record By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_record_by_id(projectId: str, tableId: str, recordId: str, viewId: str = "", include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a single record by ID.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        recordId: The record primary key value.
        viewId: Optional view ID context.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_record_by_id(projectId, tableId, recordId, get_user_token(), include_all_fields=include_all_fields, viewId=viewId)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Record", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_record(projectId: str, tableId: str, fields_json: str, view_id: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a record in a table.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        fields_json: JSON object mapping field titles to values. DateTime values must use ISO 8601 format (2026-06-22T15:00:00-04:00). Example: {"Name":"Example","Status":"Open","Score":5,"DueDate":"2026-06-22T15:00:00-04:00"}
        view_id: Optional view ID context for the create.
    """
    _parse_json_object(fields_json, "fields_json", allow_empty=False)
    data = await get_client().create_record(projectId, tableId, fields_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, view_id=view_id)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Record", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_record(projectId: str, tableId: str, recordId: str, fields_json: str, expected_json: str = "", view_id: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a record in a table.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        recordId: The record primary key value.
        fields_json: JSON object of field values to update. DateTime values must use ISO 8601 format (2026-06-22T15:00:00-04:00). Example: {"Status":"Closed","DueDate":"2026-06-22T15:00:00-04:00"}
        expected_json: Optional JSON object of conditions that must still hold. Example: {"Status":"Open"}
        view_id: Optional view ID context for the update.
    """
    _parse_json_object(fields_json, "fields_json", allow_empty=False)
    if expected_json:
        _parse_json_object(expected_json, "expected_json")
    data = await get_client().update_record(projectId, tableId, recordId, fields_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, expected_json=expected_json, view_id=view_id)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Delete Record By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_record_by_id(projectId: str, tableId: str, recordId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a record by ID.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        recordId: The record primary key value to delete.
    """
    await get_client().delete_record_by_id(projectId, tableId, recordId, get_user_token())
    return {"deleted": True, "id": recordId}


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Upsert Records", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def upsert_records(projectId: str, tableId: str, fieldsToMergeOn: list[str], records_json: list[str], ctx: Context = None) -> dict[str, Any]:
    """Create or update records by matching values in merge fields.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        fieldsToMergeOn: Field titles or IDs used to find existing records. Between 1 and 3 fields.
        records_json: List of JSON objects of field values. Each list item is one JSON object string. DateTime values must use ISO 8601 format (2026-06-22T15:00:00-04:00).
            Example: ["{\"Name\":\"Alpha\",\"Status\":\"Open\"}", "{\"Name\":\"Beta\",\"Status\":\"Closed\"}"]
    """
    if not fieldsToMergeOn:
        raise ValueError("fieldsToMergeOn must contain at least one field")
    if not records_json:
        raise ValueError("records_json must contain at least one record object")
    for item in records_json:
        _parse_json_object(item, "each records_json item", allow_empty=False)
    data = await get_client().upsert_records(projectId, tableId, fieldsToMergeOn, records_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)
    return data


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Count Records", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def count_records(projectId: str, tableId: str, where: str = "", whereTz: str = "", ctx: Context = None) -> dict[str, Any]:
    """Count records in a table, optionally filtered.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        where: NocoDB filter expression. Example: (Status,eq,Open)
        whereTz: IANA timezone for date filters.
    """
    return await get_client().count_records(projectId, tableId, get_user_token(), where=where, whereTz=whereTz)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="List All Linked Records", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_linked_records(projectId: str, tableId: str, linkFieldId: str, recordId: str, where: str = "", sort: str = "", page: int = 1, pageSize: int = 50, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List records linked through a link field.

    Returns the backend record envelope keyed by ``records`` (with
    ``nestedNext`` when more pages are available). Pagination bounds are
    page >= 1 and 1 <= pageSize <= 1000.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table containing the link field.
        linkFieldId: ID of the link field.
        recordId: Primary key of the source record.
        where: Optional filter expression.
        sort: Optional JSON array string of sort objects.
        page: Page number starting at 1. Defaults to 1. Must be >= 1.
        pageSize: Records per page, between 1 and 1000. Defaults to 50.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    if page < 1:
        raise ValueError("page must be >= 1")
    if pageSize < 1 or pageSize > 1000:
        raise ValueError("pageSize must be between 1 and 1000")
    data = await get_client().list_all_linked_records(projectId, tableId, linkFieldId, recordId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False, where=where, sort=sort, page=page, pageSize=pageSize)
    return _toon_collection(data)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Link Records", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def link_records(projectId: str, tableId: str, linkFieldId: str, recordId: str, relatedRecordIds: list[str], view_id: str = "", ctx: Context = None) -> dict[str, Any]:
    """Link one or more related records through a link field.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table containing the link field.
        linkFieldId: ID of the link field.
        recordId: Primary key of the source record.
        relatedRecordIds: List of related record IDs to link.
        view_id: Optional view ID context.
    """
    if not relatedRecordIds:
        raise ValueError("relatedRecordIds must contain at least one ID")
    return await get_client().link_records(projectId, tableId, linkFieldId, recordId, relatedRecordIds, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, view_id=view_id)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Unlink Records", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def unlink_records(projectId: str, tableId: str, linkFieldId: str, recordId: str, relatedRecordIds: list[str], view_id: str = "", ctx: Context = None) -> dict[str, Any]:
    """Unlink one or more related records through a link field.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table containing the link field.
        linkFieldId: ID of the link field.
        recordId: Primary key of the source record.
        relatedRecordIds: List of related record IDs to unlink.
        view_id: Optional view ID context.
    """
    if not relatedRecordIds:
        raise ValueError("relatedRecordIds must contain at least one ID")
    return await get_client().unlink_records(projectId, tableId, linkFieldId, recordId, relatedRecordIds, get_user_token(), view_id=view_id)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Upload Attachment", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def upload_attachment(projectId: str, tableId: str, recordId: str, fieldId: str, filename: str, contentType: str, fileBase64: str, ctx: Context = None) -> dict[str, Any]:
    """Upload a base64-encoded attachment into an Attachment field cell.

    Args:
        projectId: The unique ID of the project.
        tableId: The unique ID of the table.
        recordId: Primary key of the record.
        fieldId: ID of the Attachment field.
        filename: Original filename including extension.
        contentType: MIME type, for example text/plain or image/png.
        fileBase64: Base64-encoded file bytes.
    """
    data = await get_client().upload_attachment(projectId, tableId, recordId, fieldId, filename, contentType, fileBase64, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)
    return data


# =============================================================================
# Views, view columns, row colors, shared views (CE v2/v1)
# =============================================================================

@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="List All Views", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_views(tableId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List all views for a table using the CE v2 API.

    Args:
        tableId: The unique ID of the table.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_views(tableId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Get View By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_view_by_id(tableId: str, viewId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a single view by ID from a table's view list.

    Args:
        tableId: The unique ID of the table.
        viewId: The unique ID of the view.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_view_by_id(tableId, viewId, get_user_token(), include_all_fields=include_all_fields)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create View", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_view(tableId: str, title: str, type: str, description: str = "", options_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a view on a table using the CE v2 type-specific endpoint.

    Args:
        tableId: The unique ID of the table.
        title: View title.
        type: View type: grid, gallery, form, kanban, map or calendar.
        description: View description. The CE v2 view API may ignore this field.
        options_json: JSON object of type-specific create options. Examples: {"fk_grp_col_id":"fld1"} for kanban; {"fk_geo_data_col_id":"fld1"} for map; {"calendar_range":[{"fk_from_column_id":"fld1","fk_to_column_id":"fld2"}]} for calendar.
    """
    options = _parse_json_object(options_json, "options_json")
    data = await get_client().create_view(tableId, title, type, description, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, **options)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update View", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_view(viewId: str, viewType: str = "grid", title: str = "", description: str = "", lock_type: str = "", order: int = None, show_system_fields: bool = None, options_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update an existing view using its CE v2 type-specific endpoint.

    Args:
        viewId: The unique ID of the view.
        viewType: View type used to select the type-specific endpoint: grid, gallery, form, kanban, map or calendar. Defaults to grid.
        title: New view title. Omit to leave unchanged.
        description: New view description. Omit to leave unchanged.
        lock_type: New lock type: collaborative, locked or personal. Omit to leave unchanged.
        order: New view order. Omit to leave unchanged.
        show_system_fields: Whether to show system fields. Omit to leave unchanged.
        options_json: JSON object of additional type-specific fields merged into the request body.
    """
    options = _parse_json_object(options_json, "options_json")
    data = await get_client().update_view(viewId, viewType, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, title=title, description=description, lock_type=lock_type, order=order, show_system_fields=show_system_fields, options_json=json.dumps(options) if options else "")
    return data


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete View By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_view_by_id(viewId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a view by ID.

    Args:
        viewId: The unique ID of the view to delete.
    """
    await get_client().delete_view_by_id(viewId, get_user_token())
    return {"deleted": True, "id": viewId}


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="List View Columns", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_view_columns(viewId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List columns configured on a view.

    Args:
        viewId: The unique ID of the view.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_view_columns(viewId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Add View Column", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def add_view_column(viewId: str, fk_column_id: str, show: bool = True, order: int = 0, ctx: Context = None) -> dict[str, Any]:
    """Add a column configuration to a view.

    Args:
        viewId: The unique ID of the view.
        fk_column_id: ID of the table field to add to the view.
        show: Whether the column is visible. Defaults to True.
        order: Display order. Defaults to 0.
    """
    return await get_client().add_view_column(viewId, fk_column_id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, show=show, order=order)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Update View Column", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_view_column(viewId: str, columnId: str, show: bool = None, order: int = None, width: int = None, group_by: bool = None, group_by_order: int = None, group_by_sort: str = "", help: str = "", label: str = "", description: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a column configuration on a view.

    Args:
        viewId: The unique ID of the view.
        columnId: ID of the view-column record to update.
        show: Whether the column is visible. Omit to leave unchanged.
        order: New display order. Omit to leave unchanged.
        width: New grid column width in pixels. Omit to leave unchanged.
        group_by: Whether the column is grouped. Omit to leave unchanged.
        group_by_order: Group order. Omit to leave unchanged.
        group_by_sort: Group sort direction. Omit to leave unchanged.
        help: Help text. Omit to leave unchanged.
        label: Custom label. Omit to leave unchanged.
        description: Field description. Omit to leave unchanged.
    """
    return await get_client().update_view_column(viewId, columnId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, show=show, order=order, width=width, group_by=group_by, group_by_order=group_by_order, group_by_sort=group_by_sort, help=help, label=label, description=description)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Show All View Columns", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def show_all_view_columns(viewId: str, ctx: Context = None) -> dict[str, Any]:
    """Show all columns in a view.

    Args:
        viewId: The unique ID of the view.
    """
    return await get_client().show_all_view_columns(viewId, get_user_token())


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Hide All View Columns", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def hide_all_view_columns(viewId: str, ctx: Context = None) -> dict[str, Any]:
    """Hide all columns in a view.

    Args:
        viewId: The unique ID of the view.
    """
    return await get_client().hide_all_view_columns(viewId, get_user_token())


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="List Shared Views", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_shared_views(tableId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List shared-view links for a table.

    Args:
        tableId: The unique ID of the table.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_shared_views(tableId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Create Shared View", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_shared_view(viewId: str, password: str = "", custom_url_path: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a public share link for a view.

    Args:
        viewId: The unique ID of the view.
        password: Optional password protecting the shared view.
        custom_url_path: Optional custom URL path segment.
    """
    return await get_client().create_shared_view(viewId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, password=password, custom_url_path=custom_url_path)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Update Shared View", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_shared_view(viewId: str, password: str = "", custom_url_path: str = "", meta_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a view's public share link settings.

    Args:
        viewId: The unique ID of the view.
        password: New password. Omit to leave unchanged.
        custom_url_path: New custom URL path. Omit to leave unchanged.
        meta_json: JSON object of share metadata. Omit to leave unchanged. Example: {"allowDownload":true}
    """
    if meta_json:
        _parse_json_object(meta_json, "meta_json")
    return await get_client().update_shared_view(viewId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, password=password, custom_url_path=custom_url_path, meta_json=meta_json)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Shared View", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_shared_view(viewId: str, ctx: Context = None) -> dict[str, Any]:
    """Disable and remove a view's public share link.

    Args:
        viewId: The unique ID of the view.
    """
    return await get_client().delete_shared_view(viewId, get_user_token())


# =============================================================================
# Shared projects (CE v2)
# =============================================================================

@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Get Shared Project", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_shared_project(projectId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get the public share link for a project.

    Args:
        projectId: The unique ID of the project.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_shared_base(projectId, get_user_token(), include_all_fields=include_all_fields)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Create Shared Project", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_shared_project(projectId: str, roles: str = "viewer", ctx: Context = None) -> dict[str, Any]:
    """Create a public share link for a project.

    Args:
        projectId: The unique ID of the project.
        roles: Shared-project role, normally viewer. Defaults to viewer.
    """
    return await get_client().create_shared_base(projectId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, roles=roles)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Update Shared Project", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_shared_project(projectId: str, roles: str = "viewer", custom_url_path: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a project's public share link settings.

    Args:
        projectId: The unique ID of the project.
        roles: Shared-project role, normally viewer. Defaults to viewer.
        custom_url_path: Optional custom URL path. Omit to leave unchanged.
    """
    return await get_client().update_shared_base(projectId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, roles=roles, custom_url_path=custom_url_path)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Shared Project", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_shared_project(projectId: str, ctx: Context = None) -> dict[str, Any]:
    """Disable and remove a project's public share link.

    Args:
        projectId: The unique ID of the project.
    """
    return await get_client().delete_shared_base(projectId, get_user_token())


# =============================================================================
# Hooks (CE v2, v3 payload shape)
# =============================================================================

@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="List All Hooks", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_hooks(tableId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List webhooks configured on a table.

    Args:
        tableId: The unique ID of the table.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_hooks(tableId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Get Hook By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_hook_by_id(tableId: str, hookId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a hook by ID from a table's hooks list.

    Args:
        tableId: The unique ID of the table.
        hookId: Hook ID.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_hook_by_id(tableId, hookId, get_user_token(), include_all_fields=include_all_fields)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Create Hook", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_hook(tableId: str, title: str, description: str, operation: str, type: str, notification_json: str, active: bool = False, event: str = "after", trigger_field: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Create a webhook rule on a table.

    Args:
        tableId: The unique ID of the table.
        title: Hook title.
        description: Hook description.
        operation: Trigger operation: insert, update, delete, bulkInsert, bulkUpdate or bulkDelete.
        type: Hook type, normally url.
        notification_json: JSON object of the webhook notification. Example: {"type":"URL","payload":{"method":"POST","path":"https://example.com/hook","body":"{{ json data }}"}}
        active: Whether the hook is active. Defaults to False for safe setup.
        event: Hook timing event, for example after, before or manual. Defaults to after.
        trigger_field: Whether to trigger only when fields change. Defaults to False.
    """
    _parse_json_object(notification_json, "notification_json", allow_empty=False)
    data = await get_client().create_hook(tableId, title, description, operation, type, notification_json, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, active=active, event=event, trigger_field=trigger_field)
    return data


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Update Hook", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_hook(tableId: str, hookId: str, title: str = "", description: str = "", operation: str = "", type: str = "", notification_json: str = "", active: bool = None, event: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update an existing webhook rule.

    Args:
        tableId: The unique ID of the table that owns the hook.
        hookId: Hook ID.
        title: New title. Omit to leave unchanged.
        description: New description. Omit to leave unchanged.
        operation: New trigger operation. Omit to leave unchanged.
        type: New hook type. Omit to leave unchanged.
        notification_json: JSON object of new notification settings. Omit to leave unchanged.
        active: New active state. Omit to leave unchanged.
        event: New timing event. Omit to leave unchanged.
    """
    if notification_json:
        _parse_json_object(notification_json, "notification_json")
    return await get_client().update_hook(tableId, hookId, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, title=title, description=description, operation=operation, type=type, notification_json=notification_json, active=active, event=event)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Hook By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_hook_by_id(hookId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a webhook rule by ID.

    Args:
        hookId: Hook ID to delete.
    """
    await get_client().delete_hook_by_id(hookId, get_user_token())
    return {"deleted": True, "id": hookId}


# =============================================================================
# Comments (CE v2)
# =============================================================================

@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="List All Comments", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_comments(tableId: str, recordId: str, include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List comments on a record.

    Args:
        tableId: The unique ID of the table.
        recordId: Primary key of the record.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_comments(tableId, recordId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Comment", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_comment(tableId: str, recordId: str, comment: str, parent_comment_id: str = "", fk_column_id: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a comment on a record.

    Args:
        tableId: The unique ID of the table.
        recordId: Primary key of the record as a string.
        comment: Comment text in Markdown.
        parent_comment_id: Optional parent comment ID for a threaded reply.
        fk_column_id: Optional field ID the comment refers to.
    """
    return await get_client().create_comment(tableId, recordId, comment, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE, parent_comment_id=parent_comment_id, fk_column_id=fk_column_id)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Comment", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_comment(commentId: str, tableId: str, comment: str, ctx: Context = None) -> dict[str, Any]:
    """Update the text of a comment.

    Args:
        commentId: Comment ID.
        tableId: Table ID that owns the comment.
        comment: New comment text in Markdown.
    """
    return await get_client().update_comment(commentId, tableId, comment, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Delete Comment By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_comment_by_id(commentId: str, ctx: Context = None) -> dict[str, Any]:
    """Delete a comment by ID.

    Args:
        commentId: Comment ID to delete.
    """
    await get_client().delete_comment_by_id(commentId, get_user_token())
    return {"deleted": True, "id": commentId}


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Count Comments", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def count_comments(tableId: str, ids: list[str] = [], ctx: Context = None) -> dict[str, Any]:
    """Count comments on a table, optionally restricted to specific record IDs.

    Args:
        tableId: The unique ID of the table.
        ids: Optional list of record IDs whose comments should be counted.
    """
    data = await get_client().count_comments(tableId, get_user_token(), ids=ids or None)
    if isinstance(data, list):
        return {"counts": data}
    return data if isinstance(data, dict) else {"counts": data}


# =============================================================================
# Attachment download, exports/jobs, duplication (CE v2)
# =============================================================================

@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Get Attachment Download Url", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_attachment_download_url(tableId: str, fieldId: str, recordId: str, urlOrPath: str, ctx: Context = None) -> dict[str, Any]:
    """Resolve an attachment cell object to a signed download URL or storage path.

    Args:
        tableId: The unique ID of the table.
        fieldId: ID of the Attachment field.
        recordId: Primary key of the record.
        urlOrPath: Exact attachment url or path value from the record's attachment object.
    """
    return await get_client().get_attachment_download_url(tableId, fieldId, recordId, urlOrPath, get_user_token())


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Export View", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def export_view(viewId: str, exportAs: str, options_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Start an asynchronous export of a view as csv, json, excel or ics.

    Args:
        viewId: The unique ID of the view.
        exportAs: Export format: csv, json, excel or ics.
        options_json: JSON object of export options. Example: {"fields":["Name","Status"],"where":"(Status,eq,Open)"}
    """
    options = _parse_json_object(options_json, "options_json")
    return await get_client().export_view(viewId, exportAs, get_user_token(), **options)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="List Jobs", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_jobs(projectId: str, job: str = "", status: str = "", include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List asynchronous jobs for a project, such as exports and duplicates.

    Returns an envelope keyed by ``jobs`` applied through TOON; job records may
    include id, job, status, base_id and fk_user_id.

    Args:
        projectId: The unique ID of the project.
        job: Optional job type filter.
        status: Optional job status filter, for example waiting, active, completed or failed.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_jobs(projectId, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False, job=job, status=status)
    if isinstance(data, list):
        return {"jobs": json_to_toon(data)}
    return data if isinstance(data, dict) else {"jobs": json_to_toon(data)}


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Duplicate Project", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def duplicate_project(projectId: str, title: str, description: str, iconColor: str, excludeData: bool = False, excludeViews: bool = False, excludeHooks: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Start an asynchronous duplicate of a project.

    Args:
        projectId: Source project ID.
        title: Title for the duplicated project.
        description: Description for the duplicated project.
        iconColor: Hex icon color for the duplicated project.
        excludeData: Exclude record data from the duplicate. Defaults to False.
        excludeViews: Exclude views from the duplicate. Defaults to False.
        excludeHooks: Exclude hooks from the duplicate. Defaults to False.
    """
    return await get_client().duplicate_base(projectId, title, description, iconColor, get_user_token(), excludeData=excludeData, excludeViews=excludeViews, excludeHooks=excludeHooks)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Duplicate Table", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def duplicate_table(projectId: str, tableId: str, title: str, excludeData: bool = False, excludeViews: bool = False, excludeHooks: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Start an asynchronous duplicate of a table.

    Args:
        projectId: Project ID containing the table.
        tableId: Source table ID.
        title: Title for the duplicated table.
        excludeData: Exclude record data. Defaults to False.
        excludeViews: Exclude views. Defaults to False.
        excludeHooks: Exclude hooks. Defaults to False.
    """
    return await get_client().duplicate_table(projectId, tableId, title, get_user_token(), excludeData=excludeData, excludeViews=excludeViews, excludeHooks=excludeHooks)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Duplicate Field", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def duplicate_field(projectId: str, fieldId: str, excludeData: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Start an asynchronous duplicate of a field.

    Args:
        projectId: Project ID containing the field.
        fieldId: Source field ID.
        excludeData: Exclude data from the duplicate. Defaults to False.
    """
    return await get_client().duplicate_field(projectId, fieldId, get_user_token(), excludeData=excludeData)


# =============================================================================
# Documents (CE core Documents via internal UI operations API)
# =============================================================================

@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="List All Documents", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_all_documents(projectId: str, workspaceId: str = "", parentId: str = "", include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """List documents inside a project's Documents tree.

    Args:
        projectId: The unique ID of the project.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        parentId: Optional parent document ID. Omit to list all documents as a flat array; use "root" for top-level documents or a document ID for its direct children.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_documents(projectId, workspaceId or None, include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False, parentId=parentId, api_key=get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Get Document By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_document_by_id(projectId: str, docId: str, workspaceId: str = "", include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Get a single document by ID, including its ProseMirror content when include_all_fields is True.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_document_by_id(projectId, docId, workspaceId or None, include_all_fields=include_all_fields, api_key=get_user_token())


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Create Document", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_document(projectId: str, title: str, workspaceId: str = "", content_json: str = "", meta_json: str = "", parentId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Create a document in a project's Documents tree.

    Args:
        projectId: The unique ID of the project.
        title: Document title.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        content_json: Optional JSON object with a ProseMirror/TipTap document node tree. Markdown and HTML strings are not parsed. Defaults to an empty document when omitted.
            Example: {"type":"doc","content":[{"type":"paragraph","content":[{"type":"text","text":"Hello world"}]}]}
        meta_json: Optional JSON object of document metadata such as icon, cover or settings. Example: {"icon":"file-text"}
        parentId: Optional parent document ID. Omit for a root-level document; use "root" for root explicitly.
    """
    if content_json:
        _parse_json_object(content_json, "content_json", allow_empty=False)
    if meta_json:
        _parse_json_object(meta_json, "meta_json", allow_empty=False)
    data = await get_client().create_document(projectId, title, workspaceId or None, content_json=content_json, meta_json=meta_json, parentId=parentId, api_key=get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)
    return data


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Update Document", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_document(projectId: str, docId: str, version: int, workspaceId: str = "", title: str = "", content_json: str = "", meta_json: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a document's title, ProseMirror content or metadata using optimistic concurrency.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document.
        version: Current document version required for optimistic concurrency control.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        title: New document title. Omit to leave unchanged.
        content_json: New JSON object with a ProseMirror/TipTap document node tree. Example: {"type":"doc","content":[{"type":"paragraph","content":[{"type":"text","text":"Updated text"}]}]}
        meta_json: New JSON object of document metadata. Example: {"icon":"star"}
    """
    if content_json:
        _parse_json_object(content_json, "content_json", allow_empty=False)
    if meta_json:
        _parse_json_object(meta_json, "meta_json", allow_empty=False)
    return await get_client().update_document(projectId, docId, version, workspaceId or None, title=title, content_json=content_json, meta_json=meta_json, api_key=get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Delete Document By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
async def delete_document_by_id(projectId: str, docId: str, workspaceId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Delete a document by ID.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document to delete.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
    """
    return await get_client().delete_document_by_id(projectId, docId, workspaceId or None, api_key=get_user_token())


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Duplicate Document", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def duplicate_document(projectId: str, docId: str, workspaceId: str = "", title: str = "", ctx: Context = None) -> dict[str, Any]:
    """Duplicate a document, optionally with a new title.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document to duplicate.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        title: Optional title for the duplicated document.
    """
    return await get_client().duplicate_document(projectId, docId, workspaceId or None, title=title, api_key=get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"primary", "nocodb"}, annotations=ToolAnnotations(title="Reorder Document", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def reorder_document(projectId: str, docId: str, workspaceId: str = "", order: float = None, parentId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Reorder a document among siblings or move it to another parent.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        order: New fractional sort order. Provide at least one of order or parentId.
        parentId: New parent document ID, or "root" to move to the top level. Omit to keep the current parent.
    """
    return await get_client().reorder_document(projectId, docId, workspaceId or None, order=order, parentId=parentId, api_key=get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"basic", "nocodb"}, annotations=ToolAnnotations(title="Search Documents", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def search_documents(projectId: str, search: str, workspaceId: str = "", include_all_fields: bool = False, ctx: Context = None) -> dict[str, Any]:
    """Search documents in a project by title and content.

    Args:
        projectId: The unique ID of the project.
        search: Text to search for in document titles and content.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    if not search.strip():
        raise ValueError("search must not be empty")
    data = await get_client().search_documents(projectId, search, workspaceId or None, include_all_fields=include_all_fields, api_key=get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Share Document", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def share_document(projectId: str, docId: str, workspaceId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Enable public sharing for a document and return its share UUID.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
    """
    return await get_client().share_document(projectId, docId, workspaceId or None, api_key=get_user_token())


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Update Document Share", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_document_share(projectId: str, docId: str, include_subtree: bool, workspaceId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Update a document's public share settings.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document.
        include_subtree: Whether child documents are included in the public share.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
    """
    return await get_client().update_document_share(projectId, docId, include_subtree, workspaceId or None, api_key=get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={"advanced", "nocodb"}, annotations=ToolAnnotations(title="Unshare Document", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def unshare_document(projectId: str, docId: str, workspaceId: str = "", ctx: Context = None) -> dict[str, Any]:
    """Disable public sharing for a document.

    Args:
        projectId: The unique ID of the project.
        docId: The unique ID of the document.
        workspaceId: Optional workspace ID. Omit to use the first available workspace.
    """
    return await get_client().unshare_document(projectId, docId, workspaceId or None, api_key=get_user_token())


# =============================================================================
# Entry Point
# =============================================================================

def main():
    """Run the NocoDB MCP server."""
    base_url = os.getenv("NOCODB_BASE_URL", "").strip()
    if not base_url:
        print("ERROR: NOCODB_BASE_URL environment variable is required", file=sys.stderr)
        print("Example: export NOCODB_BASE_URL=http://nocodb-app:8080", file=sys.stderr)
        sys.exit(1)
    if not base_url.startswith(("http://", "https://")):
        print("ERROR: NOCODB_BASE_URL must start with http:// or https://", file=sys.stderr)
        sys.exit(1)
    public_url = os.getenv("NOCODB_PUBLIC_URL", "").strip()
    if public_url and not public_url.startswith(("http://", "https://")):
        print("ERROR: NOCODB_PUBLIC_URL must start with http:// or https://", file=sys.stderr)
        sys.exit(1)

    port_env = os.getenv("MCP_SERVER_PORT")
    if not port_env:
        print("ERROR: MCP_SERVER_PORT environment variable is required", file=sys.stderr)
        print("Example: export MCP_SERVER_PORT=9428", file=sys.stderr)
        sys.exit(1)
    try:
        port = int(port_env)
    except ValueError:
        print("ERROR: MCP_SERVER_PORT must be an integer", file=sys.stderr)
        sys.exit(1)
    if port < 1 or port > 65535:
        print("ERROR: MCP_SERVER_PORT must be between 1 and 65535", file=sys.stderr)
        sys.exit(1)

    host = "0.0.0.0"
    path = "/mcp"
    if IS_STATEFUL:
        app = mcp.http_app(path=path)
    else:
        app = mcp.http_app(path=path, stateless_http=True)
    app = AuthMiddleware(app)
    print(f"Starting NocoDB MCP server on http://{host}:{port}{path}")
    import uvicorn

    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
