# Running PersisTag behind authentik

This guide covers deploying PersisTag in `proxy` auth mode, where
[authentik](https://goauthentik.io) handles login for browser access and
PersisTag-issued API keys handle MCP/Claude client access.

## How it works

```
Browser ──► authentik outpost ──► nginx/Traefik ──► PersisTag
                                   (injects X-authentik-uid header)

Claude/MCP ──► nginx/Traefik ──► PersisTag
               (pt- API key, no authentik involved)
```

In `proxy` mode PersisTag:
1. Reads the `X-authentik-uid` header (or whichever header you configure)
   and uses it as `auth_user_id` for browser sessions.
2. If that header is absent, falls back to validating a `pt-` API key —
   so MCP clients on a laptop or remote network work without going through
   authentik.

Both paths write to the **same user's memories** as long as the API key is
bound to the same UID (see [API key setup](#api-keys) below).

---

## 1. authentik setup

### 1a. Create a Proxy Provider

1. In authentik Admin → **Applications → Providers → Create**
2. Choose **Proxy Provider**
3. Set **External host** to your PersisTag domain, e.g. `https://memory.example.com`
4. Set **Authorization flow** to your default authentication flow
5. Under **Advanced protocol settings**, ensure **Token validity** is suitable
6. Save

### 1b. Create the Application

1. Admin → **Applications → Applications → Create**
2. Name: `PersisTag`
3. Slug: `persistag`
4. Provider: select the proxy provider you just created
5. Save

### 1c. Assign to an Outpost

1. Admin → **Applications → Outposts**
2. Edit your existing embedded outpost (or create a new one)
3. Add `PersisTag` to **Applications**
4. Save — the outpost will reconfigure automatically

### 1d. (Optional) Create an admin group

If you want certain authentik users to have PersisTag admin scope:

1. Admin → **Directory → Groups → Create**
2. Name: `persistag-admins`
3. Add your admin user(s) to the group
4. Set `PERSISTAG_AUTH__PROXY_ADMIN_GROUP=persistag-admins` in your `.env`

### 1e. Find your authentik UID

Your stable UID is the value authentik injects in `X-authentik-uid`. To find it:

**Option A** — check the authentik user detail page:
Admin → Directory → Users → click your user → note the **UID** field (hashed).

**Option B** — after configuring the proxy, make a test request and log it:
```bash
curl -s https://memory.example.com/api/v1/auth/mode \
  -H "Cookie: <your session cookie>" -v 2>&1 | grep -i "x-authentik"
```

You need this value when creating a PersisTag API key for MCP access.

---

## 2. Reverse proxy configuration

### nginx (recommended)

```nginx
server {
    listen 443 ssl;
    server_name memory.example.com;

    # Forward auth to authentik outpost
    location /outpost.goauthentik.io/ {
        proxy_pass https://authentik.example.com/outpost.goauthentik.io/;
        proxy_set_header Host $host;
        proxy_set_header X-Original-URL $scheme://$http_host$request_uri;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location / {
        # Strip any client-supplied X-authentik-* headers before auth check
        proxy_set_header X-authentik-uid "";
        proxy_set_header X-authentik-username "";
        proxy_set_header X-authentik-groups "";

        auth_request /outpost.goauthentik.io/auth/nginx;
        error_page 401 = @authentik_redirect;

        # Propagate identity headers from authentik auth response
        auth_request_set $authentik_uid $upstream_http_x_authentik_uid;
        auth_request_set $authentik_groups $upstream_http_x_authentik_groups;

        proxy_set_header X-authentik-uid $authentik_uid;
        proxy_set_header X-authentik-groups $authentik_groups;

        proxy_pass http://127.0.0.1:8005;
        proxy_set_header Host $host;
    }

    location @authentik_redirect {
        return 302 /outpost.goauthentik.io/start?rd=$scheme://$http_host$request_uri;
    }
}
```

> **Security note:** The `proxy_set_header X-authentik-uid ""` lines before
> `auth_request` clear any client-supplied headers. authentik also strips them
> on its side, but defence-in-depth is good practice.

### Traefik (Docker labels)

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.http.routers.persistag.rule=Host(`memory.example.com`)"
  - "traefik.http.routers.persistag.middlewares=authentik@docker"
  - "traefik.http.services.persistag.loadbalancer.server.port=8005"
```

Use the standard [authentik Traefik middleware](https://docs.goauthentik.io/add-secure-apps/providers/proxy/server_traefik/)
— it forwards `X-authentik-*` headers automatically.

---

## 3. PersisTag `.env`

```bash
PERSISTAG_AUTH__MODE=proxy
PERSISTAG_AUTH__PROXY_HEADER=X-authentik-uid
# Optional: grant admin scope to members of this authentik group
# PERSISTAG_AUTH__PROXY_ADMIN_GROUP=persistag-admins

# Master key for bootstrapping (used to create DB keys; keep secret)
PERSISTAG_AUTH__API_KEYS=<your-strong-bootstrap-key>

# Allow requests from the authentik outpost origin and your local dev UI
PERSISTAG_AUTH__ALLOWED_ORIGINS=https://memory.example.com
```

Bind PersisTag to localhost only so it is not reachable without the proxy:

```bash
# docker-compose.yml
ports:
  - "127.0.0.1:8005:8005"
```

---

## 4. API keys for MCP / Claude clients

PersisTag-issued `pt-` keys bypass authentik entirely. They are **scoped only
to PersisTag** — a compromised key cannot be used to authenticate to any other
service behind your authentik instance.

### Critical: bind the key to your real authentik UID

The key's `user_id` must match the `X-authentik-uid` value authentik injects
for your account. Otherwise browser sessions and MCP sessions write to separate
memory stores.

### Step 1 — Bootstrap with the master key

```bash
# Verify the master key works
curl -s https://memory.example.com/api/v1/auth/mode
# → {"mode":"proxy"}

curl -s https://memory.example.com/health
# → {"status":"ok","version":"0.1.0"}
```

### Step 2 — Find your authentik UID

Log into PersisTag via the browser, then call:

```bash
# While logged in via browser (session cookie) or paste your session token:
curl -s https://memory.example.com/api/v1/memories?user_id=me \
  -H "X-Api-Key: <master-key>" 2>&1
# The 403 "Access denied" response confirms auth works; your UID is in
# the authentik admin panel under Directory → Users → <your user> → UID
```

Or read it directly from authentik:
Admin → **Directory → Users → [your user]** — copy the **UID** value shown
(it looks like a long hex string, e.g. `a1b2c3d4e5f6...`).

### Step 3 — Create a PersisTag API key bound to your UID

```bash
curl -s -X POST https://memory.example.com/api/v1/admin/api-keys \
  -H "X-Api-Key: <master-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Claude laptop",
    "user_id": "<your-authentik-uid>",
    "scope": "user"
  }'
```

Response:
```json
{
  "key": "pt-XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX",
  "record": {
    "id": "...",
    "name": "Claude laptop",
    "user_id": "<your-authentik-uid>",
    "scope": "user",
    ...
  }
}
```

**Copy the `key` value now — it is shown once and never stored.**

### Step 4 — Configure Claude's MCP client

In your MCP configuration (e.g. `~/.config/claude/mcp.json` or Claude
Desktop settings):

```json
{
  "mcpServers": {
    "persistag": {
      "url": "https://memory.example.com/mcp",
      "headers": {
        "X-Api-Key": "pt-XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"
      }
    }
  }
}
```

The key goes directly to PersisTag over HTTPS. nginx/Traefik passes it
through because it is not an authentik auth header — PersisTag validates
it against its own database and maps it to your UID.

---

## 5. Access from a remote network (no direct port)

If PersisTag is only reachable through authentik (no exposed port, VPN not
available), you still have two options:

### Option A — Tunnel via VPN or SSH

Open an SSH tunnel to the server:
```bash
ssh -L 8005:127.0.0.1:8005 user@your-server
```
Then use `http://localhost:8005` as the MCP URL with your `pt-` key.

### Option B — Token from authentik (goes through the proxy)

Create an authentik service account and use its token. **Important:** the
service account must have the **same UID as your personal account bound in
the PersisTag API key** — otherwise it creates a separate memory store.

The practical way to achieve this is:

1. Do NOT create a separate service account.
2. Instead, use your **personal authentik API token**:
   Admin → **Directory → Tokens → Create token for your user** →
   set **Intent: API** → copy the token.
3. Use this token as a Bearer token to the proxy:
   ```
   Authorization: Bearer <your-authentik-api-token>
   ```
   authentik validates it, injects your real `X-authentik-uid`, and
   PersisTag sees the same UID as your browser session.
4. In MCP config:
   ```json
   {
     "headers": {
       "Authorization": "Bearer <your-authentik-api-token>"
     }
   }
   ```

> **Why not a service account?** A service account gets its own UID, so its
> memories would be separate from your browser session. Using your personal
> API token ensures both paths write to the same memory store.

---

## 6. Security checklist

- [ ] PersisTag port is NOT publicly reachable (bound to `127.0.0.1` or Docker internal network)
- [ ] nginx/Traefik strips client-supplied `X-authentik-*` headers before forwarding
- [ ] `PERSISTAG_AUTH__API_KEYS` master key is strong and not the default `persistag-dev-key`
- [ ] `pt-` API keys are stored securely (password manager, not plaintext config files)
- [ ] authentik application policy restricts PersisTag access to intended users/groups
