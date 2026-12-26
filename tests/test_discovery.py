"""Synthetic IDs only. No provider, external side effects or private fixtures."""

from unittest.mock import Mock, call

import pytest
from pydantic import ValidationError

from src.holostark.collaboration import Execution
from src.holostark.discovery import (
    MatchQueue,
    Outcome,
    PagedSearch,
    ReviewSelection,
    SearchPage,
)


def test_query_fairness_deduplication_and_repeated_pages():
    pages = {
        ("first", 0): SearchPage((1, 2, 3), True),
        ("second", 0): SearchPage((4, 2), False),
        ("first", 1): SearchPage((5, 6), True),
        ("first", 2): SearchPage((6, 5), True),
    }
    source = Mock()
    source.page.side_effect = lambda q, i: pages[q, i]
    result = PagedSearch(5, 20).collect(source, ["first", "first", "second"])
    assert result.ids == (1, 4, 2, 3, 5, 6)
    assert result.pages == 4 and result.duplicates == 3
    assert source.page.call_count == 4


def test_depth_and_result_budget():
    source = Mock()
    source.page.side_effect = [SearchPage((), True), SearchPage((1, 2), True)]
    assert PagedSearch(2, 5).collect(source, ["one"]).ids == (1, 2)
    source.page.side_effect = [SearchPage((3, 4), True)]
    assert PagedSearch(5, 1).collect(source, ["one"]).ids == (3,)
    with pytest.raises(ValueError):
        PagedSearch(True, 5)


def test_overlapping_exclusions_and_unreviewed_overflow():
    selected = ReviewSelection.select([1, 2, 2, 3, 4], {1}, {1, 2}, 1)
    assert selected == ReviewSelection((3,), 1, 1, 1)
    assert ReviewSelection.select([1, 2, 3, 4], {1}, {2, 3}, 1).ids == (4,)


def test_resume_queue_without_resubmitting_previous_results(tmp_path):
    path = tmp_path / "queue.json"
    queue = MatchQueue(path)
    queue.update([1, 2, 2, 3, 4, 5, 6], discard=[1])
    send = Mock(side_effect=[Outcome.SKIP, Outcome.CONFIRMED, Outcome.CONFIRMED])
    assert queue.dispatch([2, 3, 4, 5], send, limit=2) == 2
    assert send.call_args_list == [call(2), call(3), call(4)]
    resumed = MatchQueue(path)
    resumed.update([5, 7])
    assert resumed.select(8) == [5, 6, 7]
    check = Mock(return_value=Outcome.HOLD)
    assert resumed.dispatch([6, 7], check, limit=3) == 0
    check.assert_called_once_with(6)
    assert MatchQueue(path).select(8) == [5, 6, 7]


def test_unrecognized_result_and_corruption_fail_closed(tmp_path):
    path = tmp_path / "queue.json"
    queue = MatchQueue(path)
    queue.update([1, 2])
    with pytest.raises(ValueError):
        queue.dispatch([1, 2], lambda _: None, 2)
    assert MatchQueue(path).select(2) == [1, 2]
    path.write_text("[true]")
    with pytest.raises(ValueError):
        MatchQueue(path)


def test_execution_counts_are_optional_and_strict():
    base = {"run": "demo", "agent": "worker", "mode": "live", "state": "done", "started_ms": 1, "updated_ms": 2}
    assert Execution(**base).discovery is None
    assert Execution(**base, discovery={"discovered": 0}).discovery.discovered == 0
    for extra in ({"pages": True}, {"queued": -1}, {"source": "private"}):
        with pytest.raises(ValidationError):
            Execution(**base, discovery={"discovered": 1, **extra})
