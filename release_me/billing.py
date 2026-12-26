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
    50p a minute: 45 minutes costs 2250p, and 45 minutes 1 second costs 2300p.
    """
    minutes = max(1, math.ceil(duration_s / 60))
    return (minutes * price_pence + per_minutes - 1) // per_minutes  # whole numbers, so no rounding drift


def scan_price_pence(settings: Settings, duration_s: float, fact_check: bool) -> int:
    """What a scan costs the customer. Fact checking is an extra, scaled by length in the same way."""
    extra = settings.fact_price_pence if fact_check else 0
    return quote_pence(duration_s, settings.price_pence + extra, settings.price_minutes)


def rate_text(pence: int, minutes: int, currency: str) -> str:
    """"50p a minute", or "£25 for every 45 minutes"."""
    small = currency.lower() == "gbp" and pence < 100
    amount = f"{pence}p" if small else price_text(pence, currency).replace(".00", "")
    return f"{amount} a minute" if minutes == 1 else f"{amount} for every {minutes} minutes"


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


def may_start_a_company(settings: Settings, email: str, email_verified: bool) -> bool:
    """While there are no card payments, every scan on a public website is at the operator's cost. So only the people
    named to test it may start a company there; whoever they invite may join it."""
    if settings.billing_mode != "stub" or not settings.base_url.startswith("https://"):
        return True
    return email_verified and email.casefold() in settings.testers


def get_billing_gateway(settings: Settings) -> BillingGateway:
    if settings.billing_mode == "stub":
        if settings.base_url.startswith("https://"):
            log.warning("payments are not set up: scans are free, so only RELEASE_ME_TESTERS may start a company")
        return StubBillingGateway()
    raise NotImplementedError(f"Billing mode '{settings.billing_mode}' is not implemented yet")
