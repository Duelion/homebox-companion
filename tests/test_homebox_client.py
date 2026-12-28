"""Integration tests for HomeboxClient with local Docker container.

These tests communicate with a Homebox instance running in a Docker container
started by the ``homebox_container`` session fixture in conftest.py.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import HomeboxAuth

from homebox_companion import HomeboxAuthError, HomeboxClient, ItemCreate
from homebox_companion.core.exceptions import HomeboxAPIError
from homebox_companion.homebox.models import Location, Tag

# All tests in this module hit the disposable Homebox Docker server.
pytestmark = pytest.mark.live


@pytest.mark.asyncio
async def test_login_with_valid_credentials_returns_token(
    homebox_api_url: str, homebox_credentials: tuple[str, str]
) -> None:
    """Login with valid credentials should return a login response dict."""
    username, password = homebox_credentials

    async with HomeboxClient(base_url=homebox_api_url) as client:
        response = await client.login(username, password)

        # Should return a dict with token and expiresAt
        assert response
        assert isinstance(response, dict)
        assert "token" in response
        assert "expiresAt" in response

        # Token should be a non-empty string
        token = response["token"]
        assert isinstance(token, str)
        assert len(token) > 20  # Tokens are typically long strings


@pytest.mark.asyncio
async def test_refreshed_token_authenticates_against_homebox(
    homebox_api_url: str, homebox_credentials: tuple[str, str]
) -> None:
    """Homebox's refresh response must produce a usable canonical token."""
    async with HomeboxClient(base_url=homebox_api_url) as client:
        login = await client.login(*homebox_credentials)
        refreshed = await client.refresh_token(login["token"])

        assert refreshed["token"]
        assert not refreshed["token"].startswith("Bearer ")

    # Validate the returned bearer itself, without cookies from login or refresh.
    async with HomeboxClient(base_url=homebox_api_url) as verifier:
        assert await verifier.validate_token(refreshed["token"])


@pytest.mark.asyncio
async def test_login_with_invalid_credentials_raises_error(
    homebox_api_url: str,
) -> None:
    """Login with invalid credentials should raise an error."""
    async with HomeboxClient(base_url=homebox_api_url) as client:
        with pytest.raises(HomeboxAuthError):
            await client.login("invalid@example.com", "wrongpassword")


@pytest.mark.asyncio
async def test_list_locations_returns_non_empty_list(homebox_client: HomeboxClient, homebox_auth: HomeboxAuth) -> None:
    """List locations should return a non-empty list with expected structure."""
    client = homebox_client
    token = homebox_auth.token
    locations = await client.list_locations(token)

    assert locations
    assert isinstance(locations, list)
    assert len(locations) > 0

    # Check structure of first location
    first_location = locations[0]
    assert "id" in first_location
    assert "name" in first_location
    assert isinstance(first_location["id"], str)
    assert isinstance(first_location["name"], str)


@pytest.mark.asyncio
async def test_list_locations_with_filter_children(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, cleanup_locations: list[str]
) -> None:
    """List locations with filter_children should only return top-level locations."""
    client = homebox_client
    token = homebox_auth.token

    parent = await client.create_location(token, "Filter root")
    cleanup_locations.append(parent["id"])
    child = await client.create_location(token, "Filter child", parent_id=parent["id"])
    cleanup_locations.append(child["id"])
    all_locations = await client.list_locations(token)
    filtered_locations = await client.list_locations(token, filter_children=True)

    assert {parent["id"], child["id"]} <= {row["id"] for row in all_locations}
    roots = {row["id"] for row in filtered_locations}
    assert parent["id"] in roots
    assert child["id"] not in roots
    assert len(filtered_locations) <= len(all_locations)
    # All filtered locations should have expected structure
    for location in filtered_locations:
        assert "id" in location
        assert "name" in location


@pytest.mark.asyncio
async def test_get_single_location_returns_with_children(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth
) -> None:
    """Get single location should return location with children field."""
    client = homebox_client
    token = homebox_auth.token
    locations = await client.list_locations(token)

    assert locations
    location_id = locations[0]["id"]

    location = await client.get_location(token, location_id)

    assert location["id"] == location_id
    assert "name" in location
    assert "children" in location  # Should include children


@pytest.mark.asyncio
async def test_create_item_returns_item_with_id(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, cleanup_items: list[str]
) -> None:
    """Create item should return item with ID matching request data."""
    client = homebox_client
    token = homebox_auth.token
    locations = await client.list_locations(token)

    assert locations
    location_id = locations[0]["id"]

    # Create unique item name with timestamp
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    item_name = f"Test Item {timestamp}"

    item = ItemCreate(
        name=item_name,
        quantity=3,
        description="Integration test item",
        parent_id=location_id,
    )

    created = await client.create_item(token, item)
    cleanup_items.append(created["id"])  # Track for cleanup

    # Verify response structure
    assert "id" in created
    assert created["id"]  # Non-empty ID
    assert created["name"] == item_name
    assert created["quantity"] == 3
    assert created["description"] == "Integration test item"


@pytest.mark.asyncio
async def test_update_item_returns_updated_values(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, cleanup_items: list[str]
) -> None:
    """Update item should return item reflecting changes."""
    client = homebox_client
    token = homebox_auth.token
    locations = await client.list_locations(token)

    assert locations
    location_id = locations[0]["id"]

    # Create item first
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    item = ItemCreate(
        name=f"Original Name {timestamp}",
        quantity=1,
        description="Original description",
        parent_id=location_id,
    )
    created = await client.create_item(token, item)
    item_id = created["id"]
    cleanup_items.append(item_id)  # Track for cleanup

    # Fetch the item to get its full structure
    await client.get_item(token, item_id)

    # Update the item with complete payload
    updated_name = f"Updated Name {timestamp}"
    update_data = {
        "id": item_id,
        "name": updated_name,
        "quantity": 5,
        "description": "Updated description",
        "parentId": location_id,
    }

    updated = await client.update_item(token, item_id, update_data)

    # Verify updates
    assert updated["id"] == item_id
    assert updated["name"] == updated_name
    assert updated["quantity"] == 5
    assert updated["description"] == "Updated description"


@pytest.mark.asyncio
async def test_get_item_returns_full_details(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, cleanup_items: list[str]
) -> None:
    """Get item should return full item details."""
    client = homebox_client
    token = homebox_auth.token
    locations = await client.list_locations(token)

    assert locations
    location_id = locations[0]["id"]

    # Create item
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    item = ItemCreate(
        name=f"Get Test {timestamp}",
        quantity=2,
        parent_id=location_id,
    )
    created = await client.create_item(token, item)
    item_id = created["id"]
    cleanup_items.append(item_id)  # Track for cleanup

    # Get the item
    fetched = await client.get_item(token, item_id)

    assert fetched["id"] == item_id
    assert "name" in fetched
    assert "quantity" in fetched
    assert "parent" in fetched  # Full parent (location) object


@pytest.mark.asyncio
async def test_list_tags_returns_tags_list(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, known_tag: dict
) -> None:
    """List tags should return available tags."""
    client = homebox_client
    token = homebox_auth.token
    tags = await client.list_tags(token)

    assert isinstance(tags, list)
    assert all("id" in tag and "name" in tag for tag in tags)
    assert (known_tag["id"], known_tag["name"]) in [(tag["id"], tag["name"]) for tag in tags]


@pytest.mark.asyncio
async def test_create_location_returns_created_location(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, cleanup_locations: list[str]
) -> None:
    """Create location should return the created location."""
    client = homebox_client
    token = homebox_auth.token

    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    location_name = f"Test Location {timestamp}"

    created = await client.create_location(
        token=token,
        name=location_name,
        description="Integration test location",
    )
    cleanup_locations.append(created["id"])  # Track for cleanup

    assert "id" in created
    assert created["name"] == location_name
    assert created["description"] == "Integration test location"


@pytest.mark.asyncio
async def test_typed_methods_return_correct_types(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, known_tag: dict, cleanup_locations: list[str]
) -> None:
    token = homebox_auth.token
    room = await homebox_client.create_location(token, "Typed location")
    cleanup_locations.append(room["id"])
    locations = await homebox_client.list_locations_typed(token)
    assert locations and all(isinstance(row, Location) for row in locations)
    assert (room["id"], room["name"]) in [(row.id, row.name) for row in locations]

    tags = await homebox_client.list_tags_typed(token)
    assert isinstance(tags, list) and all(isinstance(tag, Tag) for tag in tags)
    assert (known_tag["id"], known_tag["name"]) in [(tag.id, tag.name) for tag in tags]


@pytest.mark.asyncio
async def test_delete_item_removes_item(
    homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, cleanup_items: list[str]
) -> None:
    """Delete item should remove the item from Homebox."""
    client = homebox_client
    token = homebox_auth.token
    locations = await client.list_locations(token)

    assert locations
    location_id = locations[0]["id"]

    # Create an item
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    item_name = f"Delete Test Item {timestamp}"

    item = ItemCreate(
        name=item_name,
        quantity=1,
        description="Item to be deleted",
        parent_id=location_id,
    )

    created = await client.create_item(token, item)
    item_id = created["id"]
    cleanup_items.append(item_id)  # Track for cleanup if deletion fails

    # Verify item exists
    fetched = await client.get_item(token, item_id)
    assert fetched["id"] == item_id

    # Delete the item
    await client.delete_item(token, item_id)

    # Verify item is gone (should raise 404)
    with pytest.raises(HomeboxAPIError) as exc_info:
        await client.get_item(token, item_id)

    # Check it's a 404 error
    assert "404" in str(exc_info.value)


@pytest.mark.asyncio
async def test_logout_invalidates_token(homebox_api_url: str, homebox_credentials: tuple[str, str]) -> None:
    """Logout should invalidate the token so subsequent API calls fail."""
    username, password = homebox_credentials

    async with HomeboxClient(base_url=homebox_api_url) as client:
        response = await client.login(username, password)
        token = response["token"]

        # Sanity check: token works before logout
        locations = await client.list_locations(token)
        assert isinstance(locations, list)

        # Logout should succeed without raising
        await client.logout(token)

        # Token should now be invalidated — using it should fail
        with pytest.raises(HomeboxAuthError):
            await client.list_locations(token)
