"""Backend truth/snapshot/tenant helper for the NocoDB semantic audit.

Direct REST calls are used ONLY for independent truth checks, pre/post
snapshots, disposable tenant setup/teardown and residue scans. Never for
replacing an MCP call whose behavior is under test.
"""

from __future__ import annotations

import os
import secrets
from typing import Any

import httpx

from .harness import id_shape_tag
from .mcp_client import AuditError


class NocoDBAdapter:
    def __init__(self, api_key: str, base_url: str | None = None):
        self.api_key = api_key or ""
        self.base_url = (
            base_url
            or os.getenv("NOCODB_BASE_URL")
            or ""
        ).rstrip("/")
        if not self.base_url:
            raise AuditError("NOCODB_BASE_URL is required for snapshot/residue checks")
        self.client = httpx.Client(timeout=120.0)
        self._style = "bearer"
        self.workspace_id = ""
        self.profile: dict[str, Any] = {}
        self.own_user_id = ""
        self.snapshot_before: dict[str, Any] = {}
        self.tenant: dict[str, Any] | None = None
        self.tenant_api_key = ""
        self.tenant_failure = ""
        self.tenant_opted_out = False
        self.allowed_mutation_ids: set[tuple[str, str, str]] = set()

    # -- low level ---------------------------------------------------------

    def _auth_headers(self, style: str) -> dict[str, str]:
        if style == "jwt":
            return {"xc-auth": self.api_key, "Content-Type": "application/json"}
        return {
            "Authorization": f"Bearer {self.api_key}",
            "xc-token": self.api_key,
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        styles = [self._style] + [s for s in ("bearer", "jwt") if s != self._style]
        last: httpx.Response | None = None
        for style in styles:
            response = self.client.request(
                method, f"{self.base_url}{path}",
                headers=self._auth_headers(style), **kwargs,
            )
            last = response
            if response.status_code == 401 and style != styles[-1]:
                continue
            if response.status_code == 204:
                return {}
            if response.status_code >= 400:
                if response.status_code in (401, 403):
                    raise AuditError(
                        f"backend {method} {path} failed: {response.status_code} {response.text[:400]}"
                    )
                raise AuditError(
                    f"backend {method} {path} failed: {response.status_code} {response.text[:400]}"
                )
            self._style = style
            if not response.content:
                return {}
            return response.json()
        raise AuditError(
            f"backend {method} {path} failed: {last.status_code if last else 'no response'}"
        )

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, params=params)

    def _post(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return self._request("POST", path, json=payload or {})

    def _delete(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return self._request("DELETE", path, json=payload or {})

    def _jwt(self, method: str, path: str, token: str = "",
             **kwargs: Any) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["xc-auth"] = token
        with httpx.Client(timeout=self.client.timeout) as client:
            return client.request(
                method, f"{self.base_url}{path}", headers=headers, **kwargs
            )

    def _list_bases(self) -> list[dict[str, Any]]:
        if not self.workspace_id:
            return []
        data = self._get(f"/api/v2/meta/workspaces/{self.workspace_id}/bases")
        if isinstance(data, dict):
            return [b for b in data.get("list", []) if isinstance(b, dict)]
        return data if isinstance(data, list) else []

    # -- snapshot ----------------------------------------------------------

    RESOURCE_TYPES = (
        "workspaces", "bases", "tables", "fields", "records", "views",
        "columns", "filters", "sorts", "hooks", "comments", "documents",
        "shared_views", "shared_projects",
    )

    @staticmethod
    def _list_from(data: Any) -> list[Any]:
        if isinstance(data, dict):
            for key in ("list", "records", "items", "results"):
                value = data.get(key)
                if isinstance(value, list):
                    return value
            return []
        return data if isinstance(data, list) else []

    @staticmethod
    def _empty_resources() -> dict[str, dict[str, Any]]:
        return {
            name: {"ids": set(), "titles": {}, "count": 0}
            for name in NocoDBAdapter.RESOURCE_TYPES
        }

    @staticmethod
    def _add_resource(resources: dict[str, dict[str, Any]], name: str,
                      key: Any, title: Any = "") -> None:
        text_key = str(key)
        resources[name]["ids"].add(text_key)
        if title:
            resources[name]["titles"][text_key] = str(title)

    @staticmethod
    def _walk_filter_nodes(data: Any) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("id") is not None and (
                    "field_id" in node or "operator" in node
                    or "filters" in node or "group_operator" in node
                ):
                    nodes.append(node)
                children = node.get("filters")
                if isinstance(children, dict):
                    walk(children)
                elif isinstance(children, list):
                    for child in children:
                        walk(child)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        if isinstance(data, dict) and "list" in data:
            walk(data["list"])
        else:
            walk(data)
        return nodes

    def snapshot(self) -> dict[str, Any]:
        resources = self._empty_resources()
        errors: dict[str, str] = {}

        def fetch(label: str, fn: Any, default: Any) -> Any:
            try:
                return fn()
            except Exception as exc:
                errors[label] = f"{type(exc).__name__}: {exc}"[:300]
                return default

        workspaces = fetch(
            "workspaces", lambda: self._get("/api/v3/meta/workspaces"), {}
        )
        ws_list = self._list_from(workspaces)
        if not self.workspace_id and ws_list:
            self.workspace_id = str(ws_list[0].get("id") or "")
        for workspace in ws_list:
            if isinstance(workspace, dict) and workspace.get("id"):
                self._add_resource(
                    resources, "workspaces", workspace["id"],
                    workspace.get("title") or "",
                )

        bases = fetch("bases", lambda: self._list_bases(), [])
        for base in bases:
            if not isinstance(base, dict) or base.get("id") is None:
                continue
            base_id = str(base["id"])
            base_title = str(base.get("title") or "")
            self._add_resource(resources, "bases", base_id, base_title)
            workspace_id = self.workspace_id

            documents = fetch(
                f"documents:{base_id}",
                lambda b=base_id: self._get(
                    f"/api/v2/internal/{workspace_id}/{b}",
                    params={"operation": "documentListAll"},
                ),
                [],
            )
            for document in self._list_from(documents):
                if isinstance(document, dict) and document.get("id") is not None:
                    self._add_resource(
                        resources, "documents",
                        f"{base_id}:{document['id']}", document.get("title") or "",
                    )

            shared_base = fetch(
                f"shared_projects:{base_id}",
                lambda b=base_id: self._get(f"/api/v2/meta/bases/{b}/shared"),
                {},
            )
            if isinstance(shared_base, dict) and shared_base.get("uuid"):
                self._add_resource(
                    resources, "shared_projects",
                    f"{base_id}:{shared_base['uuid']}", base_title,
                )

            tables = fetch(
                f"tables:{base_id}",
                lambda b=base_id: self._get(f"/api/v3/meta/bases/{b}/tables"),
                [],
            )
            for table in self._list_from(tables):
                if not isinstance(table, dict) or table.get("id") is None:
                    continue
                table_id = str(table["id"])
                table_title = str(table.get("title") or "")
                table_key = f"{base_id}:{table_id}"
                self._add_resource(resources, "tables", table_key, table_title)

                detail = fetch(
                    f"fields:{table_key}",
                    lambda b=base_id, t=table_id: self._get(
                        f"/api/v3/meta/bases/{b}/tables/{t}"
                    ),
                    {},
                )
                fields = detail.get("fields") if isinstance(detail, dict) else []
                for field in fields or []:
                    if isinstance(field, dict) and field.get("id") is not None:
                        self._add_resource(
                            resources, "fields",
                            f"{table_key}:{field['id']}", field.get("title") or "",
                        )

                records = fetch(
                    f"records:{table_key}",
                    lambda b=base_id, t=table_id: self._get(
                        f"/api/v3/data/{b}/{t}/records",
                        params={"page": 1, "pageSize": 1000},
                    ),
                    {},
                )
                for record in self._list_from(records):
                    if not isinstance(record, dict) or record.get("id") is None:
                        continue
                    record_id = str(record["id"])
                    record_key = f"{table_key}:{record_id}"
                    self._add_resource(resources, "records", record_key)

                    comments = fetch(
                        f"comments:{record_key}",
                        lambda t=table_id, r=record_id: self._get(
                            "/api/v2/meta/comments",
                            params={"fk_model_id": t, "row_id": r},
                        ),
                        {},
                    )
                    for comment in self._list_from(comments):
                        if isinstance(comment, dict) and comment.get("id") is not None:
                            self._add_resource(
                                resources, "comments",
                                f"{record_key}:{comment['id']}",
                            )

                views = fetch(
                    f"views:{table_key}",
                    lambda t=table_id: self._get(f"/api/v2/meta/tables/{t}/views"),
                    {},
                )
                for view in self._list_from(views):
                    if not isinstance(view, dict) or view.get("id") is None:
                        continue
                    view_id = str(view["id"])
                    view_key = f"{table_key}:{view_id}"
                    self._add_resource(
                        resources, "views", view_key, view.get("title") or ""
                    )

                    columns = fetch(
                        f"columns:{view_key}",
                        lambda v=view_id: self._get(f"/api/v2/meta/views/{v}/columns"),
                        {},
                    )
                    for column in self._list_from(columns):
                        if isinstance(column, dict) and column.get("id") is not None:
                            self._add_resource(
                                resources, "columns",
                                f"{view_key}:{column['id']}", column.get("title") or "",
                            )

                    filters = fetch(
                        f"filters:{view_key}",
                        lambda b=base_id, v=view_id: self._get(
                            f"/api/v3/meta/bases/{b}/views/{v}/filters"
                        ),
                        {},
                    )
                    for node in self._walk_filter_nodes(filters):
                        self._add_resource(
                            resources, "filters", f"{view_key}:{node['id']}"
                        )

                    sorts = fetch(
                        f"sorts:{view_key}",
                        lambda b=base_id, v=view_id: self._get(
                            f"/api/v3/meta/bases/{b}/views/{v}/sorts"
                        ),
                        {},
                    )
                    for sort in self._list_from(sorts):
                        if isinstance(sort, dict) and sort.get("id") is not None:
                            self._add_resource(
                                resources, "sorts", f"{view_key}:{sort['id']}"
                            )

                hooks = fetch(
                    f"hooks:{table_key}",
                    lambda t=table_id: self._get(f"/api/v2/meta/tables/{t}/hooks"),
                    {},
                )
                for hook in self._list_from(hooks):
                    if isinstance(hook, dict) and hook.get("id") is not None:
                        self._add_resource(
                            resources, "hooks",
                            f"{table_key}:{hook['id']}", hook.get("title") or "",
                        )

                shared_views = fetch(
                    f"shared_views:{table_key}",
                    lambda t=table_id: self._get(f"/api/v2/meta/tables/{t}/share"),
                    {},
                )
                for share in self._list_from(shared_views):
                    if isinstance(share, dict):
                        share_id = share.get("uuid") or share.get("view_id") or share.get("id")
                        if share_id is not None:
                            self._add_resource(
                                resources, "shared_views",
                                f"{table_key}:{share_id}", share.get("title") or "",
                            )

        for entry in resources.values():
            entry["count"] = len(entry["ids"])
        id_shapes: dict[str, list[str]] = {}
        for name, entry in resources.items():
            shapes = set()
            for key in entry.get("ids", set()):
                leaf = str(key).split(":")[-1]
                if name == "filters" and leaf == "root":
                    continue
                tag = id_shape_tag(leaf)
                if tag:
                    shapes.add(tag)
            id_shapes[name] = sorted(shapes)
        return {"resources": resources, "errors": errors, "id_shapes": id_shapes}

    # -- preflight / tenant ------------------------------------------------

    def preflight(self, run_id: str, full: bool = True) -> list[str]:
        warnings: list[str] = []
        try:
            me = self._get("/api/v1/auth/user/me")
            if isinstance(me, dict):
                self.profile = dict(me)
                self.own_user_id = str(me.get("id") or "")
                roles = str(me.get("roles") or "")
                self.profile["isAdmin"] = ("super" in roles or "admin" in roles.lower())
        except Exception as exc:
            warnings.append(f"identity lookup failed: {exc}")
        workspaces = self._get("/api/v3/meta/workspaces")
        ws_list = workspaces.get("list", []) if isinstance(workspaces, dict) else []
        if ws_list:
            self.workspace_id = str(ws_list[0].get("id") or "")
        else:
            warnings.append("no NocoDB workspace found for the primary user")
        if full:
            self.snapshot_before = self.snapshot()
        self.tenant_failure = ""
        opt_out = os.getenv("AUDIT_TENANT", "true").lower() in ("false", "0", "no")
        self.tenant_opted_out = opt_out
        if not opt_out:
            try:
                self._setup_tenant(run_id)
            except Exception as exc:
                self.tenant_failure = f"disposable tenant setup failed: {exc}"
                self.tenant = None
        return warnings

    def _mint_api_token(self, jwt: str, name: str) -> str:
        response = self._jwt("POST", "/api/v1/tokens", jwt, json={"name": name})
        if response.status_code >= 400:
            raise AuditError(
                f"tenant API token creation failed: {response.status_code} {response.text[:300]}"
            )
        token = str((response.json() or {}).get("token") or "")
        if not token:
            raise AuditError("tenant API token creation returned no token")
        return token

    def _setup_tenant(self, run_id: str) -> None:
        second_user = os.getenv("AUDIT_SECOND_USER", "").strip()
        second_password = os.getenv("AUDIT_SECOND_PASSWORD", "").strip()
        admin_email = os.getenv("NOCODB_ADMIN_EMAIL", "").strip()
        admin_password = os.getenv("NOCODB_ADMIN_PASSWORD", "").strip()
        if second_user and second_password:
            login = self._jwt(
                "POST", "/api/v1/auth/user/signin",
                json={"email": second_user, "password": second_password},
            )
            if login.status_code >= 400:
                raise AuditError(f"second-user login failed: {login.status_code}")
            jwt = str((login.json() or {}).get("token") or "")
            if not jwt:
                raise AuditError("second-user login returned no token")
            me = self._jwt("GET", "/api/v1/auth/user/me", jwt)
            user_id = str((me.json() or {}).get("id") or "") if me.status_code < 400 else ""
            self.tenant_api_key = self._mint_api_token(jwt, f"MCPAudit-{run_id}-key")
            self.tenant = {"user_id": user_id, "created": False}
            return
        if admin_email and admin_password:
            admin_login = self._jwt(
                "POST", "/api/v1/auth/user/signin",
                json={"email": admin_email, "password": admin_password},
            )
            if admin_login.status_code >= 400:
                raise AuditError(
                    "admin login failed before tenant signup: "
                    f"{admin_login.status_code} {admin_login.text[:200]}"
                )
            admin_jwt = str((admin_login.json() or {}).get("token") or "")
            if not admin_jwt:
                raise AuditError("admin login returned no token before tenant signup")
            email = f"mcpaudit-{run_id}@example.test"
            password = secrets.token_urlsafe(18)
            signup = self._jwt(
                "POST", "/api/v1/auth/user/signup",
                json={"email": email, "password": password},
            )
            if signup.status_code >= 400:
                raise AuditError(f"tenant signup failed: {signup.status_code} {signup.text[:200]}")
            jwt = str((signup.json() or {}).get("token") or "")
            if not jwt:
                raise AuditError("tenant signup returned no token")
            user_id = ""
            try:
                me = self._jwt("GET", "/api/v1/auth/user/me", jwt)
                if me.status_code >= 400:
                    raise AuditError(f"tenant identity lookup failed: {me.status_code}")
                user_id = str((me.json() or {}).get("id") or "")
                if not user_id:
                    raise AuditError("tenant identity lookup returned no id")
                self.tenant_api_key = self._mint_api_token(jwt, f"MCPAudit-{run_id}-key")
            except Exception as exc:
                if user_id:
                    try:
                        self._delete_tenant_user(admin_jwt, user_id)
                    except Exception as cleanup_exc:
                        raise AuditError(
                            f"{exc}; tenant cleanup failed: {cleanup_exc}"
                        ) from exc
                raise
            self.tenant = {"user_id": user_id, "created": True}
            return
        raise AuditError(
            "no disposable tenant credentials configured "
            "(set NOCODB_ADMIN_EMAIL/NOCODB_ADMIN_PASSWORD or AUDIT_SECOND_USER/AUDIT_SECOND_PASSWORD)"
        )

    def tenant_token(self) -> str:
        return self.tenant_api_key

    def _delete_tenant_user(self, admin_jwt: str, user_id: str) -> None:
        response = self._jwt("DELETE", f"/api/v1/users/{user_id}", admin_jwt)
        if response.status_code >= 400:
            raise AuditError(
                f"tenant delete failed: {response.status_code} {response.text[:200]}"
            )

    def teardown_tenant(self) -> list[str]:
        errors: list[str] = []
        tenant = self.tenant
        if not tenant:
            return errors
        user_id = tenant.get("user_id", "")
        if tenant.get("created") and user_id:
            admin_email = os.getenv("NOCODB_ADMIN_EMAIL", "").strip()
            admin_password = os.getenv("NOCODB_ADMIN_PASSWORD", "").strip()
            try:
                login = self._jwt(
                    "POST", "/api/v1/auth/user/signin",
                    json={"email": admin_email, "password": admin_password},
                )
                if login.status_code >= 400:
                    raise AuditError(f"admin login failed: {login.status_code}")
                jwt = str((login.json() or {}).get("token") or "")
                self._delete_tenant_user(jwt, user_id)
                listing = self._jwt("GET", "/api/v1/users", jwt)
                users = (listing.json() or {}).get("list", []) if listing.status_code < 400 else []
                if any(str(u.get("id")) == user_id for u in users if isinstance(u, dict)):
                    errors.append("tenant user still present after teardown")
            except Exception as exc:
                errors.append(f"tenant user teardown failed: {exc}")
        self.tenant = None
        self.tenant_api_key = ""
        return errors

    # -- residue -----------------------------------------------------------

    def residue(self, run_id: str) -> dict[str, Any]:
        prefix = f"MCPAudit-{run_id}-"
        after_snapshot = self.snapshot()
        after = after_snapshot["resources"]
        errors: dict[str, str] = dict(after_snapshot.get("errors", {}))
        before_snapshot = self.snapshot_before or {}
        before = before_snapshot.get("resources", {})
        for label, error in before_snapshot.get("errors", {}).items():
            errors.setdefault(f"before:{label}", error)
        counts: dict[str, int] = {}
        examples: dict[str, list[str]] = {}
        count_diffs: dict[str, dict[str, int]] = {}
        missing_pre_existing: dict[str, list[str]] = {}
        for name, after_entry in after.items():
            matches = [
                key for key, title in after_entry.get("titles", {}).items()
                if title.startswith(prefix)
            ]
            counts[name] = len(matches)
            if matches:
                examples[name] = sorted(matches)[:5]
            if before and name in before:
                before_entry = before[name]
                count_diffs[name] = {
                    "before": before_entry.get("count", 0),
                    "after": after_entry.get("count", 0),
                }
                missing = sorted(
                    before_entry.get("ids", set()) - after_entry.get("ids", set())
                )
                missing_pre_existing[name] = missing[:10]
        return {
            "prefix": prefix,
            "counts": counts,
            "examples": examples,
            "errors": errors,
            "count_diffs": count_diffs,
            "missing_pre_existing": missing_pre_existing,
            "side_effects": {
                "jobs": (
                    "NocoDB async export/duplicate job entries (list_jobs) are "
                    "backend-internal ephemeral records scoped to the fixture base "
                    "with no separate delete API; they are removed when the fixture "
                    "base is deleted, verified by the bases snapshot/residue gate."
                ),
            },
        }

    def close(self) -> None:
        self.client.close()
