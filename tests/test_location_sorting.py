"""Unit tests for natural sorting of location tree nodes and children.

Homebox returns siblings in lexicographic order, so numbered containers
came back as 1, 10, 11, 2. The server sorts them naturally before
handing them to the frontend.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from homebox_companion import HomeboxClient
from homebox_companion.core.exceptions import HomeboxAPIError
from server.api import locations as locations_module
from server.api.locations import natural_sort_key, sort_tree_naturally

pytestmark = pytest.mark.unit


def _names(nodes: list[dict]) -> list[str]:
    return [node["name"] for node in nodes]


@pytest.mark.parametrize(
    "names,expected",
    [
        pytest.param(
            ["1", "10", "11", "2", "21", "3"], ["1", "2", "3", "10", "11", "21"], id="numbers_sort_numerically"
        ),
        pytest.param(
            ["Box 10", "Box 2", "Box 1", "Box 21"], ["Box 1", "Box 2", "Box 10", "Box 21"], id="mixed_text_and_numbers"
        ),
        pytest.param(["banana", "Apple", "cherry"], ["Apple", "banana", "cherry"], id="case_insensitive"),
        pytest.param(
            ["Garage", "Attic", "Basement"], ["Attic", "Basement", "Garage"], id="plain_text_stays_alphabetical"
        ),
        pytest.param(
            ["Shelf", "2 Shelf", "10 Shelf"], ["2 Shelf", "10 Shelf", "Shelf"], id="numeric_prefix_before_text"
        ),
        pytest.param(["A2-B10", "A2-B2", "A10-B1"], ["A2-B2", "A2-B10", "A10-B1"], id="multiple_digit_runs"),
    ],
)
def test_natural_sort_key(names: list[str], expected: list[str]) -> None:
    assert sorted(names, key=natural_sort_key) == expected


class TestSortTreeNaturally:
    def test_sorts_nested_children_recursively(self) -> None:
        tree = [
            {
                "name": "Garage",
                "children": [
                    {"name": "Box 10", "children": [{"name": "11"}, {"name": "2"}]},
                    {"name": "Box 2"},
                ],
            }
        ]
        result = sort_tree_naturally(tree)
        assert _names(result[0]["children"]) == ["Box 2", "Box 10"]
        assert _names(result[0]["children"][1]["children"]) == ["2", "11"]

    def test_handles_missing_or_null_names(self) -> None:
        tree = [{"name": "A"}, {"name": None}, {"id": "no-name"}]
        assert sort_tree_naturally(tree) == [{"name": None}, {"id": "no-name"}, {"name": "A"}]

    def test_empty_tree(self) -> None:
        assert sort_tree_naturally([]) == []

    def test_preserves_node_data(self) -> None:
        tree = [{"name": "10", "id": "b", "type": "item"}, {"name": "2", "id": "a", "type": "location"}]
        result = sort_tree_naturally(tree)
        assert result[0] == {"name": "2", "id": "a", "type": "location"}
        assert result[1] == {"name": "10", "id": "b", "type": "item"}

    def test_does_not_mutate_input(self) -> None:
        tree = [{"name": "10", "children": [{"name": "2"}, {"name": "1"}]}]
        original = [{"name": "10", "children": [{"name": "2"}, {"name": "1"}]}]

        result = sort_tree_naturally(tree)

        assert tree == original
        assert result is not tree
        assert result[0] is not tree[0]
        assert result[0]["children"] is not tree[0]["children"]

    def test_equal_numeric_keys_are_stable(self) -> None:
        tree = [{"name": "02", "id": "first"}, {"name": "2", "id": "second"}]

        result = sort_tree_naturally(tree)

        assert [node["id"] for node in result] == ["first", "second"]

    def test_preserves_null_and_empty_children(self) -> None:
        tree = [
            {"name": "A", "children": None, "extra": {"kind": "null"}},
            {"name": "B", "children": [], "extra": {"kind": "empty"}},
        ]

        result = sort_tree_naturally(tree)

        assert result[0]["children"] is None
        assert result[1]["children"] == []
        assert result[1]["children"] is not tree[1]["children"]
        assert result[0]["extra"] == {"kind": "null"}


class _LocationClient:
    def __init__(self, tree: list[dict[str, Any]] | None = None) -> None:
        self.tree = tree or []
        self.locations: dict[str, dict[str, Any]] = {}
        self.details: dict[str, dict[str, Any]] = {}
        self.all_locations: list[dict[str, Any]] = []
        self.item_pages: list[list[dict[str, Any]]] = []
        self.requested_item_pages: list[int] = []
        self.fail_ids: set[str] = set()

    async def get_location_tree(self, token: str, *, with_items: bool = False) -> list[dict[str, Any]]:
        return self.tree

    async def get_version(self, token: str) -> str:
        return "0.27.0"

    async def list_items(self, token: str, *, include_archived: bool, page: int, page_size: int) -> dict[str, Any]:
        self.requested_item_pages.append(page)
        return {
            "items": self.item_pages[page - 1],
            "pageSize": len(self.item_pages[0]),
            "total": sum(map(len, self.item_pages)),
        }

    async def get_item(self, token: str, item_id: str) -> dict[str, Any]:
        return self.details[item_id]

    async def get_location(self, token: str, location_id: str) -> dict[str, Any]:
        if location_id in self.fail_ids:
            raise RuntimeError("simulated child lookup failure")
        return self.locations[location_id]

    async def list_locations(
        self, token: str, *, filter_children: bool | None = None, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        return self.all_locations


def _http_client(location_client: _LocationClient) -> TestClient:
    app = FastAPI()
    app.include_router(locations_module.router)
    from server.dependencies import get_client, get_token

    app.dependency_overrides[get_client] = lambda: location_client
    app.dependency_overrides[get_token] = lambda: "test-token"
    return TestClient(app)


def test_tree_route_sorts_without_mutating_client_payload() -> None:
    tree = [
        {"id": "root", "name": "10", "children": [{"id": "child", "name": "2"}]},
        {"id": "root-2", "name": "2", "children": []},
    ]
    client = _LocationClient(tree)

    with _http_client(client) as http_client:
        response = http_client.get("/locations/tree")

    assert response.status_code == 200
    assert [node["name"] for node in response.json()] == ["2", "10"]
    assert tree[0]["name"] == "10"
    assert tree[0]["children"][0]["name"] == "2"


@pytest.mark.parametrize(("status", "code"), [(401, "AUTH_FAILED"), (502, "HOMEBOX_API_KEY_REJECTED")])
def test_totals_preserve_authentication_errors(monkeypatch, status, code):
    from homebox_companion import HomeboxAuthError
    from server.app import create_app
    from server.dependencies import get_gateway

    async def expired(gateway):
        exc = HomeboxAuthError("expired")
        exc.status_code = status
        exc.error_code = code
        raise exc

    app = create_app()
    app.dependency_overrides[get_gateway] = lambda: object()
    monkeypatch.setattr(locations_module, "location_totals", expired)
    response = TestClient(app).get("/api/locations/tree?include_item_totals=true")
    assert response.status_code == status and response.json()["code"] == code


def test_tree_totals_include_nested_locations_and_items_and_skip_archived() -> None:
    root = {
        "id": "room",
        "name": "Room",
        "type": "location",
        "children": [
            {
                "id": "shelf",
                "name": "Shelf",
                "type": "location",
                "children": [
                    {
                        "id": "box",
                        "type": "item",
                        "children": [{"id": "screws", "type": "item"}],
                    },
                    {"id": "archived", "type": "item"},
                ],
            },
            {"id": "lamp", "type": "item"},
        ],
    }
    client = _LocationClient([root])
    client.all_locations = [root, dict(root["children"][0], parent={"id": "room"})]
    client.item_pages = [
        [
            {"id": "box", "parent": {"id": "shelf"}, "quantity": 1},
            {"id": "screws", "parent": {"id": "box"}, "quantity": 12},
        ],
        [
            {"id": "archived", "parent": {"id": "shelf"}, "quantity": 50, "archived": True},
            {"id": "lamp", "parent": {"id": "room"}, "quantity": 2},
        ],
    ]

    with _http_client(client) as http_client:
        response = http_client.get("/locations/tree?include_item_totals=true")

    assert response.status_code == 200
    assert client.requested_item_pages == [1, 2]
    room = response.json()[0]
    assert room["totalItemQuantity"] == 15
    assert [(child["id"], child["totalItemQuantity"]) for child in room["children"]] == [("shelf", 13)]
    assert room["children"][0]["children"] == []
    assert "totalItemQuantity" not in root


def test_location_route_sorts_nested_children_and_preserves_fallback_data() -> None:
    client = _LocationClient()
    client.locations["root"] = {
        "id": "root",
        "name": "Garage",
        "children": [
            {"id": "shelf-10", "name": "Shelf 10"},
            {"id": "shelf-2", "name": "Shelf 2"},
            {"id": "missing", "name": "Zone 99", "description": "Fallback description"},
        ],
    }
    client.locations["shelf-10"] = {
        "id": "shelf-10",
        "name": "Shelf 10",
        "description": "Ten",
        "children": [{"id": "bin-11", "name": "11"}, {"id": "bin-2", "name": "2"}],
    }
    client.locations["shelf-2"] = {
        "id": "shelf-2",
        "name": "Shelf 2",
        "description": "Two",
        "children": [],
    }
    client.fail_ids.add("missing")
    client.all_locations = [
        {"id": "root", "itemCount": 7},
        {"id": "shelf-10", "itemCount": 10},
        {"id": "shelf-2", "itemCount": 2},
        {"id": "missing", "itemCount": 99},
    ]

    with _http_client(client) as http_client:
        response = http_client.get("/locations/root")

    assert response.status_code == 200
    body = response.json()
    assert body["itemCount"] == 7
    assert [child["name"] for child in body["children"]] == ["Shelf 2", "Shelf 10", "Zone 99"]
    assert [child["name"] for child in body["children"][1]["children"]] == ["2", "11"]
    fallback = body["children"][2]
    assert fallback["name"] == "Zone 99"
    assert fallback["description"] == "Fallback description"
    assert fallback["itemCount"] == 99


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat", [True, False])
async def test_location_pages(repeat: bool) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"total": 2, "items": [{"id": str(1 if repeat else page), "itemCount": 1.5}]})

    async with HomeboxClient("http://test", transport=httpx.MockTransport(respond)) as client:
        if repeat:
            with pytest.raises(HomeboxAPIError) as error:
                await client.list_locations("token")
            assert error.value.status_code == 503
            assert error.value.error_code == "LOCATION_PAGINATION_INCOMPLETE"
        else:
            assert [r["itemCount"] for r in await client.list_locations("token")] == [1.5, 1.5]


def test_navigation_needs_no_enrichment() -> None:
    client = _LocationClient()
    client.locations["root"] = {"id": "root", "children": [{"id": "a", "name": "A"}]}
    with _http_client(client) as api:
        body = api.get("/locations/root?enrich=false").json()
    assert body == client.locations["root"]


@pytest.mark.parametrize("parents", [{"a": "a"}, {"root": None, "a": "b", "b": "a"}, {"a": "missing"}])
def test_invalid_components(parents: dict[str, str | None]) -> None:
    from homebox_companion.homebox.totals import _order

    with pytest.raises(ValueError):
        _order(parents)


def test_deep_shared_ancestors() -> None:
    from homebox_companion.homebox.totals import _order

    parents: dict[str, str | None] = {str(i): str(i + 1) for i in range(5000)}
    parents.update({"5000": None, "other": "22"})
    assert len(_order(parents)) == 5002


@pytest.mark.asyncio
async def test_descendant_move_rejected() -> None:
    from homebox_companion.homebox.relationships import check_move

    async def fetch(key: str) -> dict[str, Any]:
        return {"id": key, "parent": {"id": "original"}}

    with pytest.raises(ValueError, match="descendant"):
        await check_move("original", "child", fetch)


def test_override_is_local_and_incomplete_reads_fail_closed() -> None:
    box = {"id": "box", "type": "item", "children": [{"id": "loose", "type": "item"}]}
    client = _LocationClient(
        [
            {"id": "a", "type": "location", "children": [{"id": "outer", "type": "item"}]},
            {"id": "b", "type": "location", "children": [box]},
        ]
    )
    client.all_locations = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    client.item_pages = [
        [
            {"id": "outer", "parent": {"id": "a"}, "quantity": 1, "archived": True},
            {"id": "box", "parent": {"id": "outer"}, "quantity": 1, "archived": True},
            {"id": "loose", "parent": {"id": "box"}, "quantity": 0.5},
        ]
    ]
    client.details["box"] = {"id": "box", "parent": {"id": "outer"}, "locationId": "b"}
    with _http_client(client) as http:
        path = "/locations/tree?include_item_totals=true"
        a, b = http.get(path).json()
        assert a["totalItemCount"] == 1 and a["totalItemQuantity"] == 0.5
        assert b["totalItemCount"] == 0
        client.item_pages[0][1]["archived"] = False
        a, b = http.get(path).json()
        assert a["totalItemQuantity"] == 0.5 and b["totalItemQuantity"] == 1
        # The same tree with a direct move instead of an override is stale.
        client.details["box"] = {"id": "box", "parent": {"id": "b"}}
        assert http.get(path).status_code == 503
        client.item_pages[0][1]["archived"] = True
        client.tree.append(box)
        assert http.get(path).status_code == 503
        client.tree.pop()
        client.item_pages.append(client.item_pages[0])
        assert http.get(path).status_code == 503


@pytest.mark.parametrize("parent", [None, {"id": "a"}])
def test_move_during_inventory_read_never_splits_box_from_contents(parent):
    box = {"id": "box", "type": "item", "children": [{"id": "inner", "type": "item"}]}
    client = _LocationClient([{"id": "a", "type": "location"}, {"id": "b", "type": "location", "children": [box]}])
    client.all_locations = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    client.item_pages = [
        [{"id": "box", "parent": parent, "quantity": 1}, {"id": "inner", "parent": {"id": "box"}, "quantity": 2}]
    ]
    with _http_client(client) as http:
        path = "/locations/tree?include_item_totals=true"
        assert http.get(path).status_code == 503
        client.item_pages[0][0]["parent"] = {"id": "b"}
        a, b = http.get(path).json()
        assert a["totalItemQuantity"] == 0 and b["totalItemQuantity"] == 3


@pytest.mark.parametrize("moved", [False, True])
def test_many_physical_overrides_recheck_parents_in_bulk(moved, monkeypatch):
    children = [{"id": f"nested-{i}", "type": "item"} for i in range(21)]
    client = _LocationClient(
        [
            {"id": "a", "type": "location", "children": [{"id": "box", "type": "item"}]},
            {"id": "b", "type": "location", "children": children},
        ]
    )
    client.all_locations = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    client.item_pages = [
        [{"id": "box", "parent": {"id": "a"}, "quantity": 1}],
        [{"id": child["id"], "parent": {"id": "box"}, "quantity": 2} for child in children],
    ]
    original = client.get_location_tree

    async def tree(*args, **kwargs):
        if moved:
            client.item_pages[1][0] = {**client.item_pages[1][0], "parent": {"id": "b"}}
        return await original(*args, **kwargs)

    monkeypatch.setattr(client, "get_location_tree", tree)
    with _http_client(client) as http:
        response = http.get("/locations/tree?include_item_totals=true")
    assert client.requested_item_pages == [1, 2, 1, 2]
    if moved:
        assert response.status_code == 503
    else:
        assert [row["totalItemQuantity"] for row in response.json()] == [1, 42]
