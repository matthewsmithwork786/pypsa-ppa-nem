"""Streamlit view for hedging residual wholesale exposure."""
import hashlib
import math

import pandas as pd
import streamlit as st

from ppa.data import nem_data, wem_data
from ppa.procurement_hedging import (
    FIVE_MINUTE_SETTLEMENT, Cap, FirmingOffer, Swap, daily_residual_cost, historical_cap_prices,
    optimise_hedges, settle_hedges, weekly_portfolio_cost,
)

from ui.procurement_hedging_charts import (
    daily_hedge_scatter, hedge_volume_chart, hourly_hedge_chart, weekly_hedge_chart,
)


@st.cache_data(show_spinner=False)
def _nsw_cap_prices(year):
    return historical_cap_prices(nem_data.load_regional_price("NSW1", year))


def _offer_terms(label, key, optimise):
    if not optimise:
        return st.number_input("Contracted MW", min_value=0.0, step=1.0, key=key), 1.0
    maximum = st.number_input("Available eligible MW", min_value=0.0, step=1.0, key=f"{key}_limit",
                              help=f"Maximum available volume for {label}. Enter zero to exclude this offer.")
    return maximum, st.number_input("Firmness credit (%)", min_value=1.0, max_value=100.0,
                                    value=100.0, step=5.0, key=f"{key}_firmness") / 100


def render_hedging(result, ts, uploaded_prices, fingerprint):
    dispatch = result["dispatch"]
    year = dispatch.index[0].year
    market, clock = ts.attrs.get("market", "NEM"), ts.attrs.get("clock", "AEST")
    st.header("Residual load hedging")
    st.write(f"Price caps and fixed-price swaps on the {year} portfolio’s spot purchases less excess sales.")
    optimise = st.radio("Hedge sizing", ["Manual", "Optimise firm cover"], horizontal=True, key="hedge_sizing") == "Optimise firm cover"
    st.caption("Enter quoted prices. Starting prices are illustrative.")
    if market == "WEM":
        st.caption("These are illustrative financial contracts against WEM prices. Enter your counterparty's product terms; NEM cap and swap eligibility is not assumed for WA.")
    if optimise:
        target_col, ppa_col = st.columns(2)
        target = target_col.number_input("Firm cover target (% of forecast load)", min_value=0.0,
                                         max_value=100.0, value=100.0, step=5.0) / 100
        ppa_credit = ppa_col.number_input("Direct wind and solar firmness credit (%)", min_value=0.0,
                                          max_value=100.0, value=0.0, step=5.0) / 100
        st.caption("The target applies in each model hour. Enter eligible same-region, project-backed offers "
                   "under your scenario assumptions. BESS credit is its feasible discharge to load. This "
                   "historical scenario uses assumed firmness credits and eligibility.")

    cap_col, swap_col = st.columns(2)
    caps = {}
    swap_terms = {}
    firmness = {}
    with cap_col:
        st.subheader("Caps")
        for strike, example in [(300, 20.0), (600, 15.0)]:
            st.markdown(f"**A${strike}/MWh strike**")
            size, cost = st.columns(2)
            label = f"${strike} cap"
            with size:
                mw, firmness[label] = _offer_terms(label, f"hedge_cap_mw_{strike}", optimise)
            premium = cost.number_input("Premium (A$/MWh)", min_value=0.0, value=example,
                                        key=f"hedge_cap_premium_{strike}",
                                        help="Paid on contracted MW in every hour of the model year.")
            caps[label] = Cap(mw, strike, premium)
    with swap_col:
        st.subheader("Fixed-price swaps")
        for key, label in [("base", "Baseload swap"), ("block", "Daily block swap")]:
            st.markdown(f"**{label}**")
            size, cost = st.columns(2)
            with size:
                mw, firmness[label] = _offer_terms(label, f"hedge_swap_mw_{key}", optimise)
            fixed = cost.number_input("Fixed price (A$/MWh)", value=100.0, key=f"hedge_swap_price_{key}")
            swap_terms[key] = (mw, fixed)
        start, end = st.columns(2)
        start_hour = start.selectbox(f"Block starts ({clock})", range(24), index=16,
                                     format_func=lambda h: f"{h:02d}:00")
        end_hour = end.selectbox(f"Block ends ({clock})", range(25), index=22,
                                 format_func=lambda h: f"{h:02d}:00")
    swaps = {
        "Baseload swap": Swap(*swap_terms["base"]),
        "Daily block swap": Swap(*swap_terms["block"], start_hour, end_hour),
    }
    if swaps["Daily block swap"].mw and start_hour == end_hour:
        st.error("Choose different start and end hours for the block swap.")
        return
    if uploaded_prices is not None:
        prices = uploaded_prices
        minutes = (prices.index[1] - prices.index[0]) / pd.Timedelta(minutes=1)
        price_note = f"Caps use the uploaded {minutes:g}-minute spot prices."
        if minutes == 60:
            price_note += " Hourly averages can miss short price spikes."
    elif market == "WEM":
        prices = wem_data.load_prices(year)
        price_note = "Caps use half-hourly WEM Reference Trading Prices in AWST."
    else:
        prices = _nsw_cap_prices(year)
        price_note = "Caps use five-minute NSW spot prices."
        if year <= FIVE_MINUTE_SETTLEMENT.year:
            price_note = ("Caps use half-hourly averages of NSW dispatch prices as a proxy before "
                          "1 October 2021 and five-minute prices from that date." if year == 2021 else
                          "Caps use half-hourly averages of NSW dispatch prices as a proxy for historical settlement prices.")
    try:
        settle_hedges(dispatch, {}, {}, prices)
    except ValueError:
        prices = dispatch["Spot price"]
        price_note = ("Caps use hourly scenario prices because the finer price series does not "
                      "reconcile to all dispatch hours. Hourly averages can miss short price spikes.")

    baseline_cost = result["net_cost"]
    if optimise:
        offers = {name: FirmingOffer(contract, contract.mw, firmness[name])
                  for name, contract in {**caps, **swaps}.items()}
        price_hash = hashlib.sha256(pd.util.hash_pandas_object(prices).values.tobytes()).hexdigest()
        signature = (fingerprint, price_hash, target, ppa_credit, offers)
        if st.button("Optimise hedge volumes", type="primary"):
            st.session_state.pop("firm_hedge_result", None)
            try:
                with st.spinner("Optimising eligible hedges and battery dispatch…"):
                    solved = optimise_hedges(ts, result, prices, offers, target, ppa_credit)
                st.session_state["firm_hedge_result"] = (signature, solved)
            except ValueError as exc:
                st.error(str(exc))
        saved = st.session_state.get("firm_hedge_result")
        if not saved or saved[0] != signature:
            st.caption(price_note)
            return
        result, caps, swaps, coverage = saved[1]
        dispatch = result["dispatch"]
        st.subheader("Firm cover")
        with_load = coverage.loc[dispatch.Load > 0]
        minimum = (with_load["Total firm cover"] / dispatch.Load.loc[with_load.index]).clip(upper=1).min()
        st.metric("Lowest hourly firm cover", f"{minimum:.1%}", help=f"Target is {target:.1%} in each hour.")
        st.dataframe(pd.DataFrame([
            {"Contract": name, "Optimised MW": contract.mw, "Firm MW in delivery hours": contract.mw * firmness[name]}
            for name, contract in {**caps, **swaps}.items()
        ]).style.format(precision=2), hide_index=True, width="stretch")
        constrained = with_load.assign(
            **{"Margin (MW)": with_load["Total firm cover"] - with_load["Firm cover target"]}
        ).nsmallest(10, "Margin (MW)")
        with st.expander("Hours with the least headroom"):
            st.dataframe(constrained.style.format(precision=2), width="stretch")

    hourly, contracts, overhedged_hours = settle_hedges(dispatch, caps, swaps, prices)
    hedge_cost = contracts["Net hedge cost"].sum()
    annual_load = hourly.Load.sum()
    hedged_cost = result["net_cost"] + hedge_cost
    st.subheader("Annual cost")
    before, after, difference = st.columns(3)
    before.metric("Original portfolio before hedges" if optimise else "Portfolio before hedges", f"A${baseline_cost / annual_load:,.2f}/MWh")
    after.metric("Portfolio after hedges", f"A${hedged_cost / annual_load:,.2f}/MWh")
    difference.metric("Change in portfolio cost" if optimise else "Net hedge cost", f"A${(hedged_cost - baseline_cost) / annual_load:,.2f}/MWh",
                      help="Includes changes in battery dispatch when optimising firm cover.")
    if optimise:
        st.caption("Daily risk compares settlements with and without hedges using the firm-cover dispatch.")

    active_contracts = [label for label, contract in {**caps, **swaps}.items() if contract.mw > 0]
    if active_contracts:
        with st.expander("Contract cash flows (A$)", expanded=True):
            active = contracts.loc[contracts.Contract.isin(active_contracts)]
            st.dataframe(active.style.format({name: "{:,.0f}" for name in active if name != "Contract"}),
                         hide_index=True, width="stretch")
            st.caption("Positive net hedge cost is a payment by the customer. Floating swap receipts can be negative.")
        st.caption(f"Hedge volume exceeded positive net spot exposure for {overhedged_hours:,.1f} equivalent hours. "
                   "This includes swaps in their delivery window and caps while the spot price is above their strike.")

    st.subheader("Residual spot cost and risk")
    daily = daily_residual_cost(hourly)
    tail_days = math.ceil(len(daily) * 0.05)
    risk = pd.DataFrame({
        "Annual residual cost (A$)": hourly[daily.columns].sum(),
        "Annual residual cost (A$/MWh of load)": hourly[daily.columns].sum() / annual_load,
        "Average of worst 5% of days (A$/MWh of load)": daily.apply(lambda cost: cost.nlargest(tail_days).mean()),
        "Worst day (A$/MWh of load)": daily.max(),
    }).rename_axis("Scenario").reset_index()
    st.dataframe(risk.style.format({name: "{:,.2f}" for name in risk if name != "Scenario"}),
                 hide_index=True, width="stretch")
    st.caption("Daily risk measures cover residual spot costs and hedge cash flows per MWh of customer load. "
               "Days with zero customer load are excluded from the daily measures.")
    _render_hedge_charts(hourly, daily, result, caps, swaps)
    st.caption(f"{price_note} Dispatch stays hourly. The block swap runs daily in {clock} and can cross midnight.")


def _select_diagnostic_day():
    points = st.session_state["hedge_daily_scatter"]["selection"]["points"]
    if points:
        st.session_state["hedge_diagnostic_day"] = points[-1]["customdata"][0]
        st.session_state["hedge_hourly_period"] = "Day selected in diagnostics"


def _render_hedge_charts(hourly, daily, result, caps, swaps):
    clock = result["dispatch"].attrs.get("clock", "AEST")
    st.subheader("Hourly residual load and purchase price")
    period = st.radio("Hours to show", [
        "Worst day before hedging", "Worst day after hedging", "Date range", "Day selected in diagnostics",
    ], horizontal=True, key="hedge_hourly_period")
    if period == "Date range":
        first, last = hourly.index[0].date(), hourly.index[-1].date()
        dates = st.date_input(f"Dates ({clock})", (first, min(first + pd.Timedelta(days=6), last)),
                              min_value=first, max_value=last, key=f"hedge_dates_{first.year}")
        start, end = (dates[0], dates[-1]) if dates else (None, None)
    elif period == "Day selected in diagnostics":
        day = st.session_state.get("hedge_diagnostic_day")
        start = end = pd.Timestamp(day).date() if day else None
    else:
        column = "Before hedges" if period == "Worst day before hedging" else "After hedges"
        start = end = daily[column].idxmax().date()
    if start is None or not hourly.index[0].date() <= start <= hourly.index[-1].date():
        message = ("Choose a date range." if period == "Date range"
                   else "Select a day in Hedge diagnostics to see its hourly prices.")
        st.info(message)
    else:
        part = hourly.loc[str(start):str(end)]
        date_label = f"{start:%d %b %Y}" if start == end else f"{start:%d %b} – {end:%d %b %Y}"
        st.caption(date_label)
        st.plotly_chart(hourly_hedge_chart(part, caps, swaps, clock), width="stretch", key="hedge_hourly_chart")
        st.caption("Negative residual load means net export. The effective price includes net hedge settlements "
                   "per MWh of net imports. It is shown when net imports are at least 5% of that hour’s load "
                   "and positive. Hover over a residual-load bar for hourly dollar amounts.")

    st.subheader("Hedge volumes by time of day")
    st.plotly_chart(hedge_volume_chart(hourly, caps, swaps, clock), width="stretch", key="hedge_volume_chart")
    st.caption("The band shows the 10th to 90th percentiles of historical residual load at each hour. "
               "Caps show contracted MW and only pay out above their own strike.")

    st.subheader("Weekly all-in procurement cost")
    st.plotly_chart(weekly_hedge_chart(weekly_portfolio_cost(hourly, result), clock),
                    width="stretch", key="hedge_weekly_chart")
    st.caption("Includes PPA payments, BESS tolling, spot purchases, export revenue and hedge settlements. "
               "Both lines use the same dispatch to show the effect of financial hedges.")

    with st.expander("Hedge diagnostics"):
        st.markdown("**Daily hedge payoff versus exposure**")
        st.plotly_chart(daily_hedge_scatter(daily), width="stretch", key="hedge_daily_scatter",
                        on_select=_select_diagnostic_day, selection_mode="points")
        st.caption("Each dot is a day. Below the diagonal some residual cost remains. Above it the residual "
                   "position is a net receipt. Select a dot to load that day in the hourly chart above.")
        st.markdown("**Daily residual cost before and after hedging**")
        st.line_chart(daily, y_label="A$/MWh of load")
