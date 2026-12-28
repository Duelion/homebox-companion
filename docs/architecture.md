# Homebox Companion architecture

Homebox owns the inventory. Companion runs a FastAPI application that serves a static
SvelteKit app and exposes HTTP endpoints for the browser and optional MCP clients.
The Python library in [src/homebox_companion](../src/homebox_companion/) runs
inside the same process.

## How the components connect

Arrows show who calls or uses whom. The diagram follows inventory operations
and omits response arrows. Chat calls tools in process, so it works with both
external MCP endpoints disabled.

```mermaid
flowchart TB
    subgraph Browser["SvelteKit in the browser"]
        Scan["ScanWorkflow"] --> Drafts[("IndexedDB drafts")]
        Scan --> API["Browser API clients"]
        UI["Chat and approval cards"] --> API
    end
    Host["External MCP client"]
    subgraph Server["FastAPI application"]
        API -->|Photos| Vision["/api/tools/vision"]
        API -->|Confirmed items and photos| Items["/api/items"]
        API -->|HTTP and SSE| ChatAPI["/api/chat"]
        Host -->|Streamable HTTP| MCP["/mcp/read-only or /mcp/read-write"]
    end
    subgraph Library["homebox_companion"]
        Vision --> Detect["Vision tools"]
        Detect --> Router["LiteLLM router"]
        ChatAPI --> Chat["Chat orchestration and approvals"]
        Chat --> Router
        Chat --> Tools["ChatTools"]
        Tools --> Catalog["Shared tool catalog"]
        MCP --> Catalog
        Tools --> Dispatch["Inventory read and write dispatch"]
        MCP --> Dispatch
        Dispatch -->|Write keys and outcomes| DB[("SQLite receipts")]
        Dispatch --> Handlers["Inventory queries and commands"]
        Dispatch --> Creation["Scan creation and enrichment"]
        Creation --> Gateway
        Handlers --> Gateway["HomeboxGateway"]
        Items -->|Keyed scan rows| Dispatch
        Items -->|Attachments and direct edits| Gateway
        Vision -->|Context and duplicate checks| Gateway
        Gateway --> Client["HomeboxClient"]
    end
    Client --> HB["Homebox API"]
    Router --> Model["Configured model provider"]
```

[server/app.py](../server/app.py) creates the app, registers routes and manages
the shared Homebox HTTP client. [Request dependencies](../server/dependencies.py)
bind credentials and collection context to a gateway. The
[MCP server](../server/mcp/server.py) binds its own gateway for tool calls.
The shared [client](../src/homebox_companion/homebox/client.py) handles the
Homebox HTTP contract.

## From a photo to a saved item

The scan workflow owns the draft across pages. Detection produces suggestions.
The browser sends confirmed items in a separate request after review. This
sequence shows the successful path for one item.

```mermaid
sequenceDiagram
    actor User
    participant Scan as ScanWorkflow
    participant Vision as Vision API
    participant AI as LiteLLM router
    participant Items as Items API
    participant HB as Homebox
    User->>Scan: Capture photos
    Scan->>Vision: POST /api/tools/vision/detect
    par Identify items
        Vision->>AI: Send images and prompt
        AI-->>Vision: Structured detections
    and Prepare photos
        Vision->>Vision: Compress images
    end
    opt Detected serial numbers
        Vision->>HB: Check for duplicates
        HB-->>Vision: Matching items
    end
    Vision-->>Scan: Suggestions, matches and compressed photos
    User->>Scan: Review, edit and submit
    Scan->>Scan: Save row key and draft in IndexedDB
    Scan->>Items: POST /api/items with submission_id
    Items->>Items: Reserve key or return recorded outcome
    Items->>HB: Create base item
    HB-->>Items: Created item with ID
    Items->>Items: Checkpoint ID in SQLite
    opt Extended fields
        Items->>HB: Fetch full item
        HB-->>Items: Current record
        Items->>HB: PUT full record with changes
    end
    Items-->>Scan: Creation result with ID
    Scan->>Scan: Save ID before uploading photos
    loop Each selected attachment
        Scan->>Items: POST /api/items/{id}/attachments
        Items->>HB: Upload attachment
    end
    opt Custom asset ID
        Scan->>Items: PUT /api/items/{id}
        Items->>HB: Read and replace item with selected ID
    end
```

The [vision routes](../server/api/tools/vision.py) share `VisionContext` for
detection, detailed analysis and corrections. The
[item routes](../server/api/items.py) build complete updates with
`item_update_payload()` because Homebox replaces the record on PUT.
The [scan service](../server/services/scan.py) keeps the created ID if
enrichment fails. The [submission service](../frontend/src/lib/workflows/submission.svelte.ts)
uploads photos and assigns custom asset IDs separately. If either step fails,
open **See Items** and finish the existing record in Homebox.

## Which writes share safeguards?

| Entry point | What authorizes the change? | What happens on retry? |
| --- | --- | --- |
| Browser scan | The user submits reviewed items through the item API. | The browser saves one key per row. **Check saved results** looks up the original receipt without submitting another write. Unkeyed API requests have no replay protection. |
| AI Chat | [ApprovalService](../src/homebox_companion/chat/approvals.py) handles the user's decision before [ChatTools](../src/homebox_companion/chat/tools.py) dispatches a write. | The proposal carries a generated write key. Chat can look up the recorded outcome. |
| External MCP | The enabled writer executes permitted calls immediately. Deletes require separate opt-in. The reader exposes no writes. | The client supplies an idempotency key and reuses it for the same intended change. |

The scan operation uses the write dispatcher directly and stays outside the tool catalog.
Chat and MCP each filter [tool registrations](../src/homebox_companion/tooling/)
for their audience. Reads go through [dispatch_read](../src/homebox_companion/inventory/dispatch.py).
For writes, [dispatch_write](../src/homebox_companion/inventory/mutations.py)
checks the key against [SQLite receipts](../src/homebox_companion/inventory/receipts.py)
before running a handler. A matching completed request returns its recorded
outcome. Reusing the key for a different change causes a conflict.

Browser item mutations and tool writes acquire the same **in-process lock**
for a Homebox base URL and group. It serializes mutations within one Companion
process. A startup lock prevents two workers from sharing a receipt database.
Direct Homebox edits can still race a Companion update.
Chat sessions and pending approvals live in memory. Restarting Companion
clears them, while write receipts survive.

## Further reading

- [Frontend architecture](frontend-architecture.md) covers scan state, draft recovery and resource ownership.
- [Chat and MCP architecture](mcp-architecture.md) details the tool contracts, approval flow and recovery design.
- [Homebox compatibility](homebox-compatibility.md) describes the upstream API constraints.
- [Deployment](deployment.md) covers settings, credentials and MCP profiles.
