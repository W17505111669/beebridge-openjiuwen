"""Immutable evidence supplied by a trusted, durable compensation authority."""
from dataclasses import dataclass
from typing import Protocol

from .order_evidence import amount_minor


def void_verdict(owned: set[tuple[str, str]], observed: list[tuple[str, str, str]], *, complete: bool) -> str:
    if not owned or not complete or len(observed) != len(owned):
        return "REVIEW_REQUIRED"
    expected = {(target, key, "VOIDED") for target, key in owned}
    return "ROLLED_BACK" if set(observed) == expected else "REVIEW_REQUIRED"


@dataclass(frozen=True, slots=True)
class Creation:
    target: str
    source: str
    rowid: str


@dataclass(frozen=True, slots=True)
class VoidPlan:
    """Only confirmed creations, in execution order. Complete covers all downstream actions."""
    run_id: str
    key: str
    vendor: str
    minor: int
    tax_id: str
    created: tuple[Creation, ...]
    complete: bool

    def matches(self, order: dict) -> bool:
        return (
            bool(self.key and self.vendor and self.tax_id)
            and self.key == order.get("idempotency_key") and self.vendor == order.get("vendor")
            and self.tax_id == order.get("tax_id") and type(self.minor) is int
            and self.minor == amount_minor(order.get("amount"))
        )

    def valid_for(self, run_id: str, order: dict, sources: dict[str, str]) -> bool:
        return (
            self.complete is True and bool(run_id) and self.run_id == run_id and self.matches(order)
            and type(self.created) is tuple and bool(self.created)
            and all(type(c) is Creation and isinstance(c.rowid, str) and c.rowid.isascii()
                    and c.rowid.isdecimal() and not c.rowid.startswith("0") for c in self.created)
            and [(c.target, c.source) for c in self.created] == list(sources.items())
            and len(set(sources.values())) == len(sources)
        )


class VoidAuthority(Protocol):
    """Server-side only. No default implementation and no transport-supplied plans.

    lookup must return an independently authorized compensation request backed by
    durable creation evidence (also after consumption). consume must atomically
    check the entire plan and spend its permission once, before the first write.
    """
    def lookup(self, key: str) -> VoidPlan | None: ...
    def consume(self, plan: VoidPlan) -> bool: ...
