"""Offline WEM availability profiles and matching AWST settlement prices."""
from pathlib import Path

import numpy as np
import pandas as pd

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache" / "wem"


def calendar_hours(year):
    return pd.date_range(f"{year}-01-01", f"{year+1}-01-01", freq="h", inclusive="left")


def available_years(cache_dir=CACHE_DIR):
    root = Path(cache_dir)
    manifest = root / "registry" / "plant_years.parquet"
    if not manifest.exists():
        return []
    plants = pd.read_parquet(manifest)
    eligible_years = set(plants.loc[plants.eligible, "year"])
    return sorted(int(p.stem.split("_")[-1]) for p in (root / "profiles").glob("uif_cf_*.parquet")
                  if int(p.stem.split("_")[-1]) in eligible_years
                  and (root / "price" / f"rtp_{p.stem.split('_')[-1]}.parquet").exists())


def list_eligible_plants(year, cache_dir=CACHE_DIR):
    path = Path(cache_dir) / "registry" / "plant_years.parquet"
    if not path.exists():
        return pd.DataFrame(columns=["duid", "station_name", "fuel_tech", "region", "lat", "lon",
                                     "capacity_registered_mw", "cuf"])
    plants = pd.read_parquet(path)
    return plants.loc[(plants.year == year) & plants.eligible].copy()


def load_prices(year, hourly=False, cache_dir=CACHE_DIR):
    """Thirty-minute Reference Trading Prices, labelled by interval start in AWST."""
    prices = pd.read_parquet(Path(cache_dir) / "price" / f"rtp_{year}.parquet")["price"]
    expected = pd.date_range(f"{year}-01-01", f"{year+1}-01-01", freq="30min", inclusive="left")
    if not prices.index.equals(expected) or not np.isfinite(prices).all():
        raise ValueError(f"WEM {year} prices must cover every half hour in AWST.")
    return prices.resample("h").mean() if hourly else prices


def load_cf(facility, year, cache_dir=CACHE_DIR):
    if facility is None:
        return pd.Series(0.0, index=calendar_hours(year))
    allowed = list_eligible_plants(year, cache_dir)
    if facility not in set(allowed.duid):
        raise ValueError(f"No validated full-year WEM availability profile for {facility} in {year}.")
    profile = pd.read_parquet(Path(cache_dir) / "profiles" / f"uif_cf_{year}.parquet")[facility]
    if (not profile.index.equals(calendar_hours(year)) or not np.isfinite(profile).all()
            or not profile.between(0, 1).all()):
        raise ValueError(f"Invalid WEM availability profile for {facility} in {year}.")
    return profile


def timeseries(pv, wind, year, load, cache_dir=CACHE_DIR):
    plants = list_eligible_plants(year, cache_dir).set_index("duid")
    for code, tech in [(pv, "Solar"), (wind, "Wind")]:
        if code is not None and (code not in plants.index or plants.loc[code, "fuel_tech"] != tech):
            raise ValueError(f"Select a WEM {tech.lower()} availability profile.")
    frame = pd.DataFrame({"ts_PVGen": load_cf(pv, year, cache_dir),
                          "ts_WindGen": load_cf(wind, year, cache_dir),
                          "ts_MktPrice": load_prices(year, hourly=True, cache_dir=cache_dir),
                          "ts_LoadMW": load})
    frame.attrs.update(market="WEM", clock="AWST", settlement_region="WEM")
    return frame
