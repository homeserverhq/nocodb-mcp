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
        self.allowed_mutation_ids: set[str] = set()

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
        return self.client.request(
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

    def snapshot(self) -> dict[str, Any]:
        workspaces = self._get("/api/v3/meta/workspaces")
        ws_list = workspaces.get("list", []) if isinstance(workspaces, dict) else []
        ws_ids = {str(w.get("id")) for w in ws_list if w.get("id")}
        bases = self._list_bases()
        return {
            "workspaces": {"ids": ws_ids, "count": len(ws_ids)},
            "bases": {
                "ids": {str(b.get("id")) for b in bases if b.get("id")},
                "titles": {str(b.get("id")): str(b.get("title") or "") for b in bases if b.get("id")},
                "count": len(bases),
            },
        }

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
        tenant_enabled = os.getenv("AUDIT_TENANT", "true").lower() not in ("false", "0", "no")
        if tenant_enabled:
            try:
                self._setup_tenant(run_id)
            except Exception as exc:
                warnings.append(f"disposable tenant setup failed: {exc}")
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
            me = self._jwt("GET", "/api/v1/auth/user/me", jwt)
            if me.status_code >= 400:
                raise AuditError(f"tenant identity lookup failed: {me.status_code}")
            user_id = str((me.json() or {}).get("id") or "")
            if not user_id:
                raise AuditError("tenant identity lookup returned no id")
            self.tenant_api_key = self._mint_api_token(jwt, f"MCPAudit-{run_id}-key")
            self.tenant = {"user_id": user_id, "created": True}
            return
        raise AuditError(
            "no disposable tenant credentials configured "
            "(set NOCODB_ADMIN_EMAIL/NOCODB_ADMIN_PASSWORD or AUDIT_SECOND_USER/AUDIT_SECOND_PASSWORD)"
        )

    def tenant_token(self) -> str:
        return self.tenant_api_key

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
                response = self._jwt("DELETE", f"/api/v1/users/{user_id}", jwt)
                if response.status_code >= 400:
                    raise AuditError(
                        f"tenant delete failed: {response.status_code} {response.text[:200]}"
                    )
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
        after = self.snapshot()
        before = self.snapshot_before or {}
        counts: dict[str, int] = {}
        examples: dict[str, list[str]] = {}
        errors: dict[str, str] = {}
        after_bases = after.get("bases", {})
        titles = after_bases.get("titles", {})
        matches = [
            base_id for base_id, title in titles.items()
            if title.startswith(prefix)
        ]
        counts["bases"] = len(matches)
        if matches:
            examples["bases"] = sorted(matches)[:5]
        count_diffs: dict[str, dict[str, int]] = {}
        missing_pre_existing: dict[str, list[str]] = {}
        if before:
            before_count = before.get("bases", {}).get("count", 0)
            after_count = after_bases.get("count", 0)
            if before_count != after_count:
                count_diffs["bases"] = {"before": before_count, "after": after_count}
            missing = sorted(
                before.get("bases", {}).get("ids", set()) - after_bases.get("ids", set())
            )
            if missing:
                missing_pre_existing["bases"] = missing[:10]
            if before.get("workspaces", {}).get("count") != after.get("workspaces", {}).get("count"):
                count_diffs["workspaces"] = {
                    "before": before.get("workspaces", {}).get("count", 0),
                    "after": after.get("workspaces", {}).get("count", 0),
                }
        return {
            "prefix": prefix,
            "counts": counts,
            "examples": examples,
            "errors": errors,
            "count_diffs": count_diffs,
            "missing_pre_existing": missing_pre_existing,
            "side_effects": {},
        }

    def close(self) -> None:
        self.client.close()
