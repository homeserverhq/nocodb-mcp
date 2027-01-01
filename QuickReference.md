# Quick Reference — NocoDB MCP Server

> Committed project quickstart notes. Contains NO secrets. Never paste API
> keys, tokens, or passwords here; use `$API_KEY`/env vars.

## Durable Facts
| Item | Value |
|------|-------|
| MCP port | `MCP_SERVER_PORT` (e.g. 9428) |
| Internal base URL | `NOCODB_BASE_URL` (e.g. `http://mcpdev-nocodb-<task>-app:8080`) |
| Public URL | `NOCODB_PUBLIC_URL` (e.g. `http://public.nocodb.local`, defaults to `NOCODB_BASE_URL`) |
| Auth scheme | Caller sends `Authorization: Bearer <api-token>`; NocoDB CE accepts API tokens as Bearer (also `xc-token`). Admin JWT routes use `xc-auth` during bootstrap only. |
| API quirks | Fresh NocoDB CE volume has SQLite embedded (`/usr/app/data`), workspaces at `/api/v3/meta/workspaces`; bases at `/api/v2/meta/bases`; tables/fields at `/api/v3/meta/bases/{base}/...`; records at `/api/v3/data/{base}/{table}/records`; docs via `/api/v2/internal/{workspace}/{project}?operation=document*`; repeat deletes return 404/422 for bases/tables/fields/records/views/sorts/hooks/comments/documents; filters return 400 on repeat while shared links/unlink no-op; `remove_field_options` repeat no-ops while another choice remains and returns 400 validation error for the last remaining choice; API tokens are minted via `POST /api/v1/tokens` with an admin `xc-auth` JWT (`/api/v3/meta/tokens` requires a license); shared-project `url` and attachment `path`/`signedPath` anchored to the internal origin or `download/`/`dltemp/` prefixes are rewritten to `NOCODB_PUBLIC_URL` (arbitrary record fields named `path`/`url`/`link`/`href` are not rewritten) |
| Key API paths | `/api/v1/health`, `/api/v1/auth/user/signup`, `/api/v1/auth/user/signin`, `/api/v1/tokens`, `/api/v1/users`, `/api/v3/meta/workspaces`, `/api/v2/meta/bases`, `/api/v3/meta/bases/*`, `/api/v3/data/*`, `/api/v2/meta/*`, `/api/v2/internal/*`, `/api/v2/jobs/*` |
| Smoke / audit commands | see below |

## Disposable Dev Stack (dind — §3M)
```bash
export DOCKER_HOST="${DOCKER_HOST:?point at the dind daemon}"
TASK_ID="<short-id>"
OWNER="<agent-name>"
NET="mcpdev-nocodb-${TASK_ID}"
APP="mcpdev-nocodb-${TASK_ID}-app"
docker network create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "$NET"
docker volume create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "mcpdev-nocodb-${TASK_ID}-data"
docker run -d --name "$APP" --network "$NET" \
  --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -e NC_AUTH_JWT_SECRET="$(openssl rand -hex 24)" \
  -e NC_DISABLE_TELEMETRY=true \
  -v "mcpdev-nocodb-${TASK_ID}-data:/usr/app/data" \
  nocodb/nocodb:latest
# Readiness: poll HTTP 200 {"message":"OK"} (about 6-10s cold)
until docker run --rm --network "$NET" curlimages/curl:8.11.0 -sS -m 3 \
  "http://${APP}:8080/api/v1/health" | grep -q OK; do sleep 1; done
# Bootstrap once on a fresh volume (generated values only in
# ${HOME}/.mcpdev/${TASK_ID}/sandbox.env or /tmp/mcpdev/${TASK_ID}/sandbox.env, chmod 600):
#   POST /api/v1/auth/user/signup {"email","password"} -> JWT
#   POST /api/v1/auth/user/signin {"email","password"} -> JWT
#   POST /api/v1/tokens (xc-auth: <JWT>) {"name":"mcpdev-${TASK_ID}-token"} -> API token
# Use the API token as API_KEY (works as Authorization: Bearer for MCP calls).
# Never commit generated values; pass backend URL by task-network container name.
```

## Build & Run MCP Server (task network)
```bash
docker build --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -t "nocodb-mcp:${TASK_ID}" /repos/nocodb-mcp
MCP_CONTAINER="mcpdev-nocodb-${TASK_ID}-mcp"
docker rm -f "$MCP_CONTAINER" 2>/dev/null
docker run -d --name "$MCP_CONTAINER" --network "$NET" \
  --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -e NOCODB_BASE_URL="http://${APP}:8080" \
  -e NOCODB_PUBLIC_URL="http://public.nocodb.local" \
  -e MCP_SERVER_PORT=9428 \
  "nocodb-mcp:${TASK_ID}"
```

## Run Tests and Semantic Audit
```bash
docker exec "$MCP_CONTAINER" \
  env API_KEY="$API_KEY" MCP_URL="http://${MCP_CONTAINER}:9428/mcp" \
      NOCODB_BASE_URL="http://${APP}:8080" \
      NOCODB_PUBLIC_URL="http://public.nocodb.local" \
  python -m src.test_runner
docker exec "$MCP_CONTAINER" \
  env API_KEY="$API_KEY" MCP_URL="http://${MCP_CONTAINER}:9428/mcp" \
      NOCODB_BASE_URL="http://${APP}:8080" \
      NOCODB_PUBLIC_URL="http://public.nocodb.local" \
      NOCODB_ADMIN_EMAIL="$ADMIN_EMAIL" NOCODB_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
  python -m src.audit.runner --all \
      --report /tmp/nocodb-audit.md --json /tmp/nocodb-audit.json
docker exec "$MCP_CONTAINER" python -m src.audit.runner --l0
docker exec "$MCP_CONTAINER" python -m src.audit.selftest

# Optional aggregate-gate true-mode check: restart MCP with
# -e ALLOW_ALL_AGGREGATE=true and pass ALLOW_ALL_AGGREGATE=true to the audit.
```

## Teardown
```bash
docker ps -aq --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker rm -f
docker network rm "$NET" 2>/dev/null || true
docker volume ls -q --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker volume rm 2>/dev/null || true
docker images -q --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker rmi 2>/dev/null || true
rm -f "${HOME}/.mcpdev/${TASK_ID}/sandbox.env" "/tmp/mcpdev/${TASK_ID}/sandbox.env"
```

## Files
- `src/main.py` — Tool definitions, `@mcp.tool()` signatures, tags/annotations, MCP entrypoint
- `src/client.py` — NocoDB API client, projection, ISO timestamps, `NOCODB_PUBLIC_URL` rewriting
- `src/test_runner.py` — Smoke test harness
- `src/audit/` — Semantic audit suite
