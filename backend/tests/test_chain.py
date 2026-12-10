from datetime import datetime, timezone

from app.audit import record_audit
from app.chain import GENESIS, ChainReport, verify_chain
import pytest

from app.chain import append_link, call_payload
from app.models import AuditEvent, Call, ChainHead
from tests.factories import ts


def _three(db, tenant):
    for i in range(3):
        record_audit(db, tenant_id=tenant.tenant_id, actor="system", actor_kind="system", action=f"test.{i}",
                     subject_type="test", subject_id=str(i), details={"i": i})
    db.commit()


def test_audit_events_chain_and_verify(db, tenant):
    _three(db, tenant)
    events = db.query(AuditEvent).order_by(AuditEvent.id).all()
    assert events[0].prev_hash == GENESIS
    assert events[1].prev_hash == events[0].row_hash
    assert verify_chain(db, tenant_id=tenant.tenant_id, chain="audit") == ChainReport(ok=True, length=3, broken_at_id=None)


def test_tampering_is_detected(db, tenant):
    _three(db, tenant)
    second = db.query(AuditEvent).order_by(AuditEvent.id).all()[1]
    second.details_json = '{"i": 99}'; db.commit()
    report = verify_chain(db, tenant_id=tenant.tenant_id, chain="audit")
    assert report.ok is False and report.broken_at_id == second.id


def test_chains_are_per_tenant(db, tenant):
    _three(db, tenant)
    assert verify_chain(db, tenant_id="other", chain="audit").length == 0
    record_audit(db, tenant_id="other", actor="system", actor_kind="system", action="x",
                 subject_type="t", subject_id="1", details={})
    db.commit()
    other = db.query(AuditEvent).filter_by(tenant_id="other").one()
    assert other.prev_hash == GENESIS
    assert verify_chain(db, tenant_id="other", chain="audit") == ChainReport(ok=True, length=1, broken_at_id=None)
    assert verify_chain(db, tenant_id=tenant.tenant_id, chain="audit").length == 3


def test_deleting_a_middle_row_is_detected(db, tenant):
    _three(db, tenant)
    events = db.query(AuditEvent).order_by(AuditEvent.id).all()
    db.delete(events[1]); db.commit()
    report = verify_chain(db, tenant_id=tenant.tenant_id, chain="audit")
    assert report.ok is False and report.broken_at_id == events[2].id


def test_truncating_the_tail_is_detected(db, tenant):
    _three(db, tenant)
    db.delete(db.query(AuditEvent).order_by(AuditEvent.id.desc()).first()); db.commit()
    report = verify_chain(db, tenant_id=tenant.tenant_id, chain="audit")
    assert report.ok is False and report.broken_at_id is None and "2 of 3" in report.reason


def test_deleting_whole_chain_is_detected(db, tenant):
    _three(db, tenant)
    db.query(AuditEvent).delete(); db.commit()
    assert verify_chain(db, tenant_id=tenant.tenant_id, chain="audit").ok is False


def test_head_tracks_length_and_last_hash(db, tenant):
    _three(db, tenant)
    head = db.get(ChainHead, (tenant.tenant_id, "audit"))
    last = db.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert head.length == 3 and head.last_hash == last.row_hash


def test_unknown_chain_raises(db, tenant):
    with pytest.raises(ValueError):
        verify_chain(db, tenant_id=tenant.tenant_id, chain="nope")
    with pytest.raises(ValueError):
        append_link(db, tenant_id=tenant.tenant_id, chain="nope", payload={})


def test_calls_chain_round_trips_through_sqlite(db, tenant):
    customer = tenant.customers["bluefin"]
    for i in range(2):
        call = Call(tenant_id=tenant.tenant_id, end_customer_id=customer.id, call_id=f"c{i}",
                    started_at=datetime.fromtimestamp(ts("2026-12-10") + i * 60, timezone.utc),
                    duration_seconds=61, billable_minutes=2, cost_stt_micros=1, cost_llm_micros=2,
                    cost_tts_micros=3, cost_telephony_micros=4, cost_total_micros=10, payload_hash="h" * 64)
        call.prev_hash, call.row_hash = append_link(
            db, tenant_id=tenant.tenant_id, chain="calls", payload=call_payload(call))
        db.add(call)
    db.commit()
    db.expire_all()
    assert verify_chain(db, tenant_id=tenant.tenant_id, chain="calls") == ChainReport(ok=True, length=2, broken_at_id=None)


# --- R5 under concurrent writers (SQLite: with_for_update() is a no-op) ---------------------------------------

def _append(session_factory, name, tenant_id="aurva"):
    with session_factory() as s:
        record_audit(s, tenant_id=tenant_id, actor=name, actor_kind="system", action="race",
                     subject_type="test", subject_id=name, details={"who": name})
        s.commit()


@pytest.fixture()
def file_db(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.database import Base
    # A real file, as on stage: two connections, SQLite's own locking, a busy timeout longer than the barrier below.
    engine = create_engine(f"sqlite:///{tmp_path / 'chain.db'}", connect_args={"check_same_thread": False, "timeout": 15})
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)  # the app's session settings
    engine.dispose()


@pytest.mark.parametrize("existing_head", [True, False])
def test_two_concurrent_writers_never_fork_the_chain(file_db, monkeypatch, existing_head):
    import threading
    from app import chain
    if existing_head:
        _append(file_db, "seed")
    # Both writers are held right after reading the head (inside append_link, before hashing) until the other one
    # arrives too, or 1 s passes. Without a write lock taken before the read, both read the same head and fork.
    barrier = threading.Barrier(2, timeout=1)
    real_hash = chain._hash

    def held_hash(prev, payload):
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass  # the other writer is blocked on the write lock: expected once appends are serialized
        return real_hash(prev, payload)

    monkeypatch.setattr(chain, "_hash", held_hash)
    errors = []

    def writer(name):
        try:
            _append(file_db, name)
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    monkeypatch.setattr(chain, "_hash", real_hash)
    assert errors == []
    with file_db() as s:
        report = verify_chain(s, tenant_id="aurva", chain="audit")
        prevs = [e.prev_hash for e in s.query(AuditEvent).order_by(AuditEvent.id)]
    assert report == ChainReport(ok=True, length=3 if existing_head else 2, broken_at_id=None)
    assert len(set(prevs)) == len(prevs)  # no two events extend the same head


def test_a_long_lived_session_reads_the_current_head(file_db):
    # Sessions keep objects after commit (expire_on_commit=False): a writer that appended before must not reuse
    # its cached head after another session moved it (e.g. a webhook's audit between two commits of a request).
    with file_db() as first:
        record_audit(first, tenant_id="aurva", actor="first", actor_kind="system", action="one",
                     subject_type="test", subject_id="1", details={})
        first.commit()
        cached = first.get(ChainHead, ("aurva", "audit"))  # still in this session's identity map  # noqa: F841
        _append(file_db, "second")
        record_audit(first, tenant_id="aurva", actor="first", actor_kind="system", action="two",
                     subject_type="test", subject_id="2", details={})
        first.commit()
    with file_db() as s:
        assert verify_chain(s, tenant_id="aurva", chain="audit") == ChainReport(ok=True, length=3, broken_at_id=None)


def test_call_ingest_and_its_audit_both_extend_their_chains(file_db):
    from app.calls import ingest_calls
    from app.models import EndCustomer
    with file_db() as s:
        s.add(EndCustomer(tenant_id="aurva", external_ref="cc_x", name="X", country="US", plan_key="standard",
                          stripe_customer_id="cus_x", stripe_subscription_id="sub_x", period_start=0, period_end=1))
        s.commit()
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    record = {"call_id": "c1", "customer": "cc_x", "started_at": "2026-12-19T10:00:00Z", "duration_seconds": 90,
              "costs": {"stt": "0.01", "llm": "0.02", "tts": "0.01", "telephony": "0.01"}}
    with file_db() as s:
        ingest_calls(s, tenant_id="aurva", records=[record], now=now)
        s.commit()
    _append(file_db, "after-ingest")
    with file_db() as s:
        ingest_calls(s, tenant_id="aurva", records=[{**record, "call_id": "c2"}], now=now)
        s.commit()
        assert verify_chain(s, tenant_id="aurva", chain="calls").ok
        assert verify_chain(s, tenant_id="aurva", chain="audit").ok


def test_tampering_with_a_calls_total_cost_is_detected(db, tenant):
    # R1's cost basis sums cost_total_micros, so the total itself must be in the chained payload.
    customer = tenant.customers["bluefin"]
    for i in range(2):
        call = Call(tenant_id=tenant.tenant_id, end_customer_id=customer.id, call_id=f"t{i}",
                    started_at=datetime.fromtimestamp(ts("2026-12-10") + i * 60, timezone.utc),
                    duration_seconds=120, billable_minutes=2, cost_stt_micros=1, cost_llm_micros=2,
                    cost_tts_micros=3, cost_telephony_micros=4, cost_total_micros=10, payload_hash="h" * 64)
        call.prev_hash, call.row_hash = append_link(
            db, tenant_id=tenant.tenant_id, chain="calls", payload=call_payload(call))
        db.add(call)
    db.commit()
    first = db.query(Call).order_by(Call.id).first()
    first.cost_total_micros = 1  # a cheaper-looking call would loosen R1
    db.commit()
    report = verify_chain(db, tenant_id=tenant.tenant_id, chain="calls")
    assert report.ok is False and report.broken_at_id == first.id
