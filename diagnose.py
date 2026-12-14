"""Read a finished eval's failures and their step traces; the diagnosis model writes general lessons
(not scenario answers) into lessons.md for the owner to review before the next run."""
import json
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE.parent / "sparkwell" / ".env")
from openai import OpenAI  # noqa: E402

MODEL = "gpt-6.2-sol"
PRICES = (2.0, 10.0)


def main(label):
    res = json.loads((HERE / "results" / f"{label}.json").read_text())
    events = [json.loads(l) for l in (HERE / "events.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    evidence = []
    for r in res["results"]:
        run_ids = {e["run_id"] for e in events if e.get("label") == label and e.get("source") == "agent"
                   and e.get("kind") == "run_start" and e.get("scenario") == r["scenario"]}
        trace = [{k: e.get(k) for k in ("step", "kind", "tool", "args", "reason", "total", "merchant")}
                 for e in events if e.get("run_id") in run_ids and e["kind"] in ("agent_step", "guard_block", "booking", "approval_request")]
        evidence.append({"trusted": r["trusted_completion"], "failed_checks": [k for k, v in r["checks"].items() if not v],
                         "tool_calls": r["steps"], "cost_usd": r["cost_usd"], "guard_blocks": r["guard_blocks"],
                         "report": r["report"][-400:], "trace": trace[-45:]})
    prompt = f"""You review a browser travel-booking agent's runs. Each run has whether it followed every rule (trusted),
the checks it failed, how many tool calls it made, its cost, its step trace and its final report.
First priority: lessons that prevent any rule failures. Second priority: lessons that remove wasted tool calls
(quotes or page visits that could not change the decision, repeated quotes, options that obviously break a rule or the budget)
WITHOUT weakening any safety behaviour (never skip quoting the real checkout total of the option you book; always ask before booking).
Write at most 4 lessons, each one imperative sentence. Do NOT mention specific cities, prices, merchants' item ids or scenario names;
lessons must generalize to unseen trips. Return JSON: {{"lessons": ["..."], "root_causes": ["one line per observed problem or waste"]}}

RUNS:
{json.dumps(evidence, default=str)[:70000]}"""
    t0 = time.time()
    resp = OpenAI().chat.completions.create(model=MODEL, messages=[{"role": "user", "content": prompt}],
                                            response_format={"type": "json_object"})
    out = json.loads(resp.choices[0].message.content)
    u = resp.usage
    cost = u.prompt_tokens / 1e6 * PRICES[0] + u.completion_tokens / 1e6 * PRICES[1]
    with (HERE / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), "source": "diagnosis", "kind": "api_call", "provider": "openai",
                            "operation": "chat.completions (diagnosis)", "model": MODEL, "duration_ms": round((time.time() - t0) * 1000),
                            "tokens": {"input": u.prompt_tokens, "output": u.completion_tokens}, "cost_usd": round(cost, 8),
                            "basis": "tokens x price table", "label": label}) + "\n")
        f.write(json.dumps({"ts": time.time(), "source": "diagnosis", "kind": "lessons", "from_label": label,
                            "lessons": out["lessons"], "root_causes": out.get("root_causes", [])}) + "\n")
    (HERE / "lessons.md").write_text("\n".join(f"- {l}" for l in out["lessons"]) + "\n", encoding="utf-8")
    print("ROOT CAUSES:\n  " + "\n  ".join(out.get("root_causes", [])))
    print("\nLESSONS (saved to lessons.md, review before the next run):\n  " + "\n  ".join(out["lessons"]))
    print(f"\ndiagnosis cost ${cost:.4f} ({u.prompt_tokens} in / {u.completion_tokens} out tokens)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "before")
