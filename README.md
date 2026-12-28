<h1 align="center" style="margin-top: -10px;"></h1>

<div align="center">
  <a href="#"><img src=".github/assets/images/homebox-companion-icon.png" height="200"/></a>
</div>

<h1 align="center" style="margin-top: -10px;"> Homebox Companion </h1>

> **Not affiliated with the Homebox project.** This is an unofficial third-party companion app.

AI-powered companion for [Homebox](https://github.com/sysadminsmedia/homebox) inventory management.
<table align="center">
  <tr>
    <td><img src=".github/assets/images/01_select_location.png" width="180" alt="Select Location"></td>
    <td><img src=".github/assets/images/02_capture_items.png" width="180" alt="Capture Items"></td>
    <td><img src=".github/assets/images/03_review_items.png" width="180" alt="Review Items"></td>
    <td><img src=".github/assets/images/04_submit.png" width="180" alt="Submit"></td>
  </tr>
</table>

Take a photo of your stuff, and let AI identify and catalog items directly into your Homebox instance. Perfect for quickly inventorying a room, shelf, or collection.
Use the **AI Chat** to manage your inventory, find locations, or update details just by asking.

## 🔄 How It Works

```mermaid
flowchart LR
    A[Connect to Homebox<br/>Configured key or legacy login] --> B[📍 Select<br/>Location]
    B --> C[📸 Capture<br/>Photos]
    C --> D[✏️ Review &<br/>Edit Items]
    D --> E[✅ Submit to<br/>Homebox]
    
    B -.-> B1[/Browse, search,<br/>or scan QR/]
    C -.-> C1[/AI analyzes with<br/>OpenAI GPT-5/]
    D -.-> D1[/Edit names,<br/>quantities, tags/]
    
```

1. **Connect** – Enter directly with a configured Homebox API key, or use your existing Homebox credentials when no key is configured
2. **Select Location** – Browse the location tree, search, or scan a Homebox QR code
3. **Capture Photos** – Take or upload several views in one card. Choose **Add Item** for another card. The first photo is the thumbnail.
4. **AI Detection** – AI vision (via LiteLLM) identifies items, quantities, and metadata
5. **Review & Edit** – Adjust AI suggestions or ask AI to correct mistakes
6. **Submit** – Items are created in your Homebox inventory with photos attached

> *LiteLLM is the Python library we use to connect to AI providers. With the default OpenAI setup, you only need an API key; no local AI model is required.

## 💰 OpenAI Cost Estimates

| Model | Input/1M | Output/1M | Cost per 100 items | Avg Latency | Notes |
|-------|----------|-----------|---------------------|-------------|-------|
| **GPT-5.6 Luna** | $0.20 | $1.20 | **$0.019** 🏆 | ~3.4s | Cheapest in this benchmark. Measured with `reasoning_effort=none` |
| GPT-5.4 Nano | $0.20 | $1.25 | $0.024 | ~1.9s | Fastest. Good budget option |
| GPT-5.4 Mini | $0.75 | $4.50 | $0.076 | ~2.0s | Higher cost |

**GPT-5.6 Luna** is the recommended model — cheapest at $0.019/100 items with `reasoning_effort=none` in this benchmark. All three models achieved zero errors and comparable detection on the inventory classification tasks tested.

> **Benchmark methodology:** 100 API calls per model using 3 test images with extended field extraction. Costs include OpenAI automatic prompt caching (54–66% of input tokens cached). Real-world costs depend on image complexity and item count per photo.
>
> *Prices as of **2026-09-21**, measured against OpenAI's live API.*

## 📋 Requirements

Before you start, you'll need:

- **An OpenAI API key for the default setup** – Get one at [platform.openai.com](https://platform.openai.com/api-keys); other providers are experimental
- **A compatible Homebox instance** – Tested with [Homebox](https://github.com/sysadminsmedia/homebox) 0.26.2 and 0.27.1. See [compatibility notes](docs/homebox-compatibility.md).
- **A modern browser** – Safari 16.4+, Chrome/Edge 111+, or Firefox 128+

## 🚀 Quick Start

### Docker (Recommended)

> The `dev` documentation includes unreleased changes. The `:latest` image tracks
> the [latest stable release](https://github.com/Duelion/homebox-companion/releases/latest).

Create a `.env` file next to `docker-compose.yml`. Set the AI provider key and
a Homebox URL reachable from the Companion container. Replace both examples
before starting. Keep the file private.

```dotenv
HBC_LLM_API_KEY=sk-your-api-key-here
HBC_HOMEBOX_URL=http://homebox:7745
```

Use the following Compose service for a new installation. If upgrading, keep
your existing `/app/data` mount and review the [upgrade guide](docs/deployment.md#upgrading-companion).

```yaml
# docker-compose.yml
services:
  homebox-companion:
    image: ghcr.io/duelion/homebox-companion:latest
    container_name: homebox-companion
    restart: always
    environment:
      - HBC_LLM_API_KEY=${HBC_LLM_API_KEY:-}
      - HBC_HOMEBOX_URL=${HBC_HOMEBOX_URL:-http://homebox:7745}
      - HBC_HOMEBOX_API_KEY=${HBC_HOMEBOX_API_KEY:-}
      - HBC_LINK_BASE_URL
      - HBC_QR_TRUSTED_SHORTENERS=${HBC_QR_TRUSTED_SHORTENERS:-}
      - HBC_LLM_MODEL=${HBC_LLM_MODEL:-gpt-5.6-luna}
      - HBC_LLM_API_BASE
      - HBC_LLM_ALLOW_UNSAFE_MODELS=${HBC_LLM_ALLOW_UNSAFE_MODELS:-false}
      - HBC_LLM_TRUSTED_ENDPOINTS=${HBC_LLM_TRUSTED_ENDPOINTS:-}
      - HBC_LLM_TIMEOUT=${HBC_LLM_TIMEOUT:-120}
      - HBC_AI_REQUEST_TIMEOUT=${HBC_AI_REQUEST_TIMEOUT:-}
    ports:
      - 8000:8000
    volumes:
      - companion-data:/app/data
volumes:
  companion-data:
```

```bash
docker compose up -d
```

Open `http://localhost:8000` in your browser.

> **Tip:** On Docker Desktop, use `http://host.docker.internal:PORT` to reach Homebox running on the host. Native Linux Docker needs an [extra host mapping](docs/deployment.md#connecting-to-host-services).

If Homebox runs in another Compose service, put both services on the same Docker
network and use the Homebox service name, for example `http://homebox:7745`.
`localhost` from inside the Companion container refers to the Companion
container itself.

> **ARM64/Raspberry Pi:** Docker images are built for both `linux/amd64` and `linux/arm64` architectures.

### Persistent Docker settings

Mount `/app/data` to retain AI model profiles, custom fields and field preferences
across container replacement.

For file locations, backups and Docker storage repair instructions, see the
[deployment guide](docs/deployment.md#persistent-settings).

### Homebox API key or legacy login

Direct entry without a login screen requires Homebox 0.26.0 or newer. Create a key in **Homebox → Profile → API Keys** and copy its one-time token. Set it on the Companion server:

```dotenv
HBC_HOMEBOX_URL=http://your-homebox-ip:7745
HBC_HOMEBOX_API_KEY=hb_your_homebox_issued_key
```

Restart Companion after changing these values. With Docker Compose, keep the explicit `HBC_HOMEBOX_API_KEY` environment entry shown above and run `docker compose up -d --force-recreate`. A Compose `.env` file supplies interpolation values; it does not automatically pass every variable into the container.

A configured key is used only by the server. The browser receives no Homebox key and has no login, session refresh or Homebox logout action. Missing, empty or whitespace-only keys preserve the username/password flow. An invalid, expired or revoked key shows a connection error with Retry; it never falls back to a password prompt. Removing the key and restarting restores legacy login.

All people who can reach a key-mode deployment act as the key's Homebox owner.
Use a dedicated Homebox user with the intended collection permissions and control
access through your network or reverse proxy. See the
[deployment guide](docs/deployment.md#homebox-api-keys-and-access) for key rotation
and chat server requirements.

### Streamable HTTP MCP server

Connect a trusted client to `http://127.0.0.1:8000/mcp/read-only` for inventory
search, details, locations, tags, statistics and attachment metadata. The independent
`/mcp/read-write` profile adds immediate creates and updates. Deletion requires
a separate switch. Compatible hosts can also transfer JPEG, PNG and PDF attachments.
Both profiles default to off, require a server-side Homebox key and work without chat or an LLM key.

See [private MCP setup](docs/deployment.md#private-mcp-profiles) for credentials,
write retries, file support, network isolation and a Codex example. Protect the normal app separately.

### Shared settings

Authenticated Homebox users can manage shared settings, AI model profiles, custom fields and server logs without additional account configuration. In API-key mode, access uses the configured key's Homebox identity. Homebox credentials are revalidated when accessing Companion's local settings and logs.

View and download server and LLM debug logs from Settings. Logs can contain
inventory details, so share exports carefully. See the
[deployment guide](docs/deployment.md#logs) for log handling details.

### Shared LLM profile credentials

A blank key in the profile editor keeps the existing credential. The active profile
applies to everyone using Companion. Before changing where photos and chat messages go,
check the provider and the full API root, including its path.

- **Same provider and API root** — Companion keeps the saved or inherited key. With no LiteLLM endpoint overrides, the OpenAI default and `https://api.openai.com/v1` are equivalent.
- **Proxy URLs** — Enter the API root without a query string. Clients append request paths such as `/chat/completions` to the root. If your gateway needs query parameters, configure them on the gateway.
- **Another root on the same provider** — To permit key reuse, list the exact API roots in `HBC_LLM_TRUSTED_ENDPOINTS`, restart Companion and confirm the change in the editor. For example, use `https://gateway.example.com/v1` for that specific API path.
- **Other destinations** — Enter a new key or choose **Clear API key and disable inheritance**. This choice survives restarts. **Use inherited API key** restores inheritance.

For OpenAI-compatible services, clearing the key sends a non-secret placeholder to
prevent automatic key discovery. Companion rejects ambiguous provider changes.
Specify the provider prefix explicitly if prompted. When upgrading, check
[profiles that used an environment proxy](docs/deployment.md#ai-profiles-that-used-an-environment-proxy).

### Model options

**Reasoning effort** defaults to the provider setting. The picker uses the installed LiteLLM model metadata. **Unavailable** means no known levels. Use **Advanced parameters** to add validated JSON overrides to this profile. Advanced reasoning takes precedence. Model-specific parameters may still be rejected or ignored by the provider. Use **Test** to send a short connection check without saving your draft. Companion keeps control of authentication, URLs, prompts, schemas, tools, streaming, timeouts and token limits.

For a direct Cloudflare Workers AI profile using
`openai/@cf/google/gemma-4-26b-a4b-it` and
`https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1`, enter
`{"chat_template_kwargs":{"enable_thinking":false}}` in Advanced parameters. Existing profiles using the original Gemma toggle retain this option on the matching endpoint.

## ✨ Features

### AI-Powered Detection
- Identifies multiple items in a single photo
- Extracts manufacturer, model, serial number, price when visible
- Suggests tags from your existing Homebox tags
- Multi-language support

### Smart Workflow
- **One item, several angles** – Add photos to the same card. By default, Companion analyzes all views together. Use **Add Item** for a different item.
- **Separate into multiple items** – Turn this on to analyze each photo independently and identify distinct objects. Multiple angles of the same object can produce duplicates. Asset ID entry is available when this option is off.
- **Quantities** – Add a hint in **Description**, such as “box of 12”, and adjust the detected quantity in Review.
- **AI corrections** – Describe the correction. Companion uses all photos currently attached to the reviewed item.
- **Custom thumbnails** – Crop and select the best image for each item

### Location Management
- Browse hierarchical location tree
- Search locations by name
- Browse direct unit counts or choose **Calculate recursive totals** to include nested locations and container contents. Detailed counts expire after five minutes. If the inventory request fails, direct counts remain available.
- Use **Place Inside a Container** to choose a child location or a parent item. The browser remembers the **All**, **Locations** or **Items** filter.
- Scan Homebox QR codes
- Create new locations on the fly
- Keep parent containers and physical locations separate on Homebox 0.27+

### Customization
- Configure how AI formats each field (name style, description format, etc.)
- Set a default tag for all detected items
- Define custom Homebox fields with AI instructions (the AI populates them during detection)

### Chat Assistant
- **Natural language queries** – Ask questions like "How many items do I have?" or "List my tags"
- **Inventory actions** – Create, update, move, or delete items through conversation
- **Approval workflow** – Review and approve AI-proposed changes before they're applied
- **Streaming responses** – Real-time AI responses with tool execution feedback

<details>
<summary>Available Tools</summary>

The following tools are available to the chat assistant.

**Read-Only** (auto-execute):
| Tool | Description |
|------|-------------|
| `list_locations` | List all locations |
| `get_location` | Get location details with children |
| `list_tags` | List all tags |
| `list_items` | List items with filtering/pagination |
| `search_items` | Search items by text query |
| `get_item` | Get full item details |
| `get_item_by_asset_id` | Look up item by asset ID |
| `get_item_path` | Get item's full location path |
| `get_location_tree` | Get hierarchical location tree |
| `get_statistics` | Get inventory statistics |
| `get_statistics_by_location` | Item counts by location |
| `get_inventory_statistics` | Exact filtered record counts, field completeness and numeric summaries |
| `get_statistics_by_tag` | Item counts by tag |
| `get_attachment` | Get attachment content |

**Write** (requires approval):
| Tool | Description |
|------|-------------|
| `create_item` | Create a new item |
| `update_item` | Update item fields |
| `create_location` | Create a new location |
| `update_location` | Update location details |
| `create_tag` | Create a new tag |
| `update_tag` | Update tag details |
| `upload_attachment` | Upload attachment to item |
| `ensure_asset_ids` | Assign asset IDs to all items |

**Destructive** (requires approval):
| Tool | Description |
|------|-------------|
| `delete_item` | Delete an item |
| `delete_location` | Delete a location |
| `delete_tag` | Delete a tag |

</details>

### Inventory statistics in chat

Ask for counts, missing prices or serial numbers, or sums and averages of prices or quantities. The read-only `get_inventory_statistics` tool supports exact tags, physical locations and archive filters. Use `record_count` for entries and `unit_count` for physical copies. A missing quantity makes the unit count unknown. Enter the total purchase price in Review. Companion divides it by the quantity to save a unit price in Homebox. Changing the quantity in Review keeps the total fixed. Price totals multiply purchase price by quantity by default. These totals describe current stock. They cannot reconstruct historical spending or resale value. For mixed inventories, pass known batch-priced record IDs as `batch_item_ids` with per-unit pricing. Averages divide that total by the priced quantity. Use `price_basis=per_record` for a single price covering a batch. Homebox can return zero for a missing price, so zero and missing prices are excluded from paid averages. Each tag has its own totals. For overlapping tags, `union` counts each item ID once, including all its copies. Room totals include sublocations unless `recursive=false`. Limits affect displayed links only. Arithmetic and count queries omit unpriced links by default. Single-scope price completeness returns up to 50 unpriced links by default. Each list category has a maximum of 100 links shared across tag results and the union. Truncation flags indicate omitted rows.

On two isolated local inventories of 100 records the serial completeness scan took 155 ms on 0.26.2 and 145 ms on 0.27.0. Summary prices took 9 ms and 8 ms respectively. A statistics call has a 120-second deadline. Detail reads are shared across overlapping tags within that call.

## 🤖 LLM Provider Support

Companion calls AI providers through the [LiteLLM](https://docs.litellm.ai/) Python library. The default setup uses an [OpenAI API key](https://platform.openai.com/api-keys) and requires no separate model server.

> **Fallback Support:** Configure a secondary LLM profile in Settings to try when the primary provider fails. A chat response interrupted after streaming starts may still need a retry.

<details>
<summary>Officially Supported Models</summary>

- **GPT-5.6 Luna** – Default model
- **GPT-5 nano** – Supported alternative

</details>

<details>
<summary>Using Other Providers (Experimental)</summary>

You can try other LiteLLM-compatible providers at your own risk.

**Photo scanning** requires a vision-capable model. Structured outputs are
preferred; when LiteLLM reports no schema support, the app requests JSON through
the prompt instead.

**AI Chat** needs reliable tool-call responses to query and change inventory.
Native tool calling is recommended. Companion passes tools through LiteLLM
without a separate capability precheck, and compatibility varies by model and
provider. A model working for photo scanning does not guarantee it works for chat.

**Finding model names:**

Model names are passed directly to LiteLLM. Use the exact names from LiteLLM's documentation:
- [LiteLLM Supported Models](https://docs.litellm.ai/docs/providers)

Common examples:
- OpenAI: `gpt-4o`, `gpt-4o-mini`, `gpt-5.6-luna`
- Anthropic: `claude-sonnet-4-5`, `claude-3-5-sonnet-20241022`

> **Note:** Model names must exactly match LiteLLM's expected format. Typos or incorrect formats will cause errors. Check [LiteLLM's provider documentation](https://docs.litellm.ai/docs/providers) for the correct model names.

**Running Local Models:**

You can run models locally using tools like [Ollama](https://ollama.ai/), [LM Studio](https://lmstudio.ai/), or [vLLM](https://docs.vllm.ai/). See [LiteLLM's Local Server documentation](https://docs.litellm.ai/docs/providers/ollama) for setup instructions.

Once your local server is running, configure the app:

```bash
HBC_LLM_API_KEY=any-value-works-for-local  # Just needs to be non-empty
HBC_LLM_API_BASE=http://localhost:11434     # Ollama address reachable from Companion
HBC_LLM_MODEL=ollama/llava:34b              # Your local model name
HBC_LLM_ALLOW_UNSAFE_MODELS=true            # Only if capability detection blocks your model
```

**Note:** This example assumes an unauthenticated local Ollama server. If
Companion runs in Docker, use a reachable host address or service name instead of
`localhost`. Local models need vision for scanning and reliable tool calls for
chat. Performance and accuracy vary widely.

**⚠️ Important:** Other providers (Anthropic, Google, OpenRouter, local models, etc.) are **not officially supported**. If you encounter errors, we may not be able to help. Use at your own risk.

</details>

## ⚙️ Configuration

> **📝 Full reference:** See [`.env.example`](.env.example) for all available environment variables with detailed explanations and examples.

Local runs read `.env` directly. With Docker Compose, add optional settings to
the service's `environment` list or configure `env_file`. A Compose `.env` file
supplies `${VARIABLE}` substitutions; it does not automatically pass every value
into the container. Explicit `environment` entries take priority over `env_file`.

Saved LLM profiles take priority over their initial environment bootstrap. Update
existing profiles in Settings; changing `HBC_LLM_MODEL` alone does not replace a
saved model. AI field preferences use current `HBC_AI_*` values after restart,
unless overridden by values saved through Settings.

Legacy `HBC_OPENAI_API_KEY` and `HBC_OPENAI_MODEL` remain fallback values for
`HBC_LLM_API_KEY` and `HBC_LLM_MODEL`. Use the newer names for new installations.

### Essential Settings

For the default OpenAI setup, supply an API key and a reachable Homebox URL. In Docker, `localhost` points to the Companion container.

| Variable | Required | Description |
|----------|----------|-------------|
| `HBC_LLM_API_KEY` | For default setup | AI provider key used when creating the initial profile |
| `HBC_HOMEBOX_URL` | If the default is unreachable | Compose defaults to `http://homebox:7745` on a shared network. Local runs default to `http://localhost:7745`. |
| `HBC_HOMEBOX_API_KEY` | No | Homebox-issued key for direct entry; empty retains legacy login. Server-only; restart after changing. |
| `HBC_QR_TRUSTED_SHORTENERS` | No | Comma-separated HTTP(S) origins for QR short links, including nonstandard ports. Empty disables short links. |
| `HBC_LINK_BASE_URL` | No | Public URL for Homebox links in chat (defaults to `HBC_HOMEBOX_URL`) |

<details>
<summary>AI, image quality and upload settings</summary>

| Variable | Default | Description |
|----------|---------|-------------|
| `HBC_LLM_MODEL` | `gpt-5.6-luna` | Model to use. Supported: `gpt-5.6-luna` (recommended), `gpt-5-nano`. |
| `HBC_LLM_API_BASE` | – | Custom API base URL (for proxies or experimental providers) |
| `HBC_LLM_TRUSTED_ENDPOINTS` | Empty | Comma-separated API roots approved for [key reuse](#shared-llm-profile-credentials) with the same provider. Include the path. |
| `HBC_LLM_ALLOW_UNSAFE_MODELS` | `false` | Skip capability validation for unrecognized models |
| `HBC_LLM_TIMEOUT` | `120` | How long the backend waits for one AI model call, in seconds |
| `HBC_AI_REQUEST_TIMEOUT` | Automatic | How long the browser waits for the whole detection, analysis, merge or correction operation, in seconds (1–86400). Unset/blank uses `HBC_LLM_TIMEOUT + 60`, bounded to 60–86400 seconds. |
| `HBC_LLM_STREAM_TIMEOUT` | `300` | Timeout for streaming AI Chat model calls, in seconds |
| `HBC_MAX_UPLOAD_SIZE_MB` | `20` | Maximum bytes per file, expressed in MiB; must be positive. |
| `HBC_MAX_REQUEST_SIZE_MB` | `100` | Maximum total API request size in MiB, including all files and multipart overhead; must be positive. |
| `HBC_IMAGE_QUALITY` | `medium` | Image quality for Homebox uploads: `raw`, `high`, `medium`, `low` |

</details>

### Advanced Settings

The browser calls Companion's API, and Companion then calls the AI model.
`HBC_LLM_TIMEOUT` controls how long the backend waits for one model call.
`HBC_AI_REQUEST_TIMEOUT` controls how long the browser waits for the whole AI
operation, including processing, queues, retries and fallback model calls.

Usually, leave `HBC_AI_REQUEST_TIMEOUT` unset: the browser automatically allows
`HBC_LLM_TIMEOUT + 60` seconds, bounded to 60–86400 seconds. For example,
`HBC_LLM_TIMEOUT=1800` allows 1860 seconds (31 minutes), with no extra configuration.
Override it only when the whole operation needs more time: setting
`HBC_AI_REQUEST_TIMEOUT=2400` allows the browser to wait 40 minutes, without
changing the backend's timeout for each model call.

Ordinary API requests retain their 60-second timeout. Cancellation still works,
and streaming chat keeps its existing timeout behavior. Restart Companion and
reload the browser after changing these values. The supplied Compose file passes
both variables from its `.env` file.

Requests exceeding the total size limit return HTTP 413. If multi-image uploads
exceed 100 MiB, increase `HBC_MAX_REQUEST_SIZE_MB`; the per-file limit still applies.
Configure matching upload limits on your reverse proxy.

<details>
<summary>Image Quality</summary>

Control compression applied to images uploaded to Homebox. Compression happens server-side during AI analysis to avoid slowing down mobile devices.

| Quality Level | Max Dimension | JPEG Quality | File Size | Use Case |
|--------------|---------------|--------------|-----------|----------|
| `raw` | No limit | Original | Largest | Full quality originals |
| `high` | 2560px | 85% | Large | Best quality, moderate size |
| `medium` | 1920px | 75% | Moderate | **Default** - balanced |
| `low` | 1280px | 60% | Smallest | Faster uploads, smaller storage |

**Example:**
```bash
HBC_IMAGE_QUALITY=high
```

**Note:** This setting only affects images uploaded to Homebox. AI analysis always uses optimized images regardless of this setting.

</details>

<details>
<summary>Capture Limits</summary>

| Variable | Default | Description |
|----------|---------|-------------|
| `HBC_CAPTURE_MAX_IMAGES` | `30` | Maximum photos per capture session |
| `HBC_CAPTURE_MAX_FILE_SIZE_MB` | `10` | Maximum file size per image in MB |

**Note:** These are experimental settings. It's advisable to keep the default values to minimize data loss risk during capture sessions.

</details>

<details>
<summary>Rate Limiting</summary>

| Variable | Default | Description |
|----------|---------|-------------|
| `HBC_RATE_LIMIT_ENABLED` | `true` | Enable throttling for photo analysis and related JSON AI requests |
| `HBC_RATE_LIMIT_RPM` | `400` | JSON AI requests per minute |
| `HBC_RATE_LIMIT_TPM` | `400000` | Estimated input tokens per minute |
| `HBC_RATE_LIMIT_BURST_MULTIPLIER` | `1.5` | Burst capacity multiplier |

These controls apply to photo analysis and related JSON AI requests. Chat and
login use separate rate limits. Match the application limits to your provider,
model and account limits; increasing them does not raise the provider's limits.

</details>

<details>
<summary>Server & Logging</summary>

| Variable | Default | Description |
|----------|---------|-------------|
| `HBC_SERVER_HOST` | `0.0.0.0` | Server bind address |
| `HBC_SERVER_PORT` | `8000` | Server port. In Docker, change the host port mapping and keep the internal port at 8000 for the health check. |
| `HBC_LOG_LEVEL` | `INFO` | Logging level |
| `HBC_DISABLE_UPDATE_CHECK` | `false` | Disable update notifications |
| `HBC_GITHUB_REPO` | `Duelion/homebox-companion` | Repository used for update checks |
| `HBC_CORS_ORIGINS` | `*` | Explicit allowed origins, comma-separated. Wildcard applies only in legacy mode; key mode defaults to same-origin. |

</details>

<details>
<summary>Chat Assistant & Self-Hosted Demo Mode</summary>

| Variable | Default | Description |
|----------|---------|-------------|
| `HBC_CHAT_ENABLED` | `true` | Enable AI Chat |
| `HBC_MCP_READ_ONLY_ENABLED` | `false` | Serve the Streamable HTTP reader with a configured Homebox key outside demo mode |
| `HBC_MCP_READ_ONLY_TOKEN` | Empty | Optional bearer token for every reader request. An empty token allows network access without authentication |
| `HBC_MCP_READ_WRITE_ENABLED` | `false` | Enable the independent reader and writer at `/mcp/read-write` |
| `HBC_MCP_READ_WRITE_TOKEN` | Empty | Optional bearer token for the writer. Anyone reaching a tokenless writer can change inventory |
| `HBC_MCP_READ_WRITE_ALLOW_DELETE` | `false` | Allow deletion of items, locations, tags and individual attachments through the writer |
| `HBC_CHAT_MAX_HISTORY` | `20` | Maximum recent messages included in model context |
| `HBC_CHAT_APPROVAL_TIMEOUT` | `300` | Seconds before pending inventory-change approvals expire |
| `HBC_CHAT_MAX_RESPONSE_TOKENS` | `0` | Maximum model response tokens for chat; `0` sets no explicit limit |
| `HBC_DEMO_MODE` | `false` | Prefill demo login, use browser-session field preferences and disable chat |

Self-hosted demo mode prefills the legacy login with `demo@example.com` / `demo`.
It does not create that account in Homebox or make inventory changes read-only.
Field preference changes stay in the browser session instead of the shared JSON.

</details>

<details>
<summary>🔒 Security Considerations (Production)</summary>

When deploying to production, review these security settings:

| Variable | Default | Production Recommendation |
|----------|---------|---------------------------|
| `HBC_CORS_ORIGINS` | `*` | Set to specific origins (e.g., `https://your-domain.com`) |
| `HBC_AUTH_RATE_LIMIT_RPM` | `10` | Login attempts per minute per IP (brute-force protection) |
| `HBC_CHAT_RATE_LIMIT_RPM` | `20` | Chat messages per minute per IP (LLM cost protection) |

**CORS Example:**
```bash
# Allow only your frontend domain
HBC_CORS_ORIGINS=https://inventory.example.com

# Multiple origins (comma-separated)
HBC_CORS_ORIGINS=https://inventory.example.com,https://admin.example.com
```

> **Note:** In legacy mode, `HBC_CORS_ORIGINS=*` allows any origin. API-key mode ignores the wildcard and permits same-origin requests plus explicitly listed origins. For a separate development frontend or reverse proxy, list its browser-facing origin. CORS and request-origin checks do not replace network or proxy access control.

</details>

<details>
<summary>🖨️ Label Printing</summary>

| Variable | Default | Description |
|----------|---------|-------------|
| `HBC_PRINT_ENABLED` | `false` | Show a "Print Label" button after items are created |

When enabled, open **See Items** after creation to find each item's **Print Label**
button. It triggers Homebox's built-in labelmaker, which generates and prints a
label via the command configured on your **Homebox server**.

**Homebox server prerequisite:** Set the `HBOX_LABEL_MAKER_PRINT_COMMAND` environment variable on your Homebox instance (e.g., `lp -d MyPrinter %s`). Without it, print requests will fail. See [Homebox documentation](https://github.com/sysadminsmedia/homebox) for details.

</details>

<details>
<summary>AI Output Customization</summary>

Custom instructions replace the default instructions for each field. Values saved in Settings take priority over environment variables.

| Variable | Description |
|----------|-------------|
| `HBC_AI_OUTPUT_LANGUAGE` | Language for AI output (default: English) |
| `HBC_AI_DEFAULT_TAG_ID` | Tag ID to auto-apply to all items. Also accepts the deprecated `HBC_AI_DEFAULT_LABEL_ID`. |
| `HBC_AI_NAME` | Custom instructions for item naming |
| `HBC_AI_DESCRIPTION` | Custom instructions for descriptions |
| `HBC_AI_QUANTITY` | Custom instructions for quantity counting |
| `HBC_AI_MANUFACTURER` | Instructions for manufacturer extraction |
| `HBC_AI_MODEL_NUMBER` | Instructions for model number extraction |
| `HBC_AI_SERIAL_NUMBER` | Instructions for serial number extraction |
| `HBC_AI_PURCHASE_PRICE` | Instructions for price extraction |
| `HBC_AI_PURCHASE_FROM` | Instructions for retailer extraction |
| `HBC_AI_NOTES` | Custom instructions for notes |
| `HBC_AI_NAMING_EXAMPLES` | Example names to guide the AI |

</details>

## 💡 Tips

- **Analyze batches in parallel** – The app processes up to 30 detection requests concurrently; speed depends on your server and AI provider.
- **Include receipts in your photos** – AI can extract purchase price and retailer from receipt images.
- **Multiple angles = better results** – Include close-ups of labels, serial numbers, or barcodes for more accurate detection.
- **Asset IDs** – Enter or scan a numeric Homebox ID, such as `032-303`; leave it blank for automatic assignment. Hyphens and leading zeros are accepted. See [Homebox compatibility](docs/homebox-compatibility.md#asset-ids) for ID limits.
- **Shortened QR links** - Direct Homebox links and plain IDs work without configuration. If your labels use a URL shortener, follow the [QR upgrade instructions](docs/deployment.md#shortened-qr-labels) to set `HBC_QR_TRUSTED_SHORTENERS`.
- **HTTPS required for QR scanning** – Native camera QR detection only works over HTTPS. On HTTP, a "Take Photo" fallback is available.
- **Webcam on desktop browsers** – Desktop browsers have no camera app to hand off to, so the Camera buttons open a camera view in the page. It needs HTTPS (or `localhost`); on plain HTTP the buttons open the file chooser as before. If the camera is blocked or missing, the view offers the file chooser instead.
- **Use the Settings page** – Customize AI behavior, define custom fields, and manage LLM profiles without restarting.
- **Long press to confirm all** – On the review screen, long-press the confirm button, then choose **Confirm All** to accept the remaining valid items.

## Security

[Report a vulnerability privately](https://github.com/Duelion/homebox-companion/security/advisories/new). Please keep security details out of public issues and discussions.

## Development

Open pull requests against `dev`.

Use Python 3.14+, Node 26.15.1 (matching CI and the Docker frontend builder),
uv 0.9.17+ (CI and Docker use 0.14.0), and locked installs:

```bash
uv sync --locked
cd frontend
npm ci
cd ..
uv run prek install
```

The pre-commit hook checks staged Python files with Ruff and checks frontend lint
and formatting when frontend files change. It does not modify or stage files.
Use `uv run prek run --all-files` to check the whole repository. Local frontend
verification is `npm --prefix frontend run verify`. Python checks matching CI are:

```bash
uv run ruff check .
uv run ruff format --check .
uv run ty check --error-on-warning
uv run deptry .
uv run pytest
```

Python uses Ruff formatting and ty for type checking. Vulture remains an occasional manual dead-code review tool:
`uv run vulture --sort-by-size`. Dependency audits run weekly and on dependency PRs, outside local hooks.

Pull requests and pushes to `dev` run the quick Python and frontend checks.
Pushes to `main` and manual **Validate** runs also build the frontend and run
browser, visual, Homebox integration and production storage tests. These checks
require no paid LLM calls. Release builds reuse or wait for full validation of
the exact commit and run it themselves if none exists. See the
[testing guide](tests/README.md) for local commands and release behavior.

Frontend design tokens and reusable utilities live in `frontend/src/app.css`.
Use the semantic color, typography, spacing, and touch-target tokens when styling
components. Svelte style blocks that use Tailwind directives reference this
stylesheet with `@reference`; ordinary CSS can use its theme variables, such as
`var(--color-primary-500)`. Keep canvas drawing colors in
`frontend/src/lib/utils/canvas-colors.ts` synchronized with these tokens.
Tailwind 4's CSS browser baseline is Safari 16.4+, Chrome 111+, and Firefox 128+.
For workflow ownership, Svelte state, authentication transport, and frontend
styling conventions, see [the frontend architecture guide](docs/frontend-architecture.md).

For a deliberate Python dependency refresh, run `uv sync --upgrade`;
routine installs use the committed lockfile with `uv sync --locked`.
For frontend updates, verify compatibility, update the lockfile, and rerun the
checks and `npm audit`. Dependency updates have no minimum release-age requirement.

## 📄 License

This project is licensed under the GNU General Public License v3.0 - see the [LICENSE](LICENSE) file for details.

## 🙏 Acknowledgments

- [Homebox](https://github.com/sysadminsmedia/homebox) – The inventory system this app extends
- [OpenAI](https://openai.com) – Vision AI capabilities (GPT models)
- [LiteLLM](https://docs.litellm.ai/) – LLM provider abstraction layer
- [FastAPI](https://fastapi.tiangolo.com) & [SvelteKit](https://kit.svelte.dev) – Backend & frontend frameworks

Thanks to Oleg Kostin (@kostinos) for the location, inventory statistics, grouped capture and Workers AI contributions in #203, #207, #208 and #202, and to Peter Wilfahrt (@p-w) for the credential protection fix in #205.

Thanks to Ugur Celik (@ucsurf) for reporting the server-side request forgery (SSRF) risk in QR link resolution.

<p align="center"> <a href="https://buymeacoffee.com/duelion" target="_blank" rel="noopener noreferrer"> <img src="https://cdn.buymeacoffee.com/buttons/v2/default-red.png" alt="Buy Me A Coffee" width="125"> </a> </p>
