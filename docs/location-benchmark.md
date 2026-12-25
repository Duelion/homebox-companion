# Location request benchmark

Run `uv run python scripts/benchmark_locations.py <path-to-homebox-0.26.2> <path-to-homebox-0.27.0>` with the unpacked official executables. Use the pinned versions. The script launches isolated loopback servers with temporary databases and default timeouts. It first checks deep nesting and physical overrides against a known fixture. It then seeds 100 locations and 100 boxes, distributing the remaining items among both. The fixture includes archived items and 0.27 overrides.

## Local Windows run, 24 December 2026

All times are milliseconds for one run per case. Tree availability approximates the earliest selectable row, excluding Companion transport and browser rendering. Cold and refresh start the tree and summaries together. Warm models a summary cache hit with just a tree read. A browser may also reuse its existing tree. Cold reads used two requests and about 66 kB combined at every size. None of these modes requested items or individual details.

| Homebox | Records | Tree alone | Cold tree | Cold counts | Warm tree | Refresh tree | Refresh counts | Full probe requests | Full bytes | Full elapsed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.26.2 | 1000 | 7 | 7 | 10 | 5 | 6 | 8 | 3 | 952992 | 34 |
| 0.26.2 | 3000 | 8 | 9 | 29 | 12 | 13 | 16 | 5 | 2729419 | 95 |
| 0.26.2 | 10000 | 30 | 37 | 45 | 23 | 42 | 44 | 12 | 8946568 | 522 |
| 0.27.0 | 1000 | 5 | 7 | 12 | 6 | 6 | 8 | 3 | 953148 | 218 |
| 0.27.0 | 3000 | 11 | 11 | 15 | 10 | 10 | 13 | 5 | 2729785 | 1635 |
| 0.27.0 | 10000 | 26 | 37 | 55 | 26 | 38 | 41 | 12 | 7998132 partial | 19183 disconnected |

The full probe launches paginated items, locations and the placement tree concurrently to isolate endpoint cost. Bytes are decoded response bodies for completed reads. It is a comparison of Homebox endpoints, not the elapsed time of the production calculation. Companion reads summaries, checks the server version and skips the placement tree on 0.26. On 0.27 it checks up to 20 missing or ambiguous placements individually. When the combined count exceeds 20, it confirms structural parents with one more paginated inventory pass and uses detail reads only for missing rows. More than 20 missing rows still abort the calculation. For 10,000 records across 108 locations this means 12 upstream requests on 0.26 and 13 on 0.27 before any fallback details. A disconnect, missing coverage or invalid hierarchy leaves the direct view usable. There is no automatic full retry.

## Production totals and interactive checks

A repeat run on disposable local Homebox servers timed the production location_totals function including pagination, placement and aggregation. Counts include completed HTTP responses and decoded bytes. The servers ran concurrently, so treat these as observations specific to this machine.

| Items | Homebox 0.26.2 | Homebox 0.27.0 |
|---|---|---|
| 1,000 | 46 ms · 3 responses · 849,763 B | 339 ms · 4 responses · 953,376 B |
| 3,000 | 150 ms · 5 responses · 2,438,149 B | 2,322 ms · 6 responses · 2,729,748 B |
| 10,000 | 603 ms · 12 responses · 7,997,240 B | Connection closed during the placement tree after 18,733 ms · 12 completed responses · 7,997,099 B |

At 10,000 items on 0.27.0 the direct requests still completed in 30 ms (tree) and 43 ms (counts). Keep the direct view available if optional totals fail.

The location-preferences browser test holds back the summary response and waits for a selectable row. In a Chrome run with a mocked one-location API, the first row was actionable 294 ms after starting navigation. Visiting Settings and returning reused the cached summary, with one total summary request over both visits. This browser measurement isolates UI behavior from Homebox performance.
