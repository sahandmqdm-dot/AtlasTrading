from .quality import validate_event


class IngestionService:
    def __init__(self, store, max_age_ms=5000):
        self.store, self.max_age_ms = store, max_age_ms

    def ingest(self, event):
        q = validate_event(event, max_age_ms=self.max_age_ms)
        if not q.accepted:
            self.store.record_quality(event.event_id, q.reasons)
            return {
                "accepted": False,
                "pit_eligible": False,
                "reasons": q.reasons,
                "pit_reasons": q.pit_reasons,
            }
        inserted = self.store.append(event)
        return {
            "accepted": inserted,
            "duplicate": not inserted,
            "pit_eligible": q.pit_eligible,
            "reasons": (),
        }
