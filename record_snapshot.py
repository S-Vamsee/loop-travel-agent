"""Re-record the eval snapshot from the live test sites: python record_snapshot.py"""
import os, pathlib, socket, subprocess, sys, time
from datetime import date

import requests

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from loop.adapters import testworld
from loop.core.money import Money
from loop.core.trip import Brief, DateRange
from loop.eval.snapshot import record

OUT = pathlib.Path(__file__).parent / "tests" / "fixtures" / "world-snapshot.json"


def _free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    ports = {"flights": _free(), "stays": _free()}
    procs = [subprocess.Popen([sys.executable, "sites.py"], cwd=pathlib.Path(__file__).parent,
                              env={**os.environ, "SITE": k, "PORT": str(p), "HOST": "127.0.0.1",
                                   "ADMIN_TOKEN": "record"},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for k, p in ports.items()]
    try:
        for p in ports.values():
            for _ in range(40):
                try:
                    requests.get(f"http://127.0.0.1:{p}/", timeout=2)
                    break
                except Exception:
                    time.sleep(0.5)
        brief = Brief(origin="SFO", destinations=("LAX", "SAN", "SMF", "LAS", "PHX", "PDX"),
                      dates=DateRange(date(2027, 3, 12), date(2027, 3, 15)),
                      cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
        snap = record(testworld.flights(f"http://127.0.0.1:{ports['flights']}"),
                      testworld.stays(f"http://127.0.0.1:{ports['stays']}"), brief, brief.destinations)
        snap.save(OUT)
        print(f"{OUT}  fingerprint {snap.fingerprint}")
        for d, items in sorted(snap.destinations.items()):
            f = sum(1 for i in items if i.kind == "flight")
            s = sum(1 for i in items if i.kind == "stay")
            print(f"  {d}: {f} flight quotes, {s} stay quotes")
    finally:
        for pr in procs:
            pr.terminate()


if __name__ == "__main__":
    main()
