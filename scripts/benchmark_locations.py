"""Measure Homebox request costs on a disposable server with default timeouts.

Pass paths to the official unpacked Homebox binaries. Each run verifies a
deep placement fixture in a separate database, then measures concurrent raw
reads. Warm simulates reuse of the five-minute summary by omitting its GET.
Recursive probes all three data sources even on 0.26, where Companion skips
the placement tree. Each tuple is requests, decoded bytes, ms, status.
"""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import cast

import httpx

from homebox_companion.homebox.client import HomeboxClient, HomeboxGateway
from homebox_companion.homebox.relationships import item_update_payload
from homebox_companion.homebox.totals import location_totals


@contextmanager
def instance(exe):
    with tempfile.TemporaryDirectory() as cwd:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = dict(
            {k: v for k, v in os.environ.items() if not k.startswith("HBOX_")},
            HBOX_WEB_HOST="127.0.0.1",
            HBOX_WEB_PORT=str(port),
            HBOX_AUTH_API_KEY_PEPPER=uuid.uuid4().hex,
            HBOX_OPTIONS_ALLOW_ANALYTICS="false",
            HBOX_STORAGE_DATA=cwd,
            HBOX_DATABASE_SQLITE_PATH=str(Path(cwd) / "data.db"),
        )
        p = subprocess.Popen(
            [str(Path(exe).resolve())],
            env=env,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1/", timeout=30, trust_env=False) as c:
                for _ in range(100):
                    try:
                        if c.get("status").is_success:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Server startup failed")
                email = "benchmark@example.org"
                pw = uuid.uuid4().hex
                c.post("users/register", json=dict(name="Benchmark", email=email, password=pw)).raise_for_status()
                token = (
                    c.post("users/login", data=dict(username=email, password=pw))
                    .raise_for_status()
                    .json()["token"]
                    .removeprefix("Bearer ")
                )
                c.headers["Authorization"] = "Bearer " + token
                types = [
                    c.post("entity-types", json=dict(name=n, isLocation=i)).raise_for_status().json()["id"]
                    for n, i in [("Item", False), ("Location", True)]
                ]

                def add(name, parent=None, loc=False, **kw):
                    return (
                        c.post(
                            "entities", json=dict(name=name, parentId=parent, entityTypeId=types[loc], quantity=1, **kw)
                        )
                        .raise_for_status()
                        .json()["id"]
                    )

                yield c, add, token
        finally:
            p.terminate()
            p.wait()


async def verify(exe):
    with instance(exe) as (c, add, t):
        a = add("A", loc=True)
        b = add("B", loc=True)
        shelf = add("Shelf", a)
        box = add("Box", shelf)
        loose = add("Loose", box)
        pin = add("Pinned", box)
        modern = c.get("status").json()["build"]["version"].removeprefix("v").startswith("0.27.")
        if modern:
            for k in [box, pin]:
                payload = item_update_payload(c.get("entities/" + k).json())
                payload["locationId"] = b
                c.put("entities/" + k, json=payload).raise_for_status()
                assert c.get("entities/" + k).json()["locationId"] == b
        assert not c.get("entities/" + loose).json().get("locationId")
        parent = loose
        for i in range(13):
            parent = add(f"Deep {i}", parent)
        async with HomeboxClient(base_url=str(c.base_url).rstrip("/")) as client:

            class Bound:
                def __getattr__(self, name):
                    return partial(getattr(client, name), t)

            result = await location_totals(cast(HomeboxGateway, Bound()))
            counts = {n["id"]: n["totalItemCount"] for n in result}
            print(exe, counts[a], counts[b])
            assert (counts[a], counts[b]) == ((15, 2) if modern else (17, 0))


async def measure_totals(c, token):
    """Run the production aggregate with its real timeout and count upstream responses."""
    sizes = []

    async def record(response):
        sizes.append(len(await response.aread()))

    async with httpx.AsyncClient(timeout=30, trust_env=False, event_hooks={"response": [record]}) as http:
        client = HomeboxClient(base_url=str(c.base_url).rstrip("/"), client=http)

        class Bound:
            def __getattr__(self, name):
                return partial(getattr(client, name), token)

        start = time.perf_counter()
        try:
            async with asyncio.timeout(30):
                await location_totals(cast(HomeboxGateway, Bound()))
            outcome = "ok"
        except Exception as exc:
            outcome = type(exc).__name__
        return len(sizes), sum(sizes), round((time.perf_counter() - start) * 1000), outcome


def measure(c, mode):
    start = time.perf_counter()

    def fetch(route):
        count = size = rows = 0
        try:
            while True:
                count += 1
                params = {"pageSize": 1000, "page": count} if "tree" not in route else {}
                r = c.get(route + ("&" if "?" in route else "?") + str(httpx.QueryParams(params))).raise_for_status()
                size += len(r.content)
                data = r.json()
                if not params:
                    break
                rows += len(data["items"])
                if rows == data["total"]:
                    break
                if not data["items"] or count >= 1000:
                    raise ValueError
            status = "ok"
        except (httpx.HTTPError, ValueError) as exc:
            status = type(exc).__name__
        return count, size, round(1000 * (time.perf_counter() - start)), status

    routes = {
        "baseline": ["entities/tree"],
        "cold": ["entities/tree", "entities?isLocation=true"],
        "warm": ["entities/tree"],
        "refresh": ["entities/tree", "entities?isLocation=true"],
        "recursive": [
            "entities?includeArchived=true",
            "entities?isLocation=true&includeArchived=true",
            "entities/tree?withItems=true",
        ],
    }
    with ThreadPoolExecutor(3) as pool:
        return list(pool.map(fetch, routes[mode]))


def run(exe):
    with instance(exe) as (c, add, token):
        locs = [add(f"Zone {i}", loc=True) for i in range(100)]
        boxes = [add(f"Box {i}", locs[i]) for i in range(100)]
        if c.get("status").json()["build"]["version"].removeprefix("v").startswith("0.27."):
            for i, k in enumerate(boxes[:10]):
                payload = item_update_payload(c.get("entities/" + k).json())
                payload["parentId"] = boxes[99 - i]
                payload["locationId"] = locs[i + 1]
                c.put("entities/" + k, json=payload).raise_for_status()

        def seed(i):
            add(f"Part {i:05}", (boxes if i % 3 == 0 else locs)[i % 100], archived=i % 37 == 0)

        prev = 100
        for size in [1000, 3000, 10000]:
            for i in range(prev, size):
                seed(i)
            prev = size
            print(size, "production totals", asyncio.run(measure_totals(c, token)), flush=True)
            for mode in ["baseline", "cold", "warm", "refresh", "recursive"]:
                print(size, mode, measure(c, mode), flush=True)


if __name__ == "__main__":
    for binary in sys.argv[1:]:
        asyncio.run(verify(binary))
        run(binary)
