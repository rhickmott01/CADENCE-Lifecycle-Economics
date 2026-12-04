"""Documented dollar-year conversion with BLS CPI-U all items (CUUR0000SA0).

Source years use published annual averages. A target year without a published
annual average uses the mean of its available months and is labelled partial.
"""
from pathlib import Path

import polars as pl

from .contracts import ContractViolationError
from .scenario import REFERENCE_DIR

CPI_PATH = REFERENCE_DIR / "cpi_u_CUUR0000SA0.csv"


def cpi_level(year: int, path: Path = CPI_PATH) -> tuple[float, str]:
    cpi = pl.read_csv(path).filter(pl.col("year") == year)
    annual = cpi.filter(pl.col("period") == "M13")
    if annual.height == 1:
        return float(annual["index_value"][0]), f"CPI-U {year} annual average"
    months = cpi.filter(pl.col("period").str.starts_with("M") & (pl.col("period") != "M13"))
    if months.is_empty():
        raise ContractViolationError(f"No CPI-U observations for {year}")
    return (float(months["index_value"].mean()),
            f"CPI-U {year} mean of {months.height} published months (partial year)")


def conversion_factor(source_year: int, target_year: int, path: Path = CPI_PATH) -> dict:
    """Multiply source-year dollars by ``factor`` to express them in target-year dollars."""
    if source_year == target_year:
        return dict(source_year=source_year, target_year=target_year, factor=1.0,
                    method="same_dollar_year")
    source, source_label = cpi_level(source_year, path)
    target, target_label = cpi_level(target_year, path)
    return dict(source_year=source_year, target_year=target_year, factor=target / source,
                method=f"BLS CUUR0000SA0: {target_label} / {source_label}")
