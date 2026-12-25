"""Billing gateway: quote by programme length, and checkout.

v0.1 ships only the StubBillingGateway (auto-approves, for development).
The production adapter is Stripe Checkout, fulfilling on the
``checkout.session.completed`` webhook after signature verification:
  https://docs.stripe.com/checkout/fulfillment
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Protocol

from .config import Settings
from .models import Job

log = logging.getLogger(__name__)


def quote_pence(duration_s: float, price_pence: int, per_minutes: int) -> int:
    """``price_pence`` buys ``per_minutes`` of programme; other lengths pay in proportion.

    Charged by the started minute, minimum one, and rounded up to the whole penny. At the default
    GBP 25 for 45 minutes: 45 minutes costs 2500p, 44 minutes 2445p and 90 minutes 5000p.
    """
    minutes = max(1, math.ceil(duration_s / 60))
    return (minutes * price_pence + per_minutes - 1) // per_minutes  # whole numbers, so no rounding drift


def scan_price_pence(settings: Settings, duration_s: float, fact_check: bool) -> int:
    """What a scan costs the customer. Fact checking is an extra, scaled by length in the same way."""
    extra = settings.fact_price_pence if fact_check else 0
    return quote_pence(duration_s, settings.price_pence + extra, settings.price_minutes)


def price_text(pence: int, currency: str) -> str:
    """"£25.00", or "25.00 USD" where we have no sign for the currency."""
    amount = f"{pence / 100:,.2f}"
    return f"£{amount}" if currency.lower() == "gbp" else f"{amount} {currency.upper()}"


@dataclass(frozen=True)
class CheckoutResult:
    paid: bool
    checkout_url: str | None = None


class BillingGateway(Protocol):
    def start_checkout(self, job: Job) -> CheckoutResult: ...


class StubBillingGateway:
    """Development only: every checkout is treated as immediately paid."""

    def start_checkout(self, job: Job) -> CheckoutResult:
        return CheckoutResult(paid=True)


def get_billing_gateway(settings: Settings) -> BillingGateway:
    if settings.billing_mode == "stub":
        if settings.base_url.startswith("https://"):
            log.warning("payments are not set up: every scan on this public site is free")
        return StubBillingGateway()
    raise NotImplementedError(f"Billing mode '{settings.billing_mode}' is not implemented yet")
