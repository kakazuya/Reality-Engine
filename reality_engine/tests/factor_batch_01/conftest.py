"""Skip the factor_batch_01 locked tests on machines without the batch data.

The tests read Stage A outputs under D:/RealityEngine/blueprints/factor_batch_01/
(docs/research/FACTOR_BATCH_01.md). Elsewhere (PC helper, CI, an empty
REALITY_DATA_ROOT run) they would fail on missing files, not on a real defect.
"""
from pathlib import Path

import pytest

BATCH_DIR = Path("D:/RealityEngine/blueprints/factor_batch_01")


def pytest_collection_modifyitems(config, items):
    if (BATCH_DIR / "pre_registration.json").exists():
        return
    skip = pytest.mark.skip(reason=f"factor_batch_01 data not on this machine ({BATCH_DIR})")
    for item in items:
        if "factor_batch_01" in str(item.fspath):
            item.add_marker(skip)
