from __future__ import annotations

from pathlib import Path

import pytest

from eve_esi.sde import SDE

FIXTURES = Path(__file__).parent / "fixtures" / "sde"


@pytest.fixture(scope="session")
def sde() -> SDE:
    return SDE.from_directory(FIXTURES, release="test")
