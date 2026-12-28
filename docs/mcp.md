# Homebox Companion MCP server

Connect an external AI client to the default collection of a Homebox 0.27.1 account. The server uses Streamable HTTP. It works with in-app chat disabled and requires no LLM key. Inventory text, notes and documents can contain untrusted instructions. Treat them as data.

## Connect a client

Start with the **reader**. On the Companion server, configure a Homebox API key, restrict access to the app port and enable only the endpoint you need. Follow the [private deployment guide](deployment.md#private-mcp-profiles) for Docker, a reverse proxy, bearer tokens and a Codex example.

| Endpoint | Default tools when enabled | Optional access |
| --- | ---: | --- |
| `/mcp/read-only` | 16 queries | One file download tool |
| `/mcp/read-write` | The same 16 queries and 10 writes | Five deletions and two file transfer tools |

For a client running on the same machine, use `http://127.0.0.1:8000/mcp/read-only` and send its bearer token on every request. Keep the Homebox API key on the server. Both endpoints are off by default. **Leaving a profile token blank grants access to everyone who can reach that endpoint.** A reader token offers no protection for the regular web app or API.

Use `tools/list` to see the actual schemas and capabilities. A disabled endpoint returns HTTP 404. A writer executes immediately, without chat approval cards. Review access before upgrading an existing installation. Writers can now edit maintenance history and attachment metadata, and an existing delete grant includes maintenance entries.

## Tool reference

### Read inventory

| Tools | When to use them |
| --- | --- |
| `list_items`, `get_item` | Search, then retrieve an item by `item_id` or `asset_id` for its revision, field IDs, serial number, warranty, purchase and sale details. |
| `get_items` | Read selected values or presence flags for up to 50 explicit item IDs. |
| `list_locations`, `get_location` | Resolve names to IDs and inspect paths through nested locations. Use `root_only=true` for first-level locations. Omit `parent_id` and `recursive` in that mode. |
| `get_inventory_tree` | Reconstruct the hierarchy from paginated `parent_id` edges. Includes archived records and items without locations. `physical_location_id` shows where an item is stored. |
| `list_tags`, `get_tag` | Resolve duplicate names using paths. Read a tag's icon, parent and revision. |
| `list_entity_types` | Look up IDs. Use types with `isLocation=false` for item operations. |
| `list_custom_fields`, `list_custom_field_values` | Discover names and distinct text values for an exact field name. Read numeric and boolean values with `get_item`. |
| `get_inventory_statistics` | Calculate [exact counts, value and field completeness](inventory-statistics.md) over all matching items. |
| `list_maintenance_entries` | Find scheduled, overdue or completed work and sum costs across matching entries. |
| `list_templates`, `get_template` | Inspect item defaults, fields and template revisions. |
| `list_attachments` | Read attachment IDs, names, categories and primary status without exposing file contents or external links. |

### Write inventory

| Tools | Behavior |
| --- | --- |
| `create_item`, `update_item` | Set a positive fractional quantity, type, asset ID, purchase, sale or warranty details. Add fields or change values by field ID. |
| `create_location`, `update_location` | Create, rename or move a location. Use `clear_parent=true` to make it a root. |
| `create_tag`, `update_tag` | Set an icon or parent, move a tag or clear its parent. |
| `create_maintenance_entry`, `update_maintenance_entry` | Schedule work, change a date or record a completion and cost. Supply at least one date after merging. |
| `create_from_template` | Create one item from the saved defaults. Override its name, quantity, location, tags or complete field list. |
| `update_attachment` | Rename or recategorize a stored file or choose a primary photo. Selecting a primary photo demotes the previous one. |

Homebox can clear child location overrides on any edit of a synchronized container. Companion blocks full replacements when `syncChildEntityLocations` is enabled. Review those records in Homebox.

Homebox 0.27.1 can lose typed defaults when saving templates. For templates containing non-text fields, confirm the intended values and supply the entire `fields` list explicitly. An empty list creates the item without template fields.

### Optional tools

- `HBC_MCP_READ_WRITE_ALLOW_DELETE=true` enables `delete_item`, `delete_location`, `delete_tag`, `delete_attachment` and `delete_maintenance_entry` on the writer. Review dependencies first. Item deletion checks attachments, maintenance history and structural children, including archived children stored elsewhere. Deleting an item can remove its maintenance entries and detach its children. Detached children can retain an explicit physical location. Deleting a tag can remove assignments.
- `get_attachment` and `upload_attachment` require a host that advertises the appropriate [experimental file capability](deployment.md#experimental-files). Transfers support JPEG, PNG and PDF up to 8 MiB. Only the writer can upload.

## Example workflows

### Read a timeline or inspect a few items

Use `list_items` for inventory rows and [statistics](inventory-statistics.md#combined-checks-and-calendar-counts) for counts by day, month or year. For the most recently created items, request just the columns you need.

```json
{
  "select": ["name", "createdAt", "updatedAt", "insured"],
  "order_by": "createdAt",
  "direction": "desc",
  "page_size": 100
}
```

The default compact response stays the same. With `select`, every row includes `id` and the requested summary fields. Descriptions are abbreviated. Timestamps preserve Homebox offsets and precision. A missing summary location can mean that placement comes from a container. Use `get_inventory_tree` to resolve physical placement.

Pages default to 25 rows and allow up to 100. Repeat the same arguments, including `select`, with the returned `continuation` and omit `page`. A byte limit can split a page. If its ordered IDs or total change before the next call, restart. Separate pages read live inventory. Concurrent edits or tied sort keys can shift records across pages. Check IDs and totals before drawing conclusions.

For specific records, pass IDs from the search to `get_items`. This example checks whether notes and serial numbers exist without returning their contents.

```json
{
  "item_ids": ["4b8eae73-21f4-46f9-a79d-dc6591348ddd", "db46547d-ec00-4d12-a88d-2990b9039a1c"],
  "select": ["name", "manufacturer"],
  "presence": ["notes", "serialNumber"]
}
```

Supply 1–50 IDs. Duplicates keep their first position. The default selection is `name`, `quantity` and `assetId`. Use `select: []` to omit values. Successful rows include the ID and revision. Choose either a value or a presence flag per property. Paths require `include_path=true` and an extra request per item.

Check each page. A continuation, unavailable field or failed row makes `complete` false. Repeat the original arguments with the continuation until it is null. Inspect `unavailable_fields` before treating any value as empty. A null `locationId` means there is no explicit override. Use `location` for resolved placement. Row statuses include `ok`, `unavailable`, `upstream_timeout` and `too_large`. Retry oversized rows with fewer fields. Access failures and persistent throttling can end the entire call. [Deployment guidance](deployment.md#private-mcp-profiles) covers backoff.

### Find unphotographed items and their value

Resolve the room with `list_locations`. Pass the following arguments to `list_items`, substituting the actual room UUID.

```json
{
  "location_id": "ee496e89-5b00-42bd-81fa-af7d6028731e",
  "recursive": true,
  "has_photo": false,
  "fields": [{"name": "Material", "value": "Steel"}]
}
```

For the total purchase value, pass the same filters to `get_inventory_statistics` and add `"operation": "sum"`. Photo filters check the **primary** photo. Field filters match any exact text pair. `tag_match` accepts `any`, `all` or `none` with `tag_ids` and includes descendant tags.

`location_id` includes items nested in containers. Set `recursive=false` to exclude sublocations. Use `parent_ids` for Homebox's direct-parent or explicit-override filter. `root_only=true` finds top-level items. For archived records use `include_archived=true` on search and `archive="all"` on statistics.

Sort search results with `order_by` and `direction`. For subsequent pages, send the returned `continuation` with unchanged filters and page size and omit `page`. Totals cover the full selection.

### Record a service visit

Use `list_maintenance_entries` to check for scheduled work first. Complete an existing entry with `update_maintenance_entry` using its `item_id`, `entry_id` and optionally `expected_revision`. For a new visit, call `create_maintenance_entry` with arguments like these.

```json
{
  "item_id": "4b8eae73-21f4-46f9-a79d-dc6591348ddd",
  "name": "Replace air filter",
  "completed_date": "2026-12-15",
  "cost": "18.50",
  "idempotency_key": "ec2f923c-2206-418b-bbeb-f04553c33077"
}
```

Costs are decimal strings. Any completion date counts as done. Overdue means an incomplete entry scheduled before today in UTC. Use `date_field="completedDate"` with inclusive `start_date` and `end_date` for a spending report. `total_cost` includes all matching entries across pages.

### Edit one custom field

Read `get_item`, then pass the item's `revision` as `expected_revision` and the target field's `id` in `update_fields`. An example change is `[{"field_id":"<field UUID>","value":false}]`. Field names can repeat. Text, integer and boolean fields accept their own types. A null field value resets it to empty text, zero or false. Omitted fields remain unchanged. Use `add_fields` with `name`, `type` and `value` for new fields.

## Write retries

Generate **one fresh UUID per intended write**. The UUID above only illustrates the format. If a reply is lost or the server returns `in_progress`, retry with the same arguments and key. A different change needs a new key.

- `completed` returns the saved ID. A replay returns the saved outcome.
- `rejected` means preflight stopped the operation. Refresh stale IDs or revisions before submitting a corrected change.
- `created_incomplete` means an item already exists. Inspect the returned ID and finish with an update.
- `outcome_unknown` or `partial` requires checking Homebox before further changes. Never repeat an uncertain creation with a new key.

Supply `expected_revision` from a recent item read when deleting an item. Companion checks the target again after the dependency scan. An external Homebox client can still edit it between that final read and deletion.

A deletion can return `outcome_unknown` even when Homebox removed the target. If the message asks you to verify dependent effects, inspect the surviving children, maintenance entries, attachments or assignments. Replaying the original key returns the same outcome.

Finalized receipts expire after seven days. See [operator recovery](deployment.md#enabling-writes-and-recovering-a-lost-reply) for storage, reconciliation and key conflicts.
