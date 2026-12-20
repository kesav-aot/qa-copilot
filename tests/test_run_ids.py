"""Run IDs must sort in the order the runs were made.

They used to end in a random suffix, so two runs in the same second listed in
a coin-flip order and "the most recent run" was wrong half the time.
"""

from qa_copilot.executor.runner import new_run_id
from qa_copilot.htmlreport import RUN_ID


def test_run_ids_made_in_a_burst_sort_in_the_order_they_were_made():
    ids = [new_run_id() for _ in range(500)]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_run_ids_keep_the_shape_existing_reports_use():
    assert RUN_ID.match(new_run_id())
