"""Streamlit view for hedging residual wholesale exposure."""
import hashlib
import math

import pandas as pd
import streamlit as st

from ppa.data import nem_data
from ppa.procurement_hedging import (
    FIVE_MINUTE_SETTLEMENT, Cap, FirmingOffer, Swap, daily_residual_cost, historical_cap_prices,
    optimise_hedges, settle_hedges,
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
    st.header("Residual load hedging")
    st.write(f"Price caps and fixed-price swaps on the {year} portfolio’s spot purchases less excess sales.")
    optimise = st.radio("Hedge sizing", ["Manual", "Optimise firm cover"], horizontal=True, key="hedge_sizing") == "Optimise firm cover"
    st.caption("Enter quoted prices. Starting prices are illustrative.")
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
        start_hour = start.selectbox("Block starts (AEST)", range(24), index=16,
                                     format_func=lambda h: f"{h:02d}:00")
        end_hour = end.selectbox("Block ends (AEST)", range(25), index=22,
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
    with st.expander("Daily residual cost and worst day"):
        st.line_chart(daily, y_label="A$/MWh of load")
        worst_day = hourly.loc[str(daily["Before hedges"].idxmax().date())]
        st.markdown(f"**Worst day before hedging · {worst_day.index[0]:%d %b %Y}**")
        st.line_chart(worst_day[["Before hedges", "After hedges"]], y_label="A$ per hour")
    st.caption(f"{price_note} Dispatch stays hourly. The block swap runs daily in NEM time and can cross midnight.")
