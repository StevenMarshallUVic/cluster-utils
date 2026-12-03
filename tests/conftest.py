from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def tests_root_dir():
    """Absolute path to the tests directory."""
    return Path(__file__).parent.resolve()

@pytest.fixture(scope="session")
def project_dir(tests_root_dir):
    """Absolute path to the root directory of the project."""
    return tests_root_dir.parent.resolve()
