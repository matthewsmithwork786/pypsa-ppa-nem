"""Map clicks select the same cached profiles as the plant dropdowns."""
import folium
import streamlit as st
from streamlit_folium import st_folium

from ui.procurement_charts import COLOURS
from ui.tabs.nem_map import _duid_from_tooltip, _filter_capacity_factors, _marker_radius, _tooltip


# Approximate WGS84 site markers for the 2025 WEM registry (no coordinates).
# Global Energy Monitor project pages, WA wind farm list, Warradarge EPA
# referral and Greenough River Solar Farm project location. Display only.
_WEM_SITES = {
    "ALBANY_WF1": (-35.0552, 117.7842),
    "ALINTA_WWF": (-28.8988, 114.8690),
    "BADGINGARRA_WF1": (-30.4146, 115.3313),
    "EDWFMAN_WF1": (-30.4818, 115.3399),
    "FLATROCKS_WF1": (-33.9717, 117.3435),
    "GRASMERE_WF1": (-35.0658, 117.7975),
    "GREENOUGH_RIVER_PV1": (-28.9040, 115.1054),
    "INVESTEC_COLLGAR_WF1": (-31.5509, 118.4443),
    "MERSOLAR_PV1": (-31.5467, 118.2351),
    "MWF_MUMBIDA_WF1": (-28.9883, 114.9628),
    "WARRADARGE_WF1": (-29.9650, 115.4860),
    "YANDIN_WF1": (-30.7629, 115.6359),
}


def apply_map_selection(state, tooltip, plants, year):
    """Consume each click once, before constructing dropdown widgets."""
    token = (year, tooltip)
    if not tooltip or state.get("simple_map_handled") == token:
        return
    state["simple_map_handled"] = token
    duid = _duid_from_tooltip(tooltip, plants)
    if duid is not None:
        tech = plants.set_index("duid").loc[duid, "fuel_tech"]
        state[f"simple_{'PV' if tech == 'Solar' else 'Wind'}_plant"] = duid


def plant_map(plants, year, market="NEM"):
    regions = sorted(plants.region.unique())
    region_key = "simple_map_regions" if market == "NEM" else "simple_map_regions_WEM"
    selected = st.multiselect("Plant regions", regions, default=regions, key=region_key)
    cols = st.columns(2)
    help_text = ("Filters the map and plant dropdowns using the capacity factor shown in each tooltip. "
                 "0% shows all plants; a positive minimum hides plants without capacity-factor data. "
                 "This uses unconstrained available generation before dispatch curtailment.")
    wind = cols[0].slider("Minimum wind capacity factor (%)", min_value=0, max_value=100, value=0,
                           step=1, format="%d%%", key="simple_cf_min_wind", help=help_text)
    pv = cols[1].slider("Minimum PV capacity factor (%)", min_value=0, max_value=100, value=0,
                         step=1, format="%d%%", key="simple_cf_min_pv", help=help_text)
    subset = _filter_capacity_factors(plants[plants.region.isin(selected)], wind, pv)
    counts = subset.fuel_tech.value_counts()
    st.caption(f"Matching plants: {counts.get('Wind', 0)} wind · {counts.get('Solar', 0)} solar.")
    st.caption("Click a yellow PV or green wind marker to select its generation profile. You can also use the dropdowns below. Only cached, simulation-ready plants are shown.")
    mapped = subset.copy()
    if market == "WEM":
        missing = mapped[["lat", "lon"]].isna().any(axis=1)
        for idx in mapped.index[missing]:
            site = _WEM_SITES.get(mapped.at[idx, "duid"])
            if site:
                mapped.loc[idx, ["lat", "lon"]] = site
    mapped = mapped.dropna(subset=["lat", "lon"])
    if mapped.empty:
        st.caption("Select a plant using the dropdowns below; map locations are unavailable for this selection.")
        return subset
    fmap = folium.Map(location=[-30, 117] if market == "WEM" else [-29, 140], zoom_start=5 if market == "WEM" else 4, tiles="OpenStreetMap")
    if market == "WEM":
        st.caption("WA locations are approximate. Zoom in to separate nearby plants.")
        fmap.fit_bounds(mapped[["lat", "lon"]].values.tolist(), padding=(30, 30), max_zoom=12)
    for _, row in mapped.iterrows():
        colour = COLOURS["PV" if row.fuel_tech == "Solar" else "Wind"]
        folium.CircleMarker(location=[row.lat, row.lon], radius=_marker_radius(row.capacity_registered_mw),
                            color=colour, fill=True, fill_color=colour, fill_opacity=0.8,
                            tooltip=_tooltip(row)).add_to(fmap)
    clicked = st_folium(fmap, height=420, use_container_width=True, key=f"simple_map_{market}_{year}",
                         returned_objects=["last_object_clicked_tooltip"])
    apply_map_selection(st.session_state, clicked.get("last_object_clicked_tooltip"), subset, year)
    return subset
