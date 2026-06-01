"""
Consolidated Research Funding / Security Dashboard
Federal obligations to research recipients · FY2020–FY2026 · Source: USAspending.gov

All figures are summed by RECIPIENT LOCATION (where the recipient institution is
headquartered) — NOT place of performance.

NAICS hierarchy note:
  USAspending stores award NAICS as 6-digit codes. The naics_codes filter uses
  prefix matching, so "5417" matches all 6-digit codes under Scientific R&D
  Services (541713, 541714, 541715, 541720). The exact JSON shape the API expects
  varies, so we negotiate it at runtime (object → flat → nested → none).
"""

import streamlit as st
import requests
import plotly.express as px
import pandas as pd

st.set_page_config(page_title="Research Funding Dashboard", layout="wide")
st.title("Federal Research Funding to Higher Education (FY2020–FY2026)")
st.caption(
    "Federal obligations summed by recipient location · Source: USAspending.gov"
)

BASE = "https://api.usaspending.gov/api/v2"

AGENCIES = {
    "Department of Defense":                    "Department of Defense",
    "Department of Energy":                     "Department of Energy",
    "Department of Health and Human Services":  "Department of Health and Human Services",
    "Department of Homeland Security":          "Department of Homeland Security",
    "National Science Foundation":              "National Science Foundation",
    "NASA":                                     "National Aeronautics and Space Administration",
}

HE_RECIPIENT_TYPES = [
    "public_institution_of_higher_education",
    "private_institution_of_higher_education",
    "minority_serving_institution_of_higher_education",
]

# NAICS presets — prefix strings for USAspending's naics_codes filter.
NAICS_PRESETS = {
    "A — 5417 only (R&D Services)": {
        "require": ["5417"],
        "exclude": [],
        "description": "NAICS 5417: Scientific Research and Development Services "
                       "(includes 541713, 541714, 541715, 541720).",
    },
    "B — 5417 + dual-use sectors": {
        "require": ["5417", "3344", "3345", "3364", "5112", "5415"],
        "exclude": [],
        "description": "5417 R&D plus selected dual-use sectors: semiconductors (3344), "
                       "instruments (3345), aerospace (3364), software (5112), "
                       "computer systems (5415).",
    },
}

# 2023 Census estimates – per-capita normalisation
STATE_POP = {
    "AL": 5108468, "AK": 733406, "AZ": 7431344, "AR": 3067732, "CA": 38965193,
    "CO": 5877610, "CT": 3617176, "DE": 1031890, "FL": 22610726, "GA": 11029227,
    "HI": 1435138, "ID": 1964726, "IL": 12549689, "IN": 6862199, "IA": 3207004,
    "KS": 2940546, "KY": 4526154, "LA": 4573749, "ME": 1395722, "MD": 6180253,
    "MA": 7001399, "MI": 10037261, "MN": 5737915, "MS": 2939690, "MO": 6196156,
    "MT": 1132812, "NE": 1978379, "NV": 3194176, "NH": 1402054, "NJ": 9290841,
    "NM": 2114371, "NY": 19571216, "NC": 10835491, "ND": 783926, "OH": 11785935,
    "OK": 4053824, "OR": 4233358, "PA": 12961683, "RI": 1095962, "SC": 5373555,
    "SD": 919318, "TN": 7126489, "TX": 30503301, "UT": 3417734, "VT": 647464,
    "VA": 8642274, "WA": 7812880, "WV": 1770071, "WI": 5910955, "WY": 584057,
    "DC": 678972, "PR": 3205691, "GU": 153836, "VI": 87146, "AS": 43895,
    "MP": 47329,
}

# Geography & recipient queries are always scoped to recipient location.
SCOPE = "recipient_location"
LOCATION_FIELD = "recipient_locations"


# ---------- Formatting helpers ----------
def fmt_dollars(v):
    if v is None or pd.isna(v):
        return "$0"
    if abs(v) >= 1e9:
        return f"${v / 1e9:.2f}B"
    if abs(v) >= 1e6:
        return f"${v / 1e6:.2f}M"
    if abs(v) >= 1e3:
        return f"${v / 1e3:.1f}K"
    return f"${v:,.0f}"


# ---------- Filter builders ----------
def fy_dates(fy):
    return {"start_date": f"{fy - 1}-10-01", "end_date": f"{fy}-09-30"}


def build_filters(agency_name, fy, naics_preset, higher_ed_only,
                  state_code=None, naics_shape="object"):
    """Build a USAspending AdvancedFilterObject scoped to recipient location."""
    f = {
        "time_period": [fy_dates(fy)],
        "agencies": [{"type": "awarding", "tier": "toptier", "name": agency_name}],
    }
    req = naics_preset["require"]
    exc = naics_preset["exclude"]
    if naics_shape == "object":
        f["naics_codes"] = {"require": req, "exclude": exc}
    elif naics_shape == "flat":
        f["naics_codes"] = req
    elif naics_shape == "nested":
        f["naics_codes"] = {
            "require": [[c] for c in req],
            "exclude": [[c] for c in exc],
        }
    # naics_shape == "none" → omit naics_codes entirely
    if higher_ed_only:
        f["recipient_type_names"] = HE_RECIPIENT_TYPES
    if state_code:
        f[LOCATION_FIELD] = [{"country": "USA", "state": state_code}]
    return f


def post_with_naics_fallback(url, base_payload_builder):
    """Try four NAICS serializations against `url`.
    Return (json_data | None, used_shape | None, attempts)."""
    attempts = []
    for shape in ("object", "flat", "nested", "none"):
        payload = base_payload_builder(shape)
        try:
            r = requests.post(url, json=payload, timeout=60)
        except requests.RequestException as e:
            attempts.append((shape, "REQ_ERR", str(e)[:200]))
            continue
        if r.status_code == 200:
            attempts.append((shape, 200, "ok"))
            return r.json(), shape, attempts
        attempts.append((shape, r.status_code, r.text[:200]))
    return None, None, attempts


# ---------- API calls (cached) ----------
@st.cache_data(ttl=3600, show_spinner=False)
def get_state_spending(agency_name, fy, naics_preset_key, higher_ed_only):
    preset = NAICS_PRESETS[naics_preset_key]

    def builder(naics_shape):
        return {
            "scope": SCOPE,
            "geo_layer": "state",
            "filters": build_filters(agency_name, fy, preset, higher_ed_only,
                                     naics_shape=naics_shape),
        }

    data, shape, attempts = post_with_naics_fallback(
        f"{BASE}/search/spending_by_geography/", builder)
    if data is None:
        return pd.DataFrame(), None, attempts
    return pd.DataFrame(data.get("results", [])), shape, attempts


@st.cache_data(ttl=3600, show_spinner=False)
def get_top_recipients(agency_name, fy, naics_preset_key, higher_ed_only,
                       state_code, naics_shape="object"):
    preset = NAICS_PRESETS[naics_preset_key]

    def builder(shape):
        return {
            "category": "recipient",
            "filters": build_filters(agency_name, fy, preset, higher_ed_only,
                                     state_code=state_code, naics_shape=shape),
            "limit": 10,
        }

    shapes_to_try = [naics_shape] + [s for s in ("object", "flat", "nested", "none")
                                     if s != naics_shape]
    for shape in shapes_to_try:
        try:
            r = requests.post(f"{BASE}/search/spending_by_category/recipient",
                              json=builder(shape), timeout=60)
            if r.status_code == 200:
                return pd.DataFrame(r.json().get("results", []))
        except requests.RequestException:
            continue
    return pd.DataFrame()


@st.cache_data(ttl=3600, show_spinner=False)
def get_yearly_totals(agency_name, fy_start, fy_end, naics_preset_key,
                      higher_ed_only, state_code=None, naics_shape="object"):
    preset = NAICS_PRESETS[naics_preset_key]
    rows = []
    for fy in range(fy_start, fy_end + 1):
        def builder(shape, _fy=fy):
            return {
                "scope": SCOPE,
                "geo_layer": "state",
                "filters": build_filters(agency_name, _fy, preset, higher_ed_only,
                                         state_code=state_code, naics_shape=shape),
            }
        shapes_to_try = [naics_shape] + [s for s in ("object", "flat", "nested", "none")
                                         if s != naics_shape]
        for shape in shapes_to_try:
            try:
                resp = requests.post(f"{BASE}/search/spending_by_geography/",
                                     json=builder(shape), timeout=60)
                if resp.status_code == 200:
                    df = pd.DataFrame(resp.json().get("results", []))
                    if not df.empty and "aggregated_amount" in df.columns:
                        total = df["aggregated_amount"].fillna(0).sum()
                        rows.append({"Fiscal Year": f"FY{fy}",
                                     "Total Obligations": total})
                    break
            except requests.RequestException:
                continue
    return pd.DataFrame(rows)


# ---------- Sidebar ----------
with st.sidebar:
    st.header("Filters")
    agency_label = st.selectbox("Agency", list(AGENCIES.keys()))
    agency_name = AGENCIES[agency_label]
    fy = st.selectbox("Fiscal Year (snapshot)", list(range(2026, 2019, -1)), index=1)

    st.markdown("---")
    st.subheader("View toggles")

    naics_preset_key = st.radio(
        "NAICS preset",
        list(NAICS_PRESETS.keys()),
        index=0,
        help=NAICS_PRESETS[list(NAICS_PRESETS.keys())[0]]["description"],
    )
    st.caption(NAICS_PRESETS[naics_preset_key]["description"])

    higher_ed_only = st.toggle("Higher-ed recipients only", value=True)
    per_capita = st.toggle("Per-capita obligations", value=False)

    st.markdown("---")
    st.caption("All figures summed by **recipient location**.")
    st.markdown("**Active NAICS prefixes**")
    for code in NAICS_PRESETS[naics_preset_key]["require"]:
        st.markdown(f"- `{code}`")

# ---------- View summary banner ----------
view_bits = [
    "Recipient location",
    naics_preset_key,
    "Higher-ed only" if higher_ed_only else "All recipients",
    agency_label,
    f"FY{fy}",
]
st.info(" · ".join(view_bits))

# ---------- Fetch state data ----------
try:
    with st.spinner(f"Loading {agency_label} FY{fy}…"):
        df_state, used_naics_shape, attempts = get_state_spending(
            agency_name, fy, naics_preset_key, higher_ed_only)
except Exception as e:
    st.error(f"Failed to load state data: {e}")
    st.stop()

# ---------- Debug panel ----------
with st.expander("🔧 API debug (NAICS format negotiation)", expanded=False):
    st.write(f"**Used NAICS shape:** `{used_naics_shape}`")
    st.write("**Attempts (each format tried in order):**")
    for shape, status, msg in attempts:
        if status == 200:
            st.success(f"`{shape}` → 200 OK ✓")
        else:
            st.code(f"{shape} → {status}\n{msg}", language=None)

if used_naics_shape == "none":
    st.warning(
        "⚠️ The API rejected every NAICS filter format we tried. Showing data "
        "WITHOUT NAICS filtering — totals include all "
        f"{agency_label} obligations to "
        f"{'higher-ed recipients' if higher_ed_only else 'all recipients'}, "
        "not just R&D / dual-use sectors. Expand the debug panel above for details."
    )

if df_state.empty or "aggregated_amount" not in df_state.columns:
    st.warning("No data returned for this combination of filters.")
    st.stop()

# ---------- Per-capita enrichment ----------
df_state["population"] = df_state["shape_code"].map(STATE_POP)
df_state["per_capita"] = (
    df_state["aggregated_amount"].fillna(0) / df_state["population"]
)
color_col = "per_capita" if per_capita else "aggregated_amount"
color_label = "Per-Capita ($)" if per_capita else "Obligations ($)"

df_state["hover_text"] = df_state.apply(
    lambda r: (
        f"{r['display_name']}<br>"
        f"{fmt_dollars(r['aggregated_amount'])}"
        + (f"<br>{fmt_dollars(r['per_capita'])}/person" if per_capita else "")
    ),
    axis=1,
)

# ---------- KPI row ----------
total = df_state["aggregated_amount"].fillna(0).sum()
funded = int((df_state["aggregated_amount"].fillna(0) > 0).sum())
top_idx = df_state[color_col].fillna(0).idxmax()
top = df_state.loc[top_idx]

c1, c2, c3 = st.columns(3)
c1.metric("Total Obligations", fmt_dollars(total))
c2.metric("States/Territories Funded", funded)
top_label = (
    f"{top['display_name']} ({fmt_dollars(top[color_col])}"
    + ("/person)" if per_capita else ")")
)
c3.metric("Top State" + (" (per capita)" if per_capita else ""), top_label)

# ---------- Map ----------
map_title = f"{agency_label} — Obligations by State (FY{fy})"
if per_capita:
    map_title += " · Per Capita"
st.subheader(map_title)

fig_map = px.choropleth(
    df_state,
    locations="shape_code",
    locationmode="USA-states",
    color=color_col,
    scope="usa",
    color_continuous_scale="Blues",
    labels={color_col: color_label},
)
fig_map.update_traces(
    customdata=df_state[["hover_text"]].values,
    hovertemplate="%{customdata[0]}<extra></extra>",
)
fig_map.update_layout(
    margin=dict(l=20, r=20, t=10, b=10),
    height=500,
    geo=dict(lakecolor="rgba(255,255,255,0.5)", showlakes=True),
)
st.plotly_chart(fig_map, use_container_width=True)

# ---------- State picker ----------
_funded = df_state[df_state["aggregated_amount"].fillna(0) > 0].sort_values("display_name")
state_options = ["All States"] + [
    f"{row['display_name']} ({row['shape_code']})" for _, row in _funded.iterrows()
]
state_pick = st.selectbox("Drill down to a state", state_options)
selected_state = None
if state_pick != "All States":
    selected_state = state_pick.split("(")[-1].rstrip(")")

# ---------- Recipients + Trend ----------
col_left, col_right = st.columns(2)

with col_left:
    label = (f"Top 10 Recipients in {selected_state} (FY{fy})"
             if selected_state else f"Top 10 Recipients (FY{fy})")
    st.subheader(label)
    try:
        with st.spinner("Loading recipients…"):
            df_recip = get_top_recipients(
                agency_name, fy, naics_preset_key, higher_ed_only,
                selected_state, naics_shape=used_naics_shape or "none")
        if not df_recip.empty and "amount" in df_recip.columns:
            df_recip = df_recip.sort_values("amount", ascending=True)
            name_col = "name" if "name" in df_recip.columns else df_recip.columns[0]
            fig_bar = px.bar(
                df_recip, x="amount", y=name_col, orientation="h",
                labels={"amount": "Obligations ($)", name_col: ""},
                color_discrete_sequence=["#1f4e79"],
            )
            fig_bar.update_layout(height=400, margin=dict(l=0, r=0, t=0, b=0))
            st.plotly_chart(fig_bar, use_container_width=True)
        else:
            st.info("No recipient data for this selection.")
    except Exception as e:
        st.info(f"Recipient query failed: {e}")

with col_right:
    label = (f"{agency_label} — {selected_state} Trend (FY2020–FY2026)"
             if selected_state else f"{agency_label} — Funding Trend (FY2020–FY2026)")
    st.subheader(label)
    with st.spinner("Loading trend…"):
        df_trend = get_yearly_totals(
            agency_name, 2020, 2026, naics_preset_key, higher_ed_only,
            state_code=selected_state, naics_shape=used_naics_shape or "none")
    if not df_trend.empty:
        fig_trend = px.bar(
            df_trend, x="Fiscal Year", y="Total Obligations",
            text_auto=".2s", color_discrete_sequence=["#2c7fb8"],
        )
        fig_trend.update_layout(height=400, margin=dict(l=0, r=0, t=0, b=0))
        st.plotly_chart(fig_trend, use_container_width=True)
    else:
        st.info("No trend data for this selection.")

st.caption(
    "Data source: USAspending.gov API. All figures summed by recipient location. "
    "NAICS filtering uses prefix matching: `5417` matches 541713, 541714, 541715, 541720."
)
