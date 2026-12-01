"""Financial settlement over a completed hourly procurement run."""
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd


FIVE_MINUTE_SETTLEMENT = pd.Timestamp("2021-10-01")


@dataclass(frozen=True)
class Cap:
    mw: float
    strike: float
    premium: float


@dataclass(frozen=True)
class Swap:
    mw: float
    fixed_price: float
    start_hour: int = 0
    end_hour: int = 24

    def applies(self, hours):
        if self.start_hour < self.end_hour:
            return (hours >= self.start_hour) & (hours < self.end_hour)
        return (hours >= self.start_hour) | (hours < self.end_hour)


def historical_cap_prices(prices: pd.Series) -> pd.Series:
    """Use half-hourly dispatch-price averages as a proxy before five-minute settlement."""
    earlier = prices.loc[prices.index < FIVE_MINUTE_SETTLEMENT]
    if earlier.empty:
        return prices
    half_hour_average = earlier.groupby(earlier.index.floor("30min")).transform("mean")
    return pd.concat([half_hour_average, prices.loc[prices.index >= FIVE_MINUTE_SETTLEMENT]])


def settle_hedges(dispatch, caps, swaps, cap_prices):
    """Return hourly residual costs, contract cash flows and overhedge exposure."""
    hourly = dispatch[["Load", "Spot price", "Spot purchases", "Excess sold"]].copy()
    hourly["Net spot exposure (MW)"] = hourly["Spot purchases"] - hourly["Excess sold"]
    hourly["Before hedges"] = hourly["Net spot exposure (MW)"] * hourly["Spot price"]
    hourly["Net hedge cost"] = 0.0

    # Constant hourly dispatch is the reference for exposure within the hour.
    # Swap cash flows are linear in price and can settle on the hourly mean.
    interval_hours = len(hourly) / len(cap_prices)
    expected = pd.date_range(hourly.index[0], periods=len(cap_prices),
                             freq=pd.Timedelta(hours=interval_hours))
    cap_hour = cap_prices.index.floor("h")
    if (not cap_prices.index.as_unit("ns").equals(expected.as_unit("ns"))
            or not np.isfinite(cap_prices.to_numpy()).all()
            or not np.allclose(cap_prices.groupby(cap_hour).mean().reindex(hourly.index),
                               hourly["Spot price"], rtol=1e-6, atol=1e-5)):
        raise ValueError("Cap prices must cover the dispatch hours and reconcile to their hourly averages.")

    price_sensitive_mw = np.zeros(len(cap_prices))
    cash_flows = []
    for label, cap in caps.items():
        payout_rate = (cap_prices - cap.strike).clip(lower=0)
        payout = (payout_rate * cap.mw * interval_hours).groupby(cap_hour).sum()
        premium = cap.premium * cap.mw
        hourly["Net hedge cost"] += premium - payout
        price_sensitive_mw += cap.mw * (payout_rate > 0).to_numpy()
        cash_flows.append((label, premium * len(hourly), payout.sum()))

    swap_mw = pd.Series(0.0, index=hourly.index)
    for label, swap in swaps.items():
        if swap.mw and swap.start_hour == swap.end_hour:
            raise ValueError("Choose different start and end hours for the block swap.")
        volume = swap.mw * swap.applies(hourly.index.hour)
        fixed_payment = volume * swap.fixed_price
        floating_receipt = volume * hourly["Spot price"]
        hourly["Net hedge cost"] += fixed_payment - floating_receipt
        swap_mw += volume
        cash_flows.append((label, fixed_payment.sum(), floating_receipt.sum()))

    hourly["After hedges"] = hourly["Before hedges"] + hourly["Net hedge cost"]
    price_sensitive_mw += swap_mw.reindex(cap_hour).to_numpy()
    residual_mw = hourly["Net spot exposure (MW)"].clip(lower=0).reindex(cap_hour).to_numpy()
    overhedged = (price_sensitive_mw > 0) & (price_sensitive_mw - residual_mw > 1e-6)
    contracts = pd.DataFrame(cash_flows, columns=["Contract", "Premium or fixed leg", "Floating receipt"])
    contracts["Net hedge cost"] = contracts["Premium or fixed leg"] - contracts["Floating receipt"]
    return hourly, contracts, float(overhedged.sum() * interval_hours)


def daily_residual_cost(hourly):
    """Daily residual costs per MWh of customer load for days with positive load."""
    daily = hourly[["Load", "Before hedges", "After hedges"]].resample("D").sum()
    daily = daily.loc[daily.Load > 0]
    return daily[["Before hedges", "After hedges"]].div(daily.Load, axis=0)


def weekly_portfolio_cost(hourly, result):
    """Same-dispatch weekly procurement costs per MWh of customer load."""
    dispatch = result["dispatch"]
    assumptions = result["assumptions"]
    contracted_cost = (dispatch.PV * assumptions.pv_tariff + dispatch.Wind * assumptions.wind_tariff
                       + result["fees"]["BESS fee"] / len(dispatch))
    columns = ["Before hedges", "After hedges"]
    totals = hourly[columns].add(contracted_cost, axis=0)
    totals["Load"] = hourly.Load
    weekly = totals.resample("W-MON", label="left", closed="left").sum()
    return weekly[columns].div(weekly.Load.where(weekly.Load > 0), axis=0)


@dataclass(frozen=True)
class FirmingOffer:
    contract: Cap | Swap
    max_mw: float
    firmness: float


@dataclass(frozen=True)
class FirmCover:
    target: float
    ppa_credit: float
    offers: dict[str, FirmingOffer]
    costs: pd.Series

    def add_to_model(self, model, ts, delivery, discharge):
        products = pd.Index(self.offers, name="hedge_product")
        bounds = pd.Series({name: offer.max_mw for name, offer in self.offers.items()})
        volumes = model.add_variables(lower=0, upper=bounds.to_numpy(), coords=[products], name="Hedge-mw")
        # All offered products overlap in at least one hour with the current product set.
        peak = float(ts.ts_LoadMW.max())
        firmness = np.array([offer.firmness for offer in self.offers.values()])
        model.add_constraints((volumes * firmness).sum() <= peak, name="Hedge_volume_limit")
        contracted = 0
        all_day_offers = True
        for name, offer in self.offers.items():
            window = (offer.contract.applies(ts.index.hour) if isinstance(offer.contract, Swap)
                      else np.ones(len(ts)))
            all_day_offers &= not offer.max_mw or bool(np.all(window))
            delivery_hours = pd.Series(window, index=ts.index, dtype=float)
            contracted = contracted + volumes.sel(hedge_product=name) * (delivery_hours * offer.firmness)
        required = self.target * ts.ts_LoadMW
        physical = self.ppa_credit * (delivery - discharge) + discharge
        model.add_constraints(physical + contracted >= required, name="Firm_cover")
        if all_day_offers and self.ppa_credit == 0:
            # The battery cannot discharge in every hour of a cyclic year: it
            # must either recharge in an hour with zero discharge or remain idle.
            model.add_constraints(contracted.isel(snapshot=0) >= required.min(), name="Minimum_all_day_cover")
        model.objective += (volumes * self.costs.to_numpy()).sum()


def optimise_hedges(ts, portfolio, cap_prices, offers, target, ppa_credit):
    """Optimise eligible hedge MW and dispatch for one chronological scenario."""
    from ppa.procurement import dispatch_procurement

    if not 0 <= target <= 1 or not 0 <= ppa_credit <= 1:
        raise ValueError("The firm-cover target and PPA firmness must be between 0% and 100%.")
    for offer in offers.values():
        if not np.isfinite(offer.max_mw) or offer.max_mw < 0 or not 0 < offer.firmness <= 1:
            raise ValueError("Eligible offers need finite MW limits and positive firmness up to 100%.")
    if not offers:
        raise ValueError("Enter eligible offers before optimising firm cover.")

    caps = {name: replace(offer.contract, mw=1) for name, offer in offers.items()
            if isinstance(offer.contract, Cap)}
    swaps = {name: replace(offer.contract, mw=1) for name, offer in offers.items()
             if isinstance(offer.contract, Swap)}
    _, unit_settlements, _ = settle_hedges(portfolio["dispatch"], caps, swaps, cap_prices)
    costs = unit_settlements.set_index("Contract")["Net hedge cost"].reindex(offers)
    ts = ts.astype(float).rename_axis("snapshot")
    firming = FirmCover(target, ppa_credit, offers, costs)
    result = dispatch_procurement(ts, portfolio["assumptions"], portfolio["capacities"], firming)
    volumes = result["hedge_mw"]
    caps = {name: replace(contract, mw=max(0., volumes[name])) for name, contract in caps.items()}
    swaps = {name: replace(contract, mw=max(0., volumes[name])) for name, contract in swaps.items()}

    dispatch = result["dispatch"]
    discharge = dispatch["Battery discharge"]
    coverage = pd.DataFrame({
        "Firm cover target": target * dispatch.Load,
        "PPA credit": ppa_credit * (dispatch["Renewable delivery"] - discharge).clip(lower=0),
        "BESS contribution": discharge,
        "Eligible hedge cover": sum(
            volumes[name] * offer.firmness
            * (offer.contract.applies(ts.index.hour) if isinstance(offer.contract, Swap) else 1)
            for name, offer in offers.items()
        ),
    }, index=ts.index)
    coverage["Total firm cover"] = coverage[["PPA credit", "BESS contribution", "Eligible hedge cover"]].sum(axis=1)
    return result, caps, swaps, coverage
