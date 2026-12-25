"""Billing gateway: per-block quote and checkout.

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


def quote_pence(duration_s: float, block_minutes: int, price_per_block_pence: int) -> int:
    """Charge per started block of ``block_minutes``, minimum one block.

    At the default 1 minute and 100p (GBP 1 a minute): 45 minutes costs 4500p, and 45 minutes
    1 second costs 4600p.
    """
    blocks = max(1, math.ceil(duration_s / (block_minutes * 60)))
    return blocks * price_per_block_pence


def scan_price_pence(settings: Settings, duration_s: float, fact_check: bool) -> int:
    """What a scan costs the customer. Fact checking is an extra, charged by the same block as the scan."""
    extra = settings.fact_price_per_block_pence if fact_check else 0
    return quote_pence(duration_s, settings.block_minutes, settings.price_per_block_pence + extra)


def price_text(pence: int, currency: str) -> str:
    """"£45.00", or "45.00 USD" where we have no sign for the currency."""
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
