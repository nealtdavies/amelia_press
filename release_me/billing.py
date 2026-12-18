"""Billing gateway: per-minute quote and checkout.

v0.1 ships only the StubBillingGateway (auto-approves, for development).
The production adapter is Stripe Checkout, fulfilling on the
``checkout.session.completed`` webhook after signature verification:
  https://docs.stripe.com/checkout/fulfillment
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

from .config import Settings
from .models import Job


def quote_pence(duration_s: float, price_per_minute_pence: int) -> int:
    """Charge per started minute, minimum one minute."""
    minutes = max(1, math.ceil(duration_s / 60))
    return minutes * price_per_minute_pence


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
        return StubBillingGateway()
    raise NotImplementedError(f"Billing mode '{settings.billing_mode}' is not implemented yet")
