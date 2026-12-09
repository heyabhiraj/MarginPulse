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
