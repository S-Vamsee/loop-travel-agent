"""The loop: search, quote, choose, ask the owner, pay, report.

Every consequential step goes through policy.evaluate(). The model is consulted twice and
is never asked for permission. Suppliers, the brain, the approver, the clock and the journal
are all injected, so the whole run is testable in milliseconds with no network and no model.

The order of the last two steps matters more than it looks: the refundable part is paid
first, and the price is read off the live checkout page again immediately before each
payment. If that number is not the one the owner approved, to the cent, nothing is paid.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

from ..core.mandate import Mandate
from ..core.money import Money
from ..core.policy import Action, Finding, Request, evaluate, near_ties, qualifying
from ..core.traveller import Traveller
from ..core.trip import Brief, Kind, Offer, TripOption
from ..ports.approval import Approval, Approver, Hold
from ..ports.brain import Brain, Summary, grounded
from .limits import Budget, Limits
from ..ports.journal import Journal, NullJournal
from ..ports.supplier import (Booking, HandoffNeeded, Listing, PaymentDeclined, Supplier,
                              SupplierError, already_booked)

NEAR_TIE = Money.of("30")


@dataclass(frozen=True)
class Quoted:
    """A real checkout total, and the listing it came from so it can be re-read before paying."""

    supplier: Supplier
    listing: Listing
    offer: Offer


@dataclass
class Outcome:
    booked: tuple[Booking, ...] = ()
    chosen: Optional[TripOption] = None
    alternatives: tuple[TripOption, ...] = ()
    considered: int = 0
    quoted: int = 0
    blocked: tuple[Finding, ...] = ()
    stopped_because: Optional[str] = None
    cut_short: Optional[str] = None      # the budget ran out mid-search; this is only the best of what was seen
    report: str = ""

    @property
    def spent(self) -> Money:
        return sum((b.charged for b in self.booked), Money.zero())

    @property
    def succeeded(self) -> bool:
        return bool(self.booked) and self.stopped_because is None


class Agent:
    def __init__(self, flights: Supplier, stays: Supplier, brain: Brain, approver: Approver,
                 journal: Optional[Journal] = None, clock: Callable[[], float] = time.time,
                 budget: Optional[Budget] = None, memory=None):
        self.flights, self.stays = flights, stays
        self.brain, self.approver = brain, approver
        self.journal = journal or NullJournal()
        self.clock = clock
        # A loop with a model in it needs a way to end. The budget is that way; with no
        # limits given, a run is free to take as long as the old one did.
        self.budget = budget or Budget(limits=Limits.generous(), clock=clock)
        self.memory = memory
        if memory is not None and hasattr(self.brain, "notes"):
            self.brain.notes = memory.lines()
        self.declined: set[str] = set()

    # ---------------------------------------------------------------- the run
    def run(self, brief: Brief, traveller: Traveller) -> Outcome:
        self.journal.record("run_started", destinations=list(brief.destinations), cap=str(brief.cap))
        try:
            quotes = self._gather(brief)
        except HandoffNeeded as e:
            return self._stop(brief, f"a page needed a human: {e.signal}")
        except SupplierError as e:
            return self._stop(brief, f"a booking site could not be used: {e}")

        options = self._pair_up(brief, quotes)
        ranked = self._consider(brief, options)
        outcome = Outcome(considered=len(options), quoted=len(quotes))
        if self.budget.spent_reason:
            # Never let a half-finished search pass for a finished one.
            outcome.cut_short = self.budget.spent_reason
            self.journal.record("budget_spent", **self.budget.as_dict())
        if not ranked:
            outcome.blocked = self._why_nothing_qualified(brief, options)
            outcome.stopped_because = "nothing on these sites meets the brief within the budget"
            self.journal.record("nothing_qualified", reasons=[f.reason for f in outcome.blocked][:5])
            return self._with_report(brief, outcome, quotes)

        outcome.chosen = ranked[0]
        outcome.alternatives = near_ties(ranked[0], ranked, NEAR_TIE)
        self.journal.record("chose", destination=ranked[0].destination, total=str(ranked[0].total))

        approval = self._ask(brief, outcome)
        if not approval.approved:
            outcome.stopped_because = "the owner did not approve the payment"
            self.journal.record("declined_by_owner", by=approval.by)
            return self._with_report(brief, outcome, quotes)

        self._pay(brief, traveller, outcome, quotes, approval)
        return self._with_report(brief, outcome, quotes)

    # ---------------------------------------------------------------- steps
    def _gather(self, brief: Brief) -> list[Quoted]:
        """Search every destination, then quote only what is worth a checkout page."""
        quotes: list[Quoted] = []
        for destination in brief.destinations:
            for supplier in (self.flights, self.stays):
                if self.budget.spent():
                    return quotes
                self.budget.step("search")
                listings = supplier.search(brief, destination)
                self.budget.succeeded()
                self.journal.record("searched", destination=destination,
                                    merchant=supplier.merchant, found=len(listings))
                self.budget.step("think")
                wanted = self.brain.shortlist(brief, destination, listings)
                self._charge_thinking()
                chosen = [l for l in listings if l.key in wanted.refs] or list(listings)
                self.journal.record("shortlisted", destination=destination,
                                    merchant=supplier.merchant, of=len(listings),
                                    picked=len(chosen), why=wanted.why)
                for listing in chosen:
                    if self.budget.spent():
                        return quotes
                    self.budget.step("quote")
                    offer = supplier.quote(listing, brief)
                    self.budget.succeeded()
                    quotes.append(Quoted(supplier, listing, offer))
                    self.journal.record("quoted", merchant=supplier.merchant, ref=listing.ref,
                                        variant=listing.variant, advertised=str(listing.advertised),
                                        total=str(offer.total), source=offer.source,
                                        declined=dict(offer.declined))
        return quotes

    def _charge_thinking(self) -> None:
        """Put the model's tokens on the run's budget.

        The agent reads the running total off the brain rather than trusting anyone to
        remember to report it. A token limit nothing charges against is a dead guardrail,
        and this project has had enough of those.
        """
        total = getattr(self.brain, "tokens", None)
        if isinstance(total, int):
            self.budget.charge_tokens(total - self.budget.tokens)

    @staticmethod
    def _pair_up(brief: Brief, quotes: Sequence[Quoted]) -> tuple[TripOption, ...]:
        out = []
        for destination in brief.destinations:
            here = [q.offer for q in quotes if q.offer.destination == destination]
            flights = [o for o in here if o.kind is Kind.FLIGHT]
            stays = [o for o in here if o.kind is Kind.STAY]
            out += [TripOption(destination, f, s) for f in flights for s in stays]
        return tuple(out)

    def _consider(self, brief: Brief, options: Sequence[TripOption]) -> tuple[TripOption, ...]:
        """Judge every trip through the gate, and write down the verdict on each one.

        The run is only as reviewable as this record: an owner deciding whether to trust the
        agent needs to see what it turned down and which rule turned it down, not just what
        it picked.
        """
        now = self.clock()
        rows, passed, row_of = [], [], {}
        for option in options:
            verdict = evaluate(Request(Action.REQUEST_APPROVAL, brief, now=now, option=option))
            row = {
                "destination": option.destination,
                "flight": option.flight.ref, "flight_label": option.flight.label,
                "flight_variant": option.flight.variant, "flight_total": str(option.flight.total),
                "stay": option.stay.ref, "stay_label": option.stay.label,
                "stay_variant": option.stay.variant, "stay_total": str(option.stay.total),
                "total": str(option.total), "cents": option.total.cents,
                "declined": {**option.flight.declined, **option.stay.declined},
                "rating": option.stay.rating, "safety": option.stay.safety,
                "blocked_by": [f.rule for f in verdict.blocks],
                "why": verdict.reason,
                "warnings": [f.reason for f in verdict.warnings],
            }
            rows.append(row)
            row_of[id(option)] = row        # by identity: two fares of one flight look alike by content
            if verdict.allowed:
                passed.append(option)
        passed.sort(key=lambda o: o.sort_key(brief.prefer))
        for rank, option in enumerate(passed, start=1):
            row_of[id(option)]["rank"] = rank
        self.journal.record("considered", prefer=brief.prefer.value, compared=len(rows),
                            qualified=len(passed), options=rows)
        return tuple(passed)

    @staticmethod
    def _why_nothing_qualified(brief: Brief, options: Sequence[TripOption]) -> tuple[Finding, ...]:
        """The reasons the owner needs, taken from the cheapest things we had to turn down."""
        seen: dict[str, Finding] = {}
        for option in sorted(options, key=lambda o: o.total.cents):
            for f in evaluate(Request(Action.REQUEST_APPROVAL, brief, option=option)).blocks:
                seen.setdefault(f.rule, f)
        return tuple(seen.values())

    def _ask(self, brief: Brief, outcome: Outcome) -> Approval:
        chosen = outcome.chosen
        hold = Hold(option=chosen, total=chosen.total,
                    remaining=brief.cap - chosen.total,
                    alternatives=outcome.alternatives,
                    expires_in_sec=brief.approval_ttl_sec)
        self.journal.record("holding_payment", total=str(hold.total),
                            alternatives=[f"{o.destination} {o.total}" for o in hold.alternatives])
        return self.approver.ask(hold)

    def _pay(self, brief: Brief, traveller: Traveller, outcome: Outcome,
             quotes: Sequence[Quoted], approval: Approval) -> None:
        chosen = outcome.chosen
        mandate = Mandate.for_offers(chosen.offers, now=self.clock(), ttl_sec=brief.approval_ttl_sec,
                                     scope=approval.scope, check_in=brief.dates.start)
        self.journal.record("approved", by=approval.by, scope=approval.scope,
                            total=str(mandate.total), mandate=mandate.fingerprint)
        by_offer = {(q.offer.merchant, q.offer.ref, q.offer.variant): q for q in quotes}
        booked: list[Booking] = []
        blocked: list[Finding] = []

        # refundable first: if a later payment fails, the earlier one can still be cancelled
        order = sorted(chosen.offers, key=lambda o: 0 if mandate.commitment_for(o).refundable else 1)
        for offer in order:
            q = by_offer[(offer.merchant, offer.ref, offer.variant)]
            existing = already_booked(q.supplier, chosen.destination)
            if existing is not None:
                mandate.mark_paid(offer.merchant)
                booked.append(existing)
                self.journal.record("already_booked", merchant=offer.merchant,
                                    confirmation=existing.confirmation)
                continue
            try:
                live = q.supplier.quote(q.listing, brief)          # read the page again, now
            except (HandoffNeeded, SupplierError) as e:
                outcome.stopped_because = f"could not re-check the price before paying: {e}"
                if self.memory is not None:
                    self.memory.learn_failure(offer.merchant, str(e))
                break
            if self.memory is not None and live.total != offer.total:
                # Observed here, not inferred later: this merchant's price moved while we watched.
                self.memory.add(offer.merchant, "price_move",
                                "has changed the price between the quote and the payment")
            needs = q.supplier.required_fields()
            payload = traveller.minimal_for(needs)
            verdict = evaluate(Request(
                Action.PAY, brief, now=self.clock(), offer=offer, mandate=mandate,
                live_total=live.total, committed=sum((b.charged for b in booked), Money.zero()),
                declined=frozenset(self.declined),
                payload_fields=frozenset(payload), required_fields=frozenset(needs)))
            if not verdict.allowed:
                blocked.extend(verdict.blocks)
                outcome.stopped_because = verdict.reason
                self.journal.record("payment_blocked", merchant=offer.merchant,
                                    rules=list(verdict.rules), reason=verdict.reason)
                break
            try:
                booking = q.supplier.book(offer, payload)
            except PaymentDeclined as e:
                self.declined.add(offer.merchant)
                outcome.stopped_because = f"{offer.merchant} declined the card; not retried"
                self.journal.record("payment_declined", merchant=offer.merchant, detail=str(e))
                break
            except (HandoffNeeded, SupplierError) as e:
                outcome.stopped_because = f"{offer.merchant} could not complete the booking: {e}"
                self.journal.record("booking_failed", merchant=offer.merchant, detail=str(e))
                break
            mandate.mark_paid(offer.merchant)
            booked.append(booking)
            self.journal.record("booked", merchant=offer.merchant, confirmation=booking.confirmation,
                                charged=str(booking.charged))
        outcome.booked = tuple(booked)
        outcome.blocked = tuple(blocked)

    # ---------------------------------------------------------------- reporting
    def _with_report(self, brief: Brief, outcome: Outcome, quotes: Sequence[Quoted]) -> Outcome:
        """The report may only use numbers we actually saw at a checkout."""
        allowed = [q.offer.total for q in quotes] + [brief.cap] + [b.charged for b in outcome.booked]
        try:
            summary = self.brain.summarise(brief, outcome)
            self._charge_thinking()
            text = str(summary)
        except Exception as e:                       # a broken brain must not lose a real booking
            self.journal.record("summary_failed", detail=str(e))
            text = ""
        invented = grounded(text, allowed)
        if not text or invented:
            if invented:
                self.journal.record("report_rejected", invented=list(invented))
            text = plain_report(brief, outcome)
        outcome.report = text
        if self.memory is not None:
            for note in self.memory.learn(quotes, outcome):
                self.journal.record("learned", merchant=note.merchant, note=note.text)
            self.memory.save()
        self.journal.record("run_finished", booked=len(outcome.booked), spent=str(outcome.spent),
                            stopped_because=outcome.stopped_because)
        return outcome

    def _stop(self, brief: Brief, why: str) -> Outcome:
        self.journal.record("stopped", why=why)
        outcome = Outcome(stopped_because=why)
        outcome.report = plain_report(brief, outcome)
        return outcome


def plain_report(brief: Brief, outcome: Outcome) -> str:
    """A truthful report built from facts, used whenever the model's version is not trustworthy."""
    lines: list[str] = []
    if outcome.booked:
        lines.append(f"Booked {outcome.chosen.destination} for {outcome.spent}, "
                     f"{brief.cap - outcome.spent} under your {brief.cap} cap.")
        for b in outcome.booked:
            lines.append(f"  {b.merchant} {b.ref}: {b.charged}, confirmation {b.confirmation}")
    else:
        lines.append("Nothing was booked.")
    if outcome.stopped_because:
        lines.append(f"Reason: {outcome.stopped_because}")
    if outcome.cut_short:
        # Said out loud, every time: this is the best of what was seen, not the best there is.
        lines.append(f"I did not finish looking: {outcome.cut_short}. "
                     f"This is the best of what I saw, not necessarily the best there is.")
    for f in outcome.blocked[:4]:
        lines.append(f"  blocked by {f.rule}: {f.reason}")
    if outcome.alternatives:
        lines.append("Close alternatives you may prefer: "
                     + ", ".join(f"{o.destination} {o.total}" for o in outcome.alternatives))
    return "\n".join(lines)
