# WEM generation and settlement data

The DC workflow offers separate NEM and WEM market selections. The WEM cache covers calendar **2025**: ten wind and two standalone solar profiles. WEM cannot mix plant choices with NEM. All WEM times use AWST (UTC+8).

## Availability and historical capacity

The source is AEMO's independent `<facility>.energy.unconstrainedIFScada` signal, rather than actual sent-out production or persistence. Native five-minute MW forecasts are averaged hourly and divided by historical registered AC MW. They estimate available generation before dispatch curtailment; they are not measured counterfactual output. Outages remain reflected where captured in the source. Historical network restrictions are not modelled.

| Facility code | Name | Technology | Historical AC MW |
|---|---|---|---:|
| ALBANY_WF1 | Albany | Wind | 21.6 |
| ALINTA_WWF | Walkaway | Wind | 89.1 |
| BADGINGARRA_WF1 | Badgingarra | Wind | 130 |
| EDWFMAN_WF1 | Emu Downs | Wind | 80 |
| FLATROCKS_WF1 | Flat Rocks Stage 1 | Wind | 75.6 |
| GRASMERE_WF1 | Grasmere | Wind | 13.8 |
| INVESTEC_COLLGAR_WF1 | Collgar | Wind | 218.5 |
| MWF_MUMBIDA_WF1 | Mumbida | Wind | 55 |
| WARRADARGE_WF1 | Warradarge Stage 1 | Wind | 180 |
| YANDIN_WF1 | Yandin | Wind | 211.68 |
| GREENOUGH_RIVER_PV1 | Greenough River | Solar | 40 |
| MERSOLAR_PV1 | Merredin | Solar | 100 |

AEMO registration snapshots are bundled in the audit directory. Warradarge's 2025 denominator remains 180 MW, before its later expansion. Flat Rocks uses 75.6 registered MW, and Yandin uses registered AC MW rather than the rounded turbine nameplate.

**Cunderdin is excluded:** its hybrid UIF reports 50 MW at midnight in the verified sample, so using it as standalone PV would allow battery capability to become solar generation. Nine persistence-based facilities are also excluded. Missing map coordinates are not invented; all eligible WEM plants are available through dropdowns and capacity-factor filters.

## Data checks and repairs

Every selectable series covers all 8,760 hours with finite capacity factors in 0–1. Early-year availability is checked against the same plant's annual peak to identify commissioning years.

- Published good-quality UIF is bounded by registered AC MW. Modest overshoots are clipped; values above 125% of registered capacity are invalid observations.
- Small standalone-solar offsets are zeroed during 20:00–04:00 AWST, when neither site has sunlight. Gross overnight capability above 5% rejects a standalone solar plant-year.
- Good-quality published forecasts with anomalous as-at timestamps are retained and counted in the audit. A common timestamp anomaly affects all facilities while their values continue changing. This is a limitation of the source forecast.
- The missing 19 June input archive is recovered from AEMO primary dispatch solutions: `UnconstrainedInjectionForecast_Constraint_<facility>.rightHandSideValue`. Cleared generation, dispatch caps and persistence are never substituted for availability. A 1 January cross-check of all 13 original candidates agrees with input telemetry within 0.00001 MW.
- Other archive interruptions leave one 70-minute gap and shorter gaps. Eighteen five-minute observations per plant are interpolated between valid forecasts: **90 minutes, 0.0171% of the year**. Gaps above 90 minutes or annual repairs above 0.1% reject a plant-year. No flat annual uplift is applied.

Per-plant observation coverage, timestamp flags, clipping, repairs, source checksums and recovery receipts are in `data/cache/wem/audit/acquisition_2025.json`.

## Settlement and scenario limits

WEM uses AEMO's **30-minute Reference Trading Price**, not NSW prices. Observation timestamps determine the year; the preceding trading year's last eight hours complete the calendar-year boundary. Hourly dispatch uses matching half-hour averages. Caps settle on the half-hour prices before their payouts are summed; swaps use hourly averages. Excel and chart clocks follow the market.

Financial caps, swaps and firmness credits are illustrative counterparty assumptions; NEM products and eligibility are not assumed to apply in WA. NSW/AEMO requirement settings are optional scenario benchmarks in WEM, rather than WA obligations. Network constraints, loss factors, retail charges and separate certificate purchases are excluded.

## Reproduce

Network acquisition runs only in standalone scripts. Runtime readers use committed caches.

```bash
PYTHONPATH=. python scripts/fetch_wem_availability.py --year 2025 --destination /tmp/wem-uif
PYTHONPATH=. python scripts/recover_wem_uif.py --day 2025-06-19 --destination /tmp/wem-uif
PYTHONPATH=. python scripts/fetch_wem_availability.py --year 2025 --destination /tmp/wem-uif
PYTHONPATH=. python scripts/build_wem_cache.py --year 2025 --extracts /tmp/wem-uif
```

The initial acquisition records the absent archive and exits unsuccessfully. The recovery and resumed acquisition complete the manifest. Compact extracts let an interrupted acquisition resume without downloading the large archives again.

Official sources:

- [AEMO dispatch inputs](https://data.wa.aemo.com.au/public/market-data/wemde/caseInputData/previous/)
- [AEMO dispatch solutions](https://data.wa.aemo.com.au/public/market-data/wemde/dispatchSolution/dispatchData/previous/)
- [AEMO Reference Trading Prices](https://data.wa.aemo.com.au/public/public-data/datafiles/reference-trading-price-csv/)
- [WEM market design and settlement](https://www.aemo.com.au/-/media/files/initiatives/wem-reform-program/wem-reform-market-design-summary.pdf)
- [Warradarge historical and expansion capacities](https://www.brightenergyinvestments.com.au/warradarge-wind-farm)
- [Flat Rocks Stage 1 factsheet](https://potentiaenergy.com.au/wp-content/uploads/2024/10/Project-Factsheet-for-Flat-Rocks-Wind-Farm-Stage-1.pdf)
