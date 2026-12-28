# Deployment and troubleshooting

See the [Quick Start](../README.md#-quick-start) for a basic Docker deployment and
[`.env.example`](../.env.example) for configuration variables.

Upgrade Homebox to [the supported release](homebox-compatibility.md) before updating Companion.

## Compose configuration

The repository Compose file reads `HBC_HOMEBOX_URL` from the environment or a
`.env` file next to `docker-compose.yml`. The default `http://homebox:7745` assumes a Homebox service named `homebox` on the same Docker network. For
the default AI profile, set `HBC_LLM_API_KEY` there too. Preserve your existing
data mount when updating a deployment. The repository file uses
`./homebox-companion-data` and the README example uses a named volume.

Keep the internal port at 8000 for the image health check. To serve Companion
on port 8080, change the Compose mapping to `8080:8000`. Validate the file with
`docker compose config --quiet` and apply environment changes with
`docker compose up -d --force-recreate homebox-companion`.

Two optional settings control different destinations.

- `HBC_QR_TRUSTED_SHORTENERS` accepts origins **without paths**. List every shortener hop. See the [QR upgrade instructions](#shortened-qr-labels).
- `HBC_LLM_TRUSTED_ENDPOINTS` accepts full API roots **including paths**. See [shared credentials](../README.md#shared-llm-profile-credentials) before allowing a key to be reused.

## Upgrading Companion

### Existing Compose installations

You can keep your existing Compose file and data volume. If you pinned the image
to a specific version, update the tag to `v3.3.0` first. If your QR labels use
short links, [configure your shorteners](#shortened-qr-labels) before updating.

```bash
docker compose pull homebox-companion
docker compose up -d homebox-companion
```

If you adopt the updated repository Compose example, preserve the volume or
bind mount containing your existing `/app/data` and review the
[Compose configuration](#compose-configuration).

### AI profiles that used an environment proxy

When upgrading from v3.2.2, keep your existing environment settings for the first start.

Companion automatically associates existing API keys with their current provider
and endpoint. If your active profile relies on `HBC_LLM_API_BASE`, its current
value is preserved during the upgrade. Fallback profiles keep their own routing.

After upgrading, use **Settings** to change a saved profile's endpoint.
Changing the environment variable alone won't redirect an existing saved key.
See [shared LLM profile credentials](../README.md#shared-llm-profile-credentials)
for details.

### Unavailable fallback after upgrade

If a fallback profile cannot safely inherit the primary API key, Companion
skips it and continues using the primary profile.

Edit the flagged fallback in **Settings**, verify its endpoint and enter the
appropriate API key. Clear the key if the provider doesn't require one.
Save and test the fallback before relying on it.

### Shortened QR labels

**Direct Homebox links and plain IDs still work without any changes.**

If your labels use a URL shortener, Companion now requires you to explicitly
trust it. This applies to both public and self-hosted services.

#### 1. Identify your shortener's address

Check the URL encoded in an existing trusted label.

| QR label URL | Address to configure |
|---|---|
| `https://links.example.org/lamp` | `https://links.example.org` |
| `https://short.example.com/abc123` | `https://short.example.com` |
| `http://links.lan:3000/lamp` | `http://links.lan:3000` |

Include the protocol, hostname and custom port. Omit the path.

#### 2. Configure trusted shorteners

Add the following variable to Companion's environment or your Compose `.env` file.

```dotenv
HBC_QR_TRUSTED_SHORTENERS=https://links.example.org
```

For multiple shorteners, separate their addresses with commas.

```dotenv
HBC_QR_TRUSTED_SHORTENERS=https://links.example.org,http://links.lan:3000
```

If one shortener redirects to another, include both addresses.
Only configure services you trust. Each entry permits requests to any path on that service.

You can leave out the final Homebox address. Companion extracts the ID from
the destination URL without requesting that page.

#### 3. Restart Companion

When using Docker Compose, make sure the service passes the variable through
under `environment`.

```yaml
environment:
  - HBC_QR_TRUSTED_SHORTENERS=${HBC_QR_TRUSTED_SHORTENERS:-}
```

Recreate the container after pulling the new image.

```bash
docker compose up -d --force-recreate homebox-companion
```

Scan an existing label to verify that it opens the expected item or location.

**You do not need to reprint existing labels if their shortener is reachable and supported.**

#### If a short link still fails

**Local networks**

Companion must be able to resolve and reach the hostname encoded in the QR label.
Private LAN addresses, local DNS names and custom ports are supported.

**HTTPS certificates**

Companion must trust the shortener's certificate. If you use a private certificate
authority, mount a CA bundle inside the container and set `SSL_CERT_FILE` to its
path. Include public roots if you also use public services. An OpenSSL hashed
certificate directory can also be configured through `SSL_CERT_DIR`.

**Blocked addresses**

The following remain blocked even when explicitly listed.

- Loopback addresses, including `localhost`.
- Link-local addresses.
- Cloud metadata addresses.
- DNS responses mixing public and private addresses.

If your labels use an unsupported address, replace them with a reachable LAN
address or direct Homebox links.

Thanks to Ugur Celik (@ucsurf) for reporting the server-side request forgery (SSRF) risk in QR link resolution.

## Connecting to host services

Docker Desktop provides `host.docker.internal` to reach a service running on the
host. On native Linux Docker, add this mapping to the Companion Compose service:

```yaml
extra_hosts:
  - "host.docker.internal:host-gateway"
```

Then set `HBC_HOMEBOX_URL=http://host.docker.internal:7745`, using the port where
Homebox listens. The host service must listen on an address reachable from Docker,
rather than only host loopback. The same networking rule applies to a local model
server. For another Compose service, use its service name on a shared Docker
network instead.

## Persistent settings

Mount `/app/data` to retain settings across container replacement:

| Settings | Docker storage path |
|----------|---------------------|
| LLM profiles and custom fields | `/app/data/settings.yaml` |
| Default tag, output language and AI field instructions | `/app/data/config/field_preferences.json` |

The application's `/app/config/field_preferences.json` path is a file symlink to
the JSON file in the data volume. A separate `/app/config` directory mount uses
its own JSON file instead; include that mount in backups if configured.

Field preferences are sparse overrides: hardcoded defaults → current `HBC_AI_*`
environment values → saved JSON values. Reset clears only the JSON overrides,
retaining profiles and custom fields. Invalid settings files are preserved rather
than replaced with defaults. Back up the mounted settings before changing storage
or repairing permissions.

### Storage permissions

These troubleshooting steps apply only when startup reports unwritable settings
storage. Settings saves replace files atomically, so the runtime user needs write
access to the containing directory as well as read access to saved settings.

The image runs as the non-root `appuser`. Fresh named volumes inherit the image
directory's ownership. Existing volumes and host bind mounts retain their own
permissions; the image cannot override host filesystem permissions. Startup
checks that both settings directories support creating, replacing and deleting
files before serving requests.

Stop Companion and back up the selected mount first. Obtain the UID and GID from
the exact image you deploy:

```bash
docker run --rm --entrypoint id ghcr.io/duelion/homebox-companion:latest -u
docker run --rm --entrypoint id ghcr.io/duelion/homebox-companion:latest -g
```

For a named volume, replace `YOUR_COMPANION_VOLUME` and `UID:GID` below with the
verified volume name and numeric identity from those commands. This changes only
the data directory, its settings file, and the JSON preferences directory/file
when present, preserving contents; the application continues to run non-root:

```bash
docker run --rm --user 0:0 --entrypoint sh \
  -v YOUR_COMPANION_VOLUME:/repair \
  ghcr.io/duelion/homebox-companion:latest \
  -c 'for path in /repair /repair/settings.yaml /repair/config /repair/config/field_preferences.json; do if [ -e "$path" ]; then chown UID:GID "$path" || exit; fi; done'
```

For a Linux host bind mount, verify the absolute host directory and use
`sudo chown UID:GID /absolute/companion-data`. Apply the same ownership to
`settings.yaml`, `config/`, and `config/field_preferences.json` inside that
directory when present. If `/app/config` is mounted separately, verify and repair
that mount's directory and JSON file too. Ensure the owner has write and directory
traversal permissions. For Docker Desktop bind mounts, grant the runtime account
access using the host filesystem's sharing/ACL controls.

Read-only mounts must be made writable. Do not delete settings, recursively change
ownership of unrelated directories, or grant world-write permissions as a repair.
Restart Companion after correcting the selected mount.

## Homebox API keys and access

A configured `HBC_HOMEBOX_API_KEY` is used only by the server. Everyone who can
reach Companion acts as that key's Homebox owner. Use a dedicated Homebox user
with the intended collection permissions and control access through your network
or reverse proxy.

Companion does not renew Homebox API keys automatically. Check the chosen expiry
when creating a key. To rotate it, create a replacement, update the Companion
server environment, restart Companion and verify its connection, then revoke the
old key in Homebox. See [Homebox compatibility](homebox-compatibility.md#api-key-expiry)
for the default expiry.

Homebox requires its own stable `HBOX_AUTH_API_KEY_PEPPER` of at least 32 bytes;
changing it invalidates issued keys. Configure it on **Homebox**, never on
Companion. See the [Homebox v0.27.1 configuration documentation](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/docs/src/content/docs/en/quick-start/configure/index.mdx).

### Private MCP profiles

Both profiles use Streamable HTTP and the configured Homebox key owner's current
default group. Neither depends on chat or LLM credentials. Both return 404 in demo
mode, when disabled or without a Homebox key.

| Exact path | Enable independently | Optional bearer secret | Inventory access |
| --- | --- | --- | --- |
| `/mcp/read-only` | `HBC_MCP_READ_ONLY_ENABLED` | `HBC_MCP_READ_ONLY_TOKEN` | 17 queries, plus downloads with file support |
| `/mcp/read-write` | `HBC_MCP_READ_WRITE_ENABLED` | `HBC_MCP_READ_WRITE_TOKEN` | All reader operations plus 10 creates and updates, uploads with file support and optional deletion |

All switches default to false. **A blank token opens that profile to everyone who can
reach it.** Select separate random secrets to separate privileges. Each client sends
just its profile's bearer token on every request, including file transfers. Sharing a
token grants readers the writer's permissions. Setting a token alone never enables a route.
Set `HBC_MCP_READ_WRITE_ALLOW_DELETE=true` only if writers should be able to
delete items, locations, tags, maintenance entries and individual attachments. This setting has no effect
on the reader or chat.

**Isolate the app first.** The normal Companion interface and API can change
inventory as the key owner. A reader token protects only the MCP endpoint.
For local use or a reverse proxy on the Docker host, replace the published
port in Compose with `"127.0.0.1:8000:8000"`. A native process can set
`HBC_SERVER_HOST=127.0.0.1`. Keep the app port inaccessible to remote readers.

Set these variables on the server. When using an older Compose file, forward
the profile variables in the service environment as in [docker-compose.yml](../docker-compose.yml).

```dotenv
HBC_HOMEBOX_API_KEY=hb_replace_with_a_homebox_key
HBC_MCP_READ_ONLY_ENABLED=true
HBC_MCP_READ_ONLY_TOKEN=replace_with_a_separate_random_secret
```

Clients send `Authorization: Bearer <reader token>` on every request.
Never distribute the Homebox key. **Leaving the reader token empty lets
anyone who reaches this URL read private details including notes and serial
numbers.** Use a private network and TLS for remote connections. The endpoint
accepts loopback Host values and rejects browser origins. Clients must support
static headers when the token is set.

For remote use, this Caddy example publishes just the reader on a private DNS
name. Clients must trust Caddy's internal CA. Preserve Authorization, Origin
and MCP headers, and allow streaming responses.

```caddyfile
inventory.home.arpa {
    tls internal
    handle /mcp/read-only {
        reverse_proxy 127.0.0.1:8000 {
            header_up Host 127.0.0.1:8000
        }
    }
    handle {
        respond 404
    }
}
```

Apply changes by restarting a native process with the new environment or
running `docker compose up -d --force-recreate homebox-companion` with the
existing data volume. Verify the old token gets 401 after rotation. From a
remote reader, verify the app port, `/` and `/api/version` are inaccessible.
To turn off the reader, set its enable switch to `false`, apply the change
and check that the endpoint returns 404.

For Codex, supply the reader secret in the client environment as
`HBC_MCP_READER_SECRET` and add this entry to the client configuration.
Use `https://inventory.home.arpa/mcp/read-only` when connecting via the proxy.

```toml
[mcp_servers.homebox]
url = "http://127.0.0.1:8000/mcp/read-only"
bearer_token_env_var = "HBC_MCP_READER_SECRET"
tool_timeout_sec = 330
```

Compare discovery with the [MCP tool reference](mcp.md#tool-reference).
Statistics and deletion dependency previews have 300 seconds. Other queries have 60 seconds. Allow extra
time in client and proxy timeouts. JSON requests are limited to 64 KiB. Inventory
query results have a 192 KiB budget including both structured and text copies.

#### Read limits and recovery

| Signal | What happened | How to recover |
| --- | --- | --- |
| HTTP 429, `rate_limited` | Companion admits 120 requests per rolling minute per profile and source address, including discovery and unauthorized requests. | Wait for `Retry-After`. The JSON body also gives `retry_after_seconds`. |
| Tool error `busy` | Two scans are already running on this profile. Statistics, batch reads, tree, dependency previews, custom field discovery, structural searches and physical placement reads count as scans. | Wait for `retry_after_seconds` and reduce parallel scans. Ordinary lookups have separate capacity. |
| Tool error `upstream_rate_limited` | Homebox throttled a request. Safe inventory reads share a cooldown and can retry once for delays up to five seconds. | Respect the reported delay. Never automatically issue a new write after a lost reply. |
| `upstream_timeout` or `timeout` | Homebox timed out or the tool exhausted its budget. | Narrow the selection. Follow the write recovery steps below for changes. |

The limits are local to the server process. Behind a proxy, set Uvicorn's
`FORWARDED_ALLOW_IPS` to the exact trusted proxy address as seen by the app.
Compose passes this variable through with a default of `127.0.0.1`. Export it in
the process environment for native deployments. Have the proxy replace incoming
`X-Forwarded-For` with the actual client address. Never trust `*`. If the proxy
is untrusted, callers behind it share its budget. Keep direct access blocked,
especially when a Docker gateway and proxy may share a source address.

Scans share up to ten concurrent upstream read operations per event loop.
Each page and file download checks the shared cooldown. A retry repeats only
the affected GET. Tool logs include elapsed time, upstream request counts by
route, downloaded bytes including streamed bodies, retries and cumulative
waiting time across workers. Waiting times can overlap. `upstream_429` counts
responses from Homebox and `cooldown_denials` counts reads stopped locally.
Batch logs distinguish `continued` pages from `partial` pages with failed rows
or unavailable fields. The `batch_rows` counts omit item IDs and field values.

#### Enabling writes and recovering a lost reply

Apply the same network controls before enabling the writer. Add the writer path
to the proxy only for trusted clients. To publish both profiles and the optional
transfer routes, replace `handle /mcp/read-only {` in the example with the following
two lines. Remove every path that clients should not use.

```caddyfile
    @allowed path /mcp/read-only /mcp/read-write /mcp/read-only/files /mcp/read-write/files
    handle @allowed {
```

```dotenv
HBC_MCP_READ_WRITE_ENABLED=true
HBC_MCP_READ_WRITE_TOKEN=replace_with_an_independent_random_secret
HBC_MCP_READ_WRITE_ALLOW_DELETE=false
```

The writer works alone. It executes calls immediately without chat approvals.
Use a fresh UUID `idempotency_key` for each intended change. Submit unchanged
arguments with the **same key** after a timeout, lost response or `in_progress`.
Check the structured outcome even if the tool reports an error. A conflict means
the key already belongs to a different request or scope. Restore the original
scope to inspect it. After `created_incomplete`, inspect the returned ID and
finish with an update. For `outcome_unknown` or `partial`, check Homebox and
dependent records before any further change. Never retry an ambiguous create with
a new key. Do not replay after the seven-day retention window.

Run one worker and one replica. Persist and protect `/app/data` in Docker.
If a chat creation is incomplete or uncertain, Companion blocks another creation
with the same name and destination in that conversation. Check the existing
record first. If a separate creation is actually needed, start a new conversation
after verification. The MCP writer uses the caller's idempotency key.

Browser scans, chat and MCP share `data/inventory-receipts.sqlite3`. Companion
takes an exclusive process lock beside this database at startup. A second
worker using the same data directory stops before it can recover live writes.

The browser saves each scan row's key in IndexedDB before submission. If a
reply is lost, use **Check saved results** on the summary page. This only reads
the matching receipt. Check photos and custom asset IDs in Homebox separately.
A missing receipt does not prove that Homebox rejected the item.

Only finalized receipts expire after seven days. Unresolved records stay until
reconciled. A missing volume or restoring an old backup can lose duplicate
protection. Pause writes and reconcile outstanding changes before reopening.
The collection lock serializes Companion writes only. Other Homebox clients can
still change data. Use `expected_revision` from item detail for absolute edits.

If the journal fails, stop incoming writes, restore storage and let active work
drain. Startup recovery reopens the journal and marks abandoned reservations as unknown. With Companion stopped,
inspect unresolved changes in the same data directory. Verify the original group,
target, attachments and child relationships in Homebox. Resolve only after checking
what actually happened. Use `partial` for mixed effects, `rejected` for a verified
non-write and `completed` for a verified success.

```bash
uv run python -m homebox_companion.inventory.receipts
uv run python -m homebox_companion.inventory.receipts --key UUID --resolve completed --entity-id ID --verified
```

For a completed upload, also pass `--attachment-id NEW_ID` after checking the new
attachment on the original item. Compare IDs with the saved pre-upload list.
Duplicate filenames cannot identify a new attachment. The journal records up to
100 IDs per relationship and marks truncated lists. Check the remaining records
in Homebox before resolving a receipt. A successful deletion can remain unresolved
when the effects on dependent records still need verification.

For rollback, disable the writer and remove the proxy paths, drain requests, keep
the journal and verify 404. Rotate tokens by recreating the service, then verify
401 with the old secret. Avoid downgrading across incompatible receipt versions.

#### Experimental files

Review access **before upgrading**. Readers may download private documents and
writers may upload attachments. Remove transfer paths at the proxy to block bytes
or disable the profiles. The tested [Companion File Host 1.0](../src/homebox_companion/file_host.py)
reference client uses MCP `2026-07-28` with the [files draft at de5d3fb](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/de5d3fb0e82cbc6ed3c5f2644704f6d81897106b/specification/draft/file-uploads.md).
The server uses Python MCP SDK 2.4.1. Hosts must advertise the appropriate direction
per call. Standard clients keep metadata and any authorized delete operations.
No general third-party file host compatibility is assumed.

Allow JPEG, PNG and PDF up to 8 MiB each. Transfer bytes outside the model via
a single-use GET or PUT under the same profile. Keep transfer headers private.
Targets expire after five minutes, on consumption or restart. After a lost upload
reply, start a fresh call with the same metadata, digest and UUID, omitting spent
`requestState`. A completed receipt skips transfer. Do not log bodies or headers.

**Breaking change.** The old `/api/mcp/v1` helper and Python `ToolExecutor` are
retired. Reconnect through Streamable HTTP and rediscover with `tools/list`.
Use `list_items(query=...)` for search, `get_item(asset_id=...)` for asset lookup,
and explicit `add_tag_ids` or `replace_tag_ids` for updates. No tool accepts
Homebox credentials in its arguments.

### Chat server requirements

Browser chat contexts separate conversation history and pending approvals; they
are not accounts or access credentials. Clearing browser data creates a new chat
context. Server chat state is held in memory and expires automatically. Run a
single server worker so conversations and approvals use the same state.

## Logs

Open **Settings → Logs & Debugging → View Logs**. Server files cover the whole
installation, including other collections. Each preview and download revalidates
the logged-in Homebox user or the configured Homebox key in API-key mode.
Keep Settings private and review exports before sharing. Old logs can contain
private text and credentials. Upgrading leaves historical content intact.

| Server file | Contents | Rotate at | Keep for |
| --- | --- | --- | --- |
| `homebox_companion_YYYY-MM-DD.log` | Application events in plain text | 50 MB | 7 days |
| `llm_debug_YYYY-MM-DD.log` | Chat and vision diagnostics in JSON lines | 10 MB | 3 days |
| `mcp_YYYY-MM-DD.log` | External MCP activity in JSON lines | 10 MB | 7 days |

Companion creates each file on the first event for that server-local date.
Structured timestamps use UTC and the viewer shows local time. Files live in
`logs/` under the working directory (`/app/logs` in Docker). The default
Compose setup keeps these files in the container. Replacing it can remove them.
Companion checks file modification times at startup and on rotation of that
channel, so idle files can remain past the retention period. Size-rotated
segments stay available on disk until cleanup.

Settings previews up to 300 recent lines within 512 KiB. Expand a structured
event to inspect its JSON. Use the request ID to match events to the application
log. Incomplete or older entries that cannot be parsed stay hidden until you
select **Show unreadable lines**. They may contain private text.
Filters apply only to the preview. **Download** saves the entire displayed
file including subsequent appends up to the start of the download. If rotation
replaces that file, refresh to select the new one.

The browser log buffer lives in memory. Reloading, signing out or changing
collections clears it. The chat transcript and MCP write receipts have their own
storage. Clearing a conversation leaves server diagnostics and receipts intact.

### LLM diagnostics

New LLM events record metadata such as interaction type, model, duration, counts,
token usage when available and error type. These summaries remain enabled at
every log level. Chat records always omit conversation text and tool arguments.

To troubleshoot vision or JSON repair, temporarily set `HBC_LOG_LLM_CONTENT=true`
**and** `HBC_LOG_LEVEL=DEBUG` or `TRACE`, then restart Companion. This allows
short original vision prompts and responses in the dedicated LLM file.
Generated repair prompts are omitted. Logged text can include inventory data
and instructions. Companion omits image blocks and oversized content, masks
known credentials, and keeps structured activity out of its console and
application log. Disable the flag and restart after troubleshooting. Review
any reverse proxy or external server access logs separately.

### MCP activity

Open **Settings → Logs & Debugging → View Logs → MCP Activity**. The panel
shows recent activity in the latest file. Filter them by tool, endpoint,
action or result. Expand an event for its JSON details. Refresh to fetch new
events. Download saves the complete file for the displayed date, regardless of
filters. The panel uses local time and the file stores UTC timestamps.

`HBC_LOG_LEVEL` controls MCP event detail. At `WARNING` or higher, ordinary
tool events are suppressed.

| `HBC_LOG_LEVEL` | MCP detail |
| --- | --- |
| `INFO` (default) | Tool, endpoint, request and group IDs, result, duration, upstream counts, retries, rate limits, waits, batch counts and result size. Includes access failures and file transfer outcomes. |
| `DEBUG` | Adds recognized argument names, page numbers, page size, continuation presence and batch size where supplied. |
| `TRACE` | Adds collection binding time and cumulative time to Homebox response headers by route. Parallel timings can overlap. |

`response_bytes` measures one JSON result before the MCP envelope. `received_bytes`
measures upstream traffic. Activity omits raw arguments, inventory text, credentials,
file contents and transfer tickets. A successful download tool call issues a ticket.
Look for the separate download event to confirm the host used it.

For writes, `replay` indicates whether the journal returned an existing result.
The short `receipt_ref` matches the offline [receipt inspection output](#enabling-writes-and-recovering-a-lost-reply)
without exposing the original write key. It cannot authorize retries or resolve
a receipt. Keep the original UUID and follow the recovery procedure for uncertain
outcomes. The SQLite journal has its own retention rules.
