import numpy as np
import pandas as pd

from ppa.procurement_hedging import Cap, Swap, daily_residual_cost, settle_hedges
from ppa.procurement_reporting import allocate_sources
from ui.procurement_charts import COLOURS, generation_duration_png, hourly_chart, monthly_chart
from ui.procurement_hedging_charts import daily_hedge_scatter, hedge_volume_chart, hourly_hedge_chart
from ui.procurement_plants import apply_map_selection
from ui.tabs.nem_map import _tooltip


def dispatch():
    index = pd.date_range("2025-01-01", periods=48, freq="h")
    d = pd.DataFrame({"PV": 40., "Wind": 30., "Battery discharge": 10., "Battery charge": 5.,
                      "PV to load": 30., "Wind to load": 20., "BESS to load": 10.,
                      "Spot purchases": 30., "Load": 90.}, index=index)
    return d


def test_monthly_columns_share_positions_and_colours():
    fig = monthly_chart(dispatch())
    assert fig.layout.xaxis.domain == fig.layout.xaxis2.domain
    assert fig.layout.xaxis.matches == "x2"
    assert fig.layout.barmode == "relative"
    for trace in fig.data:
        assert trace.type == "bar"
        assert list(trace.x) == ["Jan"]
        assert trace.marker.color == COLOURS[trace.name]
    charge = next(t for t in fig.data if t.name == "Battery charge")
    assert all(y < 0 for y in charge.y)


def test_hourly_columns_show_negative_charging_and_range_control():
    d = dispatch()
    fig = hourly_chart(d)
    assert fig.layout.xaxis.rangeslider.visible
    assert fig.layout.barmode == "relative"
    bars = {t.name: t for t in fig.data if t.type == "bar"}
    assert set(bars) == {"PV", "Wind", "Battery discharge", "Battery charge", "Spot purchases"}
    np.testing.assert_allclose(bars["Battery charge"].y, -d["Battery charge"])
    assert fig.data[-1].name == "Load"


def test_generation_duration_ranks_the_stack_and_load_together(monkeypatch):
    d = dispatch().iloc[:4].copy()
    d["PV"] = [10, 0, 20, 10]
    d["Wind"] = [10, 5, 10, 0]
    d["Battery discharge"] = [0, 30, 0, 10]
    d["Battery charge"] = [8, 0, 15, 0]
    d["Curtailed"] = [2, 0, 0, 0]
    d["Excess sold"] = [1, 0, 1, 0]
    d["Spot purchases"] = [0, 5, 0, 0]
    d["Load"] = [9, 40, 14, 20]
    figures = []
    monkeypatch.setattr("ui.procurement_charts.Figure.savefig",
                        lambda figure, *args, **kwargs: figures.append(figure))

    generation_duration_png(allocate_sources(d))

    ax = figures[0].axes[0]
    assert [patch.get_label() for patch in ax.patches] == ["PV", "Wind", "Battery discharge", "Battery charge"]
    net_supply = ax.patches[2].get_data().values
    np.testing.assert_array_equal(net_supply, [35, 20, 15, 10])
    np.testing.assert_array_equal(ax.patches[3].get_data().values, [0, 0, -15, -8])
    np.testing.assert_array_equal(ax.patches[3].get_data().edges, [0, 1, 2, 3, 4])
    plotted_load = ax.lines[0].get_ydata()
    np.testing.assert_array_equal(plotted_load, [40, 20, 14, 9, 9])
    ranked = d.iloc[[1, 3, 2, 0]]
    np.testing.assert_array_equal(net_supply - plotted_load[:-1],
                                  ranked["Excess sold"] - ranked["Spot purchases"])


def test_map_click_selects_correct_technology_and_does_not_override_later_dropdown():
    plants = pd.DataFrame([dict(duid="SOL1", station_name="Solar A", fuel_tech="Solar", region="NSW1",
                               capacity_registered_mw=100),
                           dict(duid="WND1", station_name="Wind A", fuel_tech="Wind", region="VIC1",
                                capacity_registered_mw=200)])
    state = {}
    tooltip = _tooltip(plants.iloc[0])
    apply_map_selection(state, tooltip, plants, 2025)
    assert state["simple_PV_plant"] == "SOL1"
    state["simple_PV_plant"] = None
    apply_map_selection(state, tooltip, plants, 2025)
    assert state["simple_PV_plant"] is None
    apply_map_selection(state, _tooltip(plants.iloc[1]), plants, 2025)
    assert state["simple_Wind_plant"] == "WND1"
    apply_map_selection(state, "Unknown marker", plants, 2025)
    assert state["simple_Wind_plant"] == "WND1"



def test_hedge_charts_show_net_exports_conditional_volume_and_payoffs():
    index = pd.date_range("2025-01-05 22:00", periods=4, freq="h")
    dispatch = pd.DataFrame({"Load": [50, 100, 80, 20], "Spot price": [50, 100, 300, 400],
                             "Spot purchases": [10, 2, 0, 20], "Excess sold": [0, 0, 15, 0]},
                            index=index)
    caps = {"Cap": Cap(5, 300, 10)}
    swaps = {"Night block": Swap(10, 100, 23, 1)}
    hourly, _, _ = settle_hedges(dispatch, caps, swaps, dispatch["Spot price"])

    event = hourly_hedge_chart(hourly, caps, swaps)
    np.testing.assert_array_equal(event.data[0].y, [10, 2, -15, 20])
    np.testing.assert_array_equal(event.data[1].y, [50, 100, 300, 400])
    np.testing.assert_allclose(event.data[2].y, [55, np.nan, np.nan, 377.5])
    assert event.layout.xaxis.matches == "x2"
    assert event.data[0].customdata[2][2] == hourly["After hedges"].iloc[2]

    volumes = {trace.name: trace for trace in hedge_volume_chart(hourly, caps, swaps).data}
    assert list(np.flatnonzero(volumes["Night block"].y)) == [0, 23]
    assert list(volumes["Cap (conditional)"].y) == [5] * 24

    daily = daily_residual_cost(hourly)
    cloud = daily_hedge_scatter(daily)
    np.testing.assert_allclose(cloud.data[0].y, daily["Before hedges"] - daily["After hedges"])
    assert cloud.data[0].customdata[0][0] == "2025-01-05"
