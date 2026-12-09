from app.audit import record_audit
from app.chain import GENESIS, ChainReport, verify_chain
from app.models import AuditEvent


def _three(db, tenant):
    for i in range(3):
        record_audit(db, tenant_id=tenant.tenant_id, actor="system", actor_kind="system", action=f"test.{i}",
                     subject_type="test", subject_id=str(i), details={"i": i})
    db.commit()


def test_audit_events_chain_and_verify(db, tenant):
    _three(db, tenant)
    events = {e.prev_hash: e for e in db.query(AuditEvent).all()}
    first = events[GENESIS]
    second = events[first.row_hash]
    assert events[second.row_hash].prev_hash == second.row_hash
    assert verify_chain(db, tenant_id=tenant.tenant_id, chain="audit") == ChainReport(ok=True, length=3, broken_at_id=None)


def test_tampering_is_detected(db, tenant):
    _three(db, tenant)
    events = {e.prev_hash: e for e in db.query(AuditEvent).all()}
    second = events[events[GENESIS].row_hash]
    second.details_json = '{"i": 99}'
    db.commit()
    report = verify_chain(db, tenant_id=tenant.tenant_id, chain="audit")
    assert report.ok is False and report.broken_at_id == second.id


def test_chains_are_per_tenant(db, tenant):
    _three(db, tenant)
    assert verify_chain(db, tenant_id="other", chain="audit").length == 0
