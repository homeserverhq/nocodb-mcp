# NocoDB MCP Multitenant Proxy Server

This repository contains a Model Context Protocol (MCP) server that acts
as a secure, multi-tenant proxy between an AI Assistant and the
NocoDB backend API. It exposes **84 MCP tools** covering **11 resource domains** with full CRUD, schema management, sharing, hooks, documents, and system operations.

## ✨ Features

- **🔑 Identity Passthrough** — Extracts the `Authorization: Bearer <token>`
  header from incoming HTTP requests and forwards it to the NocoDB
  API without server-side authentication.
- **👥 Multi-Tenancy** — Uses Python `contextvars` to maintain thread-safe
  user identity isolation, ensuring all AI-driven actions are scoped to
  the authenticated user's permissions.
- **📊 Full NocoDB Coverage** — 84 tools mapped to NocoDB
  API endpoints across 11 resource domains.
- **⚡ TOON Optimization** — Bulk list responses are automatically compressed
  using TOON (Token-Optimized Object Notation) to reduce token consumption
  and maximize context window efficiency.
- **🚀 Efficient Gets** — GET responses return only commonly used fields by
  default. Full objects are available via an `include_all_fields` flag.
- **🧪 Comprehensive Testing** — 120 automated tests covering all tool domains,
  run via the test runner pipeline.
- **🏷️ Tool Annotations** — All tools expose standard MCP ToolAnnotations hints
  (readOnlyHint, destructiveHint, idempotentHint, openWorldHint). The tags field carries
  grouping metadata (basic/primary/advanced + nocodb).

## 🔧 Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `NOCODB_BASE_URL` | Yes | Docker-internal URL of the NocoDB API (e.g. `http://nocodb-app:8080`) |
| `NOCODB_PUBLIC_URL` | Yes (env var implemented on every server) | Public-facing origin used for client-visible URLs returned by tools (e.g. `https://nocodb.example.com`). Defaults to `NOCODB_BASE_URL` when unset. See Section 3L. |
| `MCP_SERVER_PORT` | Yes | Port number the MCP server listens on |
| `ALLOW_ALL_AGGREGATE` | No | When `true`, aggregate listing tools honor the `include_all_fields` parameter. When `false` (default), the parameter is silently forced to `False` for aggregate list operations. |
| `IS_STATEFUL` | No | When `true`, uses stateful Streamable HTTP with session tracking. When `false` (default), uses stateless mode. |

## 📦 Installation & Local Development

1. Ensure you have Python 3.12+ installed.
2. Install dependencies:
   ```bash
   pip install fastmcp httpx pydantic uvicorn toon-mcp-server
   ```
3. Run the server:
   ```bash
   export NOCODB_BASE_URL=http://nocodb-app:8080
   export NOCODB_PUBLIC_URL=https://nocodb.example.com
   export MCP_SERVER_PORT=80
   python -m src.main
   ```

## 🐳 Docker Deployment

Build and run the server using Docker:

```bash
docker build -t nocodb-mcp:latest .
docker run -d --name nocodb-mcp \
    -e NOCODB_BASE_URL="http://nocodb-app:8080" \
    -e NOCODB_PUBLIC_URL="https://nocodb.example.com" \
    -e MCP_SERVER_PORT=80 \
    nocodb-mcp:latest
```

The MCP server serves at `http://nocodb-mcp:80/mcp` (Streamable HTTP).

## ⚠️ Important Notes

- **📋 `include_all_fields`** — The `include_all_fields` parameter (available
  on all `get_*` and `list_*` tools) controls whether all available fields
  are included in responses. Defaults to `False` for performance; set to
  `True` only when additional fields are needed. On aggregate list tools it is
  honored only when `ALLOW_ALL_AGGREGATE=true`; otherwise it is intentionally
  ignored to bound response size.
- **🔒 `ALLOW_ALL_AGGREGATE`** — Controls whether aggregate listing tools respect the `include_all_fields` parameter. When set to `false` (default), all aggregate list operations silently return only default fields regardless of the caller's request.
- **⚡ TOON Compression** — All bulk list responses are automatically compressed using TOON (Token-Optimized Object Notation) to reduce token consumption by 30-60%.
- **🌐 Public URL Rewriting** — Client-visible URLs returned by tools (attachment `path`/`signedPath` download links and shared-project share links) are rewritten to `NOCODB_PUBLIC_URL` (defaulting to `NOCODB_BASE_URL`) so internal Docker hostnames never leak outside the container; `get_attachment_download_url` accepts either the rewritten public URL or the raw backend path.
- **📝 Required Fields & Defaults** — Each `create_*` tool requires specific key fields (e.g. `title` for resources). All other fields default to empty strings or reasonable values.

## 🛠️ API Tool Mapping

The server implements 84 MCP tools organized into the following categories:

### 📡 System & Workspaces (2 tools)
- `check_server_status` — Check that the NocoDB backend is reachable and healthy
- `list_all_workspaces` — List all NocoDB workspaces visible to the authenticated user

### 🗄️ Projects (5 tools)
- `list_all_projects` — List all projects in a workspace
- `get_project_by_id` — Get a single project by ID
- `create_project` — Create a new project
- `update_project` — Update an existing project
- `delete_project_by_id` — Delete a project by ID

### 📋 Tables (5 tools)
- `list_all_tables` — List all tables in a project
- `get_table_by_id` — Get a table by ID including fields and views
- `create_table` — Create a new table
- `update_table` — Update an existing table
- `delete_table_by_id` — Delete a table by ID

### 🏷️ Fields (6 tools)
- `create_field` — Create a new field in a table
- `get_field_by_id` — Get a single field by ID
- `update_field` — Update an existing field
- `delete_field_by_id` — Delete a field by ID
- `add_field_options` — Add choices to a select field
- `remove_field_options` — Remove choices from a select field

### 🔎 Filters & Sorts (10 tools)
- `list_all_filters` — List all filters configured on a view
- `create_filter` — Create a single filter condition on a view
- `create_filter_group` — Create a filter group on a view
- `replace_filters` — Replace the entire filter tree on a view
- `update_filter` — Update a filter condition or filter group
- `delete_filter_by_id` — Delete a filter or filter group by ID
- `list_all_sorts` — List all sorts configured on a view
- `create_sort` — Create a sort on a view
- `update_sort` — Update a sort on a view
- `delete_sort_by_id` — Delete a sort by ID

### 📊 Records & Links (11 tools)
- `list_all_records` — List and filter records from a table
- `get_record_by_id` — Get a single record by ID
- `create_record` — Create a record in a table
- `update_record` — Update an existing record
- `delete_record_by_id` — Delete a record by ID
- `upsert_records` — Create or update records by matching merge fields
- `count_records` — Count records in a table, optionally filtered
- `list_all_linked_records` — List records linked through a link field
- `link_records` — Link related records through a link field
- `unlink_records` — Unlink related records through a link field
- `upload_attachment` — Upload a base64-encoded attachment into an Attachment field

### 🖼️ Views & View Columns (10 tools)
- `list_all_views` — List all views for a table
- `get_view_by_id` — Get a single view by ID
- `create_view` — Create a new view on a table
- `update_view` — Update an existing view
- `delete_view_by_id` — Delete a view by ID
- `list_view_columns` — List columns configured on a view
- `add_view_column` — Add a column configuration to a view
- `update_view_column` — Update a column configuration on a view
- `show_all_view_columns` — Show all columns in a view
- `hide_all_view_columns` — Hide all columns in a view

### 📄 Documents (11 tools)
- `list_all_documents` — List documents in a project, optionally under a parent document
- `get_document_by_id` — Get a single document by ID, including content and metadata when requested
- `create_document` — Create a document in a project
- `update_document` — Update a document's title, content, or metadata
- `delete_document_by_id` — Delete a document by ID
- `duplicate_document` — Duplicate a document
- `reorder_document` — Reorder a document or move it to another parent
- `search_documents` — Search documents by title and content
- `share_document` — Enable public sharing for a document
- `update_document_share` — Update a document's public share settings
- `unshare_document` — Disable public sharing for a document

### 🔗 Sharing (8 tools)
- `list_shared_views` — List shared-view links for a table
- `create_shared_view` — Create a public share link for a view
- `update_shared_view` — Update a view's public share link settings
- `delete_shared_view` — Disable and remove a view's public share link
- `get_shared_project` — Get the public share link for a project
- `create_shared_project` — Create a public share link for a project
- `update_shared_project` — Update a project's public share link settings
- `delete_shared_project` — Disable and remove a project's public share link

### 🪝 Hooks & Comments (10 tools)
- `list_all_hooks` — List all webhooks configured on a table
- `get_hook_by_id` — Get a single hook by ID
- `create_hook` — Create a webhook rule on a table
- `update_hook` — Update an existing webhook rule
- `delete_hook_by_id` — Delete a webhook rule by ID
- `list_all_comments` — List comments on a record
- `create_comment` — Create a comment on a record
- `update_comment` — Update the text of a comment
- `delete_comment_by_id` — Delete a comment by ID
- `count_comments` — Count comments on a table or record IDs

### 📎 Attachments, Exports & Duplication (6 tools)
- `get_attachment_download_url` — Resolve an attachment to a signed download URL or path
- `export_view` — Export a view as CSV, JSON, Excel, or ICS
- `list_jobs` — List asynchronous jobs for a project
- `duplicate_project` — Duplicate a project asynchronously
- `duplicate_table` — Duplicate a table asynchronously
- `duplicate_field` — Duplicate a field asynchronously
