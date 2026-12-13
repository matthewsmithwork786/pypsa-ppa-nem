"""Charts for settled hedge costs, load shape and daily exposure."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

BLUE = "#254D7E"
TEAL = "#087B70"
CORAL = "#BF4D3D"
VIOLET = "#6B4BAF"
SLATE = "#64798B"
PALE_BLUE = "#ADC9E3"


def hourly_hedge_chart(hourly, caps, swaps, clock="AEST"):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.36, 0.64], vertical_spacing=0.08)
    exposure = hourly["Net spot exposure (MW)"]
    # Net receipts and near-zero import volumes are still visible as dollar cash flows in the hover.
    material_import = exposure.gt(1e-6) & exposure.ge(0.05 * hourly.Load)
    effective_price = hourly["After hedges"].div(exposure.where(material_import))
    fig.add_bar(x=hourly.index, y=exposure.to_numpy(), name="Residual load",
                marker_color=np.where(exposure >= 0, PALE_BLUE, TEAL),
                customdata=hourly[["Before hedges", "Net hedge cost", "After hedges"]].to_numpy(),
                hovertemplate=("%{y:,.1f} MW<br>Residual spot cost A$%{customdata[0]:,.0f}/h"
                               "<br>Net hedge cost A$%{customdata[1]:,.0f}/h"
                               "<br>Cost after hedges A$%{customdata[2]:,.0f}/h"),
                row=1, col=1)
    for label, values, colour in [("Spot price", hourly["Spot price"], CORAL),
                                  ("Effective price after hedges", effective_price, BLUE)]:
        fig.add_scatter(x=hourly.index, y=values, name=label, mode="lines", connectgaps=False,
                        line=dict(color=colour, width=2.2), hovertemplate="A$%{y:,.2f}/MWh",
                        row=2, col=1)
    for cap in caps.values():
        if cap.mw > 0:
            fig.add_hline(y=cap.strike, line=dict(color=SLATE, width=1, dash="dot"),
                          annotation_text=f"A${cap.strike:g} cap", annotation_position="top left", row=2, col=1)
    if len(hourly) <= 7 * 24:
        for swap in swaps.values():
            if not swap.mw or (swap.start_hour, swap.end_hour) == (0, 24):
                continue
            active = swap.applies(hourly.index.hour)
            transitions = np.flatnonzero(np.diff(np.r_[False, active, False]))
            for first, stop in transitions.reshape(-1, 2):
                start, end = hourly.index[first], hourly.index[stop - 1]
                fig.add_vrect(x0=start - pd.Timedelta(minutes=30), x1=end + pd.Timedelta(minutes=30),
                              fillcolor=VIOLET, opacity=0.09, line_width=0, layer="below")
    fig.update_yaxes(title_text="Residual load (MW)", zeroline=True, row=1, col=1)
    fig.update_yaxes(title_text="Price (A$/MWh)", row=2, col=1)
    fig.update_xaxes(title_text=f"{'WEM' if clock == 'AWST' else 'NEM'} time ({clock})", row=2, col=1)
    fig.update_layout(height=520, hovermode="x unified", hoversubplots="axis",
                      legend=dict(orientation="h", y=1.03), margin=dict(l=65, r=20, t=45, b=45))
    return fig


def hedge_volume_chart(hourly, caps, swaps, clock="AEST"):
    hours = np.arange(24)
    by_hour = hourly["Net spot exposure (MW)"].groupby(hourly.index.hour)
    fig = go.Figure()
    fig.add_scatter(x=hours, y=by_hour.quantile(0.1).reindex(hours), mode="lines", line=dict(width=0),
                    name="P10 residual load", hovertemplate="%{y:,.1f} MW", showlegend=False)
    fig.add_scatter(x=hours, y=by_hour.quantile(0.9).reindex(hours), mode="lines", line=dict(width=0),
                    fill="tonexty", fillcolor="rgba(173, 201, 227, 0.42)", name="Residual load P10–P90",
                    hovertemplate="P90 %{y:,.1f} MW")
    for colour, (label, swap) in zip([PALE_BLUE, VIOLET], swaps.items()):
        if swap.mw > 0:
            fig.add_bar(x=hours, y=swap.mw * swap.applies(hours), name=label,
                        marker_color=colour, hovertemplate="%{y:,.1f} MW")
    for pattern, (label, cap) in zip(["/", "x"], caps.items()):
        if cap.mw > 0:
            fig.add_bar(x=hours, y=np.full(24, cap.mw), name=f"{label} (conditional)",
                        marker=dict(color=TEAL, pattern=dict(shape=pattern, fillmode="replace", bgcolor="#E4F4F0")),
                        hovertemplate=f"%{{y:,.1f}} MW above A${cap.strike:g}/MWh")
    fig.add_scatter(x=hours, y=by_hour.mean().reindex(hours), mode="lines", line=dict(color=BLUE, width=2.8),
                    name="Average residual load", hovertemplate="%{y:,.1f} MW")
    fig.update_xaxes(range=[-0.5, 23.5], tickvals=hours[::3],
                     ticktext=[f"{h:02d}:00" for h in hours[::3]], title_text=f"Hour of day ({clock})")
    fig.update_layout(height=385, barmode="stack", bargap=0, hovermode="x unified", yaxis_title="Power (MW)",
                      legend=dict(orientation="h", y=1.03), margin=dict(l=60, r=20, t=55, b=45))
    return fig


def weekly_hedge_chart(weekly, clock="AEST"):
    fig = go.Figure()
    for label, colour in [("Before hedges", SLATE), ("After hedges", BLUE)]:
        fig.add_scatter(x=weekly.index, y=weekly[label], name=label, mode="lines+markers",
                        line=dict(color=colour, width=2.2), marker=dict(size=5),
                        hovertemplate="A$%{y:,.2f}/MWh")
    fig.update_layout(height=360, hovermode="x unified", yaxis_title="Cost (A$/MWh of load)",
                      xaxis_title=f"Week starting ({clock})", legend=dict(orientation="h", y=1.03),
                      margin=dict(l=65, r=20, t=40, b=45))
    return fig


def daily_hedge_scatter(daily):
    cost = daily["Before hedges"]
    net_receipt = cost - daily["After hedges"]
    bounds = [min(cost.min(), net_receipt.min()), max(cost.max(), net_receipt.max())]
    fig = go.Figure()
    fig.add_shape(type="line", x0=bounds[0], y0=bounds[0], x1=bounds[1], y1=bounds[1],
                  line=dict(color=SLATE, dash="dot"), name="Full offset of residual cost", showlegend=True,
                  layer="below")
    fig.add_scatter(x=cost, y=net_receipt, mode="markers", name="Day", showlegend=False,
                    marker=dict(color=BLUE, size=8, opacity=0.7),
                    customdata=list(zip(daily.index.strftime("%Y-%m-%d"), daily["After hedges"])),
                    hovertemplate=("%{customdata[0]}<br>Residual spot cost A$%{x:,.2f}/MWh"
                                   "<br>Net hedge receipt A$%{y:,.2f}/MWh"
                                   "<br>Cost after hedges A$%{customdata[1]:,.2f}/MWh<extra></extra>"))
    fig.update_layout(height=390, clickmode="event+select", dragmode="pan",
                      xaxis_title="Residual spot cost before hedges (A$/MWh of load)",
                      yaxis_title="Net hedge receipt (A$/MWh of load)",
                      legend=dict(orientation="h", y=1.03), margin=dict(l=65, r=20, t=40, b=65))
    return fig
