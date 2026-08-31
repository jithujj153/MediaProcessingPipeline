"""Property tests for the pure backoff function — no Redis involved."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from mediaq.queue.backoff import compute_backoff_seconds, max_possible_delay_seconds


@given(
    attempt=st.integers(min_value=1, max_value=20),
    base=st.floats(min_value=0.01, max_value=10, allow_nan=False),
    cap=st.floats(min_value=0.5, max_value=600, allow_nan=False),
)
def test_backoff_is_never_negative_and_never_exceeds_its_cap(attempt, base, cap):
    delay = compute_backoff_seconds(attempt, base, cap)
    assert delay >= 0
    assert delay <= max_possible_delay_seconds(attempt, base, cap)
    assert delay <= cap


@given(
    base=st.floats(min_value=0.01, max_value=10, allow_nan=False),
    cap=st.floats(min_value=0.5, max_value=600),
)
def test_max_possible_delay_grows_then_plateaus_at_cap(base, cap):
    bounds = [max_possible_delay_seconds(a, base, cap) for a in range(1, 40)]
    # Non-decreasing: each attempt's ceiling is never lower than the previous one's.
    assert all(b1 <= b2 for b1, b2 in zip(bounds, bounds[1:], strict=False))
    # Eventually plateaus at the cap (exponential growth outruns any cap quickly).
    assert bounds[-1] == cap


def test_attempt_below_one_is_treated_as_one():
    assert compute_backoff_seconds(0, base_seconds=2.0, cap_seconds=300.0) <= 2.0
    assert compute_backoff_seconds(-5, base_seconds=2.0, cap_seconds=300.0) <= 2.0


def test_jitter_produces_varied_values_not_a_constant():
    """Guards against accidentally implementing 'jitter' as a no-op —
    a real full-jitter draw should not return the same value every time."""
    values = {compute_backoff_seconds(5, base_seconds=2.0, cap_seconds=300.0) for _ in range(50)}
    assert len(values) > 10
