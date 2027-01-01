# BugOutIndex
# Copyright (C) 2025 Adam Montville
# Dual-licensed under AGPL-3.0 and a commercial license.
"""
Static-site renderer. Consumes the snapshot produced by weekly_run.py and
writes three HTML pages (index, methodology, history) into /docs, plus
an SVG gauge and sparklines. No JS runtime required.
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from runtime.data.fetch.annual_inputs import AnnualInputError, load_annual_row
from runtime.publish.week_note import (
    build_week_note,
    describe_core_age,
    describe_pulse_age,
    series_is_flat,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"
TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"


# ------------------------------------------------------------------ SVG helpers

def gauge_svg(value: float, width: int = 420, height: int = 240) -> str:
    """Semi-circular gauge, 0–100, with 4 risk bands."""
    v = max(0.0, min(100.0, float(value)))
    cx, cy, r = width / 2, height - 20, height - 40
    bands = [
        (0, 40, "#c0392b"),      # critical
        (40, 55, "#e67e22"),     # low
        (55, 70, "#f1c40f"),     # moderate
        (70, 100, "#27ae60"),    # high
    ]

    def polar(angle_deg: float) -> tuple:
        # 0 -> left (180°), 100 -> right (0°)
        a = math.radians(180 - angle_deg * 1.8)
        return cx + r * math.cos(a), cy - r * math.sin(a)

    def arc(start: float, end: float, color: str) -> str:
        x1, y1 = polar(start)
        x2, y2 = polar(end)
        large = 0
        return (f'<path d="M{x1:.2f},{y1:.2f} A{r},{r} 0 {large},1 {x2:.2f},{y2:.2f}" '
                f'stroke="{color}" stroke-width="22" fill="none" stroke-linecap="butt"/>')

    arcs = "".join(arc(s, e, c) for s, e, c in bands)
    # Needle
    nx, ny = polar(v)
    needle = (f'<line x1="{cx}" y1="{cy}" x2="{nx:.2f}" y2="{ny:.2f}" '
              f'stroke="#111" stroke-width="4" stroke-linecap="round"/>'
              f'<circle cx="{cx}" cy="{cy}" r="8" fill="#111"/>')
    labels = "".join(
        f'<text x="{polar(p)[0]:.1f}" y="{polar(p)[1]:.1f}" dy="-12" '
        f'text-anchor="middle" font-size="11" fill="#6b7280">{int(p)}</text>'
        for p in (0, 40, 55, 70, 100)
    )
    score = (f'<text x="{cx}" y="{cy - 40}" text-anchor="middle" '
             f'font-size="56" font-weight="700" fill="#111">{v:.1f}</text>'
             f'<text x="{cx}" y="{cy - 16}" text-anchor="middle" '
             f'font-size="12" fill="#6b7280">BugOut Index</text>')

    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'role="img" aria-label="BugOut Index gauge: {v:.1f}">'
            f'{arcs}{labels}{needle}{score}</svg>')


def multiline_chart_svg(
    series: List[Dict[str, Any]],
    x_labels: List[str],
    width: int = 880,
    height: int = 320,
    pad_l: int = 64,
    pad_r: int = 20,
    pad_t: int = 32,
    pad_b: int = 44,
    title: Optional[str] = None,
    y_unit: str = "",
    y_digits: Optional[int] = None,
) -> str:
    """
    Render a multi-line chart as inline SVG.

    `series` is a list of {'label': str, 'color': str, 'values': [Optional[float]]}.
    Lines with all-None values are skipped. Missing points break the polyline
    so gaps show as gaps rather than artificial straight lines.
    """
    # Pull every numeric value to compute the y-domain.
    flat = [v for s in series for v in s["values"] if v is not None]
    if not flat or not x_labels:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'
                f'<text x="{width/2}" y="{height/2}" text-anchor="middle" '
                f'font-size="13" fill="#9ca3af">no data yet</text></svg>')

    lo, hi = min(flat), max(flat)
    if hi == lo:
        hi = lo + 1.0
    # Add 5% headroom top and bottom for breathing room.
    span = hi - lo
    lo -= span * 0.05
    hi += span * 0.05
    span = hi - lo

    # Pick y-axis label precision so all 5 ticks are visually distinct.
    if y_digits is None:
        if span >= 100:
            y_digits = 0
        elif span >= 10:
            y_digits = 1
        elif span >= 1:
            y_digits = 2
        else:
            y_digits = 3

    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    n = len(x_labels)
    step = plot_w / max(1, n - 1)

    def x_at(i: int) -> float:
        return pad_l + i * step

    def y_at(v: float) -> float:
        return pad_t + plot_h - ((v - lo) / span) * plot_h

    # --- gridlines (5 horizontal) + y-axis labels
    gridlines: List[str] = []
    y_labels: List[str] = []
    for i in range(5):
        frac = i / 4
        y = pad_t + plot_h * frac
        val = hi - frac * span
        gridlines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + plot_w}" y2="{y:.1f}" '
            f'stroke="#e5e7eb" stroke-width="1"/>'
        )
        y_labels.append(
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#6b7280">{val:,.{y_digits}f}{y_unit}</text>'
        )

    # --- x-axis labels: show ~6 ticks evenly spaced.
    x_ticks: List[str] = []
    n_ticks = min(6, n)
    if n_ticks > 1:
        for t in range(n_ticks):
            i = round(t * (n - 1) / (n_ticks - 1))
            x_ticks.append(
                f'<text x="{x_at(i):.1f}" y="{height - 18}" text-anchor="middle" '
                f'font-size="11" fill="#6b7280">{x_labels[i]}</text>'
            )

    # --- lines (with gaps for None)
    line_paths: List[str] = []
    legend_items: List[str] = []
    for s in series:
        vals = s["values"]
        if all(v is None for v in vals):
            continue
        # Build piecewise polylines so missing points create true gaps.
        run: List[str] = []
        runs: List[List[str]] = []
        for i, v in enumerate(vals):
            if v is None:
                if run:
                    runs.append(run)
                    run = []
                continue
            run.append(f"{x_at(i):.1f},{y_at(v):.1f}")
        if run:
            runs.append(run)
        for r in runs:
            line_paths.append(
                f'<polyline points="{" ".join(r)}" fill="none" '
                f'stroke="{s["color"]}" stroke-width="2" stroke-linejoin="round"/>'
            )
        # End-of-line dot + legend swatch
        last = next((v for v in reversed(vals) if v is not None), None)
        if last is not None:
            last_i = max(i for i, v in enumerate(vals) if v is not None)
            line_paths.append(
                f'<circle cx="{x_at(last_i):.1f}" cy="{y_at(last):.1f}" '
                f'r="3" fill="{s["color"]}"/>'
            )
        legend_items.append((s["label"], s["color"]))

    # --- legend (inline, below plot)
    legend = []
    lx = pad_l
    ly = height - 4
    for label, color in legend_items:
        legend.append(
            f'<rect x="{lx}" y="{ly - 9}" width="10" height="10" fill="{color}" rx="2"/>'
            f'<text x="{lx + 14}" y="{ly}" font-size="11" fill="#374151">{label}</text>'
        )
        lx += 14 + (len(label) * 6.5) + 18  # rough advance

    title_svg = (
        f'<text x="{pad_l}" y="18" font-size="12" fill="#374151" '
        f'font-weight="600">{title}</text>'
        if title else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'role="img" class="chart-multiline">'
        f'{title_svg}'
        f'{"".join(gridlines)}{"".join(y_labels)}{"".join(x_ticks)}'
        f'{"".join(line_paths)}{"".join(legend)}'
        f'</svg>'
    )


def sparkline_svg(values: List[Optional[float]], width: int = 120, height: int = 36) -> str:
    clean = [float(v) for v in values if v is not None and not isinstance(v, bool)]
    if len(clean) < 2:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'
                f'<text x="{width/2}" y="{height/2+4}" text-anchor="middle" '
                f'font-size="10" fill="#9ca3af">no trend</text></svg>')
    lo, hi = min(clean), max(clean)
    span = hi - lo or 1.0
    pts = []
    for i, v in enumerate(values):
        x = (i / max(1, len(values) - 1)) * (width - 4) + 2
        if v is None:
            continue
        y = height - 2 - ((float(v) - lo) / span) * (height - 4)
        pts.append(f"{x:.1f},{y:.1f}")
    path = f'<polyline points="{ " ".join(pts) }" fill="none" stroke="#374151" stroke-width="1.5"/>'
    last_x, last_y = pts[-1].split(",")
    dot = f'<circle cx="{last_x}" cy="{last_y}" r="2.2" fill="#111"/>'
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'class="sparkline">{path}{dot}</svg>')


# ------------------------------------------------------------------ Formatting

# Used only when the snapshot and the annual checklist both lack a HUD URL.
# Do not pin a year-specific AHAR PDF here; the checklist row names the report.
HUD_AHAR_FALLBACK_URL = "https://www.huduser.gov/portal/datasets/ahar.html"

METRIC_LABELS = {
    "inflation_rate": {"label": "Inflation Rate", "unit": "%", "source": "FRED (CPIAUCSL)",
                       "source_url": "https://fred.stlouisfed.org/series/CPIAUCSL"},
    "incident_rate": {"label": "Violent + Property Crime", "unit": "per 100k",
                      "source": "Real-Time Crime Index",
                      "source_url": "https://realtimecrimeindex.com/"},
    "unemployment_rate": {"label": "Unemployment Rate", "unit": "%", "source": "FRED (UNRATE)",
                          "source_url": "https://fred.stlouisfed.org/series/UNRATE"},
    "debt_to_gdp_ratio": {"label": "Debt-to-GDP Ratio", "unit": "%",
                          "source": "FRED (GFDEGDQ188S)",
                          "source_url": "https://fred.stlouisfed.org/series/GFDEGDQ188S"},
    "homelessness_rate": {"label": "Homelessness Rate", "unit": "% of pop.",
                          "source": "HUD AHAR",
                          "source_url": HUD_AHAR_FALLBACK_URL},
    "trust_in_government": {"label": "Trust in Government", "unit": "% confidence",
                            "source": "Edelman Trust Barometer",
                            "source_url": "https://www.edelman.com/trust"},
}

PULSE_LABELS = {
    "initial_jobless_claims": ("Initial Jobless Claims", "persons", "ICSA"),
    "consumer_sentiment_umich": ("U. Michigan Consumer Sentiment", "index", "UMCSENT"),
    "business_confidence": ("OECD Business Confidence (US)", "index", "BSCICP03USM665S"),
    "yield_curve_10y_2y": ("10y − 2y Treasury Spread", "%", "T10Y2Y"),
    "vix": ("VIX (Volatility)", "index", "VIXCLS"),
}

# Companion only. IDs match runtime/data/fetch/fetch_labor_shadow.py SERIES.
# Not in CORE_METRICS and not passed to compute_index.
LABOR_SHADOW_LABELS = {
    "prime_age_epop": ("Prime-age employment-population ratio", "%", "LNS12300060"),
    "prime_age_lfpr": ("Prime-age labor force participation", "%", "LNS11300060"),
}
LABOR_SHADOW_COLORS = {
    "prime_age_epop": "#2563eb",
    "prime_age_lfpr": "#b45309",
}

# Companion only. IDs match runtime/data/fetch/fetch_food_shadow.py SERIES.
# Not in CORE_METRICS and not passed to compute_index.
# The stored value is the 12-month percent change, not the index level.
FOOD_SHADOW_LABELS = {
    "food_cpi_yoy": ("Food CPI, year over year", "%", "CPIUFDNS"),
}
FOOD_SHADOW_COLORS = {
    "food_cpi_yoy": "#0f766e",
}

# Companion only. IDs match runtime/data/fetch/fetch_nyc_dhs_shadow.py SERIES.
# Not in CORE_METRICS and not passed to compute_index.
# New York City shelter headcount. Not the national HUD AHAR rate.
NYC_DHS_SHADOW_LABELS = {
    "nyc_dhs_total_individuals": (
        "Total individuals in NYC DHS shelters",
        "people",
        "total_individuals_in_shelter",
    ),
}
NYC_DHS_SOURCE_URL = "https://data.cityofnewyork.us/Social-Services/DHS-Daily-Report/k46n-sa2m"
NYC_DHS_DATASET_ID = "k46n-sa2m"

# Companion only. IDs match runtime/data/fetch/fetch_ramsey_shelter_shadow.py SERIES.
# Ramsey County, Minnesota headcount. Not the national HUD AHAR rate.
RAMSEY_SHELTER_SHADOW_LABELS = {
    "ramsey_shelter_total_people": (
        "People in Ramsey County emergency shelters",
        "people",
        "population_enrollees",
    ),
}
RAMSEY_SHELTER_SOURCE_URL = (
    "https://data.ramseycountymn.gov/dataset/"
    "Emergency-shelter-population-and-utilization/9mck-bcqu"
)
RAMSEY_SHELTER_DATASET_ID = "9mck-bcqu"

# Companion only. IDs match runtime/data/fetch/fetch_shelter_region_shadow.py SERIES.
# Manual checklist. Not a U.S. total and not the HUD AHAR rate.
SHELTER_REGION_SHADOW_LABELS = {
    "nashville_hmis_people": (
        "People experiencing homelessness",
        "people",
        "Nashville–Davidson month",
    ),
    "austin_sheltered_people": (
        "People likely experiencing sheltered homelessness",
        "people",
        "Austin/Travis County, six-month card",
    ),
    "denver_shelter_occupancy": (
        "Pilot shelter occupancy rate",
        "%",
        "Denver HOST, seven-shelter pilot",
    ),
}
SHELTER_REGION_SOURCE_URL = (
    "https://www.nashville.gov/departments/office-homeless-services/"
    "homeless-management-information-system/monthly-data-reports"
)

# Companion only. IDs match runtime/data/fetch/fetch_sf_shelter_shadow.py SERIES.
# San Francisco occupancy rate, not a headcount and not the HUD AHAR rate.
SF_SHELTER_SHADOW_LABELS = {
    "sf_shelter_occupancy_rate": (
        "SF year-round shelter occupancy rate",
        "%",
        "279",
    ),
}
SF_SHELTER_SOURCE_URL = "https://data.sf.gov/City-Management-and-Ethics/Scorecard-Measures/kc49-udxn"
SF_SHELTER_DATASET_ID = "kc49-udxn"

# Companion only. IDs match runtime/data/fetch/fetch_pew_trust_shadow.py SERIES.
# Not in CORE_METRICS and not passed to compute_index.
# Not the Edelman trust percent used in the score.
PEW_TRUST_SHADOW_LABELS = {
    "pew_public_trust": (
        "Trust the government in Washington",
        "%",
        "just about always or most of the time",
    ),
}
PEW_TRUST_SHADOW_COLORS = {
    "pew_public_trust": "#1e3a8a",
}
PEW_TRUST_SOURCE_URL = (
    "https://www.pewresearch.org/politics/2025/12/04/public-trust-in-government-1958-2025/"
)

# Companion only. IDs match runtime/data/fetch/fetch_gallup_confidence_shadow.py SERIES.
# Not in CORE_METRICS and not passed to compute_index.
# Current annual reading only. Not a Gallup historical archive.
GALLUP_CONFIDENCE_SHADOW_LABELS = {
    "gallup_congress": ("Congress", "%", "great deal + quite a lot"),
    "gallup_presidency": ("The presidency", "%", "great deal + quite a lot"),
    "gallup_supreme_court": ("U.S. Supreme Court", "%", "great deal + quite a lot"),
    "gallup_core_institutions": (
        "14 institutions since 1993",
        "%",
        "great deal + quite a lot",
    ),
}
GALLUP_CONFIDENCE_SHADOW_COLORS = {
    "gallup_congress": "#9a3412",
    "gallup_presidency": "#1d4ed8",
    "gallup_supreme_court": "#6d28d9",
    "gallup_core_institutions": "#0f766e",
}
GALLUP_CONFIDENCE_SOURCE_URL = "https://news.gallup.com/poll/1597/confidence-institutions.aspx"


def _http_url(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if text.startswith(("https://", "http://")):
        return text
    return None


def _annual_csv_source_url(metric: str) -> Optional[str]:
    try:
        row = load_annual_row(metric)
    except AnnualInputError:
        return None
    return _http_url(row.get("source_url"))


def _core_source_url(key: str, meta: Dict[str, str], entry: Dict[str, Any]) -> str:
    """Prefer the snapshot's own source link for the annual HUD input."""
    if key != "homelessness_rate":
        return meta["source_url"]
    provenance = (entry or {}).get("provenance") or {}
    for candidate in (provenance.get("source_url"), (entry or {}).get("source_url")):
        url = _http_url(candidate)
        if url:
            return url
    csv_url = _annual_csv_source_url("homelessness_rate")
    if csv_url:
        return csv_url
    return meta["source_url"]


def _fmt(val, unit: str = "", digits: int = 2) -> str:
    if val is None:
        return "—"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if unit == "persons":
        return f"{f:,.0f}"
    return f"{f:,.{digits}f}{unit and (' ' + unit)}"


def _pct_delta(current, previous) -> Optional[float]:
    try:
        c, p = float(current), float(previous)
        if p == 0:
            return None
        return (c - p) / p * 100
    except (TypeError, ValueError):
        return None


def _shadow_chart_svg(
    shadow: Dict[str, Any],
    labels: Dict[str, tuple],
    colors: Dict[str, str],
    title: str,
    y_digits: int = 1,
) -> str:
    """Monthly FRED points. The x-axis is the observation date, not the publish week."""
    observations = (shadow or {}).get("observations") or {}
    by_key: Dict[str, Dict[str, float]] = {}
    dates: List[str] = []
    seen = set()
    for key in labels:
        points: Dict[str, float] = {}
        for row in observations.get(key) or []:
            if not isinstance(row, dict):
                continue
            day = row.get("date")
            value = row.get("value")
            if not day or value is None:
                continue
            try:
                points[str(day)] = float(value)
            except (TypeError, ValueError):
                continue
        by_key[key] = points
        for day in points:
            if day not in seen:
                seen.add(day)
                dates.append(day)
    dates.sort()
    if not dates:
        return ""
    series = []
    for key, (label, _unit, _sid) in labels.items():
        points = by_key.get(key) or {}
        series.append({
            "label": label,
            "color": colors[key],
            "values": [points.get(day) for day in dates],
        })
    return multiline_chart_svg(
        series=series,
        x_labels=[day[:7] for day in dates],
        title=title,
        y_unit="%",
        y_digits=y_digits,
    )


def _labor_chart_svg(labor: Dict[str, Any]) -> str:
    return _shadow_chart_svg(
        labor,
        LABOR_SHADOW_LABELS,
        LABOR_SHADOW_COLORS,
        "Prime-age (25–54) percent — not in the BugOut Index",
    )


def _food_chart_svg(food: Dict[str, Any]) -> str:
    return _shadow_chart_svg(
        food,
        FOOD_SHADOW_LABELS,
        FOOD_SHADOW_COLORS,
        "Food CPI, 12-month percent change — not in the BugOut Index",
    )


def _cited_wave_age(observed_on: Optional[str], publication: Optional[str]) -> Dict[str, Any]:
    """Age of a manual companion wave.

    The checklist is the latest cited reading until a person replaces it.
    The pulse stale rule is not applied: an irregular or annual survey can
    be the current Pew or Gallup print and still be more than a year old.
    """
    age = describe_pulse_age(observed_on, publication or "")
    text = age["text"]
    if text.endswith(" · stale"):
        text = text[: -len(" · stale")]
    return {"text": text, "stale": False}


def _checklist_tiles(shadow: Dict[str, Any], labels: Dict[str, tuple], publication: Optional[str], fallback_url: str) -> list:
    dates = (shadow or {}).get("dates") or {}
    values = (shadow or {}).get("values") or {}
    periods = (shadow or {}).get("periods") or {}
    source_urls = (shadow or {}).get("source_urls") or {}
    tiles = []
    for key, (label, unit, question) in labels.items():
        age = _cited_wave_age(dates.get(key), publication)
        tiles.append({
            "label": label,
            "unit": unit,
            "value": values.get(key),
            "age_text": age["text"],
            "stale": age["stale"],
            "question": question,
            "period": periods.get(key) or "",
            "source_url": source_urls.get(key) or (shadow or {}).get("source_url") or fallback_url,
        })
    return tiles


def _pew_chart_svg(shadow: Dict[str, Any]) -> str:
    return _shadow_chart_svg(
        shadow,
        PEW_TRUST_SHADOW_LABELS,
        PEW_TRUST_SHADOW_COLORS,
        "Pew: trust in Washington just about always or most of the time — not in the BugOut Index",
        y_digits=0,
    )


def _gallup_chart_svg(shadow: Dict[str, Any]) -> str:
    """A time series only after a second annual reading is stored.

    The checklist keeps the current year. One date is not a chart.
    """
    observations = (shadow or {}).get("observations") or {}
    dates = set()
    for rows in observations.values():
        for row in rows or []:
            if isinstance(row, dict) and row.get("date"):
                dates.add(str(row["date"]))
    if len(dates) < 2:
        return ""
    return _shadow_chart_svg(
        shadow,
        GALLUP_CONFIDENCE_SHADOW_LABELS,
        GALLUP_CONFIDENCE_SHADOW_COLORS,
        "Gallup confidence, great deal or quite a lot — not in the BugOut Index",
        y_digits=0,
    )


def _headcount_chart_svg(
    shadow: Dict[str, Any],
    series_key: str,
    label: str,
    color: str,
    title: str,
    *,
    y_digits: int = 0,
    y_unit: str = "",
    month_axis: bool = False,
) -> str:
    """Observation dates from the source, not the publish week."""
    observations = (shadow or {}).get("observations") or {}
    points: List[dict] = []
    for row in observations.get(series_key) or []:
        if not isinstance(row, dict):
            continue
        day = row.get("date")
        value = row.get("value")
        if not day or value is None:
            continue
        try:
            points.append({"date": str(day), "value": float(value)})
        except (TypeError, ValueError):
            continue
    points.sort(key=lambda item: item["date"])
    if not points:
        return ""
    labels = [item["date"][:7] if month_axis else item["date"] for item in points]
    return multiline_chart_svg(
        series=[{
            "label": label,
            "color": color,
            "values": [item["value"] for item in points],
        }],
        x_labels=labels,
        title=title,
        y_digits=y_digits,
        y_unit=y_unit,
    )


def _nyc_dhs_chart_svg(shadow: Dict[str, Any]) -> str:
    """Daily NYC census dates. The axis is the DHS date, not the publish week."""
    return _headcount_chart_svg(
        shadow,
        "nyc_dhs_total_individuals",
        "NYC DHS total individuals in shelter",
        "#7c2d12",
        "NYC DHS shelter census — New York City only, not in the BugOut Index",
    )


def _series(history: list, key: str) -> list:
    vals = []
    for r in history:
        v = r.get(key)
        if v in ("", None):
            vals.append(None)
        else:
            try:
                vals.append(float(v))
            except ValueError:
                vals.append(None)
    return vals


# ------------------------------------------------------------------ Rendering

def render_site(snapshot: Dict[str, Any]) -> None:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["fmt"] = _fmt

    DOCS.mkdir(exist_ok=True)
    (DOCS / "assets").mkdir(exist_ok=True)
    shutil.copy(STATIC / "style.css", DOCS / "assets" / "style.css")
    # Copied on every render so a weekly publish does not drop the icon.
    shutil.copy(STATIC / "favicon.ico", DOCS / "favicon.ico")

    # Prepare metric view-models
    boi_history = snapshot.get("history", {}).get("bugout_index", [])
    markets_history = snapshot.get("history", {}).get("markets", [])
    pulse_history = snapshot.get("history", {}).get("pulse", [])

    boi_series = _series(boi_history, "bugout_index")
    metrics_vm = []
    for key, meta in METRIC_LABELS.items():
        entry = snapshot["metrics"].get(key, {})
        metric_series = _series(boi_history, key)
        age = describe_core_age(key, entry, snapshot.get("publication_date"))
        metrics_vm.append({
            "key": key,
            "label": meta["label"],
            "unit": meta["unit"],
            "source": meta["source"],
            "source_url": _core_source_url(key, meta, entry),
            "raw": entry.get("raw"),
            "normalized": entry.get("normalized"),
            "weight_pct": round(entry.get("weight", 0) * 100, 1),
            "sparkline": sparkline_svg(metric_series),
            "age_text": age["text"],
            "stale": age["stale"],
            "diagnostics": entry.get("diagnostics"),
        })

    markets = snapshot.get("markets", {})
    market_tiles = []
    for key, label, unit in [
        ("gold_usd_per_oz", "Gold", "USD/oz"),
        ("silver_usd_per_oz", "Silver", "USD/oz"),
        ("dxy", "US Dollar Index", "DXY"),
    ]:
        series = _series(markets_history, key)
        prev = series[-2] if len(series) >= 2 else None
        curr = markets.get(key)
        delta = _pct_delta(curr, prev)
        market_tiles.append({
            "label": label, "unit": unit, "value": curr,
            "delta": delta, "sparkline": sparkline_svg(series),
        })

    pulse_values = snapshot.get("pulse", {}).get("values", {})
    pulse_dates = snapshot.get("pulse", {}).get("dates", {})
    pulse_tiles = []
    for key, (label, unit, sid) in PULSE_LABELS.items():
        series = _series(pulse_history, key)
        age = describe_pulse_age(
            pulse_dates.get(key),
            snapshot.get("publication_date"),
            flat=series_is_flat(series),
        )
        pulse_tiles.append({
            "label": label,
            "unit": unit,
            "value": pulse_values.get(key),
            "age_text": age["text"],
            "stale": age["stale"],
            "source_id": sid,
            "sparkline": sparkline_svg(series),
        })

    labor = snapshot.get("labor_shadow") or {}
    labor_dates = labor.get("dates") or {}
    labor_values = labor.get("values") or {}
    labor_history = snapshot.get("history", {}).get("labor_shadow", []) or []
    labor_tiles = []
    for key, (label, unit, sid) in LABOR_SHADOW_LABELS.items():
        age = describe_pulse_age(
            labor_dates.get(key),
            snapshot.get("publication_date"),
            flat=series_is_flat(_series(labor_history, key)),
        )
        labor_tiles.append({
            "label": label,
            "unit": unit,
            "value": labor_values.get(key),
            "age_text": age["text"],
            "stale": age["stale"],
            "source_id": sid,
            "source_url": f"https://fred.stlouisfed.org/series/{sid}",
        })

    food = snapshot.get("food_shadow") or {}
    food_dates = food.get("dates") or {}
    food_values = food.get("values") or {}
    food_history = snapshot.get("history", {}).get("food_shadow", []) or []
    food_tiles = []
    for key, (label, unit, sid) in FOOD_SHADOW_LABELS.items():
        age = describe_pulse_age(
            food_dates.get(key),
            snapshot.get("publication_date"),
            flat=series_is_flat(_series(food_history, key)),
        )
        food_tiles.append({
            "label": label,
            "unit": unit,
            "value": food_values.get(key),
            "age_text": age["text"],
            "stale": age["stale"],
            "source_id": sid,
            "source_url": f"https://fred.stlouisfed.org/series/{sid}",
            "bls_series_id": (food.get("bls_series_ids") or {}).get(key) or "CUUR0000SAF1",
        })

    nyc = snapshot.get("nyc_dhs_shadow") or {}
    nyc_dates = nyc.get("dates") or {}
    nyc_values = nyc.get("values") or {}
    nyc_history = snapshot.get("history", {}).get("nyc_dhs_shadow", []) or []
    nyc_tiles = []
    for key, (label, unit, field) in NYC_DHS_SHADOW_LABELS.items():
        age = describe_pulse_age(
            nyc_dates.get(key),
            snapshot.get("publication_date"),
            flat=series_is_flat(_series(nyc_history, key)),
        )
        nyc_tiles.append({
            "label": label,
            "unit": unit,
            "value": nyc_values.get(key),
            "age_text": age["text"],
            "stale": age["stale"],
            "source_id": field,
            "dataset_id": nyc.get("dataset_id") or NYC_DHS_DATASET_ID,
            "source_url": nyc.get("source_url") or NYC_DHS_SOURCE_URL,
            "digits": 0,
            "place": "NYC only",
        })

    def _local_shelter_tiles(shadow, labels, default_url, default_dataset, digits, place, history_key):
        dates = (shadow or {}).get("dates") or {}
        values = (shadow or {}).get("values") or {}
        history = snapshot.get("history", {}).get(history_key, []) or []
        tiles = []
        for key, (label, unit, field) in labels.items():
            age = describe_pulse_age(
                dates.get(key),
                snapshot.get("publication_date"),
                flat=series_is_flat(_series(history, key)),
            )
            tiles.append({
                "label": label,
                "unit": unit,
                "value": values.get(key),
                "age_text": age["text"],
                "stale": age["stale"],
                "source_id": field,
                "dataset_id": (shadow or {}).get("dataset_id") or default_dataset,
                "source_url": (shadow or {}).get("source_url") or default_url,
                "digits": digits,
                "place": place,
            })
        return tiles

    ramsey = snapshot.get("ramsey_shelter_shadow") or {}
    region = snapshot.get("shelter_region_shadow") or {}
    sf_shelter = snapshot.get("sf_shelter_shadow") or {}
    ramsey_tiles = _local_shelter_tiles(
        ramsey, RAMSEY_SHELTER_SHADOW_LABELS, RAMSEY_SHELTER_SOURCE_URL,
        RAMSEY_SHELTER_DATASET_ID, 0, "Ramsey County only", "ramsey_shelter_shadow",
    )
    publication = snapshot.get("publication_date")
    nashville_tiles = _checklist_tiles(
        region,
        {"nashville_hmis_people": SHELTER_REGION_SHADOW_LABELS["nashville_hmis_people"]},
        publication,
        SHELTER_REGION_SOURCE_URL,
    )
    austin_tiles = _checklist_tiles(
        region,
        {"austin_sheltered_people": SHELTER_REGION_SHADOW_LABELS["austin_sheltered_people"]},
        publication,
        "https://echoatx.github.io/hrs-dashboard-site/",
    )
    denver_tiles = _checklist_tiles(
        region,
        {"denver_shelter_occupancy": SHELTER_REGION_SHADOW_LABELS["denver_shelter_occupancy"]},
        publication,
        (
            "https://www.denvergov.org/Government/Agencies-Departments-Offices/"
            "Agencies-Departments-Offices-Directory/Mayors-Office/Programs-and-Initiatives/"
            "Homelessness-Initiative/All-In-Mile-High-Dashboard"
        ),
    )
    sf_tiles = _local_shelter_tiles(
        sf_shelter, SF_SHELTER_SHADOW_LABELS, SF_SHELTER_SOURCE_URL,
        SF_SHELTER_DATASET_ID, 1, "San Francisco only",         "sf_shelter_shadow",
    )
    publication = snapshot.get("publication_date")
    pew = snapshot.get("pew_trust_shadow") or {}
    pew_tiles = _checklist_tiles(pew, PEW_TRUST_SHADOW_LABELS, publication, PEW_TRUST_SOURCE_URL)
    pew_history = snapshot.get("history", {}).get("pew_trust_shadow", []) or []
    gallup = snapshot.get("gallup_confidence_shadow") or {}
    gallup_tiles = _checklist_tiles(
        gallup, GALLUP_CONFIDENCE_SHADOW_LABELS, publication, GALLUP_CONFIDENCE_SOURCE_URL,
    )
    gallup_history = snapshot.get("history", {}).get("gallup_confidence_shadow", []) or []

    # Week-over-week BOI delta
    boi_delta = None
    if len(boi_series) >= 2 and boi_series[-1] is not None and boi_series[-2] is not None:
        boi_delta = boi_series[-1] - boi_series[-2]

    ctx = {
        "snapshot": snapshot,
        "gauge": gauge_svg(snapshot["bugout_index"]),
        "boi_delta": boi_delta,
        "metrics": metrics_vm,
        "markets": market_tiles,
        "pulse": pulse_tiles,
        "labor_tiles": labor_tiles,
        "labor_chart": _labor_chart_svg(labor),
        "labor_reused_from": labor.get("reused_from"),
        "food_tiles": food_tiles,
        "food_chart": _food_chart_svg(food),
        "food_reused_from": food.get("reused_from"),
        "nyc_tiles": nyc_tiles,
        "nyc_chart": _nyc_dhs_chart_svg(nyc),
        "nyc_reused_from": nyc.get("reused_from"),
        "nyc_dataset_id": nyc.get("dataset_id") or NYC_DHS_DATASET_ID,
        "ramsey_tiles": ramsey_tiles,
        "ramsey_chart": _headcount_chart_svg(
            ramsey,
            "ramsey_shelter_total_people",
            "Ramsey County emergency shelter population",
            "#1d4ed8",
            "Ramsey County shelter census — Minnesota only, not in the BugOut Index",
            month_axis=True,
        ),
        "ramsey_reused_from": ramsey.get("reused_from"),
        "ramsey_dataset_id": ramsey.get("dataset_id") or RAMSEY_SHELTER_DATASET_ID,
        "nashville_tiles": nashville_tiles,
        "austin_tiles": austin_tiles,
        "denver_tiles": denver_tiles,
        "region_reused_from": region.get("reused_from"),
        "nashville_chart": _headcount_chart_svg(
            region,
            "nashville_hmis_people",
            "Nashville–Davidson people experiencing homelessness",
            "#9a3412",
            "Nashville HMIS — Nashville–Davidson only, not in the BugOut Index",
            month_axis=True,
        ),
        "sf_tiles": sf_tiles,
        "sf_chart": _headcount_chart_svg(
            sf_shelter,
            "sf_shelter_occupancy_rate",
            "SF year-round shelter occupancy rate",
            "#6d28d9",
            "San Francisco shelter occupancy — San Francisco only, not in the BugOut Index",
            y_digits=1,
            y_unit="%",
            month_axis=True,
        ),
        "sf_reused_from": sf_shelter.get("reused_from"),
        "sf_dataset_id": sf_shelter.get("dataset_id") or SF_SHELTER_DATASET_ID,
        "pew_tiles": pew_tiles,
        "pew_chart": _pew_chart_svg(pew),
        "pew_reused_from": pew.get("reused_from"),
        "gallup_tiles": gallup_tiles,
        "gallup_chart": _gallup_chart_svg(gallup),
        "gallup_reused_from": gallup.get("reused_from"),
        "history_count": len(boi_history),
        "week_note": build_week_note(snapshot),
    }

    (DOCS / "index.html").write_text(env.get_template("index.html.j2").render(**ctx))
    (DOCS / "methodology.html").write_text(env.get_template("methodology.html.j2").render(**ctx))
    (DOCS / "history.html").write_text(env.get_template("history.html.j2").render(
        boi_history=boi_history, markets_history=markets_history, pulse_history=pulse_history,
        labor_history=labor_history, labor_labels=LABOR_SHADOW_LABELS,
        food_history=food_history, food_labels=FOOD_SHADOW_LABELS,
        nyc_history=nyc_history, nyc_labels=NYC_DHS_SHADOW_LABELS,
        ramsey_history=snapshot.get("history", {}).get("ramsey_shelter_shadow", []) or [],
        ramsey_labels=RAMSEY_SHELTER_SHADOW_LABELS,
        region_history=snapshot.get("history", {}).get("shelter_region_shadow", []) or [],
        region_labels=SHELTER_REGION_SHADOW_LABELS,
        sf_history=snapshot.get("history", {}).get("sf_shelter_shadow", []) or [],
        sf_labels=SF_SHELTER_SHADOW_LABELS,
        pew_history=pew_history, pew_labels=PEW_TRUST_SHADOW_LABELS,
        gallup_history=gallup_history, gallup_labels=GALLUP_CONFIDENCE_SHADOW_LABELS,
        metric_labels=METRIC_LABELS, pulse_labels=PULSE_LABELS, snapshot=snapshot,
    ))

    # Revisions page (PAYEMS vintages + UNRATE benchmark comparison).
    revisions = snapshot.get("revisions") or {}
    rev_ctx = _build_revisions_context(revisions)
    rev_ctx["snapshot"] = snapshot
    (DOCS / "revisions.html").write_text(env.get_template("revisions.html.j2").render(**rev_ctx))


def _build_revisions_context(revisions: Dict[str, Any]) -> Dict[str, Any]:
    """Shape revision data for the revisions template + render its charts."""
    payems_rows = revisions.get("payems") or []
    unrate = revisions.get("unrate") or {}
    unrate_rows = unrate.get("rows") or []

    # PAYEMS chart: three lines on the rolling 24-month window.
    payems_x = [r["observation_date"][:7] for r in payems_rows]  # YYYY-MM
    payems_chart = multiline_chart_svg(
        series=[
            {"label": "Initial release", "color": "#2563eb",
             "values": [r.get("vintage_initial") for r in payems_rows]},
            {"label": "+1 month revision", "color": "#d97706",
             "values": [r.get("vintage_first") for r in payems_rows]},
            {"label": "+2 month revision", "color": "#059669",
             "values": [r.get("vintage_second") for r in payems_rows]},
        ],
        x_labels=payems_x,
        title="Total nonfarm payrolls (PAYEMS), thousands of persons",
        y_unit="",
        y_digits=0,
    ) if payems_rows else multiline_chart_svg([], [])

    # UNRATE chart: current vs pre-benchmark snapshot.
    unrate_x = [r["observation_date"][:7] for r in unrate_rows]
    unrate_chart = multiline_chart_svg(
        series=[
            {"label": "Current vintage", "color": "#2563eb",
             "values": [r.get("value_current") for r in unrate_rows]},
            {"label": "Pre-benchmark vintage", "color": "#d97706",
             "values": [r.get("value_pre_benchmark") for r in unrate_rows]},
        ],
        x_labels=unrate_x,
        title="Unemployment rate (UNRATE), percent — current vs pre-benchmark vintage",
        y_unit="%",
    ) if unrate_rows else multiline_chart_svg([], [])

    # Tabular detail: only show PAYEMS rows that actually have at least one vintage.
    payems_table = [
        r for r in payems_rows
        if any(r.get(k) is not None for k in ("vintage_initial", "vintage_first", "vintage_second"))
    ]

    # Quick callout figure: most recent PAYEMS row with all three vintages.
    callout = None
    for r in reversed(payems_rows):
        if (r.get("vintage_initial") is not None and r.get("vintage_first") is not None
                and r.get("vintage_second") is not None):
            d_first = r["vintage_first"] - r["vintage_initial"]
            d_second = r["vintage_second"] - r["vintage_initial"]
            callout = {
                "observation_date": r["observation_date"],
                "initial": r["vintage_initial"],
                "first": r["vintage_first"],
                "second": r["vintage_second"],
                "delta_first": d_first,
                "delta_second": d_second,
            }
            break

    return {
        "revisions_status": revisions.get("status"),
        "payems_chart": payems_chart,
        "unrate_chart": unrate_chart,
        "payems_rows": list(reversed(payems_table)),  # newest first in the table
        "unrate_meta": {
            "benchmark_release_date": unrate.get("benchmark_release_date"),
            "pre_benchmark_snapshot_date": unrate.get("pre_benchmark_snapshot_date"),
        },
        "unrate_rows": list(reversed(unrate_rows)),
        "callout": callout,
    }


def _load_snapshot() -> dict:
    path = REPO_ROOT / "docs" / "data" / "latest.json"
    return json.loads(path.read_text())


if __name__ == "__main__":
    render_site(_load_snapshot())
    print("rendered.")
