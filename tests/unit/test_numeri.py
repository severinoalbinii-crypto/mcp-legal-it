"""Amounts in prose are written the Italian way, everywhere."""

import re
from decimal import Decimal
from pathlib import Path

import pytest

from src.lib._numeri import numero_it

SRC = Path(__file__).resolve().parents[2] / "plugin" / "server" / "src"


@pytest.mark.parametrize("valore, decimali, atteso", [
    (25000, 2, "25.000,00"),
    (1234567.891, 2, "1.234.567,89"),
    (0, 2, "0,00"),
    (-1500.5, 2, "-1.500,50"),
    (Decimal("999.99"), 2, "999,99"),
    (1234.4, 0, "1.234"),
    (0.35, 4, "0,3500"),
])
def test_numero_it(valore, decimali, atteso):
    assert numero_it(valore, decimali) == atteso


def test_nessun_importo_formattato_all_inglese():
    """An f-string with `,.2f` writes 25,000.00: allowed only where the separators are swapped at once."""
    # Its helper swaps the separators on the following lines.
    ammessi = {"tools/procure_quotazioni.py", "lib/_numeri.py"}
    trovati = []
    for percorso in sorted(SRC.rglob("*.py")):
        relativo = percorso.relative_to(SRC).as_posix()
        if relativo in ammessi:
            continue
        for numero, riga in enumerate(percorso.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r",\.\d?f\}", riga) and ".replace(" not in riga:
                trovati.append(f"{relativo}:{numero}")
    assert not trovati, f"usare numero_it: {trovati}"
