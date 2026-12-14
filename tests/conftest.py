"""Builders for readable tests. A test should read like the situation it describes."""
from __future__ import annotations

import socket
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from loop.core.money import Money          # noqa: E402
from loop.core.trip import Brief, DateRange, Kind, Offer, Preference, TripOption  # noqa: E402

CHECK_IN = date(2027, 3, 12)
CHECK_OUT = date(2027, 3, 15)
NOW = 1_000_000.0


@pytest.fixture
def brief() -> Brief:
    return Brief(
        origin="SFO",
        destinations=("LAX", "SAN", "SMF"),
        dates=DateRange(CHECK_IN, CHECK_OUT),
        cap=Money.of("900"),
        allowed_merchants=frozenset({"SkyHarbor", "StayNest"}),
    )


def a_flight(total="164", merchant="SkyHarbor", ref="SH240", dest="SAN", **kw) -> Offer:
    facts = dict(carry_on_included=True, overnight_layover=False, extras={})
    facts.update(kw)
    return Offer(supplier="testworld", merchant=merchant, kind=Kind.FLIGHT, ref=ref,
                 destination=dest, total=Money.of(total), label="Main", **facts)


def a_stay(total="502.88", merchant="StayNest", ref="lajolla", dest="SAN", cancel_until=date(2027, 3, 9), **kw) -> Offer:
    facts = dict(private_room=True, extras={}, rating=9.3, safety=9.3)
    facts.update(kw)
    return Offer(supplier="testworld", merchant=merchant, kind=Kind.STAY, ref=ref,
                 destination=dest, total=Money.of(total), label="La Jolla Cove Inn",
                 cancel_until=cancel_until, **facts)


def a_trip(dest="SAN", flight=None, stay=None) -> TripOption:
    return TripOption(destination=dest,
                      flight=flight or a_flight(dest=dest),
                      stay=stay or a_stay(dest=dest))


@pytest.fixture
def flight() -> Offer:
    return a_flight()


@pytest.fixture
def stay() -> Offer:
    return a_stay()


@pytest.fixture
def trip() -> TripOption:
    return a_trip()


# --------------------------------------------------------------------------- the real sites
ADMIN_TOKEN = "test-admin-token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(url: str, seconds: int = 25) -> bool:
    import requests
    for _ in range(seconds * 2):
        try:
            if requests.get(url, timeout=2).status_code < 500:
                return True
        except Exception:
            time.sleep(0.5)
    return False


@pytest.fixture(scope="session")
def sites():
    """SkyHarbor and StayNest running locally, so the adapter is tested against real HTML.

    Local subprocesses on purpose: the suite must not depend on a cloud machine that expires.
    """
    procs, urls = [], {}
    for site, merchant in (("flights", "SkyHarbor"), ("stays", "StayNest")):
        port = _free_port()
        env = {**__import__("os").environ, "SITE": site, "PORT": str(port),
               "HOST": "127.0.0.1", "ADMIN_TOKEN": ADMIN_TOKEN}
        procs.append(subprocess.Popen([sys.executable, "sites.py"], cwd=ROOT, env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        urls[site] = f"http://127.0.0.1:{port}"
    ready = all(_wait(u + "/") for u in urls.values())
    if not ready:
        for p in procs:
            p.kill()
        pytest.skip("the local test sites did not start")
    urls["token"] = ADMIN_TOKEN
    yield urls
    for p in procs:
        p.terminate()
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()


def reset_sites(sites, scenario="base") -> None:
    import requests
    for site in ("flights", "stays"):
        requests.post(f"{sites[site]}/reset", params={"scenario": scenario},
                      headers={"X-Admin-Token": sites["token"]}, timeout=20).raise_for_status()
