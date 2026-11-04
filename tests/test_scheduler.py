from datetime import date, datetime, timezone

from pressdigest.scheduler import is_due


def test_not_due_before_run_time(settings, database) -> None:
    # 06:00 UTC on 4 Nov is 06:00 in London (GMT); run time is 06:30.
    assert not is_due(settings, database, datetime(2026, 11, 4, 6, 0, tzinfo=timezone.utc))


def test_due_after_run_time_until_completed(settings, database) -> None:
    now = datetime(2026, 11, 4, 7, 0, tzinfo=timezone.utc)
    assert is_due(settings, database, now)
    run_id = database.start_run(date(2026, 11, 4), "scheduled")
    assert is_due(settings, database, now)  # still running, not completed
    database.finish_run(run_id, "completed")
    assert not is_due(settings, database, now)


def test_manual_run_does_not_replace_scheduled_run(settings, database) -> None:
    now = datetime(2026, 11, 4, 7, 0, tzinfo=timezone.utc)
    run_id = database.start_run(date(2026, 11, 4), "manual")
    database.finish_run(run_id, "completed")
    assert is_due(settings, database, now)


def test_uses_local_time_in_summer(settings, database) -> None:
    # 1 July: London is UTC+1, so 05:45 UTC is 06:45 local, after 06:30.
    assert is_due(settings, database, datetime(2026, 7, 1, 5, 45, tzinfo=timezone.utc))
