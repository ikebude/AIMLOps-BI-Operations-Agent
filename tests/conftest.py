"""Shared test set-up."""

import pytest

from src.bi_agent import ratelimit


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Every test starts with empty request counters, so tests don't throttle each other."""
    ratelimit.reset_all()
    yield
    ratelimit.reset_all()
