import pytest

from src.shared.types import pesos


@pytest.mark.parametrize(
    ("value", "text"),
    [(1234567, "$1.234.567"), (99.5, "$99,50"), (0, "$0"), (-1500, "-$1.500"), (0.004, "$0"), (1234.56, "$1.234,56")],
)
def test_pesos(value, text):
    assert pesos(value) == text
