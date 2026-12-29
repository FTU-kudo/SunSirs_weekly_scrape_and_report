import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

FIXTURES = REPO_ROOT / "tests" / "fixtures"


@pytest.fixture()
def daily_html() -> str:
    return (FIXTURES / "daily_2026-12-25.html").read_text(encoding="utf-8")
