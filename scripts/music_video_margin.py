"""Maximum-allowance subscription stress model for Music Video Studio.

Usage assumptions (conservative *scenarios*, not measured costs):
- Every subscriber consumes 100% of monthly processing credits.
- Full advertised storage allowance is occupied throughout the month.
- Uncached egress equals one download of the full storage allowance/month.
  This excludes Supabase's pooled free 250-GB allocation deliberately.
- Infrastructure reserve is 10% of post-card-fee subscription revenue.
- Only 40% of revenue remaining after reserves can fund GPU processing,
  supporting a 60% processing-margin target BEFORE unmodeled expenses.
- Current GPU pricing must be BENCHMARKED for 1080p/1440p/4K/6K/8K.
- Subscription credits roll over, so cash timing/credit liability differs
  from the single-month utilization stress case below.

This is scenario analysis and NOT guaranteed profit, forecast, tax accounting,
provider invoice reconciliation or a contractual quota.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cloud import music_video, pricing  # noqa: E402


def money(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def scenarios(
    *,
    egress_gib_per_storage_gib: Decimal = Decimal("1"),
    infrastructure_fraction: Decimal = Decimal("0.10"),
    gpu_share: Decimal = Decimal("0.40"),
):
    data = pricing.catalog()
    model = data["cost_model"]
    stripe_rate = Decimal(str(model["stripe_percentage"]))
    stripe_fixed = Decimal(str(model["stripe_fixed_usd"]))
    storage_rate = Decimal(str(model["supabase_overage_storage_usd_per_gb_month"]))
    egress_rate = Decimal("0.09")
    lowest_yield = pricing.conservative_net_credit_after_reserves(
        egress_gib_per_storage_gib=egress_gib_per_storage_gib,
        monthly_infrastructure_fraction=infrastructure_fraction,
    )
    if lowest_yield <= 0:
        raise ValueError("The advertised plans do not cover assumed fixed reserves.")
    results = []
    for plan in pricing.plans():
        if not plan["credits"]:
            continue
        price = Decimal(str(plan["price_usd"]))
        credits = Decimal(str(plan["credits"]))
        storage = Decimal(str(plan["storage_gib"]))
        payment = price * stripe_rate + stripe_fixed
        storage_cost = storage * storage_rate
        egress_cost = storage * egress_gib_per_storage_gib * egress_rate
        infra = (price - payment) * infrastructure_fraction
        available = price - payment - storage_cost - egress_cost - infra
        gpu_budget = min(available * gpu_share, credits * lowest_yield * gpu_share)
        remaining = available - gpu_budget
        results.append(
            {
                "id": plan["id"],
                "price_usd": money(price),
                "credits": int(credits),
                "storage_gib": int(storage),
                "card_fees_usd": money(payment),
                "storage_reserved_usd": money(storage_cost),
                "egress_reserved_usd": money(egress_cost),
                "infra_reserved_usd": money(infra),
                "gpu_cost_ceiling_usd": money(gpu_budget),
                "estimated_remaining_usd": money(remaining),
                "actual_profit_known": False,
                "note": "Modeled contribution, before additional unmeasured costs or taxes.",
            }
        )
    return {
        "assumptions": {
            "credits_used": "100% each billing cycle",
            "storage_used": "100% of advertised allowance all month",
            "egress_gib_per_storage_gib": str(egress_gib_per_storage_gib),
            "egress_per_gib_overage_usd": str(egress_rate),
            "supabase_included_storage_or_egress": "Intentionally not discounted",
            "infra_fraction": str(infrastructure_fraction),
            "max_gpu_share_of_postreserve_revenue": str(gpu_share),
            "minimum_net_credit_yield_after_reserves_usd": str(lowest_yield),
            "gpu_worker_costs_measured": False,
            "subscription_credit_rollover_liability": "Not quantified",
        },
        "plans": results,
        "three_minute_drill_examples": [
            {
                "resolution": resolution,
                **music_video.render_estimate(
                    180, resolution, captions=True, auto_grade=True, style="drill"
                ),
            }
            for resolution in music_video.OUTPUTS
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    arguments = parser.parse_args()
    result = scenarios()
    header = (
        "| Plan | Price | Credits | Card fees | Storage reserve | "
        "Egress reserve | Infra reserve | GPU ceiling | Contribution* |"
    )
    separator = "|---|---:|---:|---:|---:|---:|---:|---:|---:|"
    lines = [header, separator]
    for item in result["plans"]:
        lines.append(
            "| "
            + " | ".join(
                [
                    item["id"],
                    "$" + item["price_usd"],
                    str(item["credits"]),
                    "$" + item["card_fees_usd"],
                    "$" + item["storage_reserved_usd"],
                    "$" + item["egress_reserved_usd"],
                    "$" + item["infra_reserved_usd"],
                    "$" + item["gpu_cost_ceiling_usd"],
                    "$" + item["estimated_remaining_usd"],
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "*Contribution is a **modeled worst-usage scenario**, NOT a measured net profit.",
            "It excludes actual GPU invoices, taxes, staff, chargebacks, backups, "
            "transcoding/analysis, support, fixed DB costs, and future credit liabilities.",
            "The GPU ceiling is an enforceable planning budget, not proof any GPU job "
            "can render within it.",
            "All 6K and 8K jobs remain disabled until high-memory worker benchmarks pass.",
            "",
            "3-minute drill music video (adaptive grade and timed lyrics):",
        ]
    )
    for example in result["three_minute_drill_examples"]:
        lines.append(
            f"- {example['resolution']}: {example['total']} credits "
            f"(encoding {example['render']}, shot grade {example['shot_grading']}, "
            f"captions {example['lyric_captions']}, dense cuts {example['dense_editing']})."
        )
    text = "\n".join(lines) + "\n"
    print(text)
    if arguments.json:
        arguments.json.parent.mkdir(parents=True, exist_ok=True)
        arguments.json.write_text(json.dumps(result, indent=2), encoding="utf8")
    if arguments.markdown:
        arguments.markdown.parent.mkdir(parents=True, exist_ok=True)
        arguments.markdown.write_text(text, encoding="utf8")


if __name__ == "__main__":
    main()
