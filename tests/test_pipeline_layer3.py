"""End-to-end: recorded payload -> normalised -> classified -> scored.

Drives all three layers from the fixtures, so a break in the seams between them
fails here even when each layer's own tests pass.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from conftest import FakeResponse, FakeSession
from scanner.classify import EventType, Tier, classify_all
from scanner.config import Config
from scanner.ingest import run_ingestion
from scanner.score import FundamentalsStore, ScoringWeights, rank, score_all, score_summary
from scanner.sources.bse import BSEAnnouncementSource
from scanner.sources.nse import NSEAnnouncementSource

DAY = date(2026, 7, 29)
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _bse(bse_pages):
    def handler(url, params):
        page = int((params or {}).get("pageno", 1))
        if page <= len(bse_pages):
            return FakeResponse(bse_pages[page - 1])
        return FakeResponse({"Table": [], "Table1": [{"ROWCNT": 6}]})

    return BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4)


def _nse(nse_rows):
    def handler(url, params):
        if "api/" in url:
            return FakeResponse(nse_rows)
        return FakeResponse(None, status_code=200, text="<html/>")

    return NSEAnnouncementSource(session=FakeSession(handler))


@pytest.fixture
def scored(bse_pages, nse_rows):
    config = Config.load()
    run = run_ingestion(config, DAY, DAY, sources=[_bse(bse_pages), _nse(nse_rows)])
    assert run.complete
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    weights = ScoringWeights.from_config(config.scoring)
    return score_all(classify_all(run.announcements), store, weights)


# -- the calibration case, all the way to a score ---------------------------


def test_calibration_case_scores_zero(scored):
    """Tier C reaches Layer 3 and comes out unranked, not merely low-scored."""
    reorgs = [s for s in scored if s.classification.is_wholly_owned_internal_reorg]
    assert len(reorgs) == 2
    for item in reorgs:
        assert item.score.value == 0.0
        assert item.score.abs_value == 0.0
        assert item.score.magnitude_basis is None


def test_calibration_case_is_absent_from_the_ranked_feed(scored):
    ranked = rank(scored)
    assert all(not s.classification.is_wholly_owned_internal_reorg for s in ranked)
    assert all(s.classification.tier is not Tier.C for s in ranked)


# -- the ranked feed --------------------------------------------------------


def test_ranked_feed_shape(scored):
    ranked = rank(scored)
    assert len(ranked) == 5  # 5 value events on the fixture day
    values = [s.score.abs_value for s in ranked]
    assert values == sorted(values, reverse=True)
    for item in ranked:
        assert -100.0 <= item.score.value <= 100.0
        assert 0.0 <= item.score.confidence <= 1.0


def test_big_reliance_order_is_correctly_scored_small(scored):
    """₹4,250 cr is 0.4% of Reliance's revenue -- a big number, not big news.

    This is the single clearest demonstration of why classification alone is
    not enough.
    """
    reliance = next(s for s in scored if s.announcement.nse_symbol == "RELIANCE")
    assert reliance.classification.event_type is EventType.ORDER_WIN
    assert reliance.score.magnitude_known is True
    assert 0 < reliance.score.value < 20
    assert "0.4% of annual revenue" in reliance.score.rationale


def test_cfo_resignation_scores_negative(scored):
    tatamotors = next(s for s in scored if s.announcement.nse_symbol == "TATAMOTORS")
    assert tatamotors.score.value < 0
    assert tatamotors.score.components["direction_evidence"] == "resignation"


def test_rating_upgrade_scores_positive(scored):
    sbi = next(s for s in scored if s.announcement.nse_symbol == "SBIN")
    assert sbi.score.value > 0
    assert sbi.score.magnitude_basis == "rating"
    assert "AA+ -> AAA" in sbi.score.rationale


def test_every_scored_row_has_a_rationale_with_numbers_or_a_reason(scored):
    """The brief forbids a bare number."""
    for item in scored:
        assert item.score.rationale.strip()
        assert not item.score.rationale.strip().replace("-", "").replace(".", "").isdigit()


def test_summary_reports_full_coverage_on_the_fixture_day(scored):
    summary = score_summary(scored)
    assert summary["total"] == 12
    assert summary["ranked"] == 5
    assert summary["zero_scored"] == 7
    assert summary["magnitude_unknown"] == 0
    assert summary["magnitude_unknown_rate"] == 0.0


def test_scoring_without_fundamentals_still_produces_a_feed(bse_pages, nse_rows):
    """No Screener export: the feed must still rank, flagged as unsized."""
    config = Config.load()
    run = run_ingestion(config, DAY, DAY, sources=[_bse(bse_pages), _nse(nse_rows)])
    scored = score_all(classify_all(run.announcements), store=None)

    ranked = rank(scored)
    assert ranked, "an empty fundamentals store must not empty the feed"

    summary = score_summary(scored)
    assert summary["magnitude_unknown"] > 0
    assert summary["magnitude_unknown_rate"] > 0
    # and the affected rows say so
    unsized = [s for s in scored if s.score.magnitude_basis and not s.score.magnitude_known]
    assert unsized
    for item in unsized:
        assert "magnitude unknown" in item.score.notes


def test_scoring_does_not_mutate_earlier_layers(bse_pages, nse_rows):
    config = Config.load()
    run = run_ingestion(config, DAY, DAY, sources=[_bse(bse_pages), _nse(nse_rows)])
    classified = classify_all(run.announcements)
    before = [(c.announcement.subcategory, c.classification.tier) for c in classified]
    score_all(classified, FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv"))
    after = [(c.announcement.subcategory, c.classification.tier) for c in classified]
    assert before == after
