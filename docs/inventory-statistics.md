# Inventory statistics

In chat, ask “How many drills are in the workshop, how many units do I own, and which are missing serial numbers?” External clients can use [`get_inventory_statistics`](mcp.md#find-unphotographed-items-and-their-value) directly.

## Count records and units

For external MCP, use `{"compact":true,"archive":"all"}` to count records and units without computing price coverage or returning examples. Omit `operation` or set it to `count`. Combine with `tag_names` for per-tag results, a deduplicated `union` and `shared_by_all_tags`. Use [structural and physical filters](mcp.md#check-what-a-container-holds) to distinguish membership from storage.

The existing `operation="count"` response retains its field coverage. `unpriced_items_truncated` means some examples were omitted, including when none were requested. Counts still cover every matching record.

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

## Combined checks and calendar counts

External MCP clients can check several fields with one `get_inventory_statistics` call. For example, to audit items created in September in Santiago and count the records by local day, send the following arguments.

```json
{
  "metrics": ["manufacturer", "serialNumber", "notes", "purchaseDate", "hasPrimaryPhoto"],
  "created_from": "2026-09-01",
  "created_to": "2026-09-30",
  "group_by": "createdAt",
  "interval": "day",
  "timezone": "America/Santiago"
}
```

- Each metric returns `present` and `missing` totals over the whole selection. No item examples or private field values are returned. Blank text, empty tag lists, absent photos, zero prices and empty or year-0001 dates count as missing. A location check uses physical placement, including overrides.
- Use up to 16 distinct metrics. Detail checks such as manufacturer, model, serial number, notes, purchase date and warranty expiry share one detail read per matching item. Location checks can require additional placement work. For just a calendar, omit `metrics` to use count mode.
- Date limits are inclusive local dates. Combine `created_from`, `created_to`, `updated_from` and `updated_to` as needed. UTC is the default. IANA zones account for daylight saving changes.
- Group by `createdAt` or `updatedAt`. The `buckets` map counts records in nonempty days, months or years. Use `interval` of `day` (default), `month` or `year`. Keep the requested span and total output across groups within 512 buckets.
- `missing_dates` reports missing timestamps among otherwise eligible records. A missing timestamp cannot pass a bound on that field. Without such a bound, the record contributes to totals and has no bucket for that timestamp.
- For multiple named tags, each tag includes its descendants. Use `union` to avoid counting overlaps twice. `shared_by_all_tags` gives the intersection.

Use separate calls for sums, averages, single-field evidence lists or price examples. Combined checks reject incomplete or conflicting scans. Homebox provides live pages, so a scan cannot guarantee a frozen snapshot.


## Measured read costs

Run `uv run pytest -s tests/benchmark_mcp_reads.py` to repeat the optional benchmarks. The default suite covers inventory behavior and request-count regressions in [test_mcp_inventory.py](../tests/test_mcp_inventory.py). The benchmarks use an in-memory gateway, simple synthetic records, pages of 100 for browsing and 1,000 for scans. The counts exclude account binding and network overhead. The tests enforce counts and byte limits. Timings vary by machine.

| Records | Timestamp list calls | Monthly grouping list calls | Four-field audit details | Batches of 50 | Largest timestamp page, estimated bytes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | 1 | 1 | 50 | 1 | 12,928 |
| 500 | 5 | 1 | 500 | 10 | 25,447 |
| 5,000 | 50 | 5 | 5,000 | 100 | 25,653 |

Timestamp lists and monthly counts needed zero item detail reads. The combined manufacturer, model, serial number and notes check peaked at ten concurrent detail reads. Four separate scans of the same 5,000 records would require 20,000 detail reads. Batching reduces client round trips but still reads each requested item from Homebox.

Placement is rebuilt for each page. The following run used one room with all records directly inside it. Times measure local processing per page, including the mock gateway. Each page also reads the locations and placement tree once.

| Records | Tree pages | Tree item-list calls | Tree median / p95 ms | Physical search pages | Physical item-list calls | Physical median / p95 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | 1 | 1 | 0.90 / 0.90 | 1 | 2 | 1.35 / 1.35 |
| 500 | 6 | 6 | 2.39 / 3.21 | 5 | 10 | 3.09 / 3.48 |
| 5,000 | 51 | 255 | 15.52 / 19.48 | 50 | 500 | 20.56 / 24.01 |

The single-page rows have only one timing sample. These measurements cannot predict production latency or justify raising rate limits. For a room total, use a single statistics call instead of paging through the hierarchy.
