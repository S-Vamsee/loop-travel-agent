"""Traveler details and owner approvals.

Traveler details: code fills checkout forms from profile.json. The model only says "fill traveler details";
it never sees the values. Each merchant gets only the fields it requires (data minimization).

Approvals: the owner answers a held payment with Allow once, Allow always (within limits) or Deny.
"Allow always" stores a standing rule (merchant + category + max amount + expiry) that code checks
before asking again. A standing rule can never raise the trip cap."""
import json
import time
from pathlib import Path

HERE = Path(__file__).parent
PROFILE = HERE / "profile.json"
RULES = HERE / "standing_rules.json"

REQUIRED_FIELDS = {
    "SkyHarbor": ["first_name", "last_name", "date_of_birth", "gender", "email"],  # airline: Secure Flight data
    "StayNest": ["first_name", "last_name", "email", "phone"],                      # hotel: no DOB, no address
}


def profile():
    return json.loads(PROFILE.read_text(encoding="utf-8"))


def fields_for(merchant):
    p = profile()
    return {k: p[k] for k in REQUIRED_FIELDS[merchant]}


def rules():
    return json.loads(RULES.read_text()) if RULES.exists() else []


def add_rule(merchant, category, max_usd, valid_until_ts, created_by="owner"):
    r = rules()
    r.append({"merchant": merchant, "category": category, "max_usd": float(max_usd), "valid_until": valid_until_ts,
              "created_by": created_by, "created_at": time.time(), "revoked": False})
    RULES.write_text(json.dumps(r, indent=2))
    return r[-1]


def revoke_all():
    r = rules()
    for x in r:
        x["revoked"] = True
    RULES.write_text(json.dumps(r, indent=2))


def standing_match(items, cap_usd):
    """All items must each be covered by an unexpired, unrevoked rule; the trip total must stay within the cap."""
    now = time.time()
    live = [r for r in rules() if not r["revoked"] and r["valid_until"] > now]
    if not live or sum(i["total"] for i in items) > cap_usd:
        return None
    covered = []
    for i in items:
        cat = "flight" if i["merchant"] == "SkyHarbor" else "stay"
        rule = next((r for r in live if r["merchant"] == i["merchant"] and r["category"] == cat and i["total"] <= r["max_usd"]), None)
        if not rule:
            return None
        covered.append(rule)
    return covered
