import os
from pathlib import Path
from venv import EnvBuilder

import pytest

from tests.e2e.test_container_environment import probe_consumer_module


def test_e2e_consumer_import_failure_reports_command_status_and_stderr(tmp_path: Path) -> None:
    consumer = tmp_path / "empty-consumer"
    EnvBuilder().create(consumer)
    python = consumer / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    with pytest.raises(AssertionError) as error:
        probe_consumer_module(python)

    message = str(error.value)
    assert str(python) in message
    assert "returncode: 1" in message
    assert "ModuleNotFoundError: No module named 'ritebook'" in message
