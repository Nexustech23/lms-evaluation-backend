"""Shared test setup for the Reports tests.

The older Reports tests build tiny worlds (two or three students) to check the arithmetic. Since small groups are now
hidden, those worlds would come back blank, so for them the privacy thresholds are lowered to 1. The small-group rules
themselves are tested, with the real thresholds, in tests/test_reports_privacy.py (which does not use this fixture)."""
import pytest

from app.services import reports_overview, reports_privacy, reports_result_analysis


@pytest.fixture(autouse=True)
def small_thresholds(monkeypatch):
    for module in (reports_privacy, reports_overview, reports_result_analysis):
        monkeypatch.setattr(module, "SMALL_GROUP", 1, raising=False)
    for module in (reports_privacy, reports_result_analysis):
        monkeypatch.setattr(module, "LOW_NUMBER", 1, raising=False)
