"""Adjustable scenario configuration: any houses, localities and roof options.

A scenario is a JSON document validated here. Durham is only the bundled
example (``config/scenarios/durham_example.json``). Every locality-specific
input (coordinates, county, state, IECC climate zone, terrain) and every house
attribute (Hazus construction/height class, floor and roof area, bedrooms) is
an explicit field, so new localities and house types need no code changes.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[2]
REFERENCE_DIR = ROOT / "config" / "reference"
VALID_CLIMATE_ZONES = ("1A", "2A", "2B", "3A", "3B", "3C", "4A", "4B", "4C",
                       "5A", "5B", "5C", "6A", "6B", "7", "8")
OFFICIAL_MATERIALS = ("OFFICIAL_ASPHALT", "OFFICIAL_METAL", "OFFICIAL_TILE")
BEDROOMS = ("Efficiency", "One-Bedroom", "Two-Bedroom", "Three-Bedroom", "Four-Bedroom")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class HouseConfig(_Strict):
    """Hazus RES1 description; values come from Hazus tables, not this file."""
    house_type_id: str = Field(min_length=1)
    construction_class: Literal["Economy", "Average", "Custom", "Luxury"]
    height_class: Literal["One-story", "Two-story", "Three-story", "Split level"]
    basement: Literal["none", "finished", "unfinished"] = "none"
    floor_area_sqft: float = Field(gt=0)
    roof_area_sqft: float = Field(gt=0)
    bedrooms: Literal[BEDROOMS] = "Two-Bedroom"
    location_cost_factor: float = Field(default=1.0, gt=0)
    location_cost_factor_source: str = "not_applied_national_average"

    @property
    def stories(self) -> int:
        return {"One-story": 1, "Two-story": 2, "Three-story": 3, "Split level": 1}[self.height_class]

    @property
    def footprint_sqft(self) -> float:
        """Top-story footprint wetted by roof water (single-story water balance)."""
        return self.floor_area_sqft / self.stories


class AssetConfig(_Strict):
    asset_id: str = Field(min_length=1)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    county_fips: str = Field(pattern=r"^\d{5}$")
    state_code: str = Field(pattern=r"^[A-Z]{2}$")
    climate_zone: str
    terrain_id: int = Field(ge=1, le=5)
    house: HouseConfig
    existing_material_id: str = Field(min_length=1, description="Exact shared-mass subtype")
    existing_official_material_id: Literal[OFFICIAL_MATERIALS]
    existing_roof_age_years: int = Field(ge=0, le=100)
    existing_eul_years: int = Field(gt=0, le=100)

    @field_validator("climate_zone")
    @classmethod
    def _zone(cls, value):
        if value not in VALID_CLIMATE_ZONES:
            raise ValueError(f"climate_zone must be one of {VALID_CLIMATE_ZONES}")
        return value

    @model_validator(mode="after")
    def _age(self):
        if self.existing_roof_age_years > self.existing_eul_years:
            raise ValueError("existing roof is already past its EUL; supply production state upstream")
        return self


class RoofOptionConfig(_Strict):
    option_id: str = Field(min_length=1)
    timing: Literal["at_burnout", "now"]
    material_id: str | None = Field(default=None, description="Exact shared-mass subtype; None keeps existing")
    official_material_id: Literal[OFFICIAL_MATERIALS] | None = None
    new_eul_years: int | None = Field(default=None, gt=0, le=100)
    installed_cost_per_sqft: float = Field(ge=0)
    maintenance_per_sqft_year: float = Field(ge=0)
    cost_dollar_year: int = Field(ge=1900, le=2200)
    cost_source: str = Field(min_length=1)

    @model_validator(mode="after")
    def _like_for_like(self):
        if (self.material_id is None) != (self.official_material_id is None):
            raise ValueError("material_id and official_material_id are set together")
        if self.timing == "now" and self.material_id is None:
            raise ValueError("an immediate replacement must name its material")
        return self


class FinancialConfig(_Strict):
    decision_year: int = Field(ge=1900, le=2200)
    horizon_years: int = Field(ge=1, le=100)
    real_discount_rate: float = Field(gt=-1, le=1)
    base_dollar_year: int = Field(ge=1900, le=2200)
    terminal_policy: Literal["none", "straight_line"]
    climate_scaling: Literal["cadence_annual_factors", "none"] = "cadence_annual_factors"


class WaterConfig(_Strict):
    """Wind-to-water bridge settings; see docs/wind_water_bridge.md."""
    covering_leakage_fraction: float = Field(ge=0, le=1)
    total_capacity_mm: float = Field(gt=0, description="Water depth over the footprint giving full interior loss")
    capacity_proportions: dict[str, float]
    calibration_building_type: str = "WSF1"
    calibration_ages: list[int] = Field(min_length=1)
    calibration_wind_min_mph: float = 60.0
    calibration_wind_max_mph: float = 200.0
    admitted_rain_mm_override: float | None = Field(default=None, gt=0)

    @field_validator("capacity_proportions")
    @classmethod
    def _proportions(cls, value):
        if set(value) != {"ceiling", "partitions", "contents", "floor"} or min(value.values()) <= 0:
            raise ValueError("capacity_proportions needs positive ceiling/partitions/contents/floor")
        return value


class DataPaths(_Strict):
    gev_return_periods_csv: str
    wind_climate_scaling_parquet: str
    fragility_root: str
    shared_reference_root: str
    cadence_root: str

    def resolved(self) -> dict[str, Path]:
        out = {}
        for name, value in self.model_dump().items():
            path = Path(os.path.expandvars(os.path.expanduser(value)))
            out[name] = path if path.is_absolute() else (ROOT / path).resolve()
        return out


class ScenarioConfig(_Strict):
    scenario_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    data_status: Literal["illustrative"]
    housing_source_year: int
    baseline_option_id: str = Field(min_length=1)
    financial: FinancialConfig
    water: WaterConfig
    data_paths: DataPaths
    assets: list[AssetConfig] = Field(min_length=1)
    options: list[RoofOptionConfig] = Field(min_length=2)

    @model_validator(mode="after")
    def _identities(self):
        ids = [a.asset_id for a in self.assets]
        if len(set(ids)) != len(ids):
            raise ValueError("asset_id values must be unique")
        option_ids = [o.option_id for o in self.options]
        if len(set(option_ids)) != len(option_ids):
            raise ValueError("option_id values must be unique")
        if self.baseline_option_id not in option_ids:
            raise ValueError("baseline_option_id must name one of the options")
        baseline = next(o for o in self.options if o.option_id == self.baseline_option_id)
        if baseline.timing != "at_burnout":
            raise ValueError("baseline keeps the existing roof until burnout")
        return self


def load_scenario(path: Path) -> ScenarioConfig:
    return ScenarioConfig.model_validate(json.loads(Path(path).read_text()))
