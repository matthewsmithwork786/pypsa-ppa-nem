"""Validate WEM native UIF extracts and build the offline procurement cache."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from urllib.request import urlopen

import numpy as np
import pandas as pd

# Registered historical AC MW, not DC solar MW or later expansion capacity.
PLANTS = {
    "ALBANY_WF1": ("Albany Wind Farm", "Wind", 21.6),
    "ALINTA_WWF": ("Walkaway Wind Farm", "Wind", 89.1),
    "BADGINGARRA_WF1": ("Badgingarra Wind Farm", "Wind", 130.0),
    "EDWFMAN_WF1": ("Emu Downs Wind Farm", "Wind", 80.0),
    "FLATROCKS_WF1": ("Flat Rocks Stage 1 Wind Farm", "Wind", 75.6),
    "GRASMERE_WF1": ("Grasmere Wind Farm", "Wind", 13.8),
    "GREENOUGH_RIVER_PV1": ("Greenough River Solar Farm", "Solar", 40.0),
    "INVESTEC_COLLGAR_WF1": ("Collgar Wind Farm", "Wind", 218.5),
    "MERSOLAR_PV1": ("Merredin Solar Farm", "Solar", 100.0),
    "MWF_MUMBIDA_WF1": ("Mumbida Wind Farm", "Wind", 55.0),
    "WARRADARGE_WF1": ("Warradarge Stage 1 Wind Farm", "Wind", 180.0),
    "YANDIN_WF1": ("Yandin Wind Farm", "Wind", 211.68),
}


def fill_short_gaps(series, maximum=2):
    """Interpolate only complete internal gaps of at most ten minutes."""
    missing = series.isna()
    groups = missing.ne(missing.shift()).cumsum()
    short = missing & missing.groupby(groups).transform("sum").le(maximum)
    filled = series.interpolate(method="time", limit_area="inside")
    return series.mask(short, filled)


def acquire_prices(year, destination):
    sources, pieces = [], []
    for source_year in (year-1, year):
        url = ("https://data.wa.aemo.com.au/public/public-data/datafiles/"
               f"reference-trading-price-csv/ReferenceTradingPrice-{source_year}.csv")
        data = urlopen(url, timeout=90).read()
        sources.append(dict(url=url, sha256=hashlib.sha256(data).hexdigest()))
        frame = pd.read_csv(io.BytesIO(data))
        index = pd.to_datetime(frame["Trading Interval"], format="%d/%m/%Y %H:%M:%S")
        pieces.append(pd.Series(pd.to_numeric(frame["Reference Trading Price"], errors="coerce").to_numpy(), index=index))
    price = pd.concat(pieces).sort_index()
    price = price[~price.index.duplicated(keep="last")]
    expected = pd.date_range(f"{year}-01-01", f"{year+1}-01-01", freq="30min", inclusive="left")
    price = price.reindex(expected)
    if price.isna().any() or not np.isfinite(price).all():
        raise ValueError("Incomplete WEM Reference Trading Prices")
    price.rename("price").to_frame().to_parquet(destination / "price" / f"rtp_{year}.parquet")
    return sources


def build(extracts, destination, year):
    audit = json.loads((extracts / "acquisition.json").read_text())
    expected_days = (pd.Timestamp(year+1, 1, 1)-pd.Timestamp(year, 1, 1)).days + 1
    if audit["failures"] or len(audit["records"]) != expected_days:
        raise ValueError("Finish all daily availability extracts before building the cache")
    parts = [pd.read_csv(extracts / record["extract"]) for record in audit["records"]]
    data = pd.concat(parts, ignore_index=True)
    data["timestamp"] = pd.to_datetime(data.timestamp, utc=True).dt.tz_convert("Australia/Perth").dt.tz_localize(None)
    as_at = pd.to_datetime(data.as_at, utc=True, format="mixed").dt.tz_convert("Australia/Perth").dt.tz_localize(None)
    data["age_s"] = (data.timestamp-as_at).dt.total_seconds()
    data["available_mw"] = pd.to_numeric(data.available_mw, errors="coerce")
    if data.duplicated(["timestamp", "facility_code"]).any():
        raise ValueError("Duplicate WEM plant intervals; review source archive revisions")
    native_index = pd.date_range(f"{year}-01-01", f"{year+1}-01-01", freq="5min", inclusive="left")
    profiles, registry, checks = {}, [], []
    for code, (name, tech, capacity) in PLANTS.items():
        part = data[data.facility_code == code].set_index("timestamp").reindex(native_index)
        raw = part.available_mw.copy()
        # Published good-quality UIF is the bound used by AEMO. A common
        # timestamp anomaly affects all facilities while values still change;
        # retain these published bounds and count timestamp anomalies in audit.
        valid = (part.quality.isin(["good", "aemo_selected_uif"])
                 & np.isfinite(raw) & raw.ge(-capacity * 0.01) & raw.le(capacity * 1.25))
        accepted = raw.where(valid).clip(lower=0, upper=capacity)
        # These two standalone PV sites have no sunlight from 20:00 to 04:00
        # AWST in any season. Remove small positive overnight telemetry offsets.
        # Gross overnight capability instead fails the standalone-solar check.
        overnight = part.index.hour.isin([20, 21, 22, 23, 0, 1, 2, 3])
        gross_night = tech == "Solar" and raw.loc[overnight].gt(capacity * 0.05).any()
        night_offsets = int((accepted.loc[overnight] > 0).sum()) if tech == "Solar" else 0
        if tech == "Solar":
            accepted.loc[overnight & accepted.notna()] = 0.0
        # Two public-archive interruptions leave 70-minute and 15-minute gaps.
        # Bound interpolation to 90 minutes and at most 0.1% of the whole year.
        repaired = fill_short_gaps(accepted, maximum=18)
        hourly = repaired.resample("h").mean().where(repaired.notna().resample("h").sum() == 12) / capacity
        reasons = []
        filled_count = int((accepted.isna() & repaired.notna()).sum())
        if filled_count > 0.001 * len(part):
            reasons.append("More than 0.1% of the year would require interpolation")
        if hourly.isna().any():
            reasons.append(f"{hourly.isna().sum()} hours lack valid independent availability")
        early_peak = repaired.loc[:f"{year}-02-28"].max()
        if early_peak < 0.6 * repaired.max():
            reasons.append("Early-year commissioning check failed")
        if gross_night:
            reasons.append("Night-time UIF suggests non-solar capability")
        eligible = not reasons
        if eligible:
            profiles[code] = hourly.astype("float32")
        summary = dict(duid=code, year=year, station_name=name, fuel_tech=tech, region="WEM",
                       capacity_registered_mw=capacity, lat=np.nan, lon=np.nan,
                       status="operating", first_power_date=None, eligible=eligible,
                       cuf=float(hourly.mean()), reject_reasons="; ".join(reasons))
        registry.append(summary)
        checks.append(dict(**summary, native_intervals=len(part), good_intervals=int(valid.sum()),
                           short_gap_intervals_filled=filled_count,
                           observed_coverage=float(accepted.notna().mean()),
                           maximum_interpolation_minutes=90,
                           published_timestamp_anomalies=int((~part.age_s.between(-5, 300)).sum()),
                           solar_overnight_offsets_zeroed=night_offsets,
                           above_registered_capacity_intervals=int(raw.gt(capacity).sum()),
                           maximum_raw_mw=float(raw.max()), missing_hours=int(hourly.isna().sum())))
    for folder in ["profiles", "price", "registry", "audit"]:
        (destination / folder).mkdir(parents=True, exist_ok=True)
    pd.DataFrame(profiles).rename_axis("timestamp").to_parquet(destination / "profiles" / f"uif_cf_{year}.parquet")
    pd.DataFrame(registry).to_parquet(destination / "registry" / "plant_years.parquet", index=False)
    price_sources = acquire_prices(year, destination)
    audit.update(quality_checks=checks, price_sources=price_sources,
                 excluded_facilities={"SBSOLAR1_CUNDERDIN_PV1": "Hybrid UIF includes battery capability; 50 MW at midnight in verified sample"},
                 timezone="Australia/Perth", clock="AWST", interval_label="start",
                 profile_basis="independent SCADA unconstrainedIFScada MW divided by historical registered AC MW",
                 repair_policy="Only internal gaps of at most 90 minutes are interpolated, with a maximum annual repaired fraction of 0.1%; longer or more extensive gaps reject a plant-year. The longest observed archive interruption in 2025 is 70 minutes. Published good-quality UIF with anomalous timestamps is retained and flagged. Power is bounded by historical registered MW. Standalone solar offsets are zeroed during 20:00-04:00 AWST; gross overnight capability rejects a solar plant-year.")
    (destination / "audit" / f"acquisition_{year}.json").write_text(json.dumps(audit, indent=2))
    print(pd.DataFrame(checks)[["duid", "eligible", "cuf", "short_gap_intervals_filled", "missing_hours", "reject_reasons"]].to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extracts", type=Path, required=True)
    parser.add_argument("--destination", type=Path, default=Path("data/cache/wem"))
    parser.add_argument("--year", type=int, default=2025)
    args = parser.parse_args()
    build(args.extracts, args.destination, args.year)
