from datetime import datetime, timezone
from uuid import uuid4

from app.models import Call, MeterBatch


def ts(date_str: str) -> int:
    """Unix seconds for 00:00 UTC of an ISO date string."""
    return int(datetime.fromisoformat(date_str).replace(tzinfo=timezone.utc).timestamp())


def add_calls(db, ec, *, minutes: int, cost_micros_per_min: int, calls: int = 10,
              started_at: datetime | None = None, batch_status: str | None = None,
              meter_timestamp: int | None = None) -> list[Call]:
    """Insert Call rows directly (no ingestion, no hash chain). Billable minutes sum to `minutes`."""
    started_at = started_at or datetime(2026, 12, 11, tzinfo=timezone.utc)
    n = max(1, min(calls, minutes))
    base, extra = divmod(minutes, n)
    rows: list[Call] = []
    for i in range(n):
        billable = base + (1 if i < extra else 0)
        total = billable * cost_micros_per_min
        stt, llm, tts = total * 25 // 100, total * 25 // 100, total * 20 // 100
        rows.append(Call(
            tenant_id=ec.tenant_id, end_customer_id=ec.id, call_id=f"call_{uuid4().hex[:16]}",
            started_at=started_at, duration_seconds=billable * 60, billable_minutes=billable,
            cost_stt_micros=stt, cost_llm_micros=llm, cost_tts_micros=tts,
            cost_telephony_micros=total - stt - llm - tts, cost_total_micros=total,
            payload_hash="0" * 64, prev_hash="0" * 64, row_hash="0" * 64,
        ))
    db.add_all(rows)
    if batch_status is not None:
        batch_id = str(uuid4())
        batch = MeterBatch(
            id=batch_id, identifier=f"mpb_{batch_id}", tenant_id=ec.tenant_id, end_customer_id=ec.id, stripe_customer_id=ec.stripe_customer_id,
            value=minutes, meter_timestamp=meter_timestamp if meter_timestamp is not None else ts("2026-12-10") + 3600,
            status=batch_status, attempts=0, next_attempt_at=0,
        )
        db.add(batch)
        db.flush()
        for row in rows:
            row.meter_batch_id = batch.id
    db.commit()
    return rows
