# Homebox Companion - Unreleased

## Using the updated Docker Compose example

If you adopt the new Compose file, set `HBC_HOMEBOX_URL` in the shell or in
`.env` beside the file unless Homebox is reachable at the new default
`http://homebox:7745`. Move any inline `HBC_LLM_API_KEY` to the same environment and keep
your existing data volume. Existing deployments can keep their own Compose file.

## Check upgraded AI profiles that used an environment proxy

If you set `HBC_LLM_API_BASE` and the active profile inherited its endpoint, Companion now saves the effective proxy URL during upgrade. Some version 3 profiles stored a key without enough information to identify its original endpoint. Companion blocks these keys until you open Settings, edit the flagged profile, verify the API base and enter a replacement key or clear it. Leave the base blank only if you intend to use the provider default.

## Breaking change for shortened QR labels

Companion now blocks public and private QR short links by default. Previously a scanned link could cause the Companion server to contact unintended destinations on its network. Direct Homebox asset and location links and plain IDs continue to work without configuration.

### Keep using existing short links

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

### Local Kutt

Private LAN addresses (RFC 1918 and IPv6 ULA), local DNS names and custom ports are supported. The hostname must resolve from Companion. For `http://kutt:3000`, the containers can share a Docker network with Kutt named `kutt`. For a printed HTTPS domain, configure that domain and ensure Companion trusts its certificate. For a private certificate authority, mount the CA bundle inside the container and set `SSL_CERT_FILE` to its path. Include public roots in the bundle if you also use public services. An OpenSSL hashed certificate directory via `SSL_CERT_DIR` is also supported.

Loopback, link-local, cloud metadata addresses and mixed public/private DNS answers remain blocked even for listed origins. If labels use `localhost` or a blocked address, switch to a reachable LAN hostname or direct Homebox links and replace those labels.

Thanks to Ugur Celik (@ucsurf) for reporting the server-side request forgery (SSRF) risk in QR link resolution.
