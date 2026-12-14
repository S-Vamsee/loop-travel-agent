"""Real Claude Code token usage for this project, read from Claude Code's own local session logs.

Every assistant response in ~/.claude/projects/<project>/*.jsonl carries the API `usage` block
(input, output, cache-write, cache-read tokens) and the model id. We de-duplicate by message id
(one response can be logged in several chunks) and sum. Build-time only: the agent never calls Claude.
"""
import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path

def _default_log_dir():
    # Claude Code stores a project's sessions under ~/.claude/projects/<project path with non-alphanumerics as "-">
    root = Path(__file__).resolve().parent.parent
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))


LOG_DIR = Path(os.environ["CLAUDE_LOG_DIR"]) if os.environ.get("CLAUDE_LOG_DIR") else _default_log_dir()
_cache = {"at": 0, "data": None}


def usage(max_age=60):
    if _cache["data"] and time.time() - _cache["at"] < max_age:
        return _cache["data"]
    seen, models, sessions = {}, defaultdict(lambda: defaultdict(int)), defaultdict(int)
    first = last = None
    for f in sorted(LOG_DIR.glob("*.jsonl")) if LOG_DIR.exists() else []:
        with open(f, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                msg = e.get("message") or {}
                u, mid = msg.get("usage"), msg.get("id") or e.get("uuid")
                if not u or msg.get("role") != "assistant":
                    continue
                seen[mid] = (msg.get("model", "unknown"), u, f.stem, e.get("timestamp"))
    for model, u, sess, ts in seen.values():
        m = models[model]
        m["requests"] += 1
        for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
            m[k] += int(u.get(k) or 0)
        sessions[sess] += 1
        if ts:
            first = ts if not first or ts < first else first
            last = ts if not last or ts > last else last
    tot = defaultdict(int)
    for m in models.values():
        for k, v in m.items():
            tot[k] += v
    data = {"models": {k: dict(v) for k, v in models.items()}, "total": dict(tot), "sessions": len(sessions),
            "first": first, "last": last, "source": f"Claude Code session logs ({len(sessions)} sessions), usage field of every response, de-duplicated"}
    _cache.update(at=time.time(), data=data)
    return data


if __name__ == "__main__":
    print(json.dumps(usage(), indent=2))
