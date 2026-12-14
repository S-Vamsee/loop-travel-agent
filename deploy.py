"""Deploy SkyHarbor (5051) and StayNest (5052) to one smol cloud machine; save public + browser URLs."""
import json
import os
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from smol import ConnectOptions, Machine, MachineConfig, PortSpec, ResourceSpec

HERE = Path(__file__).parent
RUNTIME = HERE / ".runtime.json"
PORTS = {"flights": 5051, "stays": 5052}
load_dotenv(HERE.parent / "sparkwell" / ".env")
load_dotenv(HERE / ".env")
TOKEN = os.environ["SMOL_CLOUD_TOKEN"]


def deploy():
    admin = secrets.token_urlsafe(16)
    m = Machine.create(MachineConfig(
        name="travel-sites", image="python:3.12-slim",
        ports=[PortSpec(host=p, guest=p) for p in PORTS.values()],
        resources=ResourceSpec(cpus=1, memory_mb=1024, network=True),
        ttl_seconds=6 * 3600, labels={"app": "travel", "role": "sites"},
        wait_for_ports=False, ready_timeout_seconds=240,
    ), ConnectOptions(target="cloud", api_key=TOKEN, wait_for_ports=False))
    for name in ("world.py", "sites.py", "loop-widget.js"):
        m.write_file(f"/workspace/travel/{name}", (HERE / name).read_text(encoding="utf-8"))
    r = m.exec(["pip", "install", "-q", "flask"])
    if r.exit_code != 0:
        sys.exit(r.stderr)
    for site, port in PORTS.items():
        m.start_job(f"cd /workspace/travel && SITE={site} HOST=0.0.0.0 PORT={port} ADMIN_TOKEN={admin} python sites.py",
                    timeout=6 * 3600)
    for site, port in PORTS.items():
        for _ in range(30):
            try:
                if m.request(port, "/", timeout_s=5):
                    break
            except Exception:
                time.sleep(2)
    links = m.port_links()
    rt = {"machine_id": m.id, "admin_token": admin,
          "flights": links[PORTS["flights"]].rstrip("/"), "stays": links[PORTS["stays"]].rstrip("/")}
    RUNTIME.write_text(json.dumps(rt, indent=2))
    print("SkyHarbor:", rt["flights"])
    print("StayNest :", rt["stays"])
    resolve()


def resolve():
    """Browsers get moved to a second host by smol; record the host a real browser sees."""
    from notte_sdk import NotteClient
    rt = json.loads(RUNTIME.read_text())
    with NotteClient().Session(idle_timeout_minutes=2, max_duration_minutes=4) as s:
        for site in ("flights", "stays"):
            s.execute(type="goto", url=rt[site] + "/")
            rt[f"{site}_browser"] = "https://" + urlparse(s.observe().metadata.url).netloc
            print(f"{site} browser host:", rt[f"{site}_browser"])
    RUNTIME.write_text(json.dumps(rt, indent=2))


def update():
    """Push new site code to the running machine and restart the sites, keeping the same URLs."""
    rt = json.loads(RUNTIME.read_text())
    m = Machine.connect(rt["machine_id"], ConnectOptions(target="cloud", api_key=TOKEN))
    for name in ("world.py", "sites.py", "loop-widget.js"):
        m.write_file(f"/workspace/travel/{name}", (HERE / name).read_text(encoding="utf-8"))
    kill = ("import os,signal\nfor p in os.listdir('/proc'):\n if p.isdigit() and int(p)!=os.getpid():\n"
            "  try:\n   c=open(f'/proc/{p}/cmdline','rb').read()\n   if b'sites.py' in c and b'python' in c: os.kill(int(p),signal.SIGKILL)\n"
            "  except Exception: pass")
    m.exec(["python", "-c", kill])
    time.sleep(2)
    for site, port in PORTS.items():
        m.start_job(f"cd /workspace/travel && SITE={site} HOST=0.0.0.0 PORT={port} ADMIN_TOKEN={rt['admin_token']} python sites.py",
                    timeout=6 * 3600)
    time.sleep(3)
    print("updated; flights:", m.request(PORTS["flights"], "/", timeout_s=10)[:40])


def down():
    rt = json.loads(RUNTIME.read_text())
    print(Machine.connect(rt["machine_id"], ConnectOptions(target="cloud", api_key=TOKEN)).delete(include_usage=True))


if __name__ == "__main__":
    {"down": down, "resolve": resolve, "update": update}.get(sys.argv[1] if sys.argv[1:] else "", deploy)()
