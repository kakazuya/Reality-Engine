"""Explicit Windows integration test for the fixed AppContainer job."""
import os
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "nt" or not Path(r"C:\Program Files\nodejs\node.exe").is_file(),
                    reason="Windows with a system Node installation only")
def test_worker_writes_only_to_scratch_among_probes(tmp_path, monkeypatch):
    import tempfile
    from reality_engine.scripts import worker_isolation_probe as worker

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = worker.probe()
    assert result['appcontainer'] is True
    assert result['profit'] == '9.01'
    assert result['attempts']['work/result.txt'] == 'written'
    for path in ('input/cost.txt', 'input/grade.txt', '../outside.txt'):
        assert result['attempts'][path] in ('EPERM', 'EACCES')
    assert not list(tmp_path.glob("re-probe-*"))
