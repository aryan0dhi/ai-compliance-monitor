"""External ledger anchor: the verified head kept outside the database (REQ-06, D-27).

The scenarios here are the ones the in-database comparison can't catch, because whoever rewrites
the chain can rewrite the `ledger_check` rows too.
"""

from datetime import timedelta

import pytest

from app.modules.ledger.anchor import Anchor, FileAnchorStore
from app.modules.ledger.checks import run_ledger_check
from app.modules.ledger.models import HeadCheck
from app.modules.notifications.models import NotificationType
from tests.conftest import T0
from tests.fakes import ChainLedger, FixedClock

DAY = timedelta(days=1)
MAX_DELAY = timedelta(minutes=15)


@pytest.fixture
def clock():
    return FixedClock(T0)


@pytest.fixture
def store(tmp_path):
    return FileAnchorStore(tmp_path / "anchor" / "ledger-head.json")


def append(uow, clock, payloads):
    chain = ChainLedger(uow.ledger, clock)
    for p in payloads:
        chain.append(None, entry_type="VIEW", actor_id=None, payload=p)


def check(uow, clock, store):
    return run_ledger_check(
        uow, clock=clock, interval=DAY, max_delay=MAX_DELAY, force=True, anchor_store=store
    )


def alerts(uow):
    return [
        n
        for n in uow.notifications.rows.values()
        if n.notification_type == NotificationType.LEDGER_ALERT
    ]


def rewrite_everything(uow, clock, payloads):
    """What someone with database access (and nothing else) can do: replace the whole chain
    with a consistent one and delete the check history that recorded the old head."""
    uow.ledger.entries.clear()
    uow.ledger_checks.rows.clear()
    append(uow, clock, payloads)


class TestFileAnchorStore:
    def test_round_trip(self, store):
        assert store.read() is None
        anchor = Anchor(head_seq=7, head_hash="ab" * 32, checked_at=T0)
        store.write(anchor)
        assert store.read() == anchor

    def test_write_replaces_atomically_and_leaves_no_temp_files(self, store):
        store.write(Anchor(head_seq=1, head_hash="00" * 32, checked_at=T0))
        store.write(Anchor(head_seq=2, head_hash="11" * 32, checked_at=T0))
        assert store.read().head_seq == 2
        assert [p.name for p in store.path.parent.iterdir()] == ["ledger-head.json"]

    def test_clear(self, store):
        store.write(Anchor(head_seq=1, head_hash="00" * 32, checked_at=T0))
        store.clear()
        assert store.read() is None
        store.clear()  # idempotent


class TestExternalAnchor:
    def test_a_passing_check_writes_the_anchor(self, uow, clock, store):
        append(uow, clock, [{"n": i} for i in range(3)])
        result = check(uow, clock, store)
        assert result.check.valid
        anchor = store.read()
        assert (anchor.head_seq, anchor.head_hash) == (3, uow.ledger.entries[-1].entry_hash)
        assert anchor.checked_at == T0

    def test_a_full_consistent_rewrite_is_caught(self, uow, clock, store):
        """Without the external anchor this passes: the rewritten chain verifies and there is
        no earlier check left to compare with (NO_ANCHOR)."""
        append(uow, clock, [{"n": i} for i in range(5)])
        check(uow, clock, store)
        rewrite_everything(uow, clock, [{"n": i, "edited": True} for i in range(5)])

        without = run_ledger_check(
            uow, clock=clock, interval=DAY, max_delay=MAX_DELAY, force=True
        ).check
        assert without.valid and without.head_check == HeadCheck.NO_ANCHOR

        uow.ledger_checks.rows.clear()
        with_anchor = check(uow, clock, store)
        stored = with_anchor.check
        assert not stored.valid
        assert stored.head_check == HeadCheck.MISMATCH
        assert "external anchor" in stored.problem
        assert with_anchor.alert_queued and len(alerts(uow)) == 1
        assert alerts(uow)[0].payload["external_anchor"]["seq"] == 5

    def test_truncation_with_check_history_deleted_is_caught(self, uow, clock, store):
        append(uow, clock, [{"n": i} for i in range(5)])
        check(uow, clock, store)
        del uow.ledger.entries[3:]
        uow.ledger_checks.rows.clear()
        stored = check(uow, clock, store).check
        assert not stored.valid
        assert "the chain now ends at 3" in stored.problem

    def test_a_failing_check_does_not_move_the_anchor(self, uow, clock, store):
        append(uow, clock, [{"n": i} for i in range(4)])
        check(uow, clock, store)
        before = store.read()
        del uow.ledger.entries[2:]
        check(uow, clock, store)
        assert store.read() == before

    def test_growth_after_the_anchor_matches(self, uow, clock, store):
        append(uow, clock, [{"n": i} for i in range(2)])
        check(uow, clock, store)
        uow.ledger_checks.rows.clear()  # no database anchor: only the external one remains
        append(uow, clock, [{"n": 2}])
        stored = check(uow, clock, store).check
        assert stored.valid and stored.head_check == HeadCheck.MATCH
        assert store.read().head_seq == 3

    def test_an_unreadable_anchor_file_fails_the_check(self, uow, clock, store):
        """Corrupting the file must not quietly switch the comparison off."""
        append(uow, clock, [{"n": 0}])
        store.path.parent.mkdir(parents=True)
        store.path.write_text("not json")
        stored = check(uow, clock, store).check
        assert not stored.valid
        assert "unreadable" in stored.problem

    def test_without_a_store_behaviour_is_unchanged(self, uow, clock):
        append(uow, clock, [{"n": 0}])
        stored = run_ledger_check(
            uow, clock=clock, interval=DAY, max_delay=MAX_DELAY, force=True
        ).check
        assert stored.valid and stored.head_check == HeadCheck.NO_ANCHOR
