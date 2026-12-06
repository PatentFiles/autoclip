"""Single authoritative retail price/allowance catalog shared with the Bolt frontend.

The JSON file is included in the cloud Docker image. A Stripe Price ID never
authorizes a payout unless the verified remote Price amount/interval matches
this catalog. Company-funded jobs remain closed until measured COGS pass the
per-operation gross-margin gate.
"""

import json
import os
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

CATALOG_FILE = Path(__file__).resolve().parent.parent / "catalog" / "pricing.json"


@lru_cache(maxsize=1)
def catalog():
    data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    assert len({p["id"] for p in data["monthly"] + data["packs"]}) == (
        len(data["monthly"]) + len(data["packs"])
    ), "Duplicate Stripe product identifiers"
    return data


def plans():
    return catalog()["monthly"]


def packs():
    return catalog()["packs"]


def plan(tier):
    return next((p for p in plans() if p["id"] == tier), plans()[0])


def product(product_id):
    return next((p for p in plans() + packs() if p["id"] == product_id), None)


def is_pack(product_id):
    return any(p["id"] == product_id for p in packs())


def is_subscription(product_id):
    return any(p["id"] == product_id and p["price_usd"] > 0 for p in plans())


def rate_entry(capability):
    return next((r for r in catalog()["rates"] if r["capability"] == capability), None)


def rate(capability):
    """Backend charges the exact rate returned by /v1/account.

    Operators may override a capability rate; the live website must display
    the effective rate, and production cost gating validates its margin.
    """
    entry = rate_entry(capability)
    if not entry:
        return Decimal(0)
    baseline = Decimal(entry["credits_per_unit"])
    override = os.getenv("CREDITS_" + capability.upper().replace("-", "_"))
    if not override:
        return baseline
    try:
        value = Decimal(override)
        if not value.is_finite() or value <= 0:
            return Decimal(0)
        return value
    except (InvalidOperation, ValueError):
        return Decimal(0)


def effective_rates():
    return [{**r, "credits_per_unit": float(rate(r["capability"]))} for r in catalog()["rates"]]


def product_pricing(product_id):
    offer = product(product_id)
    if not offer:
        raise ValueError("Unknown billing product")
    return int(offer["price_usd"] * 100), offer["credits"]


def floor_net_revenue_per_credit():
    """Worst retail source: include card fees, allocated storage, bonus awards.
    Deliberately evaluate the highest advertised allowances as fully used.
    """
    settings = catalog()["cost_model"]
    fee = Decimal(str(settings["stripe_percentage"]))
    fixed = Decimal(str(settings["stripe_fixed_usd"]))
    storage_rate = Decimal(str(settings["supabase_overage_storage_usd_per_gb_month"]))
    values = []
    for offer in plans() + packs():
        if not offer["credits"] or not offer["price_usd"]:
            continue
        net = Decimal(offer["price_usd"]) * (1 - fee) - fixed
        if "storage_gib" in offer:
            # A conservative incremental allocation even if Supabase has an
            # organization-level included 100 GB. No free allowance here.
            net -= Decimal(offer["storage_gib"]) * storage_rate
        values.append(net / Decimal(offer["credits"]))
    return min(values)


def conservative_net_credit_after_reserves(
    *,
    egress_gib_per_storage_gib=Decimal("1"),
    monthly_infrastructure_fraction=Decimal("0.10"),
):
    """Least-favorable plan-wide net revenue per included credit.

    Unlike gross retail credit yield, this reserves one complete uncached
    download of every advertised storage GiB, plus a ten-percent allowance
    for non-GPU infrastructure. This is a budget/safety scenario, NOT an
    observed customer margin. Fixed costs and actual outbound bytes must be
    reconciled separately; pooled Supabase quotas are conservatively ignored.
    """
    model = catalog()["cost_model"]
    fee = Decimal(str(model["stripe_percentage"]))
    fixed = Decimal(str(model["stripe_fixed_usd"]))
    storage_gib = Decimal(str(model["supabase_overage_storage_usd_per_gb_month"]))
    egress = Decimal("0.09")
    factor = Decimal(str(egress_gib_per_storage_gib))
    overhead = Decimal(str(monthly_infrastructure_fraction))
    if not 0 <= factor <= 10 or not 0 <= overhead < 1:
        raise ValueError("Invalid operating reserve assumptions.")
    candidates = []
    for offer in plans():
        if not offer["price_usd"] or not offer["credits"]:
            continue
        revenue = Decimal(str(offer["price_usd"])) * (1 - fee) - fixed
        storage = Decimal(str(offer["storage_gib"]))
        remaining = revenue - storage * storage_gib - storage * factor * egress
        remaining -= revenue * overhead
        candidates.append(remaining / Decimal(str(offer["credits"])))
    return min(candidates)


def cost_guard(capability):
    """Return False when measured cost or projected net yield is not credible."""
    unit_rate = rate(capability)
    if unit_rate <= 0:
        return False
    if os.getenv("ENFORCE_UNIT_ECONOMICS", "0") != "1":
        return True
    key = "COST_USD_" + capability.upper().replace("-", "_")
    try:
        measured = Decimal(os.environ[key])
        hard_floor = floor_net_revenue_per_credit()
        configured = Decimal(os.getenv("NET_USD_PER_CREDIT", str(hard_floor)))
        value_per_credit = min(hard_floor, configured)
        margin = Decimal(os.getenv("TARGET_GROSS_MARGIN", "0.60"))
        return bool(
            measured.is_finite()
            and measured > 0
            and value_per_credit.is_finite()
            and value_per_credit > 0
            and margin.is_finite()
            and 0 <= margin < 1
            and measured <= unit_rate * value_per_credit * (1 - margin)
        )
    except (InvalidOperation, KeyError, ValueError):
        return False


def public_catalog():
    """All user-facing catalog fields; never expose internal cost model details."""
    values = catalog()
    return {
        "version": values["version"],
        "currency": values["currency"],
        "monthly": values["monthly"],
        "packs": values["packs"],
        "rates": effective_rates(),
        "production_surcharge": values["production_surcharge"],
        "explanation": values["explanation"],
        "rollover": values["rollover"],
        "enterprise_note": values["enterprise_note"],
    }
