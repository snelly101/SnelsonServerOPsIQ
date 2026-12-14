"""A category collected once a day at a set time, rounds that follow each other, and the "last ran" note."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.crypto import encrypt_secrets
from app.core.db import session_scope, utcnow
from app.engines import bootstrap
from app.models import CollectionRun, CollectionSchedule, IntegrationInstance
from app.worker.scheduler import dispatch_due_collections, next_daily
from tests.helpers import login


def _trend() -> tuple[uuid.UUID, uuid.UUID]:
    with session_scope() as s:
        inst = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={"region": "eu"},
                                   secrets_encrypted=encrypt_secrets({"api_key": "test-key"}))
        s.add(inst)
        s.flush()
        bootstrap.sync_schedules(s, inst)
        sched = s.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == inst.id,
                                                           CollectionSchedule.category == "component_versions")).scalar_one()
        # every other category is not what is under test
        for other in s.execute(select(CollectionSchedule).where(CollectionSchedule.id != sched.id)).scalars():
            other.enabled = False
        return inst.id, sched.id


def test_ten_o_clock_is_ten_o_clock_local_time_in_winter_and_in_summer():
    assert next_daily("10:00", datetime(2026, 12, 14, 8, 0, tzinfo=UTC)) == datetime(2026, 12, 14, 10, 0, tzinfo=UTC)   # GMT
    assert next_daily("10:00", datetime(2026, 12, 14, 10, 0, tzinfo=UTC)) == datetime(2026, 12, 15, 10, 0, tzinfo=UTC)  # not twice
    assert next_daily("10:00", datetime(2026, 7, 1, 6, 0, tzinfo=UTC)) == datetime(2026, 7, 1, 9, 0, tzinfo=UTC)        # BST
    assert next_daily("07:30", datetime(2026, 12, 14, 8, 0, tzinfo=UTC)) == datetime(2026, 12, 15, 7, 30, tzinfo=UTC)


def test_trend_component_versions_are_collected_once_a_day_at_ten():
    iid, sid = _trend()
    sent: list[tuple[str, str]] = []
    send = lambda i, c, f: sent.append((i, c))  # noqa: E731
    with session_scope() as s:
        sched = s.get(CollectionSchedule, sid)
        # a new integration is read once straight away; from then on at 10:00
        assert (sched.daily_at, sched.interval_minutes) == ("10:00", 1440) and sched.next_run_at is not None
    monday_9 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    dispatch_due_collections(utcnow(), send)
    assert sent == [(str(iid), "component_versions")]
    with session_scope() as s:
        s.get(CollectionSchedule, sid).next_run_at = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    sent.clear()
    for minutes in (0, 30, 59):  # not before ten
        dispatch_due_collections(monday_9 + timedelta(minutes=minutes), send)
    assert sent == []
    dispatch_due_collections(monday_9 + timedelta(minutes=60, seconds=20), send)
    dispatch_due_collections(monday_9 + timedelta(minutes=61), send)   # and only once
    dispatch_due_collections(monday_9 + timedelta(hours=9), send)      # ...that day
    assert sent == [(str(iid), "component_versions")]
    with session_scope() as s:
        assert s.get(CollectionSchedule, sid).next_run_at == datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
    # a schedule that has just been given a time of day (the upgrade, or an administrator) waits for it
    with session_scope() as s:
        s.get(CollectionSchedule, sid).next_run_at = None
    sent.clear()
    dispatch_due_collections(datetime(2026, 12, 14, 15, 0, tzinfo=UTC), send)
    assert sent == []
    with session_scope() as s:
        assert s.get(CollectionSchedule, sid).next_run_at == datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def test_an_administrator_can_set_change_and_clear_the_time_of_day(client):
    login(client)
    _iid, sid = _trend()
    r = client.patch(f"/api/schedules/{sid}", json={"daily_at": "07:30"})
    assert r.status_code == 200 and (r.json()["daily_at"], r.json()["interval_minutes"], r.json()["next_run_at"]) == ("07:30", 1440, None)
    assert client.patch(f"/api/schedules/{sid}", json={"interval_minutes": 60}).status_code == 400  # one or the other
    for bad in ("25:00", "10am", "9:5"):
        assert client.patch(f"/api/schedules/{sid}", json={"daily_at": bad}).status_code == 422
    r = client.patch(f"/api/schedules/{sid}", json={"daily_at": ""})  # back to an interval, starting now
    assert r.status_code == 200 and r.json()["daily_at"] is None and r.json()["next_run_at"] is not None
    assert client.patch(f"/api/schedules/{sid}", json={"interval_minutes": 360}).status_code == 200
    login(client, role="viewer")
    assert client.patch(f"/api/schedules/{sid}", json={"daily_at": "10:00"}).status_code == 403


def test_rounds_follow_each_other_until_the_pass_is_done(monkeypatch):
    """One round of a category read in parts does not reach everything: the worker runs the next at once."""
    from app.engines import collection
    from app.worker import tasks
    outcomes = [collection.RunOutcome(uuid.uuid4(), "success", more=True), collection.RunOutcome(uuid.uuid4(), "partial", more=True),
                collection.RunOutcome(uuid.uuid4(), "success", more=False)]
    queued: list[dict] = []
    monkeypatch.setattr(collection, "run_collection", lambda *a, **kw: outcomes.pop(0))
    monkeypatch.setattr(tasks.collect, "apply_async", lambda args=None, kwargs=None, **_: queued.append({"args": args, **kwargs}))
    iid = str(uuid.uuid4())
    assert tasks.collect.run(iid, "component_versions", trigger="manual")["more"] is True
    assert queued == [{"args": [iid, "component_versions"], "trigger": "manual", "round_no": 2}]
    assert tasks.collect.run(iid, "component_versions", trigger="manual", round_no=2)["more"] is True
    assert queued[-1]["round_no"] == 3
    assert tasks.collect.run(iid, "component_versions", trigger="manual", round_no=3)["more"] is False
    assert len(queued) == 2  # the pass is done: nothing more is queued
    # ...and a pass that never finishes is stopped, not chased for ever
    monkeypatch.setattr(collection, "run_collection", lambda *a, **kw: collection.RunOutcome(uuid.uuid4(), "success", more=True))
    tasks.collect.run(iid, "component_versions", round_no=tasks.MAX_ROUNDS)
    assert len(queued) == 2


def test_the_last_ran_note_says_when_it_last_ran_whether_it_is_running_and_when_it_is_next_due(client):
    login(client)
    iid, sid = _trend()
    url = f"/api/integrations/{iid}/collection-status"
    st = client.get(url, params={"category": "component_versions"}).json()
    assert (st["label"], st["daily_at"], st["timezone"], st["running"], st["last_success_at"], st["last_run"]) == \
        ("Component versions", "10:00", "Europe/London", False, None, None)
    ten = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    with session_scope() as s:
        s.add(CollectionRun(instance_id=iid, category="component_versions", status="success", trigger="schedule",
                            started_at=ten, finished_at=ten + timedelta(minutes=3)))
        s.add(CollectionRun(instance_id=iid, category="component_versions", status="failed", trigger="manual", error_class="timeout",
                            error_message="took too long", started_at=ten + timedelta(hours=2), finished_at=ten + timedelta(hours=2, minutes=5)))
        s.add(CollectionRun(instance_id=iid, category="component_versions", status="running", trigger="manual", started_at=ten + timedelta(hours=3)))
        s.add(CollectionRun(instance_id=iid, category="endpoints", status="success", started_at=ten + timedelta(hours=4), finished_at=ten + timedelta(hours=4)))
        sched = s.get(CollectionSchedule, sid)
        sched.cursor = {"pass_open": True}
        sched.next_run_at = ten + timedelta(days=1)
    st = client.get(url, params={"category": "component_versions"}).json()
    assert st["last_success_at"].startswith("2026-12-14T10:03") and st["running"] is True and st["more_rounds_due"] is True
    assert (st["last_run"]["status"], st["last_run"]["trigger"], st["last_run"]["error_message"]) == ("failed", "manual", "took too long")
    assert st["next_run_at"].startswith("2026-12-15T10:00") and st["enabled"] is True
    assert client.get(url, params={"category": "nonsense"}).status_code == 404
    login(client, role="viewer")  # anyone who can read the screen can read the note
    assert client.get(url, params={"category": "component_versions"}).status_code == 200
