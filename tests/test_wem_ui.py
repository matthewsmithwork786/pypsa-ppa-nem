from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from ppa.data import wem_data


def test_wem_market_uses_wa_profiles_prices_clock_and_hedging_then_returns_to_nem():
    if 2025 not in wem_data.available_years():
        pytest.skip("Validated WEM cache not yet bundled")
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"),
                            default_timeout=360).run()
    app.radio(key="simple_market").set_value("WEM (Western Australia)").run()
    assert not app.exception and not app.error
    assert app.selectbox(key="simple_year_WEM").value == 2025
    pv, wind = app.session_state["simple_PV_plant"], app.session_state["simple_Wind_plant"]
    plants = wem_data.list_eligible_plants(2025).set_index("duid")
    assert plants.loc[pv, "fuel_tech"] == "Solar"
    assert plants.loc[wind, "fuel_tech"] == "Wind"
    assert set(app.multiselect(key="simple_map_regions_WEM").value) == {"WEM"}
    assert "SBSOLAR1_CUNDERDIN_PV1" not in app.selectbox(key="simple_PV_plant").options
    app.radio(key="simple_capacity_mode").set_value("Manually choose capacity").run()
    app.number_input(key="simple_fixed_bess").set_value(0)
    app.number_input(key="simple_fixed_bess_energy").set_value(0.0).run()
    next(b for b in app.button if b.label == "Run optimisation").click().run()
    assert not app.exception and not app.error
    result = app.session_state["simple_result"][1]
    dispatch = result["dispatch"]
    assert dispatch.attrs["clock"] == "AWST"
    assert dispatch.attrs["market"] == "WEM"
    pd.testing.assert_series_equal(dispatch["Spot price"], wem_data.load_prices(2025, hourly=True),
                                   check_names=False, check_freq=False)
    assert any("half-hourly WEM" in caption.value for caption in app.tabs[5].caption)
    app.number_input(key="hedge_cap_mw_300").set_value(10.0).run()
    assert not app.exception and not app.error
    assert any(metric.label == "Net hedge cost" and metric.value != "A$0.00/MWh"
               for metric in app.tabs[5].metric)
    app.radio(key="simple_market").set_value("NEM (NSW settlement)").run()
    assert not app.exception and not app.error
    assert app.session_state["simple_PV_plant"] not in plants.index
    assert app.session_state["simple_Wind_plant"] not in plants.index
    assert any("Inputs have changed" in x.value for x in app.info)
