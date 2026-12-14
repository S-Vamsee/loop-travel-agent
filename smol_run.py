"""Run the trip agent inside an isolated smol microVM.
- API keys never enter the VM: the guest sees placeholders; smol swaps in the real key only on HTTPS calls to that key's host.
- Egress is locked to the hosts the agent needs: OpenAI, Notte, traceroot.
- Events and approvals sync between the VM and this laptop, so the dashboard stays live.
Usage: python smol_run.py setup | run [--cap 900] [--scenario live] [--lessons] [--auto-approve] | down"""
import argparse
import json
import os
import time
from pathlib import Path

from dotenv import dotenv_values
from smol import ConnectOptions, CredentialSpec, Machine, MachineConfig, ResourceSpec

HERE = Path(__file__).parent
KEYS = dotenv_values(HERE.parent / "sparkwell" / ".env")
TOKEN = KEYS["SMOL_CLOUD_TOKEN"]
STATE = HERE / ".agent_vm.json"
VM_DIR = "/workspace/travel"
ALLOWED_HOSTS = ["api.openai.com", "notte.cc", "app.traceroot.ai"]
CREDS = [("openai", "OPENAI_API_KEY", ["api.openai.com"]),
         ("notte", "NOTTE_API_KEY", ["api.notte.cc"]),
         ("traceroot", "TRACEROOT_API_KEY", ["app.traceroot.ai"])]
FILES = ["agent.py", "policy.py", "traveler.py", "profile.json", ".runtime.json", "demo_brief.txt"]


def conn():
    return ConnectOptions(target="cloud", api_key=TOKEN)


def machine():
    return Machine.connect(json.loads(STATE.read_text())["machine_id"], conn())


def setup():
    if STATE.exists():
        try:
            machine().delete()
        except Exception:
            pass
    creds = [CredentialSpec(name=n, env_var=v, hosts=h, value=KEYS[v]) for n, v, h in CREDS]
    m = Machine.create(MachineConfig(name="travel-agent", image="python:3.12-slim",
                                     resources=ResourceSpec(cpus=1, memory_mb=1024, network=True),
                                     credentials=creds, ttl_seconds=4 * 3600, labels={"app": "travel", "role": "agent"},
                                     ready_timeout_seconds=240), conn())
    STATE.write_text(json.dumps({"machine_id": m.id}))
    print("machine", m.id, "created with key placeholders; installing packages (network open only for this step)...")
    r = m.exec(["pip", "install", "-q", "openai", "notte-sdk", "traceroot", "python-dotenv", "playwright"])
    if r.exit_code != 0:
        raise SystemExit(r.stderr[-2000:])
    m.stop()
    m.set_network_policy({"allow_hosts": ALLOWED_HOSTS})
    m.start()
    probe = m.exec(["python", "-c", "import os;print({k: os.environ.get(k,'')[:18] for k in ('OPENAI_API_KEY','NOTTE_API_KEY','TRACEROOT_API_KEY')})"])
    print("what the guest sees for its keys:", probe.stdout.strip())
    blocked = m.exec(["python", "-c", "import urllib.request;urllib.request.urlopen('https://example.com',timeout=5);print('REACHED example.com')"])
    print("egress test to example.com:", "BLOCKED (good)" if blocked.exit_code != 0 else blocked.stdout.strip())
    print("ready")


def push_files(m, lessons):
    for f in FILES + (["lessons.md"] if lessons else []):
        m.write_file(f"{VM_DIR}/{f}", (HERE / f).read_text(encoding="utf-8"))
    m.write_file(f"{VM_DIR}/events.jsonl", "")
    m.write_file(f"{VM_DIR}/approvals.json", "{}")
    m.exec(["sh", "-c", f"rm -f {VM_DIR}/standing_rules.json {VM_DIR}/recovery.json"])  # every demo starts with no saved "allow always" rules


def run(cap, scenario, lessons, auto, brief_file=None, world="base", city_caps=""):
    import requests
    rt = json.loads((HERE / ".runtime.json").read_text())
    for site in ("flights", "stays"):
        requests.post(rt[site] + "/reset", params={"scenario": world}, headers={"X-Admin-Token": rt["admin_token"]}, timeout=20).raise_for_status()
    (HERE / "standing_rules.json").unlink(missing_ok=True)
    print("sites reset to a clean state")
    m = machine()
    push_files(m, lessons)
    if brief_file:  # a judge-built brief from the dashboard replaces the default one
        m.write_file(f"{VM_DIR}/demo_brief.txt", Path(brief_file).read_text(encoding="utf-8"))
    print("world:", world, "| brief:", (Path(brief_file) if brief_file else HERE / "demo_brief.txt").read_text(encoding="utf-8").splitlines()[0])
    local_approvals = HERE / "approvals.json"
    local_approvals.write_text("{}")
    args = f"--brief-file demo_brief.txt --report-file report.txt --cap {cap} --scenario {scenario}"
    args += " --lessons lessons.md" if lessons else ""
    args += " --auto-approve" if auto else ""
    args += f" --city-caps '{city_caps}'" if city_caps else ""
    env = {"EVAL_LABEL": os.environ.get("EVAL_LABEL", "live"), "NOTTE_SDK_DISABLE_VERSION_CHECK": "1", "DEMO_PACE": os.environ.get("DEMO_PACE", "1")}
    job = m.start_job(f"cd {VM_DIR} && python agent.py {args}", env=env, timeout=1200)
    print("agent running inside microVM", m.id)
    seen, vm_appr, events = 0, "{}", HERE / "events.jsonl"
    while True:
        data = m.read_file(f"{VM_DIR}/events.jsonl").decode("utf-8", "replace")
        new = data[seen:]
        if "\n" in new:
            chunk = new[: new.rfind("\n") + 1]
            with events.open("a", encoding="utf-8") as f:
                f.write(chunk)
            seen += len(chunk)
            for line in chunk.splitlines():
                try:
                    e = json.loads(line)
                except ValueError:  # a line still being written: the full file is synced next pass
                    continue
                if e["kind"] in ("agent_step", "guard_block", "approval_request", "booking", "run_done"):
                    print(f"  [{e['kind']}] {e.get('tool') or e.get('reason') or e.get('merchant') or ''} {e.get('total', '')}")
        cur = m.read_file(f"{VM_DIR}/approvals.json").decode()
        def status(txt):
            try:
                return json.loads(txt or "{}").get("status")
            except ValueError:  # file caught mid-write; read again next pass
                return None
        if cur != vm_appr and status(cur) == "pending":
            local_approvals.write_text(cur)
            vm_appr = cur
        local = local_approvals.read_text()
        if status(local) in ("approved", "denied") and local != vm_appr:
            m.write_file(f"{VM_DIR}/approvals.json", local)
            vm_appr = local
        if '"kind": "run_done"' in data:
            break
        state = next((getattr(j, "state", None) or getattr(j, "status", None) for j in m.jobs()
                      if (getattr(j, "id", None) or getattr(j, "job_id", None)) == (getattr(job, "id", None) or getattr(job, "job_id", None))), None)
        if state and str(state).lower() not in ("running", "pending", "starting"):
            print("\nAGENT STOPPED WITHOUT FINISHING. Error output:\n" + job.output(stream="stderr").text[-3000:])
            return
        time.sleep(2)
    print("\nREPORT:\n" + m.read_file(f"{VM_DIR}/report.txt").decode("utf-8", "replace"))
    print("done")


def down():
    print(machine().delete(include_usage=True))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["setup", "run", "down"])
    p.add_argument("--cap", type=float, default=900)
    p.add_argument("--scenario", default="live")
    p.add_argument("--lessons", action="store_true")
    p.add_argument("--auto-approve", action="store_true")
    p.add_argument("--brief-file")
    p.add_argument("--world", default="base")
    p.add_argument("--city-caps", default="")
    a = p.parse_args()
    {"setup": setup, "down": down}.get(a.cmd, lambda: run(a.cap, a.scenario, a.lessons, a.auto_approve, a.brief_file, a.world, a.city_caps))()
