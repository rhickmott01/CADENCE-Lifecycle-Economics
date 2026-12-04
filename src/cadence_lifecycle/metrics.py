"""Benefit-cost ratio and discounted payback derived from the reconciled component table."""
import polars as pl

from .cashflows import KEYS

AVOIDED_LOSS_COMPONENTS = ("building_loss", "interior_loss", "contents_loss", "downtime",
                           "debris_brick_wood", "debris_concrete_steel")


def decision_metrics(contributions: pl.DataFrame, cashflows: pl.DataFrame,
                     baseline_option_id: str) -> pl.DataFrame:
    """BCR = PV avoided losses / PV net added ownership cost (replacement, maintenance,
    disposal, terminal, salvage). Undefined when the option adds no net ownership cost.
    Payback = first year the cumulative discounted incremental net becomes >= 0 and stays there.
    """
    c = contributions.with_columns(pl.col("component").is_in(AVOIDED_LOSS_COMPONENTS).alias("is_loss"))
    agg = c.group_by(KEYS).agg(
        pl.col("npv_contribution_real").filter(pl.col("is_loss")).sum().alias("pv_avoided_losses_real"),
        (-pl.col("npv_contribution_real").filter(~pl.col("is_loss")).sum()).alias("pv_net_added_ownership_cost_real"),
        pl.col("npv_contribution_real").sum().alias("incremental_npv_real"))
    agg = agg.with_columns(
        pl.when(pl.col("pv_net_added_ownership_cost_real") > 0)
        .then(pl.col("pv_avoided_losses_real") / pl.col("pv_net_added_ownership_cost_real"))
        .otherwise(None).alias("benefit_cost_ratio"),
        pl.when(pl.col("pv_net_added_ownership_cost_real") > 0).then(pl.lit("defined"))
        .otherwise(pl.lit("undefined_no_net_added_cost")).alias("bcr_status"))
    base = cashflows.filter(pl.col("option_id") == baseline_option_id).select(
        "asset_id", "decision_year", "offset", pl.col("discounted_real").alias("baseline_discounted"))
    running = (cashflows.join(base, on=["asset_id", "decision_year", "offset"], validate="m:1")
               .sort(KEYS + ["offset"])
               .with_columns((pl.col("baseline_discounted") - pl.col("discounted_real"))
                             .cum_sum().over(KEYS).alias("cumulative_incremental_real")))
    payback = running.group_by(KEYS).agg(
        pl.col("offset").filter(pl.col("cumulative_incremental_real") < 0).max().alias("last_negative"),
        pl.col("offset").max().alias("last_offset"))
    payback = payback.with_columns(
        pl.when(pl.col("last_negative").is_null()).then(0)
        .when(pl.col("last_negative") < pl.col("last_offset")).then(pl.col("last_negative") + 1)
        .otherwise(None).alias("discounted_payback_offset"))
    return (agg.join(payback.select(KEYS + ["discounted_payback_offset"]), on=KEYS, validate="1:1")
            .with_columns((pl.col("decision_year") + pl.col("discounted_payback_offset")).alias("discounted_payback_year"),
                          (pl.col("option_id") == baseline_option_id).alias("is_baseline"))
            .sort(KEYS))
