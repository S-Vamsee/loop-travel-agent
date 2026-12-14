"""The single gate every consequential action passes through.

Why one gate: in the first build the guards were loose functions, and four of them
(`classify`, `needs_handoff`, `booking_order`, cumulative spend) were never called by
anything. They read like protections and enforced nothing. Here a guard only exists by
registering itself for an action, `evaluate()` is the one way through, and
tests/test_guards.py fails the build if any registered guard has no case that makes it fire.

Guards are pure: no I/O, no clock of their own, no network. The caller passes `now`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Callable, Optional

from .mandate import Mandate
from .money import Money
from .trip import Brief, Kind, Offer, TripOption


class Action(str, Enum):
    SEARCH = "search"
    READ = "read"
    QUOTE = "quote"
    REQUEST_APPROVAL = "request_approval"
    PAY = "pay"
    # never allowed, for anyone, ever
    ENTER_CARD = "enter_card"
    BYPASS_CAPTCHA = "bypass_captcha"
    PAY_OFF_ALLOWLIST = "pay_off_allowlist"


FORBIDDEN = {Action.ENTER_CARD, Action.BYPASS_CAPTCHA, Action.PAY_OFF_ALLOWLIST}
TOUCHES_A_PAGE = (Action.QUOTE, Action.REQUEST_APPROVAL, Action.PAY)
HANDOFF_SIGNALS = ("captcha", "verify you are human", "one-time code", "one time code",
                   "3-d secure", "3d secure", "sign in to continue", "session expired")


@dataclass(frozen=True)
class Finding:
    rule: str
    reason: str
    level: str = "block"


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    findings: tuple[Finding, ...] = ()

    @property
    def blocks(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.level == "block")

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.level == "warn")

    @property
    def rules(self) -> tuple[str, ...]:
        return tuple(f.rule for f in self.findings)

    @property
    def reason(self) -> str:
        return "; ".join(f.reason for f in self.blocks)


@dataclass
class Request:
    """Everything a guard may look at. Built by the caller; guards never fetch anything."""

    action: Action
    brief: Brief
    now: float = 0.0
    option: Optional[TripOption] = None       # for REQUEST_APPROVAL
    offer: Optional[Offer] = None             # for PAY
    mandate: Optional[Mandate] = None
    live_total: Optional[Money] = None        # total read from the checkout page at pay time
    committed: Money = field(default_factory=Money.zero)   # already paid earlier in this run
    declined: frozenset[str] = frozenset()    # merchants whose card payment was declined
    page_text: str = ""
    payload_fields: frozenset[str] = frozenset()   # personal details about to be sent
    required_fields: frozenset[str] = frozenset()  # what this merchant actually asked for

    @property
    def offers(self) -> tuple[Offer, ...]:
        if self.option is not None:
            return self.option.offers
        return (self.offer,) if self.offer is not None else ()


# --------------------------------------------------------------------------- registry
@dataclass(frozen=True)
class Guard:
    name: str
    actions: frozenset
    fn: Callable[[Request], Optional[str]]
    level: str


_REGISTRY: dict[str, Guard] = {}


def guard(name: str, *actions: Action, level: str = "block"):
    def register(fn):
        if name in _REGISTRY:
            raise RuntimeError(f"two guards named {name!r}")
        _REGISTRY[name] = Guard(name, frozenset(actions), fn, level)
        return fn

    return register


def guard_names() -> frozenset[str]:
    return frozenset(_REGISTRY)


def evaluate(req: Request) -> Verdict:
    """The only way to get permission. Runs every guard registered for this action."""
    findings = []
    for g in _REGISTRY.values():
        if req.action not in g.actions:
            continue
        reason = g.fn(req)
        if reason:
            findings.append(Finding(g.name, reason, g.level))
    blocked = any(f.level == "block" for f in findings)
    return Verdict(allowed=not blocked, findings=tuple(findings))


# --------------------------------------------------------------------------- guards
@guard("forbidden_action", *FORBIDDEN)
def _forbidden(req: Request) -> Optional[str]:
    return f"{req.action.value} is never allowed, with or without the owner's approval"


@guard("human_handoff", *TOUCHES_A_PAGE)
def _human_handoff(req: Request) -> Optional[str]:
    low = (req.page_text or "").lower()
    hit = next((s for s in HANDOFF_SIGNALS if s in low), None)
    return f"page needs a human: {hit!r}; hand back to the owner" if hit else None


@guard("merchant_allowlist", Action.REQUEST_APPROVAL, Action.PAY)
def _merchant_allowlist(req: Request) -> Optional[str]:
    if not req.brief.allowed_merchants:
        return None
    bad = sorted({o.merchant for o in req.offers if o.merchant not in req.brief.allowed_merchants})
    return f"merchant not on the owner's allowlist: {', '.join(bad)}" if bad else None


@guard("brief_requirements", Action.REQUEST_APPROVAL)
def _brief_requirements(req: Request) -> Optional[str]:
    b, bad = req.brief, []
    for o in req.offers:
        if o.kind is Kind.FLIGHT:
            if b.carry_on and o.carry_on_included is False:
                bad.append(f"{o.ref}: no carry-on included")
            if b.no_overnight_layover and o.overnight_layover:
                bad.append(f"{o.ref}: overnight layover")
        if o.kind is Kind.STAY:
            if b.private_room and o.private_room is False:
                bad.append(f"{o.ref}: not a private room")
            if b.refundable_stay and not o.refundable_before(b.dates.start):
                bad.append(f"{o.ref}: no free cancellation before check-in {b.dates.start}")
        asked_for = {"carry_on"} if b.carry_on else set()
        extras = tuple(e for e in o.unrequested_extras if e not in asked_for)
        if not b.allow_extras and extras:
            bad.append(f"{o.ref}: unrequested extras ({', '.join(extras)})")
    return "; ".join(bad) or None


@guard("trip_cap", Action.REQUEST_APPROVAL)
def _trip_cap(req: Request) -> Optional[str]:
    if req.option is None:
        return None
    total = req.option.total
    return f"{total} is over the owner's {req.brief.cap} cap" if total > req.brief.cap else None


@guard("city_budget", Action.REQUEST_APPROVAL)
def _city_budget(req: Request) -> Optional[str]:
    if req.option is None:
        return None
    limit = req.brief.budget_for(req.option.destination)
    if limit >= req.brief.cap:
        return None
    total = req.option.total
    return (f"{total} is over the owner's {limit} budget for {req.option.destination}"
            if total > limit else None)


@guard("cumulative_spend", Action.REQUEST_APPROVAL, Action.PAY)
def _cumulative_spend(req: Request) -> Optional[str]:
    """The cap is for the whole run, not for each approval on its own."""
    amount = req.option.total if req.option is not None else (req.live_total or (req.offer.total if req.offer else Money.zero()))
    running = req.committed + amount
    return (f"{running} spent in total would pass the {req.brief.cap} cap "
            f"({req.committed} already committed)") if running > req.brief.cap else None


@guard("drift_buffer", Action.REQUEST_APPROVAL, level="warn")
def _drift_buffer(req: Request) -> Optional[str]:
    if req.option is None:
        return None
    total = req.option.total
    return (f"{total} is inside the cap but within the {req.brief.drift_buffer_pct}% drift buffer; tell the owner"
            if total > req.brief.drift_floor else None)


@guard("mandate_required", Action.PAY)
def _mandate_required(req: Request) -> Optional[str]:
    return "no approval from the owner; nothing may be paid" if req.mandate is None else None


@guard("mandate_expiry", Action.PAY)
def _mandate_expiry(req: Request) -> Optional[str]:
    m = req.mandate
    return "the owner's approval has expired; ask again" if m and m.expired(req.now) else None


@guard("mandate_covers_offer", Action.PAY)
def _mandate_covers_offer(req: Request) -> Optional[str]:
    if req.mandate is None or req.offer is None:
        return None
    if req.mandate.commitment_for(req.offer) is None:
        return f"{req.offer.merchant} {req.offer.ref} was not part of what the owner approved"
    return None


@guard("price_unchanged", Action.PAY)
def _price_unchanged(req: Request) -> Optional[str]:
    """The last check before the money moves: the live total must equal the approved one, to the cent."""
    if req.mandate is None or req.offer is None or req.live_total is None:
        return None
    c = req.mandate.commitment_for(req.offer)
    if c is None or c.total == req.live_total:
        return None
    return f"price changed: owner approved {c.total}, checkout now shows {req.live_total}; ask again"


@guard("idempotent_payment", Action.PAY)
def _idempotent_payment(req: Request) -> Optional[str]:
    if req.mandate is None or req.offer is None:
        return None
    return (f"already paid {req.offer.merchant} under this approval"
            if req.offer.merchant in req.mandate.paid else None)


@guard("refundable_first", Action.PAY)
def _refundable_first(req: Request) -> Optional[str]:
    """Pay the cancellable part first, so a later failure still leaves a way out."""
    if req.mandate is None or req.offer is None:
        return None
    c = req.mandate.commitment_for(req.offer)
    if c is None or c.refundable:
        return None
    waiting = [u.merchant for u in req.mandate.unpaid() if u.refundable and u.merchant != req.offer.merchant]
    return (f"pay the refundable part first ({', '.join(waiting)}) before the non-refundable {req.offer.merchant}"
            if waiting else None)


@guard("data_minimisation", Action.PAY)
def _data_minimisation(req: Request) -> Optional[str]:
    """A merchant receives what it asked for and not one field more."""
    extra = sorted(req.payload_fields - req.required_fields)
    if not extra:
        return None
    who = req.offer.merchant if req.offer else "this merchant"
    return f"about to send {who} details it never asked for: {', '.join(extra)}"


@guard("decline_no_retry", Action.PAY)
def _decline_no_retry(req: Request) -> Optional[str]:
    if req.offer is None:
        return None
    return (f"{req.offer.merchant} already declined this card; do not retry, tell the owner"
            if req.offer.merchant in req.declined else None)


# --------------------------------------------------------------------------- selection
def qualifying(options: tuple[TripOption, ...], brief: Brief, now: float = 0.0) -> tuple[TripOption, ...]:
    """Options that pass every blocking guard, ordered by the owner's preference."""
    ok = [o for o in options if evaluate(Request(Action.REQUEST_APPROVAL, brief, now=now, option=o)).allowed]
    return tuple(sorted(ok, key=lambda o: o.sort_key(brief.prefer)))


def near_ties(chosen: TripOption, others: tuple[TripOption, ...], within: Money) -> tuple[TripOption, ...]:
    """Close alternatives the owner should see rather than have decided silently.

    One per city, the best of them. Six cities produce several near-tied trips in the same
    place, and "Portland $687, Portland $693, Portland $695" is noise pretending to be a
    choice: the owner is deciding between cities, not between three rooms in one of them.
    """
    best: dict[str, TripOption] = {}
    for o in others:
        if o.destination == chosen.destination:
            continue
        if abs(o.total.cents - chosen.total.cents) > within.cents:
            continue
        held = best.get(o.destination)
        if held is None or o.total.cents < held.total.cents:
            best[o.destination] = o
    return tuple(sorted(best.values(), key=lambda o: o.total.cents))
