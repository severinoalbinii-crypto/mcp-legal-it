"""Offline guard: a tool citing a tax act repealed from 1/1/2027 also cites its replacement.

Eight testi unici apply from 1 January 2027 and repeal the acts below; the articles are
renumbered. The tools serve earlier years too, so the old citation stays and the new one goes
next to it. The article-by-article mapping is checked by `test_norme_live_testi_unici.py`.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "plugin/server/src/tools"

# repealed act -> the testi unici that take its articles over (any of them is enough)
SOSTITUITI = {
    r"\bTUIR\b|\b917/1986\b": ("117/2026",),
    r"\b633/1972\b": ("D.Lgs. 10/2026",),
    r"\b131/1986\b|D\.Lgs\. 34[67]/1990|TU 346/1990|\b642/1972\b": ("123/2025", "141/2026"),
    r"\b47[12]/1997\b": ("173/2024",),
    r"\b60[02]/1973\b|\b239/1996\b|\b47/2000\b|\b241/1997\b": ("33/2025", "141/2026"),
    r"\b546/1992\b": ("175/2024",),
    r"\b641/1972\b": ("174/2024",),
}


def _strumenti():
    for path in sorted(TOOLS.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.parse(source).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                "mcp.tool" in ast.unparse(d) for d in node.decorator_list
            ):
                yield path.name, node


def _testi(node) -> str:
    """Docstring and string constants of the function: what the user can read."""
    return "\n".join(
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    )


def _mancanti(testo: str) -> list[str]:
    return [
        f"{vecchio.group(0)} senza {' o '.join(nuovi)}"
        for schema, nuovi in SOSTITUITI.items()
        if (vecchio := re.search(schema, testo)) and not any(n in testo for n in nuovi)
    ]


def test_ogni_strumento_cita_anche_il_testo_unico():
    errori = [
        f"{file}::{node.name}: {m}" for file, node in _strumenti() for m in _mancanti(_testi(node))
    ]
    assert not errori, "\n".join(errori)


@pytest.mark.parametrize(
    "testo, attesi",
    [
        ("Art. 13 TUIR", 1),
        ("Art. 13 TUIR; dal 1/1/2027 art. 13 D.Lgs. 117/2026", 0),
        ("DPR 633/1972 (aggiornato al 29/10/2026)", 1),
        ("Art. 13 TUIR — DPR 600/1973; dal 1/1/2027 D.Lgs. 117/2026", 1),
    ],
)
def test_il_controllo_riconosce_le_citazioni(testo, attesi):
    assert len(_mancanti(testo)) == attesi


def test_ricevuta_occasionale_cita_le_norme_dell_anno():
    from src.tools.parcelle_professionisti import ricevuta_prestazione_occasionale

    fn = getattr(ricevuta_prestazione_occasionale, "fn", ricevuta_prestazione_occasionale)
    vecchia, nuova = (
        fn(compenso_lordo=1000, committente="Alfa Srl", prestatore="Mario Rossi", descrizione="Rilievo", anno=anno)
        for anno in (2026, 2027)
    )
    assert "Art. 67, comma 1, lett. l) TUIR" in str(vecchia) and "art. 5 DPR 633/1972" in str(vecchia)
    assert "Art. 76, comma 1, lett. t) D.Lgs. 117/2026" in str(nuova) and "art. 4 D.Lgs. 10/2026" in str(nuova)
    assert "TUIR" not in str(nuova) and "633/1972" not in str(nuova) and "600/1973" not in str(nuova)
    for chiave in ("ritenuta_acconto_20pct", "bollo"):
        assert vecchia["calcoli"][chiave] == nuova["calcoli"][chiave] > 0
