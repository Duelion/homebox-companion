# Deployment and troubleshooting

See the [Quick Start](../README.md#-quick-start) for a basic Docker deployment and
[`.env.example`](../.env.example) for configuration variables.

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

- `HBC_QR_TRUSTED_SHORTENERS` accepts origins **without paths**. List every shortener hop. See the [local Kutt example](#local-kutt).
- `HBC_LLM_TRUSTED_ENDPOINTS` accepts full API roots **including paths**. See [shared credentials](../README.md#shared-llm-profile-credentials) before allowing a key to be reused.

## Upgrading Companion

### Existing Compose installations

You can keep your existing Compose file. If you adopt the repository example,
preserve the volume or bind mount that holds your current `/app/data`. Move any
inline `HBC_LLM_API_KEY` into the shell environment or the Compose `.env` file.
Set `HBC_HOMEBOX_URL` there too unless Homebox is reachable at the new default,
`http://homebox:7745`. Follow the [Compose configuration](#compose-configuration)
steps to validate and apply the changes.

### AI profiles that used an environment proxy

When upgrading from v3.2.2, keep your existing environment settings for the
first start. Companion saves the active profile's effective API base and
associates each saved key with its provider and API endpoint. If the active
profile had no API base, it uses the value of `HBC_LLM_API_BASE` at upgrade
time. Fallback profiles keep their own routing.

After upgrading, change the saved endpoint in **Settings**. Changing the
environment variable alone won't redirect a saved key. See
[shared LLM profile credentials](../README.md#shared-llm-profile-credentials)
for key inheritance and reuse options.

### Unavailable fallback after upgrade

A fallback that cannot inherit the primary key safely is skipped. The primary
still works. In **Settings**, edit the flagged fallback, verify its API base
and options, then enter a key for that endpoint. Clear the key only for an
intentionally keyless provider. Save and test the fallback before relying on it.

### Shortened QR labels

Companion blocks both public and private short links by default to prevent
scanned links from sending the server to unintended destinations. Direct
Homebox asset and location links and plain IDs still work without configuration.

To continue using existing short links, follow these steps.

1. Read the URL on a trusted label. For `http://kutt:3000/lamp`, the origin is `http://kutt:3000`. Use the scheme, hostname and port on the label, even if Kutt also has a different internal address.
2. Set `HBC_QR_TRUSTED_SHORTENERS` in Companion's environment. List only services you trust. Each entry permits requests to any path on that origin. Include every intermediate shortener, without paths, credentials or wildcards. Companion reads the ID from a Homebox destination without fetching it, so you can leave the final Homebox origin out.

   ```dotenv
   HBC_QR_TRUSTED_SHORTENERS=http://kutt:3000
   ```

   For multiple services, use a comma-separated list such as `https://links.example.org,http://kutt:3000`.

3. Restart Companion. With Docker Compose, put the value in the Compose `.env` file and ensure the service passes it through under `environment`, as in the updated sample.

   ```yaml
   - HBC_QR_TRUSTED_SHORTENERS=${HBC_QR_TRUSTED_SHORTENERS:-}
   ```

   Run `docker compose up -d --force-recreate homebox-companion` and scan a known label to verify the expected item or location. Existing labels can stay in use if their origin is reachable and supported.

#### Local Kutt

Private LAN addresses (RFC 1918 and IPv6 ULA), local DNS names and custom ports are supported. The hostname must resolve from Companion. For `http://kutt:3000`, the containers can share a Docker network with Kutt named `kutt`. For a printed HTTPS domain, configure that domain and ensure Companion trusts its certificate. For a private certificate authority, mount the CA bundle inside the container and set `SSL_CERT_FILE` to its path. Include public roots in the bundle if you also use public services. An OpenSSL hashed certificate directory via `SSL_CERT_DIR` is also supported.

Loopback, link-local, cloud metadata addresses and mixed public/private DNS answers remain blocked even for listed origins. If labels use `localhost` or a blocked address, switch to a reachable LAN hostname or direct Homebox links and replace those labels.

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
for version-specific expiry behavior.

Homebox requires its own stable `HBOX_AUTH_API_KEY_PEPPER` of at least 32 bytes;
changing it invalidates issued keys. Configure it on **Homebox**, never on
Companion. See the [Homebox v0.27 configuration documentation](https://github.com/sysadminsmedia/homebox/blob/v0.27.0/docs/src/content/docs/en/quick-start/configure/index.mdx).

### Chat server requirements

Browser chat contexts separate conversation history and pending approvals; they
are not accounts or access credentials. Clearing browser data creates a new chat
context. Server chat state is held in memory and expires automatically. Run a
single server worker so conversations and approvals use the same state.

## Logs

Authenticated users can view and download server and LLM debug logs from Settings.
Access uses the configured Homebox key's identity in API-key mode or the logged-in
Homebox user in username/password mode. Credentials are revalidated for access.

New entries redact configured credentials and common credential fields before
emission, and exception logs do not include diagnostic local variables. Historical
log files are not rewritten. Logs can contain inventory prompts, responses and
other sensitive details, so review exports before sharing them.
