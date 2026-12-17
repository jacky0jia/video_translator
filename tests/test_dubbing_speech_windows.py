from types import SimpleNamespace as Group

import pytest
from app.services.dubbing_service import DubbingService as D


def groups():
    return [Group(start=10, end=12, segment_indices=(0,)),
            Group(start=18, end=20, segment_indices=(1,))]


def test_unused_gap_is_available_without_acceleration_or_compression():
    rows = groups()
    assert D._natural_timeline_fits(rows, [4, 2], 1, .32, 22, 0)
    assert D._required_natural_tempo(rows, [4, 2], 22, .32, 0) == 1
    assert D._dubbing_sync_issues(rows, [4, 2], 1, .32, 22, 0) == []
    assert D._compression_segment_indices(rows, [4, 2], 1, .32, 22, 0) == []
    positions, _, _ = D._natural_timeline_plan(rows, [4, 2], 1, .32, 0)
    assert positions == [(10, 14), (18, 20)]


@pytest.mark.parametrize("rows,durations,total", [
    (groups(), [10, 2], 30),
    (groups(), [1, 5], 22),
    ([Group(start=10, end=20), Group(start=11, end=13)], [3, 1], 30),
])
def test_deadlines_agree_in_fit_diagnostics_and_review(rows, durations, total):
    assert not D._natural_timeline_fits(rows, durations, 1, .32, total, 0)
    assert D._required_natural_tempo(rows, durations, total, .32, 0) > 1
    assert D._dubbing_sync_issues(rows, durations, 1, .32, total, 0)


def test_short_last_speech_and_near_empty_groups_keep_nominal_starts():
    rows = groups()
    assert D._natural_timeline_fits(rows, [.001, .01], 1, .32, 19, .6)
    positions, _, _ = D._natural_timeline_plan(rows, [.001, .01], 1, .32, .6)
    assert positions[1][0] == 17.4
    assert positions[1][1] == pytest.approx(17.41)


def test_existing_contiguous_schedule_keeps_bounded_lag_tolerance():
    rows = [Group(start=0, end=1), Group(start=1, end=2)]
    assert D._natural_timeline_fits(rows, [1, 2], 1, .32, 4, 0)
    assert D._dubbing_sync_issues(rows, [1, 2], 1, .32, 4, 0) == []
    assert D._required_natural_tempo(rows, [1, 2], 4, .32, 0) == 1


def test_backlog_zero_remaining_does_not_mean_zero_original_window():
    from app.services.dubbing_review import dubbing_review_record
    from app.services.dubbing_service import DubbingCompressionRequired
    rows = [Group(start=0, end=2, segment_indices=(0,)),
            Group(start=2.5, end=4, segment_indices=(1,))]
    issues = D._dubbing_sync_issues(rows, [10, 1], 1, .32, 6, 0)
    issue = issues[1]
    assert issue['available_seconds'] == 0
    assert issue['nominal_available_seconds'] == 3.5
    assert issue['delay_seconds'] == pytest.approx(7.82)
    saved = dubbing_review_record(DubbingCompressionRequired('late', [1], issues=issues), 'Chinese')
    assert saved['issues'][1]['nominal_available_seconds'] == 3.5
    assert saved['issues'][1]['delay_seconds'] == pytest.approx(7.82)


def test_late_start_alone_does_not_suggest_shortening_following_lines():
    rows = [Group(start=start, end=end, segment_indices=(i,))
            for i, (start,end) in enumerate([(0,5),(5,13),(13,21),(21,32)])]
    assert D._compression_segment_indices(rows, [18.32,9.19,8.64,10.70],1.6,.2,32,.6) == [0]
    assert D._dubbing_sync_issues(rows,[5.12,9.19,8.64,10.70],1.6,.2,32,.6) == []
