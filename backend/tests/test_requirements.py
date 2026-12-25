"""What Vercel installs has to match what these tests ran against."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name", ["requirements.txt", "api/requirements.txt", "backend/requirements.txt"])
def test_sqlalchemy_stays_below_2_1(name):
    """2.1 reads postgresql:// as the psycopg 3 driver, which is not installed: the API will not start."""
    lines = [line.strip() for line in (ROOT / name).read_text().splitlines()]
    assert "sqlalchemy>=2.0.0,<2.1" in lines
