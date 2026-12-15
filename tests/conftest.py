"""Shared test environment: one AUTH_SECRET + canonical paths.

Two combined-suite isolation defects lived here:

1. Several test modules setdefault different AUTH_SECRET
   values at import time while flowsint_core.core.auth reads
   the secret once at its own import; whichever module
   imported first won and co-run suites then signed/verified
   with mismatched secrets.
2. The verify venv has an editable install pointing at the
   live ~/Github/flowsint checkout, so a test module that
   imported flowsint_enrichers before another module inserted
   this tree's src paths pinned the stale live-tree package
   (missing newer functions) for the whole session.

conftest loads before test modules, so pinning both here
makes combined runs deterministic. Tests needing an empty
secret still monkeypatch it per-test.
"""
import os
import sys
from pathlib import Path

os.environ["AUTH_SECRET"] = "test-secret-shared-suite"
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

_ROOT = Path(__file__).resolve().parents[1]
for _rel in (
    "flowsint-types/src",
    "flowsint-enrichers/src",
    "flowsint-api",
    "flowsint-core/src",
):
    _path = str(_ROOT / _rel)
    if _path in sys.path:
        sys.path.remove(_path)
    sys.path.insert(0, _path)
