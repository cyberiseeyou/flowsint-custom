"""Reproduce subjects/sync + jobs errors with full tracebacks."""
import traceback
from uuid import UUID

from flowsint_core.core.postgre_db import SessionLocal
from flowsint_core.core.services import (
    create_enrichment_job_service,
    create_subject_service,
)

SKETCH = UUID("778d0072-80d9-44b1-bde3-421b7e9b9e73")
USER = UUID("f85af1c6-396b-42ed-aeeb-fcbaf0ffe9de")  # Mat's profile

db = SessionLocal()
try:
    print("--- sync_from_graph")
    try:
        n = create_subject_service(db).sync_from_graph(SKETCH, USER)
        print("synced:", n)
    except Exception:
        traceback.print_exc()
    print("--- list jobs")
    try:
        jobs = create_enrichment_job_service(db).list_for_sketch(SKETCH, USER)
        print("jobs:", [(str(j.id), j.status) for j in jobs])
    except Exception:
        traceback.print_exc()
finally:
    db.close()
