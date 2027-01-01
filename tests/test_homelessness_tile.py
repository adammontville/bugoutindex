# BugOutIndex
# Copyright (C) 2025 Adam Montville
# Dual-licensed under AGPL-3.0 and a commercial license.
"""Homelessness tile link and annual age label are display-only."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from runtime.data.fetch.annual_inputs import AnnualInputError, load_annual_row
from runtime.data.fetch.fetch_homelessness_rate import fetch as fetch_homelessness
from runtime.data.fetch.fetch_trust_in_government import fetch as fetch_trust
from runtime.publish.render import HUD_AHAR_FALLBACK_URL, render_site
from runtime.publish.week_note import describe_core_age
from tests.snapshot_checks import assert_live_snapshot_matches_formula

ROOT = Path(__file__).resolve().parents[1]
LATEST = ROOT / "docs" / "data" / "latest.json"
AHAR_2024 = "https://www.huduser.gov/portal/sites/default/files/pdf/2024-AHAR-Part-1.pdf"
AHAR_2025 = "https://www.huduser.gov/portal/sites/default/files/pdf/2025-AHAR-Part-1.pdf"


def _snapshot() -> dict:
    return json.loads(LATEST.read_text())


def _render(snapshot: dict, tmp_path, monkeypatch) -> str:
    import runtime.publish.render as render

    monkeypatch.setattr(render, "DOCS", tmp_path)
    render_site(snapshot)
    return (tmp_path / "index.html").read_text(encoding="utf-8")


def test_checklist_and_snapshot_point_at_the_2025_ahar():
    row = load_annual_row("homelessness_rate")
    snapshot = _snapshot()
    provenance = snapshot["metrics"]["homelessness_rate"]["provenance"]
    assert row["source_url"] == AHAR_2025
    assert provenance["source_url"] == row["source_url"]
    assert snapshot["metrics"]["homelessness_rate"]["raw"] == 0.22
    assert fetch_homelessness()["data"]["homelessness_rate"] == 0.22
    assert_live_snapshot_matches_formula(snapshot)


def test_render_uses_snapshot_hud_url(tmp_path, monkeypatch):
    snapshot = _snapshot()
    html = _render(snapshot, tmp_path, monkeypatch)
    methodology = (tmp_path / "methodology.html").read_text(encoding="utf-8")
    assert AHAR_2025 in html
    assert AHAR_2025 in methodology
    assert AHAR_2024 not in html
    assert AHAR_2024 not in methodology
    assert "0.22 % of pop." in html
    assert f"BugOut Index — {snapshot['bugout_index']}" in html
    assert snapshot["bugout_index"] == json.loads(LATEST.read_text())["bugout_index"]


def test_render_falls_back_to_annual_csv_when_snapshot_url_is_missing(tmp_path, monkeypatch):
    snapshot = copy.deepcopy(_snapshot())
    provenance = snapshot["metrics"]["homelessness_rate"]["provenance"]
    provenance.pop("source_url", None)
    html = _render(snapshot, tmp_path, monkeypatch)
    assert load_annual_row("homelessness_rate")["source_url"] in html
    assert AHAR_2024 not in html


def test_render_falls_back_to_hud_landing_page_when_urls_are_missing(tmp_path, monkeypatch):
    import runtime.publish.render as render

    snapshot = copy.deepcopy(_snapshot())
    snapshot["metrics"]["homelessness_rate"]["provenance"].pop("source_url", None)

    def missing(metric, path=None):
        raise AnnualInputError("annual inputs table is missing")

    monkeypatch.setattr(render, "load_annual_row", missing)
    html = _render(snapshot, tmp_path, monkeypatch)
    assert HUD_AHAR_FALLBACK_URL in html
    assert AHAR_2024 not in html
    assert AHAR_2025 not in html


def test_annual_tile_labels_lead_with_report_and_period():
    publication = _snapshot()["publication_date"]
    homelessness = describe_core_age(
        "homelessness_rate",
        {"provenance": fetch_homelessness()["provenance"]},
        publication,
    )
    trust = describe_core_age(
        "trust_in_government",
        {
            "source_fetched_at": fetch_trust()["fetched_at"],
            "provenance": fetch_trust()["provenance"],
        },
        publication,
    )
    assert homelessness["text"] == "2025 HUD AHAR (January 2025 count)"
    assert "days since" not in homelessness["text"]
    assert trust["text"] == "2026 Edelman Trust Barometer US Government"
    assert "days since" not in trust["text"]


def test_rendered_tiles_show_annual_report_labels(tmp_path, monkeypatch):
    snapshot = _snapshot()
    html = _render(snapshot, tmp_path, monkeypatch)
    assert '<div class="age">2025 HUD AHAR (January 2025 count)</div>' in html
    assert '<div class="age">2026 Edelman Trust Barometer US Government</div>' in html
    assert "days since 2025-01-01" not in html
    assert "days since 2026-01-01" not in html
    assert "annual, last set 2026" not in html


def test_committed_site_uses_the_2025_ahar_link_and_annual_label():
    index = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    methodology = (ROOT / "docs" / "methodology.html").read_text(encoding="utf-8")
    latest = _snapshot()
    assert AHAR_2025 in index
    assert AHAR_2025 in methodology
    assert AHAR_2024 not in index
    assert AHAR_2024 not in methodology
    assert "2025 HUD AHAR (January 2025 count)" in index
    assert "0.22 % of pop." in index
    assert f"BugOut Index — {latest['bugout_index']}" in index
    assert latest["metrics"]["homelessness_rate"]["raw"] == 0.22
