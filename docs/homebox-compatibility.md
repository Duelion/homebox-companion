# Homebox compatibility

Companion supports **[Homebox 0.27.1](https://github.com/sysadminsmedia/homebox/releases/tag/v0.27.1)**
for the web app, in-app chat and external MCP server. Upgrade older Homebox
instances before updating Companion. Both API keys and password login work
with this release.

We target one stable Homebox release at a time. To advance the baseline,
review the upstream API changes, update the version and image digest in
[the live fixtures](../tests/conftest.py) and run the [live suite](../tests/README.md#live-homebox-tests).
Keep one implementation of each operation.

## Parent containers and physical locations

AI Chat and MCP can keep an item's parent container while setting a
separate physical location, or clear that override to follow the parent chain.

For integrations using the `update_item` tool:

- `location_override_id` sets a physical location without changing the parent.
- `clear_location_override` clears that override so the item follows its parent.
- `location_id` moves the item directly into a location.

Companion checks the server version before setting or clearing an override. It
rejects these writes if the version is unknown or older than 0.27.1.

## Typed custom field display in Homebox 0.27.1

Homebox 0.27.1 stores numeric and boolean custom fields correctly, but its item
detail page can display those values as blank. Companion preserves the stored
values. The [optional Homebox frontend patch](upstream/README.md) addresses this
display issue in Homebox itself.

## API key expiry

New API keys created by Homebox 0.27 default to a 30-day expiry when no expiry is
chosen. Existing non-expiring keys are not retroactively expired by an upgrade.
Check the expiry when creating a key and rotate it before that date. See the
[deployment guide](deployment.md#homebox-api-keys-and-access) for rotation steps.

## Asset IDs

Enter or scan a numeric Homebox ID, such as `032-303`, or leave it blank for
automatic assignment. Hyphens and leading zeros are accepted. IDs must fit
Homebox's signed 64-bit integer range. Zero is accepted by Homebox but represents
an unassigned ID. Invalid IDs must be corrected before analysis, confirmation or
submission.
