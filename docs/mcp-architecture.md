# Homebox Companion MCP and chat architecture

**Approved architecture · 27 December 2026**

Based on Homebox Companion `2dcdb91c`, PsurApi `c9167c2` and MCP revision `2026-07-28`.

**Implementation status · 28 December 2026.** The shared catalog, chat approval adapter, durable receipts, independent profiles and experimental host-mediated transfers are implemented on `dev`. See [private MCP setup](deployment.md#private-mcp-profiles) for the five settings, file access and recovery procedures. The file interoperability target is Companion File Host 1.0, the [de5d3fb draft](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/de5d3fb0e82cbc6ed3c5f2644704f6d81897106b/specification/draft/file-uploads.md), Python SDK 2.4.1 and Caddy 2.10.2. The delivery table below records the original acceptance plan.

## Python integrations

The deprecated `homebox_companion.mcp` classes and registry have been removed.
Use the [inventory handlers](../src/homebox_companion/inventory/) for in-process
operations or connect through the [MCP endpoints](mcp.md).

## Decision

See the [external MCP guide](mcp.md) for current profiles and examples. A shared registration can specify an `external` contract with a separate schema, description and projection. The catalog keeps the same permission and operation name. Chat receives the original contract. The dispatcher binds the normalized intent to the same receipt format, including integer quantities from earlier receipts.

Full replacements of synchronized items and locations are blocked before the PUT. [Homebox can clear direct child overrides on any synchronized save](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/internal/data/repo/repo_entities.go#L1873-L1888).

Chat and MCP share one [Homebox 0.27.1 API contract](homebox-compatibility.md). When adopting a new stable release, update the contract and its live tests together. Keep release-specific fallbacks out of tools and adapters.

Define each tool once. Its **permission** describes its effect on inventory. Its **exposure** selects which adapters can offer it. Chat runs in process and owns the entire approval workflow. The Streamable HTTP MCP adapter executes permitted calls immediately. Both use the same inventory handlers, validation and write recovery.

**The inventory layer must work without either adapter installed.** It receives an authorized operation with typed arguments and returns a domain result. Approval cards, edits, sessions and model instructions live entirely in chat. MCP discovery and execution work even if the chat package is absent.

Every write through the catalog carries one **idempotency key per intended change**. Chat generates it when proposing a change. External clients supply it as a tool argument. The shared dispatcher reserves the key before the first Homebox mutation and records the outcome so a retry can return it safely.

Each endpoint has its own enable switch and optional bearer token. Both default to disabled. Operators can enable either endpoint alone or both together. Deletion requires a separate opt-in on the read-write endpoint. **Anyone who can reach an enabled, tokenless writer URL can read and change inventory, including deleting records when deletion is enabled.**

Ship the private reader first. Chat can keep using its current tools while the shared queries prove themselves. Move chat writes to the new dispatcher with recovery and operator support, then enable external writes. Treat binary file access as a separate upgrade decision.

```mermaid
flowchart TB
    subgraph Chat["Companion chat"]
        UI["Svelte chat and approval cards"] <-->|"Chat SSE and HTTP"| ChatAPI["FastAPI chat routes"]
        ChatAPI <--> Orchestrator["Chat orchestrator"]
        Orchestrator <--> LLM["LiteLLM"]
        Orchestrator -->|"Read"| ChatTools["Chat execution adapter"]
        Orchestrator -->|"Propose change"| Pending["Approval service"]
        Pending --> Presenters["Custom or generic card presenter"]
        Presenters -->|"Card data"| ChatAPI
        ChatAPI -->|"Approve or reject"| Pending
        Pending -->|"Approved and claimed once"| ChatTools
    end
    subgraph External["General-purpose MCP clients"]
        Host["LLM host"] -->|"Streamable HTTP"| RO["/mcp/read-only · optional read-only token"]
        Host -->|"Streamable HTTP"| RW["/mcp/read-write · optional read-write token"]
        RO --> Adapter["MCP adapter"]
        RW --> Adapter
    end
    subgraph Library["Shared inventory layer"]
        ChatTools --> Dispatch["Check allowed operation and validate input"]
        Adapter --> Dispatch
        Dispatch --> Reads["Inventory queries and statistics"]
        Dispatch --> Guard["Reserve or replay idempotency key"]
        Guard <--> DB[("Shared SQLite receipts")]
        Guard -->|"New intent only"| Lock["One mutation lock per instance and group"]
        Lock --> Writes["Inventory commands"]
        Lock --> Scan["Browser and scan writes with their own cleanup"]
        Reads --> Gateway["Request-bound HomeboxGateway"]
        Writes --> Gateway
        Scan --> Gateway
    end
    Browser["Browser and scan routes"] -->|"Share lock and placement checks"| Lock
    Gateway --> HB["Homebox"]
```

### What the existing implementations teach us

| Evidence | Design consequence |
| --- | --- |
| PsurApi's `src/psurapi/mcp/server.py`, `lifespan.py` and `tests/api/test_mcp.py` register domain tools explicitly, run two stateless profiles and test both discovery and direct invocation. Its README places both behind Tailscale. | Copy the profile split, shared runtime and wire tests. Require an explicit permission on every operation. Describe possible side effects separately in MCP hints. A network boundary alone cannot distinguish readers from writers. |
| PsurApi's paging, timing and SQLite outcome store keep results bounded and make retries easier to reason about. Its server also installs a subscription handler through a private FastMCP member. | Keep result budgets, timing and durable mutation receipts. Reserve keys before executing. Use the official SDK's public hooks. Defer snapshots, export jobs and saved queries until an inventory workflow needs them. |
| Companion's retired router served REST discovery, individual POSTs and health under `/api/mcp/v1`. It depends on chat enablement and in legacy mode accepts a Homebox token in the body. | Retire this API with a documented breaking change. A real MCP host speaks JSON-RPC to one URL per profile. Credentials stay outside tool arguments. |
| The retired Python registry had 14 reads, 8 writes and 3 deletes. The retired executor mixed function schemas, permission classification, display lookups and a placeholder token for an already-bound gateway. | Replace the registry and executor. Retain tested inventory logic. Move approval display and chat phrasing into chat. Drop token-shaped handler signatures. |
| [The approval service](../src/homebox_companion/chat/approvals.py) validates edits before claiming and checks identity and group. [The chat prompt](../src/homebox_companion/chat/llm_client.py) assumes writes return approval badges. | Preserve chat's safety properties and SSE experience. External tool descriptions contain inventory semantics only. |

## Tool registration and exposure

A single registration declares two mandatory values with **no defaults**. `Permission` classifies the operation as `READ`, `WRITE` or `DESTRUCTIVE`. `Exposure` selects `CHAT_ONLY`, `MCP_ONLY` or `BOTH`. Exposure lives in the tool registry above the inventory layer. The registry passes only the operation's name, effect, typed contract, execution budget and handler into the inventory dispatcher.

| Exposure | Permission | In-app chat | MCP read-only | MCP read-write |
| --- | --- | --- | --- | --- |
| `CHAT_ONLY` | `READ` | Execute | Hidden | Hidden |
| `CHAT_ONLY` | `WRITE` | Review card | Hidden | Hidden |
| `CHAT_ONLY` | `DESTRUCTIVE` | Confirm deletion | Hidden | Hidden |
| `MCP_ONLY` | `READ` | Hidden | Execute | Execute |
| `MCP_ONLY` | `WRITE` | Hidden | Hidden | Execute |
| `MCP_ONLY` | `DESTRUCTIVE` | Hidden | Hidden | Only if deletion is enabled |
| `BOTH` | `READ` | Execute | Execute | Execute |
| `BOTH` | `WRITE` | Review card | Hidden | Execute |
| `BOTH` | `DESTRUCTIVE` | Confirm deletion | Hidden | Only if deletion is enabled |

The table assumes enabled endpoints and authorized callers with any required transfer capabilities. All nine combinations are valid registrations. The MCP adapter applies `HBC_MCP_READ_WRITE_ALLOW_DELETE` when building the writer's allowlist. Only `delete_item`, `delete_location`, `delete_tag`, `delete_attachment` and `delete_maintenance_entry` qualify. Future destructive operations stay hidden until explicitly reviewed and added to that list. The flag never overrides `CHAT_ONLY`.

```mermaid
flowchart TD
    Tool["One typed tool registration"] --> Registry["Validate permission and exposure"]
    Registry -->|"CHAT_ONLY or BOTH"| Chat["Chat-visible tools"]
    Registry -->|"MCP_ONLY or BOTH"| MCP["MCP-visible tools"]
    Chat -->|"READ"| Reads["Execute in process"]
    Chat -->|"WRITE or DESTRUCTIVE"| Review["Chat approval service and presenters"]
    Review -->|"Approved once"| Dispatch["Shared inventory dispatcher"]
    Reads --> Dispatch
    MCP -->|"READ"| Both["Either enabled endpoint"]
    MCP -->|"WRITE"| Writer["Read-write endpoint only"]
    MCP -->|"DESTRUCTIVE"| Delete{"Listed delete tool and deletion enabled?"}
    Delete -->|"Yes"| Writer
    Delete -->|"No"| Deny["Hidden and blocked on MCP"]
    Both --> Files{"Does the host support all required transfers?"}
    Writer --> Files
    Files -->|"Yes"| Dispatch
    Files -->|"No"| Deny
```

### Tool discovery

Follow PsurApi's `src/psurapi/mcp/server.py` pattern. Each domain explicitly registers its tools. PsurApi's FastMCP `_ReadOnlyTools` transform filters both `list_tools` and `get_tool` by `readOnlyHint`. Companion uses the official SDK callbacks and derives the same two views from the shared registry. The registry's mandatory permission and exposure fields are authoritative.

1. The host can discover server capabilities with `server/discover` on the current revision. Give each profile a distinct name and short instructions for its available workflows. Keep write guidance off the reader.
2. `tools/list` returns the permitted names, descriptions, hints and schemas in stable order. Apply exposure, endpoint permissions, the delete allowlist and request-specific file support. Register only curated tools. No REST route scanning or custom tool-search call is needed.
3. `tools/call` independently applies the same filter to the requested name or alias, even on a first call without discovery. Reject unknown, hidden or stale names before resolving inventory data. A host may choose to load schemas on demand.

For example, a host connected to the reader discovers `list_items` and `get_item`. It cannot discover or invoke `update_item`, even if it remembers that name from a writer connection. Switching to an authorized writer connection makes `update_item` available immediately. There is no approval handshake.

In-process chat builds its LiteLLM function list from the chat view of the registry. A model can propose changes, but its direct execution allowlist contains reads only. Only the approval service can submit an authorized chat mutation. The MCP adapter never imports that service.

### Adding a tool

For example, this registration in `tooling/commands.py` exposes one existing domain operation to both adapters.

```python
@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def update_item(ctx: Mutation, params: c.ItemEdit) -> Outcome:
    """Update an item while preserving fields omitted from the request."""
    return await c.edit_item(ctx, params)
```

1. Implement the domain operation and strict Pydantic input and output models. Keep each handler independent of presentation and transport. Use the same registration with `Exposure.MCP_ONLY` or `Exposure.CHAT_ONLY` to restrict its audience.
2. Include the decorated function in its domain tuple in tooling/queries.py, tooling/commands.py or tooling/files.py. Both adapters filter the same REGISTRATIONS tuple. Derive the stable name, schemas and default description from the function. Reject duplicate names, missing metadata, unsupported combinations and invalid contracts at startup. Allow descriptions to be overridden in the relevant adapter without changing the shared definition.
3. Test domain behavior and visibility. The adapters generate schemas, apply their policies and supply idempotency keys as appropriate. A chat-visible mutation gets a generic card automatically. Add a chat presenter only when the action needs a richer preview or editable fields.

### Ownership and dependency direction

Paths below are relative to `src/homebox_companion/` unless prefixed with `server/`.

| Proposed owner | Responsibility |
| --- | --- |
| `tooling/catalog.py` and domain registration modules | Define `@inventory_tool` and `Exposure`. Import inventory contracts and build filtered adapter views. Keep adapter implementations out of registration modules. |
| `inventory/dispatch.py` | Define `Permission`, validate inputs and results, check operation allowlists, enforce deadlines and concurrency limits, and dispatch queries or commands. |
| `inventory/receipts.py` | Reserve write UUIDs, check ownership and arguments, save checkpoints and replay terminal results. |
| `inventory/mutations.py` | Coordinate writes by Homebox instance and group. Share the lock with browser and scan writes without requiring those routes to use catalog receipts. |
| `inventory/queries.py`, `commands.py`, `statistics.py`, `files.py` | Implement operations with a bound gateway. Support progress and mutation checkpoints. Reuse [relationships](../src/homebox_companion/homebox/relationships.py), [views](../src/homebox_companion/homebox/views.py) and [location totals](../src/homebox_companion/homebox/totals.py). |
| `chat/tools.py` and `chat/approvals.py` | Generate LiteLLM functions, distinguish proposals from reads, validate and claim edits, manage approvals and map results to chat events and history. |
| `chat/presenters.py` | Own the card registry, generic fallback, custom previews, field labels, display lookups and edit permissions. |
| `server/mcp/server.py`, `routes.py`, `files.py` | Compose SDK profiles, check optional per-profile tokens, extract write keys and map results to MCP content. |
| [server/app.py](../server/app.py) and [server/dependencies.py](../server/dependencies.py) | Wire adapters independently. Own the Homebox HTTP pool, dispatch resources and shutdown. Bind a fresh gateway and trusted execution context per invocation. |

The application constructs the allowed operations, verified identity, group, bound gateway, deadline and request ID. The model cannot set them. For a write, the adapter also supplies a UUID and an opaque value identifying who may replay the receipt. Chat binds this value to the verified conversation. The MCP writer uses a stable deployment-specific value shared by its authorized clients, since the optional bearer token does not identify individuals. Inventory checks permissions and compares the values without interpreting their origin.

Keep imports one-way. Adapters depend on tool registration and inventory. Inventory never imports `tooling`, chat, LiteLLM, FastAPI or MCP. Load each adapter and its resources independently during application startup. Running MCP alone must skip chat initialization, including session stores, presenters and the chat LLM client. Running chat alone must skip MCP routes and session managers.

Generate input schemas from the same Pydantic model with unknown fields forbidden. Only MCP write schemas expose `idempotency_key`. Chat translates existing card aliases at its boundary. Keep approval IDs, card data, editable-field lists and statuses such as `awaiting_approval` out of inventory contracts, MCP schemas, responses and instructions.

### Target catalog

| Exposure | Permission | Operations | Contract |
| --- | --- | --- | --- |
| `BOTH` | `READ` | `list_items`, `get_item` | Merge search into `list_items(query, location_id, tag_ids, page, page_size, include_archived)`. Fetch detail by exactly one item ID or asset ID. Detail paths follow structural parents. External searches can select `physicalLocationId` for resolved placement or use `structural_parent_id` for direct children even when location overrides take precedence in `parent_ids`. |
| `BOTH` | `READ` | `list_locations`, `get_location`, `list_tags` | Return IDs and disambiguating paths. Support bounded tree traversal. Ambiguous names return candidates. |
| `BOTH` | `READ` | `get_inventory_statistics` | Exact filtered counts, completeness, per-tag totals and deduplicated unions. Keep summary and evidence limits separate. External clients can use `compact=true` for record and unit counts with the same placement filters as search. |
| `BOTH` | `WRITE` | `create_item`, `update_item`, `create_location`, `update_location`, `create_tag`, `update_tag` | Mutate one entity and return its saved identity, safe changes and any warnings. Preserve all omitted fields on full replacements, including tag parents and icons. |
| `BOTH` | `READ` | `list_attachments` | List attachment metadata for one item. |
| `MCP_ONLY` | `READ` | `get_tag`, `list_entity_types`, `list_custom_fields`, `list_custom_field_values`, `get_inventory_tree` | Resolve IDs, filter values and containment. |
| `MCP_ONLY` | `READ` | `get_delete_dependencies` | Preview bounded relationship evidence and a target revision without reserving a write. |
| `MCP_ONLY` | `READ` | `get_items` | Read explicit IDs with projected detail values, presence flags and optional paths. |
| `MCP_ONLY` | `READ` | `list_maintenance_entries`, `list_templates`, `get_template` | Inspect work history, costs and defaults. |
| `MCP_ONLY` | `WRITE` | `create_maintenance_entry`, `update_maintenance_entry`, `create_from_template`, `update_attachment` | Execute a single journaled change. |
| `MCP_ONLY` | `DESTRUCTIVE` | `delete_maintenance_entry` | Verify entry and item membership before deletion. |
| `MCP_ONLY` | `READ` | `get_attachment` | Download one attachment by item and attachment ID through a compatible host. |
| `MCP_ONLY` | `WRITE` | `upload_attachment` | Attach a file supplied by the host to one existing item. |
| `MCP_ONLY` | `DESTRUCTIVE` | `delete_attachment` | Remove one verified attachment when deletion is enabled. |
| `CHAT_ONLY` | `READ` | `get_statistics` | Return Homebox dashboard totals, including warranty and group user counts. Use the shared aggregate query for filtered totals. |
| `CHAT_ONLY` | `WRITE` | `ensure_asset_ids` | Retain the existing collection-wide operation behind chat review pending a separate bulk-operation decision. |
| `BOTH` | `DESTRUCTIVE` | `delete_item`, `delete_location`, `delete_tag` | Confirm in chat. Execute directly on the MCP writer only when deletion is enabled. |

The endpoint sets the maximum permissions. The release and the requesting host determine which binary tools are usable. Counts below assume the corresponding endpoint and its commands have shipped and are enabled.

| Usable file transfer on this request | Read-only | Read-write | Read-write with deletion |
| --- | ---: | ---: | ---: |
| Neither | 17 | 27 | 32 |
| Download only | 18 | 28 | 33 |
| Upload only | 17 | 28 | 33 |
| Download and upload | 18 | 29 | 34 |

The base catalog has 17 queries, 10 create/update commands and five optional deletes. Download adds one query to either profile. Upload adds one command to the writer. These choices use the same five MCP settings.

The external variants of `list_items`, `list_locations` and `get_inventory_statistics` add field selection, root locations and combined statistics respectively. Chat keeps its own input models. The registry marks scans for admission before binding the Homebox account. Location-filtered item searches also consume a scan slot. A shared Homebox read budget limits concurrent scan work across profiles. Each scan retains its own placement and detail observations until the request ends.

### Existing tool review

This migration table covers the original 25 Python tools. See the [shared catalog](../src/homebox_companion/tooling/) for active registrations. `list_attachments` and `delete_attachment` are additions.

| Existing tools | Migration decision |
| --- | --- |
| `list_items`, `search_items`, `get_item`, `get_item_by_asset_id`, `get_item_path` | Consolidate into list and detail. Test text search, asset lookup, parent paths and direct versus physical placement before removing aliases. |
| `list_locations`, `get_location`, `get_location_tree`, `list_tags` | Fold bounded tree traversal into location queries. Preserve hierarchy and disambiguation. |
| `get_statistics`, `get_statistics_by_location`, `get_statistics_by_tag`, `get_inventory_statistics` | Expose the exact aggregate tool. Keep chat-only dashboard functions where their results differ. Verify parity on overlapping tags and nested locations. |
| Six item, location and tag create/update tools and three deletes | Keep distinct commands, shared across both adapters with the existing approval and endpoint policies. |
| `get_attachment`, `upload_attachment` | Retire the Base64 chat functions when migrating chat. Use the MCP-only transfer contracts below. |
| `ensure_asset_ids` | This can change every unassigned item. Keep [automatic assignment during scan submission](../server/api/items.py) unchanged. Before retaining a standalone tool long term, test whether users need it outside submission and whether its scope can be previewed clearly. Do not expose it as an ordinary single-item MCP write. |

Update chat prompts, aliases, README examples and tests together. Remove obsolete names only after representative conversations pass. A chat-only alias must respect the underlying operation's exposure.

### Attachments

[Chat input](../frontend/src/lib/components/ChatInput.svelte) and the [chat message API](../server/api/chat.py) accept text. Neither supplies a file to an inventory tool. Chat can answer “Which manuals are attached to the drill?” from metadata. It cannot inspect a manual's contents or upload a user file through this workflow. Keep the existing [photo submission flow](../frontend/src/lib/workflows/submission.svelte.ts) independent.

```mermaid
flowchart LR
    Chat["Text chat"] --> List["list_attachments"]
    Host["External MCP host"] --> List
    Host -->|"Compatible download capability"| Get["get_attachment"]
    Host -->|"Writer with upload capability"| Upload["upload_attachment"]
    Host -->|"Writer with deletion enabled"| Delete["delete_attachment"]
    List --> Detail["Item detail and attachment metadata"]
    Get --> Verify["Check membership and reject link downloads"]
    Delete --> Verify
    Upload --> Validate["Validate target and host-supplied file"]
    Detail --> Gateway["Bound Homebox gateway"]
    Verify --> Gateway
    Validate --> Gateway
```

**Homebox contract.** [Homebox 0.27.1](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/app/api/handlers/v1/v1_ctrl_entities_attachments.go) exposes attachment POST, GET and DELETE routes. Companion already [uploads and downloads](../src/homebox_companion/homebox/client.py) and its [upstream round-trip test](../tests/test_homebox_upstream_live.py) reads the attachment list from item detail. The gateway supports deletion and live tests cover the [supported Homebox release](homebox-compatibility.md).

- `list_attachments(item_id)` reads the item's `attachments` array. Return bounded IDs, names, categories and available type or size metadata. Keep external links metadata-only. Omit destinations even if embedded in a name, along with file bytes, storage paths and credentials.
- `get_attachment(item_id, attachment_id)` verifies membership in the bound item and group. Reject `link/url` and other non-file entries. [Homebox 0.27.1](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/app/api/handlers/v1/v1_ctrl_entities_attachments.go#L233-L243) can redirect to external URLs. Override the [client's redirect behavior](../src/homebox_companion/homebox/client.py) on this request. Reject all redirects before reading bytes, never disclose the destination and stream only a successful file response. Enforce a running byte limit even without a reliable `Content-Length`.
- `upload_attachment(item_id, file, attachment_type, idempotency_key)` validates the safe filename, declared and detected type, category, digest and byte limit. Under the collection lock, verify the item, snapshot attachment IDs and use Homebox multipart upload. Compare IDs with the updated entity. If the new attachment cannot be identified, return the known item ID and require reconciliation. [Thumbnail processing can fail after the attachment is saved](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/internal/data/repo/repo_item_attachments.go#L373-L399). Treat an ambiguous failure as `outcome_unknown`. Never substitute the item ID or repeat the upload automatically.
- `delete_attachment(item_id, attachment_id, idempotency_key)` checks fresh membership under the collection lock. Delete only that association. Never delete the item or promise physical erasure of shared files. Apply the writer's delete policy, UUID checks and receipt replay. Chat never receives this tool or its approval card.

#### File transfer and retries

**Release gate.** Keep binary tools unregistered until a pinned SDK and a named host can round-trip a photo and PDF through the deployed proxy. Evaluate the [experimental files extension](https://blog.modelcontextprotocol.io/posts/exploring-file-uploads-and-downloads-in-mcp/) using host-managed transfer outside model context. Pin the tested draft revision and review any extra proxy routes. Never accept server paths, model-supplied URLs or model-generated Base64. Future chat uploads need a file picker, message file reference and preview before changing exposure to `BOTH`.

**Request gate.** If the [draft capabilities](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/main/specification/draft/file-uploads.md#capabilities) are adopted, require MCP `2026-07-28` and compatible `io.modelcontextprotocol/files` metadata for the applicable direction (`download` or `upload`). Check every `tools/list` and `tools/call`, including continuations, replays and calls by cached name. A missing or incompatible capability hides and blocks only the affected binary tool. Legacy `2025-11-25` clients retain metadata and authorized deletion. Keep discovery uncached or vary it by profile, policy, protocol and supported directions.

**Transfer continuation and mutation replay have separate lifetimes.**

1. For a new upload, require an immutable content digest and normalized file metadata. Check for an existing matching receipt before requesting bytes. For a new intent, use the draft's `input_required` response and `_meta` transfer targets. Bind expiring `requestState` to the verified scope, group, item, direction and intent. Keep transfer credentials out of model content, logs and receipts.
2. Reauthorize the continuation and consume its state atomically at most once. Reject [reused transfer state](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/main/specification/draft/file-uploads.md#repeated-retries). Verify the digest against immutable staged bytes before reserving the write UUID. Stage outside the lock. Release staging after use or expiry, including abandoned transfers. Cancellation must invalidate outstanding references before cleanup.
3. After a lost final reply, make a fresh authorized call **without spent `requestState`**. The same UUID, caller scope, target, digest and normalized metadata can replay the completed receipt without another transfer. A different digest conflicts. A transfer reference never authorizes a second mutation.

### Read contracts and result limits

- Start with 25 items per page and cap requests at 100. Return effective filters, count, total when known, truncation and continuation. Distinguish direct placement from physical containment. Treat inventory text as untrusted data.
- Budget the full serialized response, including both MCP text and structured content. If only 10 of 25 rows fit, resume at offset 10 of that same upstream page. Bind the continuation to the collection, filters and original page size. Advance the upstream page only once all its rows have been delivered. For a single oversized row, use a compact ID and detail link or return a clear size error. Pagination over changing inventory cannot guarantee snapshot consistency.
- Only an explicit authorized detail query may return notes or serial values to a model. Statistics may report completeness. Apply separate allowlisted projections to each adapter. Keep sensitive values out of persisted chat history, browser storage, receipts and logs. A private, transient custom card may show an allowlisted value to the approving user when essential for review.

**Example.** For “Add the Tools tag to drill 032-303,” resolve the asset ID and tag ID. The business command is `update_item(item_id, add_tag_ids=[…])`. The handler merges IDs with the latest saved set. Explicit replacement uses a separate, mutually exclusive `replace_tag_ids` field. Chat previews the change. An authorized MCP writer receives the saved tags immediately. There is no MCP confirmation tool.

## Connection and privilege setup

Both profiles use the existing server-side `HBC_HOMEBOX_API_KEY`. Missing keys and demo mode disable MCP. Keep the two optional MCP tokens separate from that outbound credential. Never forward a caller's bearer token to Homebox. Reject caller-supplied Homebox credentials, upstream URLs and collection overrides, including `X-Group-Id` and `X-Tenant`.

After checking endpoint and operation permissions, resolve the Homebox account and default group via `/users/self` with the configured key alone. Bind a fresh [HomeboxGateway](../src/homebox_companion/homebox/client.py) explicitly to that verified identity and group. Reject inventory calls when either is unresolved. Revalidate before returning any saved receipt.

For chat, treat the selected `X-Group-Id` as a request. The [current dependencies](../server/dependencies.py) accept that header after verifying the account. Verify membership from fresh, unscoped Homebox `groupIds` or `list_groups` data before accessing the conversation, history, pending cards, status, approval or receipt. Check the original user and group again on follow-up requests. Deny access if membership is missing, revoked or unverifiable, even with a valid account. Never silently fall back to the default group.

### Configuration

Both endpoint switches and deletion default to `false`. Both tokens default to empty. This example allows trusted-network reads and requires a token for creates and updates. Deletion stays disabled.

```dotenv
HBC_HOMEBOX_API_KEY=hb_...

# /mcp/read-only
HBC_MCP_READ_ONLY_ENABLED=true
HBC_MCP_READ_ONLY_TOKEN=

# /mcp/read-write
HBC_MCP_READ_WRITE_ENABLED=true
HBC_MCP_READ_WRITE_TOKEN=<replace-with-a-random-secret>
HBC_MCP_READ_WRITE_ALLOW_DELETE=false
```

| `HBC_MCP_READ_ONLY_ENABLED` | `HBC_MCP_READ_WRITE_ENABLED` | Available endpoints |
| --- | --- | --- |
| `false` | `false` | Neither endpoint (default) |
| `true` | `false` | Only `/mcp/read-only` with the available queries |
| `false` | `true` | Only `/mcp/read-write` with the available queries and enabled commands |
| `true` | `true` | Both endpoints, each with its own tool catalog |

Each URL checks only its matching token. Setting a token never enables a route. An unset or empty token leaves that endpoint open to anyone who can reach it.

**The read-write endpoint works on its own.** A client using it needs only `HBC_MCP_READ_WRITE_TOKEN` when configured, even for queries. Protecting just the read-only URL while leaving the read-write URL open exposes the whole MCP catalog.

| Deployment | Read-only endpoint | Read-write endpoint |
| --- | --- | --- |
| Trusted network, queries only | Enabled, empty token | Disabled |
| Single connection for an inventory editor | Disabled | Enabled, secret A |
| Household can search, selected clients can edit | Enabled, empty token | Enabled, secret A |
| Separate reader and writer access | Enabled, secret A | Enabled, secret B |

### Optional deletion

Set `HBC_MCP_READ_WRITE_ALLOW_DELETE=true` and [apply the configuration](#applying-configuration-changes) to let **every authorized writer** delete items, locations, tags and individual attachments. The same URL and optional write token cover all writer operations. There is no additional MCP confirmation step.

| Read-write endpoint | Allow delete | Writer catalog |
| --- | --- | --- |
| Disabled | Either value | Endpoint unavailable |
| Enabled | `false` (default) | All available queries, 10 create/update commands and upload on capable hosts |
| Enabled | `true` | The same tools plus `delete_item`, `delete_location`, `delete_tag`, `delete_attachment` and `delete_maintenance_entry` |

- The flag controls these five explicit deletions only. Moving items, overwriting fields and replacing tags remain ordinary writes. The read-only endpoint and in-app chat approval policy are unaffected.
- When disabled, omit delete tools from `tools/list` and reject direct calls, aliases and receipt replays before contacting Homebox. When enabled, mark all four with `readOnlyHint=false` and `destructiveHint=true`. The server enforces the allowlist independently of these client hints.
- Warn explicitly at startup if deletion is enabled on a reachable writer without a token. Anyone with network access to that URL can then delete inventory.

**MCP annotations.** The [annotation semantics](https://modelcontextprotocol.io/specification/2026-07-28/schema) describe possible effects. Set `readOnlyHint=true` only for queries. For writes, set `destructiveHint=false` only for purely additive operations. Mark `update_item`, `update_location` and `update_tag` as potentially destructive because they can overwrite or clear data, even with deletion disabled. They remain `Permission.WRITE`. Reserve `Permission.DESTRUCTIVE` for the deletion policy. A seven-day replay window alone does not justify `idempotentHint=true`.

### Request handling

```mermaid
flowchart TD
    Request["MCP request"] --> Enabled{"Is this URL's switch enabled?"}
    Enabled -->|No| Disabled["404"]
    Enabled -->|Yes| Guard["Validate Host and any supplied Origin"]
    Guard -->|Invalid| Reject["Reject request"]
    Guard -->|Valid| Configured{"Token set for this URL?"}
    Configured -->|No| Profile["Apply endpoint permissions and deletion setting"]
    Configured -->|Yes| Match{"Bearer token matches?"}
    Match -->|No| Deny["401 before dispatch"]
    Match -->|Yes| Profile
    Profile --> Capabilities["Filter by exposure and request file capabilities"]
    Capabilities --> List["tools/list exposes permitted tools"]
    Capabilities --> Call{"tools/call permitted?"}
    Call -->|No| Hidden["Reject without contacting Homebox"]
    Call -->|Yes| Identity["Verify key owner and default group"]
    Identity --> Dispatch["Dispatch with the bound gateway"]
```

- For a protected URL, configure the client to send `Authorization: Bearer <token>` on every request, including discovery. Compare secrets in constant time. Missing, malformed or incorrect credentials return HTTP 401 with a Bearer challenge. Rotate a shared secret by replacing it on the server, [applying the configuration](#applying-configuration-changes) and updating clients that use that URL. Warn if both enabled profiles use the same nonempty token. This private deployment mode assumes clients can set a static header. It does not implement [OAuth discovery](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization).
- For a tokenless URL, rely on network controls such as a private LAN, VPN or reverse proxy. Warn at startup for each open endpoint, especially the writer. Use HTTPS or an encrypted tunnel for bearer tokens. Shared tokens identify an access level and cannot identify individual users.
- Always enforce the profile on both discovery and execution. A direct `update_item` call to the reader URL fails regardless of the headers supplied. External writes execute immediately. Browser chat keeps its existing approval checks.
- Protect the Companion UI and `/api` separately. [Configured-key mode](deployment.md#homebox-api-keys-and-access) lets anyone who can reach the normal app act as the key owner. If a client should only have MCP access, expose only the intended MCP paths through the proxy and block direct access to the app.

### Private deployment example

Ship the network isolation example with the first reader release. [Compose](../docker-compose.yml) forwards all five switches and publishes port 8000 on all interfaces by default. For a reverse proxy on the Docker host, use this service configuration with a build containing MCP. Replace the existing port mapping so the original public binding does not remain. Keep the rest of the deployment's environment settings as needed.

```yaml
services:
  homebox-companion:
    image: ${COMPANION_IMAGE:?set a tested image tag or digest}
    environment:
      HBC_HOMEBOX_URL: ${HBC_HOMEBOX_URL:?set the Homebox URL}
      HBC_HOMEBOX_API_KEY: ${HBC_HOMEBOX_API_KEY:?set the server key}
      HBC_MCP_READ_ONLY_ENABLED: ${HBC_MCP_READ_ONLY_ENABLED:-false}
      HBC_MCP_READ_ONLY_TOKEN: ${HBC_MCP_READ_ONLY_TOKEN:-}
      HBC_MCP_READ_WRITE_ENABLED: ${HBC_MCP_READ_WRITE_ENABLED:-false}
      HBC_MCP_READ_WRITE_TOKEN: ${HBC_MCP_READ_WRITE_TOKEN:-}
      HBC_MCP_READ_WRITE_ALLOW_DELETE: ${HBC_MCP_READ_WRITE_ALLOW_DELETE:-false}
    ports:
      - "127.0.0.1:8000:8000"
    volumes:
      - ./homebox-companion-data:/app/data
```

Set `COMPANION_IMAGE` in Compose to a specific tested image tag or digest. It is a Compose substitution only. Before upgrading to a release that enables file transfer, review both audiences. Existing readers, including tokenless readers, could gain access to private receipts and warranties. Writers could also upload files. Restrict or disable affected endpoints before upgrading if needed.

For a containerized proxy, omit published ports and connect the two services over a private Docker network. Limit membership to trusted containers. See [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/).

This example uses Caddy on the host and a private DNS name. Have clients trust the internal CA. Remove any path that should stay private to the host. The proxy accepts the public hostname and sets a known upstream Host. Preserve the original Origin and Authorization headers.

```caddyfile
inventory.home.arpa {
    tls internal
    @mcp path /mcp/read-only /mcp/read-write
    handle @mcp {
        reverse_proxy 127.0.0.1:8000 {
            header_up Host 127.0.0.1:8000
        }
    }
    handle {
        respond 404
    }
}
```

Use [exact path matching](https://caddyserver.com/docs/caddyfile/matchers), [reverse proxy headers](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy) and [internal TLS](https://caddyserver.com/docs/caddyfile/directives/tls). For this non-browser setup, allow the upstream Host `127.0.0.1:8000` in the SDK and allow no browser origins. If preserving the public Host, explicitly allow that hostname. Keep the UI on a separately protected route or network. Test from a device with MCP-only access to verify that the UI, `/api` and the direct app port are unreachable.

### Applying configuration changes

For a native process, restart Companion with the new environment. For Compose, update the deployment configuration and run [`docker compose up -d --force-recreate homebox-companion`](https://docs.docker.com/reference/cli/docker/compose/up/) with the same `/app/data` volume. [`docker compose restart`](https://docs.docker.com/reference/cli/docker/compose/restart/) keeps the old container environment. Apply this procedure to token rotation, feature switches and rollback.

Verify the effective policy through the proxy. A replaced token must return 401 on a still-protected URL, the new token must work, disabled endpoints must return 404 and disabled deletes must fail even by cached name. Verify retained receipts still replay under the same authorized scope and policy.

## Streamable HTTP implementation

Use the [official Python SDK's low-level Server](https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/). Companion already locks `mcp` and `mcp-types` at 2.4.1 through LiteLLM. Declare directly imported packages as direct dependencies. Use `on_list_tools` and `on_call_tool` to project the shared catalog. This avoids regenerating Python function signatures for a second registry. Use the public `on_subscriptions_listen` hook and SDK listener for clients that open a subscription. Test the acknowledgment and cancellation. Keep inventory data out of subscription broadcasts.

- **Routing.** Reserve `/mcp` and all subpaths before the root static mount even with both profiles off. Register exact ASGI routes for enabled endpoints, using the same full path in each SDK's `streamable_http_app(streamable_http_path=…, stateless_http=True)`. Return a direct 404 for disabled or unknown paths. Exclude them from SPA fallback. A bare per-profile mount can send a slashless POST to static handling and produce 405.
- **Lifecycle.** Enter each SDK session manager once in the [parent FastAPI lifespan](https://py.sdk.modelcontextprotocol.io/run/asgi/). On server shutdown, stop accepting new work and close active SDK listeners with `ListenHandler.close()` before Uvicorn waits for connections. Bound the graceful shutdown timeout. Lifespan cleanup alone runs too late for a persistent listen stream. Then close session managers, receipts and shared Homebox resources in that order. Follow [MCP graceful closure](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/subscriptions#graceful-closure).
- Target [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/changelog). Support `server/discover` and direct first calls with per-request metadata. Let the SDK handle JSON-RPC, protocol version, `Mcp-Method`, `Mcp-Name` and body consistency. Test the SDK's older `2025-11-25` initialization flow separately. Avoid a hand-written handshake, a standing GET stream or a separate legacy SSE endpoint.
- A POST can return JSON or a request-scoped SSE stream. Allow both media types, disable proxy buffering, preserve authorization and protocol headers, and report scan progress when requested. Stop reads promptly on disconnect. A disconnected writer may have already committed. See [Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http) and [subscriptions](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/subscriptions).
- Configure SDK `TransportSecuritySettings` explicitly. Validate Host and any supplied Origin against allowlists, defaulting to loopback for local use. Reject invalid origins with 403 even when credentials are missing. Non-browser clients may omit Origin. Preserve these checks through outer CORS handling, including preflight. Trust forwarding headers only from configured proxies. The existing Companion browser guard covers `/api/` only.
- Publish an ordered catalog, private discovery cache hints with `ttlMs=0` initially, accurate read-only, destructive and idempotency annotations, and typed input and object-shaped output schemas compatible with both revisions. Validate replayed results against the published output contract after any supported migration. Return bounded `structuredContent` plus serialized JSON text for compatibility. For file operations serialize metadata only, keeping file transfer out of both representations. Unknown tools and malformed envelopes are protocol errors. Validation and domain failures use `isError: true` with a safe code, message and recovery guidance. See [MCP tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).
- Rate-limit by source IP and profile. Limit request size, concurrent scans and response bytes. Log request ID, profile, group ID, operation, duration, result code and affected entity ID where applicable. Register both MCP secrets with [existing redaction](../server/app.py). Exclude tokens, raw arguments, inventory text and file contents from logs and wire errors. Remove inventory names from reused warning logs and raw upstream response bodies from [client diagnostics](../src/homebox_companion/homebox/client.py), including exception chains. MCP remains independent of `HBC_CHAT_ENABLED` and works without an LLM key. Disable MCP in demo mode.

## Mutations and failure recovery

### One key per intended write

The dispatcher requires a UUID for every catalog command that changes Homebox. One idempotency key identifies a single intended change, even if the command makes several Homebox calls. Each write in a batch has its own UUID. A second intentional creation of the same item gets a new UUID. Retrying the first creation keeps the original UUID.

| Operations | MCP | Chat |
| --- | --- | --- |
| All queries, including statistics and attachment reads | No key on exposed queries | No key |
| `create_item`, `update_item`, `create_location`, `update_location`, `create_tag`, `update_tag` | Required `idempotency_key` argument per invocation | Server generates a UUID for each pending action |
| `delete_item`, `delete_location`, `delete_tag` | Required `idempotency_key` when exposed | Server generates a UUID for each pending deletion |
| `upload_attachment` | Required `idempotency_key` when file transfer is available | Hidden |
| `create_maintenance_entry`, `update_maintenance_entry`, `create_from_template`, `update_attachment` | Required `idempotency_key` | Hidden |
| `delete_attachment`, `delete_maintenance_entry` | Required `idempotency_key` when deletion is enabled | Hidden |
| `ensure_asset_ids` | Hidden | Server generates a UUID for each pending action |

**MCP.** Declare `idempotency_key` as a required UUID string in each write schema. Tell clients to generate a fresh UUID for each new intent and reuse it with unchanged arguments after a timeout, lost response or `in_progress`. Reject missing or malformed keys before dispatch. No preview, approval or extra tool call is required. JSON-RPC IDs and transport request IDs are independent of this key.

```json
{
  "name": "update_item",
  "arguments": {
    "idempotency_key": "b723066a-876c-440d-91b6-9743f6a8f81a",
    "item_id": "<resolved-drill-id>",
    "add_tag_ids": ["<resolved-tools-tag-id>"]
  }
}
```

**Chat.** Generate the UUID when creating the pending approval. Keep it private and stable during permitted edits. Reserve it only for the final validated command after approval. Rejected, expired or superseded proposals never start writes. A consumed approval cannot be used as a fresh grant. Keep the approval ID to UUID mapping in the verified conversation so the browser can recover a lost response without resubmitting the command. After a worker restart, durable receipts survive but the in-memory conversation and its approvals expire.

Chat keeps unresolved creation fingerprints independently of the recent history window. Match the proposed and approved names within the same operation and destination. If a matching proposal recurs, show the prior ID when available and direct the user to inspect Homebox. An intentional separate creation after verification requires a new conversation or a distinct name or destination. This guard is specific to chat. The MCP writer follows the caller’s per-operation key.

For a mixed batch, freeze the observations available to the model before running sibling reads. Publish cards after the reads finish so they start with their full review time. Compare the original evidence, including statistics samples and tag membership, before accepting replacement edits. Additive tag edits merge against current membership under the collection lock.

### Shared dispatch and receipt lifecycle

```mermaid
flowchart TD
    Command["Typed operation and trusted execution context"] --> Check
    Check["Verify access, arguments and write UUID"] --> Reserve{"Atomically reserve UUID"}
    Reserve -->|"Store unavailable"| Stop["Stop before mutation"]
    Reserve -->|"Already reserved"| Same{"Same context and command?"}
    Same -->|"No"| Conflict["Conflict without receipt disclosure"]
    Same -->|"Yes"| Replay["Return saved outcome or current status"]
    Reserve -->|"New"| Lock["Lock collection and check current state"]
    Lock -->|"Invalid or stale"| Refuse["Record rejection without writing"]
    Lock -->|"Valid"| Execute["Execute command once and checkpoint known IDs"]
    Execute --> Result{"Outcome confirmed?"}
    Result -->|"Yes"| Save["Commit terminal receipt"]
    Result -->|"No"| Unknown["Record uncertainty and known facts"]
    Unknown -->|"Committed"| Unclear["Return outcome_unknown and recovery guidance"]
    Save -->|"Committed"| Reply["Return saved result"]
    Save -->|"Commit failed"| Pause["Pause catalog writes and drain owners"]
    Unknown -->|"Commit failed"| Pause
    Pause --> Recovery["Recover store and mark orphaned reservations unknown"]
```

Use one SQLite table in the persistent data directory, for example `/app/data/inventory-receipts.sqlite3` in Docker. Run a single Companion process with one worker per deployment. Its lifespan owns the store, live reservation owners and collection locks. Keep queries available during a receipt outage. Pause new catalog writes from **both** adapters until recovery completes.

1. **Validate and authorize.** Verify the caller's current access before any lookup or replay. Normalize the final typed arguments, including target, explicit clears and any revision precondition. Preserve meaningful differences between omitted and empty values. For uploads, fingerprint the verified content digest and normalized metadata. Exclude transfer URLs and continuation state. Persist the digest with the reservation and allow a retry to resolve a completed receipt without reuploading a consumed file. Reject a changed digest. Keep file bytes out of SQLite.
2. **Reserve atomically.** Use the UUID alone as the deployment-wide primary key. Bind the receipt to the Homebox instance, verified user, group, operation and argument fingerprint. Include the opaque ownership value in the fingerprint to prevent replay across scopes. The database holds no channel names, conversation IDs, approval IDs, card data or credentials. Store the fingerprint algorithm and normalization version, result schema version, lifecycle state and timestamps alongside the binding. Rotating the Homebox API key for the same owner and group preserves the binding.
3. **Execute once.** Commit the reservation before a Homebox mutation. Only the successful inserter may execute. Track ownership from reservation through finalization, including time waiting for the collection lock. Recheck current state under that lock for a fresh command. Keep SQLite transactions short and outside network calls. A replay skips fresh mutation preconditions such as a revision that the original update already changed.
4. **Persist before responding.** Store a bounded, schema-valid result with status, affected IDs, safe saved values and warnings. Omit sensitive values, raw payloads and upstream errors. Keep the same result contract for fresh and replayed writes. A receipt describes what happened at execution time. Fetch current detail separately when needed.

**Upgrades.** Keep operation names stable. For a retained UUID, compare with the stored normalization and fingerprint version, then migrate its safe result to the advertised schema if necessary. If the server cannot verify the binding or convert the result, block execution and require operator review. Preserve the reservation. Never treat an incompatible receipt as a new intent.

| Condition | Required behavior |
| --- | --- |
| UUID matches a completed command | Revalidate access and return its saved outcome without another write. |
| UUID exists but owner, group, ownership scope, operation or arguments differ | Return `idempotency_conflict` without exposing the old receipt or executing anything. |
| Another invocation owns a live reservation | Return `in_progress` and a retry delay. Never take over an active command. |
| Definite rejection before a write or confirmed failure without effects | Record the rejection. A corrected command is a new intent. |
| Creation confirmed, enrichment definitively rejected | Return `created_incomplete` with the known ID. Inspect the item and use a separate update to finish it. |
| Dispatch interrupted, outcome uncertain or receipt finalization failed | Return `outcome_unknown` when possible. Preserve any checkpoint. Never automatically repeat the mutation. |

### Checkpoints and reconciliation

For `create_item`, commit the new ID through the dispatcher's checkpoint callback **immediately after POST and before enrichment**. The full-record PUT belongs to the same intent and UUID. A failed checkpoint stops enrichment. A timed-out PUT may have committed, so return `outcome_unknown` with the known ID when available. A crash between Homebox accepting POST and the local checkpoint can leave no ID.

On cancellation, finalize any uncertain reservation where possible. At startup, convert leftover active reservations to `outcome_unknown` before accepting writes. Keep unresolved receipts until an operator reconciles them. Retain terminal receipts for seven days after completion or reconciliation.

**Recovery while running.** A failed final SQLite commit can leave an active row after Homebox has changed. Pause catalog write admission, let live owners finish or stop safely and reopen the store. Re-read durable state, keep completed receipts and mark only provably ownerless active rows `outcome_unknown`, preserving checkpoints. Resume after this recovery commits. If ownership cannot be established, keep writes disabled until a controlled single-worker restart. Elapsed time alone never permits takeover.

**Operator reconciliation.** Ship a local maintenance command and instructions with the first durable chat writes.

1. Inspect the receipt's original collection, operation, timestamp and known ID. Verify the actual record in Homebox. For an unknown create ID, search the original collection and compare the intended values. For an upload, compare attachment IDs and metadata. For a delete, check the target, attachments and affected relationships against the pre-delete evidence. A surviving target alone cannot prove absence of effects.
2. Record the verified outcome through a local operator-only receipt maintenance command. Require evidence for complete success, confirmed partial effects or absence of effects. Leave ambiguous cases unresolved. Never delete a reservation to force a retry.
3. If a mutation definitely did not happen, a new deliberate attempt gets a new key. If only enrichment remains, update the existing ID. In chat, require a new proposal for any further change.

**Guarantee.** Duplicate suppression applies to the same retained UUID on the same persistent store. A regenerated key, expired receipt or lost volume can allow duplicate effects. Homebox and SQLite cannot commit atomically. A fresh model invocation may invent another key, so reconcile uncertain outcomes before asking the model to try again.

## Chat approval cards

Chat owns the entire proposal lifecycle. Its adapter validates arguments using the operation's input model, then automatically runs reads or prepares a pending action for each write or destructive operation. Presentation can perform authorized, read-only lookups. Creating a preview never invokes a mutation handler or reserves a receipt. External MCP calls skip this entire section.

### Generic and custom presenters

Resolve a presenter by stable operation name in `chat/presenters.py`. A presenter receives the chat card, validated arguments and fresh lookup data. It can refine the preview. It cannot dispatch a write, grant access or change the operation's exposure.

| Card behavior | Generic fallback | Optional custom presenter |
| --- | --- | --- |
| Preview | Derive a title and field labels from the name and schema. Show the target and a bounded summary of submitted changes. | Resolve names and show current and proposed values, a location path or a tag diff. |
| Editing | Approve or reject the proposed values. Editing is disabled by default. | Allow only explicitly listed fields. Validate the allowlist again on the server. |
| Sensitive data | Mask sensitive fields, omit binary payloads and escape untrusted text. | Show only allowlisted values essential to the decision in a private, transient view. Redact them before persistence or history compression. |
| Destructive operations | Clearly identify the target and known dependent effects, including affected attachments and relationships. Require explicit confirmation. | Preserve the same confirmation requirement even with a custom layout. |

If a change cannot be described safely, block the proposal and explain what is missing. A presenter failure must never authorize a change or cause an automatic downgrade to a less informative confirmation. The chat service owns policy and the Svelte components render the card.

For example, `chat/presenters.py` can register `@approval_presenter("update_item")` to show a drill's existing and proposed tags. The presenter can offer edits to the added tags while keeping the target ID fixed. Removing this presenter restores the generic read-only preview with approve and reject actions. The inventory operation and both MCP endpoints stay unchanged.

### Preventing stale proposals

For absolute changes, chat records the revision or relevant field values from the **original read** used to compute the change. Bind this evidence to the verified conversation, target and proposal. If the user specifies an absolute value directly without an earlier read, fetch a fresh baseline. If a computed change has lost its baseline, read again and recompute.

Compare the baseline with fresh detail before presenting the card and again under the collection lock before writing. On drift, refresh the facts and require a new proposal. A preview lookup cannot silently replace the original baseline. For example, if chat reads five units and proposes four after “use one”, a concurrent change to eight must invalidate that proposal, even if it happened before the card appeared. Additive tag changes merge with the latest set.

### Approval and recovery

Keep approval consumption separate from write success. The [approval service](../src/homebox_companion/chat/approvals.py) leaves invalid edits pending and the [browser store](../frontend/src/lib/stores/chat.svelte.ts) retains the card and draft. Return an explicit `approval_state` alongside the execution outcome for individual and bulk approvals.

```mermaid
sequenceDiagram
    actor User
    participant UI as Chat card
    participant Chat as Approval service
    participant View as Chat presenter
    participant Ops as Shared dispatcher
    Chat->>Chat: Verify membership and compare original read with fresh detail
    Chat->>View: Prepare preview only if still current
    View-->>Chat: Card data and editable fields
    Chat-->>UI: Show proposal with approval ID
    User->>UI: Approve edited fields
    UI->>Chat: Submit approval ID and edits
    Chat->>Chat: Recheck membership, scope, expiry, target and editable fields
    alt Invalid edit
        Chat-->>UI: Pending with field errors
        UI-->>User: Preserve draft for correction
    else Valid edit
        Chat->>Chat: Claim once and freeze final command
        Chat->>Ops: Execute with stored UUID and precondition
        Ops->>Ops: Recheck under collection lock or reject stale change
        Ops-->>Chat: Receipt or current status
        Chat-->>UI: Consumed and execution outcome
    end
    opt Response lost
        UI->>Chat: Refresh approval status in original conversation
        Chat->>Chat: Revalidate account and selected group
        Chat-->>UI: Pending, consumed or unavailable
    end
```

- Validate before claiming. Reject edits to the target ID, UUID and hidden preconditions. Enforce destructive confirmation for each target, including bulk actions. Claim synchronously once and bind the final operation and arguments to that claim within chat. Pass only the authorized command and ordinary execution context to inventory. Record an approval in model history only after consumption. Preserve safe user edits and saved quantity deltas.
- Keep invalid edits on the `pending` card with field errors. Remove `consumed` cards even if execution failed and show the actual result. On disconnect, query pending actions and the scoped outcome before changing the UI. If the session was lost, report uncertainty and direct the user to verify Homebox. Never infer success from a missing card.
- Keep tag intent through preview and edits. The [existing card](../frontend/src/lib/components/ApprovalItemPanel.svelte) only sends `tag_ids`. Distinguish adding tags from replacing the full set, including a deliberate empty replacement.

**Server-owned history.** Use the verified server result as the sole source of execution status. Replace the [browser's success summary](../frontend/src/lib/stores/chat.svelte.ts) and [orchestrator's binary interpretation](../src/homebox_companion/chat/orchestrator.py). Client messages cannot authorize writes or overwrite outcomes. Keep a compact record of status, known IDs, safe changed fields, actual quantity delta when known and the next safe step. Preserve it through [history compression](../src/homebox_companion/chat/session.py). A `created_incomplete` result calls for inspecting and completing the known item. An `outcome_unknown` result calls for reconciliation. Neither permits “continue” to repeat the original create.

## Homebox invariants

- **Entity types.** Validate the target and each supplied destination before creating, updating or deleting. For a fresh deletion, verify the exact ID, entity type and collection under the collection lock. Reject missing or mismatched targets. Replay a completed deletion from its authorized receipt without trying to fetch the removed entity again. Items and locations share the same Homebox entity API. An item ID must identify an item, a location ID a location, and an item container an item. Apply this to ordinary moves as well as overrides. Reuse ancestry reads, reject cycles and fail safely on unknown types. Classify summary parents with known location IDs.
- **Collection lock.** Serialize Companion mutations with a single lock per canonical Homebox instance and verified group. Include chat, MCP, [browser item edits, scan creation, enrichment, compensation and automatic asset assignment](../server/api/items.py), as well as standalone `ensure_asset_ids`. Acquire once at the outer mutation boundary before fresh reads and ancestry checks. Hold through the related Homebox calls, checkpoints and outcome recording. Pass the held context to nested helpers. Keep human review and file staging outside the lock. Queries and other collections remain concurrent. Direct Homebox UI edits or other processes can still race a full PUT.
- **Revision checks.** Return a revision in detail results using `updatedAt` where reliable or a stable record fingerprint. Accept `expected_revision` from MCP and enforce the chat adapter's original-read preconditions on fresh mutations. A conflict performs no write.
- **Item replacements.** Run `preflight_item_placement()` and build full replacements with `item_update_payload()`. Preserve dates, typed custom fields, tags and the physical override. Distinguish direct placement, nesting, setting an override and clearing one. Reject explicit overrides if Homebox cannot confirm the [minimum version](homebox-compatibility.md#parent-containers-and-physical-locations). Scan submission shares placement checks and locking while retaining its separate workflow and cleanup policy.
- **Tag replacements.** The previous client sent just name, description and color. [Homebox 0.27.1](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/internal/data/repo/repo_tags.go#L428-L441) can clear an omitted `parentId` and overwrite `icon`. Build the complete writable PUT from fresh detail under the lock. Merge only supplied changes and require explicit clears. Refuse a replacement when preservation cannot be verified.
- **Deletion effects.** Describe dependent effects in MCP tool descriptions and chat confirmations. [Homebox 0.27.1](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/internal/data/repo/repo_entities.go#L1562-L1587) attempts attachment cleanup before entity removal and can continue after cleanup errors. [Relationships](https://github.com/sysadminsmedia/homebox/blob/v0.27.1/backend/internal/data/ent/migrate/schema.go#L169-L181) can change too. Children can lose parents, physical overrides can clear and tag deletion can remove assignments or detach child tags. Checkpoint bounded, safe IDs of affected records and relationships before deletion. The preview and deletion share an archived-inclusive traversal. Structural edges and effective location matches are independent. Confirm ambiguous overrides with targeted detail reads. Abort a change on incomplete pagination, inconsistent reads or a changed target. A preview holds no lock. Repeat the scan and target check inside the writer lock. If effects remain uncertain, record `outcome_unknown` and reconcile before any new attempt. An upstream error alone cannot prove that nothing changed.
- **Statistics.** Distinguish records and units, per-unit and batch prices, unpriced values, overlapping tag unions and recursive location totals. Preserve bounded detail concurrency and per-call deduplication. Incomplete scans cannot produce exact totals.
- **Deadlines.** Centralize the 60-second ordinary read and 300-second scan budgets. For parallel chat reads, emit results as each finishes and fill ordered history placeholders. Send the budget in each start event and allow transport margin in the browser. Replace the browser's fixed 150-second cleanup and retire the REST helper's 120-second deadline. Document client and proxy timeouts for long scans.

## Delivery and acceptance

| Stage | Deliverable | Release gate |
| --- | --- | --- |
| 1. Extract shared contracts and queries | Review all 25 existing tools. Extract placement validation from `UpdateItemTool.Params` for [browser updates](../server/api/items.py). Add the typed registry and shared queries. Keep the legacy chat executor and REST helper working until stage 3. | Boot the app and exercise existing routes. Build fixtures from [tool](../tests/test_mcp_tools.py), [relationship](../tests/test_item_relationships.py) and [chat concurrency tests](../tests/test_chat_concurrency.py). Cover ambiguous locations, overlapping tags, missing prices and partial creation. |
| 2. Ship private reads | Add exact SDK routing, reader credentials, Compose and proxy isolation. Leave the new writer unavailable. This release can ship independently of the chat rewrite. | Discover 17 queries with chat disabled and no LLM key. Verify search and a long scan through the proxy with a named host. Test the built frontend, privacy, startup and shutdown. Keep existing chat working. |
| 3. Migrate chat and protect writes | Add collection locks across Companion, durable receipts, operator reconciliation and recovery instructions. Migrate prompts, cards, execution, history and deadlines. Retire the legacy REST routes and placeholder-token executor together with a breaking-change note. | Boot without legacy imports. Exercise browser edits and scan cleanup. Pass visibility, adapter isolation, stale proposal, approval recovery, concurrency and durable retry tests before releasing chat writes. |
| 4. Enable opt-in MCP writes | Expose 10 create/update commands and five optional deletes. Verify attachment membership and dependent effects. | Verify every mutation in disposable inventory, both writer configurations with and without a reader, real client retries and zero MCP chat state. Test rollback and credential rotation. |
| 5. Offer file transfer as a reviewed upgrade | Pin a compatible host, extension revision and SDK. Review existing access before shipping MCP-only binary tools. Filter each request by direction. | Round-trip a photo and PDF through the named host and proxy on Homebox 0.27.1. Verify capability filtering, storage cleanup, privacy, redirect refusal and retries. Otherwise keep binary tools unregistered. |

### Required regression tests

| Area | Test and expected outcome |
| --- | --- |
| Registry and exposure | Exercise all nine exposure and permission combinations with fixture tools. Check discovery and direct calls, including guessed names and aliases. Accept all nine registrations even when deletion is off. Reject duplicates and missing metadata. Assert no hidden tool reaches Homebox. Compare `tools/list` with permitted first calls and stale cached names. Check profile names and instructions. |
| Adapter independence | Run the inventory suite with both adapters absent. Start MCP without chat installed and exercise discovery and a write. Start chat without the MCP adapter and exercise a read and an approved write. Enforce import direction and assert that MCP schemas, descriptions and results contain no approval fields. |
| Card presentation | Register a new chat write with no presenter. Verify the fallback, rejection of unauthorized edits, safe binary and sensitive-field handling, and destructive confirmation. Attach a custom presenter and confirm MCP schemas and behavior stay identical. Rejecting or failing a preview must produce zero mutations and zero reservations. |
| Intent and replay | For every catalog write, race duplicate UUIDs and verify only one caller performs the mutation sequence. Restart the worker and verify MCP retries replay schema-valid receipts. Old chat approvals remain unusable after restart. Reject missing keys, altered arguments or changed operations. Reads use no keys. |
| Identity and group | Lose a create response, then change the default group or key owner. Replay must yield no second write or prior receipt data. Reject revoked keys, unresolved groups and MCP group overrides. Reusing a UUID across ownership scopes must return a conflict without disclosing the receipt. Rotation for the same verified account and group permits replay. Revoke selected-group membership while the account stays valid. Deny chat history, pending actions, approval, status and receipt access without default-group fallback. |
| Crash recovery | Interrupt before dispatch, after POST, during PUT and before final receipt commit. Verify no second POST, preservation of checkpointed IDs and recovery of orphaned reservations. Exercise unavailable storage, operator reconciliation and seven-day retention. |
| Storage recovery and upgrades | Fail the final SQLite commit after a successful POST. Restore storage while the worker is running. Ensure new catalog writes pause, live owners are respected and an orphan becomes unknown without a second POST. Replay a previous release's receipt after upgrading. Require a compatible result or a safe refusal, even when normalization or output schemas change. |
| Domain integrity | Swap item and location IDs in create and update calls on Homebox 0.27.1. Expect zero mutations. Compare chat and MCP tag additions for identical full PUTs. Test stale quantity edits, concurrent tag additions, explicit tag replacement, typed fields, overrides and cycles. |
| Full tag replacement | Rename a nested tag with an icon through each adapter. Check parent, icon, description and color after the write and replay. Exercise intentional clears separately. |
| Concurrent mutations | Race reciprocal moves A into B and B into A. At most one succeeds. Race a browser asset-ID edit and an MCP tag addition on the same item, then automatic group-wide assignment and a full update. Preserve both changes. Verify scan cleanup, parallel reads and writes to unrelated groups. |
| Chat | Run invalid edit → corrected approval → one write, double approval, Approve All, expiry, rejection and lost response after claim. Preserve invalid drafts and correct history. Use a fake clock for an immediate read paired with a 200-second scan. |
| Proposal and history integrity | Change a quantity between the original read and preview, then separately after preview. Require a refreshed proposal in each case. Inject a misleading browser success flag. After more than six intervening calls and history compression, “continue” must preserve partial and unknown statuses, known IDs, safe deltas and next steps without another create. |
| Results and privacy | Trim a page midstream and verify every row appears once on stable inventory. Test oversized rows, both response representations, and serial completeness without serial values. Inject sentinel credentials and inventory text into warnings and upstream errors. Assert they never reach logs or wire errors. Check that generic cards mask sensitive values and authorized transient previews leave no notes or serial values in browser storage, history or receipts. |
| Endpoint isolation | Test all four endpoint combinations with deletion both off and on, directly and through the proxy. Disabled URLs return 404 with or without tokens. Check open-endpoint and shared-secret warnings, wrong and swapped credentials, invalid Host, invalid Origin, preflight, group overrides, demo mode and missing key. A guessed write on the reader never reaches Homebox. With only the writer enabled, its token alone permits its full authorized catalog. |
| File capabilities | Cross all eight endpoint and deletion settings with the four [transfer combinations](#target-catalog). Assert exact names and counts for each enabled endpoint, including upload-only and download-only hosts. Try an older protocol, unsupported extension, missing direction and cached direct calls after capability loss. Block unavailable tools before upstream access. |
| Configuration changes | Recreate Compose with a rotated token, then disable deletion and the writer in turn. Verify 401 for the replaced token, denied deletes, 404 for disabled endpoints and receipt survival after re-enabling the same scope. |
| Delete policy | Changing the flag leaves the reader catalog unchanged. Check conservative update hints in both modes. With deletion off, guessed delete calls and aliases produce no Homebox traffic. With deletion on, verify the annotations on all five tools and test each delete against disposable records, including wrong entity types, missing keys, lost responses and duplicate retries. Expect one DELETE per intent and zero chat cards. Disable deletion and verify cached calls and replays are denied. Chat still requires confirmation for item, location and tag deletion in both modes. Attachment and maintenance deletion remain hidden from chat. |
| Dependent effects | Delete populated items and locations, including children and physical overrides, and nested tags with assignments. Check tool warnings and chat confirmations. Simulate failure after attachment removal with the target still present. Require reconciliation of dependents before accepting a no-effect verdict. |
| Attachment exposure | Check metadata on both adapters and verify chat cannot discover or invoke download, upload or attachment deletion. Preserve scan uploads. Verify incoming file bytes never enter prompts, history, logs or receipts. |
| Attachment integrity | Cover empty lists, wrong item or group, duplicate filenames, missing attachments, file size and type failures and interrupted transfers. Delete a disposable attachment and verify the item and sibling files remain. |
| Download boundary | Exercise a link, a file that returns 302 and an oversized chunked response. Expect no redirect request, no destination in results or logs and no bytes beyond the limit delivered. |
| Upload recovery | Reject expired or reused transfer state, digest mismatch and changed scope. Lose a final reply and retry with a fresh call, the same UUID and digest, and no spent state. Confirm no restaging and one upstream POST. A 500 after Homebox stores the file must produce uncertainty and no automatic retry. |
| Transport and shutdown | Test both protocol revisions, slashless URLs without redirects, no SPA responses, response schemas, error shapes, progress and cancellation. Keep a subscription open while stopping Uvicorn and verify completion and bounded exit. |
| Client interoperability | Use a real SDK client and a named host such as Codex through the proxy. In the reader release, exercise discovery, search and a scan lasting over 60 seconds. Allow transport margin, for example a 330-second client and proxy timeout for the 300-second scan budget. In the writer release, test a stable UUID and lost-response replay. Document host timeout and retry limitations. |

Run the repository's six CI checks, browser approval tests and the [live checks](../.github/workflows/validate.yml) against Homebox 0.27.1. Verify direct app port isolation from a separate MCP-only device. The tests above are the release checklist. Network isolation must also be verified in the target deployment.

**Rollback.** Set `HBC_MCP_READ_WRITE_ALLOW_DELETE=false` to remove deletion while keeping create and update tools available. Set `HBC_MCP_READ_WRITE_ENABLED=false` to stop MCP writes, preserving receipts for reconciliation. The read-only endpoint keeps its current setting. Set both endpoint switches to `false` to disable MCP entirely. [Apply and verify the changes](#applying-configuration-changes) with the same persistent data volume. Chat and scan workflows remain available independently. After the chat migration, rollback of MCP settings never restores the legacy REST helper or its body-token contract.
