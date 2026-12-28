# Inventory statistics

In chat, ask “How many drills are in the workshop, how many units do I own, and which are missing serial numbers?” External clients can use [`get_inventory_statistics`](mcp.md#find-unphotographed-items-and-their-value) directly.

## What the totals mean

| Result | Meaning |
| --- | --- |
| `record_count` | Number of distinct inventory records. |
| `unit_count` | Sum of quantities, including fractional amounts. Unknown if a quantity is missing. |
| `union` | Each record counted once across overlapping tags, with all its units. |
| `shared_by_all_tags` | Records matching every selected tag. |

Use `tag_name` for a unique tag or `tag_names` for per-tag results and their union. MCP clients can use `tag_ids` instead to disambiguate names and calculate one aggregate. Locations include sublocations by default. Set `recursive=false` to keep the selected location and its nested items. Archive filters select active, archived or all records.

## Prices and quantities

In Review, enter the total purchase price. Companion divides it by quantity to store a unit price. Changing quantity in Review keeps the total fixed.

By default, a record with quantity 3 and purchase price 10 contributes 30 to the inventory value. For records already priced as a batch, use `price_basis="per_record"`. For mixed inventories, keep per-unit pricing and pass the exceptions in `batch_item_ids`.

Paid averages exclude missing and zero prices because Homebox can represent a missing price as zero. Per-unit averages use the quantity of priced units as the denominator. Results describe current inventory. They cannot reconstruct historical spending or resale value.

## Completeness and evidence

Check for missing purchase prices, manufacturers, model numbers or serial numbers. A single price completeness query returns up to 50 unpriced links by default. Arithmetic and count queries omit those links unless requested. Each evidence category allows up to 100 links divided among the requested tags and their union. Check the truncation flags. Evidence limits never change the totals.

The server shares detail reads across overlapping tags within a call. Statistics have a five-minute time budget and a 100,000-record limit. Narrow the filters if a scan cannot finish or inventory changes during the scan.
