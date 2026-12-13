import io
import json

import numpy as np
import pandas as pd
import pytest

from ppa.data import wem_data
from scripts.build_wem_cache import fill_short_gaps
from scripts.fetch_wem_availability import extract_stream


@pytest.fixture
def cache(tmp_path):
    for name in ["price", "profiles", "registry"]:
        (tmp_path / name).mkdir()
    half_hours = pd.date_range("2025-01-01", periods=17520, freq="30min")
    pd.DataFrame({"price": np.tile([-20.0, 120.0], 8760)}, index=half_hours).to_parquet(tmp_path / "price/rtp_2025.parquet")
    pd.DataFrame({"TEST_PV": 0.2, "TEST_WF": 0.4}, index=wem_data.calendar_hours(2025)).to_parquet(tmp_path / "profiles/uif_cf_2025.parquet")
    pd.DataFrame([dict(duid="TEST_PV", fuel_tech="Solar", year=2025, eligible=True),
                  dict(duid="TEST_WF", fuel_tech="Wind", year=2025, eligible=True),
                  dict(duid="HYBRID", fuel_tech="Solar", year=2025, eligible=False)]).to_parquet(tmp_path / "registry/plant_years.parquet")
    return tmp_path


def test_wem_uses_matching_local_calendar_and_half_hour_prices(cache):
    ts = wem_data.timeseries("TEST_PV", "TEST_WF", 2025, 75, cache)
    assert ts.attrs == {"market": "WEM", "clock": "AWST", "settlement_region": "WEM"}
    assert ts.index.equals(wem_data.calendar_hours(2025))
    assert ts.ts_MktPrice.eq(50).all()
    assert len(wem_data.load_prices(2025, cache_dir=cache)) == 17520
    assert wem_data.available_years(cache) == [2025]
    assert wem_data.timeseries(None, None, 2025, 75, cache).ts_PVGen.eq(0).all()


def test_wem_rejects_other_market_codes_hybrid_and_wrong_technology(cache):
    for pv, wind in [("NEM_PV", "TEST_WF"), ("HYBRID", "TEST_WF"), ("TEST_WF", None)]:
        with pytest.raises(ValueError):
            wem_data.timeseries(pv, wind, 2025, 75, cache)


def test_wem_rejects_incomplete_prices_and_invalid_availability(cache):
    p = cache / "price/rtp_2025.parquet"
    pd.read_parquet(p).iloc[1:].to_parquet(p)
    with pytest.raises(ValueError, match="every half hour"):
        wem_data.load_prices(2025, cache_dir=cache)
    p = cache / "profiles/uif_cf_2025.parquet"
    bad = pd.read_parquet(p)
    bad.iloc[12, 0] = 1.2
    bad.to_parquet(p)
    with pytest.raises(ValueError, match="Invalid WEM"):
        wem_data.load_cf("TEST_PV", 2025, cache)


def test_uif_extractor_preserves_telemetry_quality_and_ignores_future_intervals():
    signal = dict(tag="YANDIN_WF1.energy.unconstrainedIFScada", value="70.5",
                  qualityFlag="bad", asAtTimeStamp="2025-01-01T07:59:00+08:00")
    case = dict(status="Normal", dispatchInterval="2025-01-01T08:00:00+08:00",
                primaryDispatchInterval="2025-01-01T08:00:00+08:00", scada=[signal], constraintLookUp={})
    future = dict(case, dispatchInterval="2025-01-01T08:05:00+08:00")
    data = json.dumps(dict(data=dict(caseData=[case, future])), separators=(",", ":")).encode()
    rows = list(extract_stream(io.BytesIO(data)))
    assert len(rows) == 1
    assert rows[0][1:4] == ["YANDIN_WF1", "70.5", "bad"]


def test_gap_repair_does_not_partially_fill_long_or_boundary_gaps():
    s = pd.Series([np.nan, 1, np.nan, np.nan, 4, np.nan, np.nan, np.nan, 8, np.nan],
                  index=pd.date_range("2025-01-01", periods=10, freq="5min"))
    repaired = fill_short_gaps(s)
    assert repaired.iloc[2:4].tolist() == [2, 3]
    assert repaired.iloc[[0, 5, 6, 7, 9]].isna().all()


def test_bundled_wem_profiles_are_independent_complete_and_separate_from_nem():
    if not wem_data.available_years():
        pytest.skip("WEM acquisition not yet bundled")
    for year in wem_data.available_years():
        plants = wem_data.list_eligible_plants(year)
        assert set(plants.region) == {"WEM"}
        assert "SBSOLAR1_CUNDERDIN_PV1" not in set(plants.duid)
        for code in plants.duid:
            series = wem_data.load_cf(code, year)
            assert len(series) == len(wem_data.calendar_hours(year))
            assert series.between(0, 1).all()
        assert plants.set_index("duid").loc["WARRADARGE_WF1", "capacity_registered_mw"] == 180
        prices = wem_data.load_prices(year)
        assert prices.index[0] == pd.Timestamp(year=year, month=1, day=1)
