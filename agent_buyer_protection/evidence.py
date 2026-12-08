"""Answer a card dispute with the record that the agent bought exactly what the buyer asked for.

For the business that took the payment: when a buyer disputes an order their AI agent placed, `dispute-evidence
ORDER --dispute dp_...` sends Stripe the mandate (what the buyer told the agent to buy), the order, and the
check that showed they matched before payment. Shipping proof can be added with --tracking, --carrier and
--shipped-on.

- `--preview` prints the evidence and calls nothing.
- Without `--submit` the evidence is saved on the dispute as a draft, to review in the Stripe dashboard.
- `--submit` sends it to the card network for a decision. Stripe allows that once per dispute, so review first.
- An order that broke its mandate is refused: the buyer is right, so refund instead of fighting.

REFUNDS_STRIPE_KEY is the secret key of the account that took the payment (the same key `refund` uses).
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import date

from .core import check
from .refunds import RefundError, _post

DP_RE = re.compile(r"^dp_[A-Za-z0-9]{6,}$")


def statement(mandate_id: str, m, o, checked_at: str) -> str:
    rules = []
    if m.keywords:
        rules.append(f"title must mention: {', '.join(m.keywords)}")
    for k, v in (m.attributes or {}).items():
        rules.append(f"{k} must be {v}")
    if m.max_unit_price is not None:
        rules.append(f"at most ${m.max_unit_price:,.2f} each")
    if m.max_total is not None:
        rules.append(f"at most ${m.max_total:,.2f} in total")
    rules.append(f"quantity {m.quantity}")
    if m.merchant_allow:
        rules.append(f"only from: {', '.join(m.merchant_allow)}")
    if m.deliver_by:
        rules.append(f"delivered by {m.deliver_by.isoformat()}")
    attrs = ", ".join(f"{k}={v}" for k, v in (o.attributes or {}).items())
    return (
        "This order was placed by the cardholder's own AI shopping agent, acting on the cardholder's "
        "instructions.\n\n"
        f'The cardholder\'s instructions to the agent (mandate {mandate_id}): "{m.description}". '
        f"Limits set: {'; '.join(rules)}.\n\n"
        f'The order: {o.quantity} x "{o.title}" from {o.merchant} at ${o.unit_price:,.2f} each plus '
        f"${o.shipping:,.2f} shipping, ${o.total:,.2f} in total"
        + (f"; attributes {attrs}" if attrs else "")
        + (f"; estimated delivery {o.eta.isoformat()}" if o.eta else "")
        + ".\n\n"
        f"Before payment, at {checked_at}, the order was checked against every one of those instructions and "
        "matched all of them, so the purchase is the one the cardholder authorised. Order reference: "
        f"{o.order_id}."
    )


def build(mandate_id: str, m, o, checked_at: str, tracking: str = "", carrier: str = "", shipped_on: str = ""):
    violations = check(m, o)
    if violations:
        rules = ", ".join(v.rule for v in violations)
        raise RefundError(f"{o.order_id} broke its mandate ({rules}); refund the buyer instead of disputing")
    if shipped_on:
        try:
            date.fromisoformat(shipped_on)
        except ValueError:
            raise RefundError(f"--shipped-on {shipped_on!r} is not a date like 2026-12-01") from None
    if bool(tracking) != bool(carrier):
        raise RefundError("give --tracking and --carrier together")
    form = {
        "evidence[product_description]": f"{o.quantity} x {o.title} from {o.merchant}"[:500],
        "evidence[uncategorized_text]": statement(mandate_id, m, o, checked_at),
        "metadata[order_id]": o.order_id,
        "metadata[mandate_id]": mandate_id,
    }
    if tracking:
        form["evidence[shipping_tracking_number]"] = tracking
        form["evidence[shipping_carrier]"] = carrier
    if shipped_on:
        form["evidence[shipping_date]"] = shipped_on
    return form


def send(dispute: str, form: dict, submit: bool, key: str | None = None, post=None) -> dict:
    key = key if key is not None else os.environ.get("REFUNDS_STRIPE_KEY", "")
    if not key.startswith(("sk_", "rk_")):
        raise RefundError("set REFUNDS_STRIPE_KEY to the secret key of the Stripe account that took the payment")
    if not DP_RE.match(dispute or ""):
        raise RefundError("--dispute must be a Stripe dispute id (dp_...)")
    body = {**form, "submit": "true" if submit else "false"}
    digest = hashlib.sha256(repr(sorted(body.items())).encode()).hexdigest()[:16]
    url = f"https://api.stripe.com/v1/disputes/{dispute}"
    res = (post or _post)(url, key, body, f"abp-evidence-{dispute}-{digest}", "the dispute evidence")
    if res.get("object") != "dispute" or res.get("id") != dispute:
        raise RefundError(f"unexpected answer from Stripe: {str(res)[:200]}")
    return res
