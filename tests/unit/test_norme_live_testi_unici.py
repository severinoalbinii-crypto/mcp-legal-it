"""Live gate: every article of the tax testi unici cited by the tools replaces the old one named.

From 1/1/2027 eight testi unici repeal and renumber the tax acts. Each new article carries a
sub-heading naming the articles it comes from: that is the mapping checked here, on the text
Normattiva publishes (first read on 2026-12-31).

Run:
    .venv/bin/pytest tests/unit/test_norme_live_testi_unici.py -m live -q -p no:cacheprovider -rfEs
Needs the network (Normattiva).
"""

from __future__ import annotations

import re

import pytest

from tests.unit import _norme_live

pytestmark = pytest.mark.live

TUIR = "22 dicembre 1986, n. 917"
IVA = "26 ottobre 1972, n. 633"
REGISTRO = "26 aprile 1986, n. 131"
SUCCESSIONI = "31 ottobre 1990, n. 346"
IPOCATASTALI = "31 ottobre 1990, n. 347"
ACCERTAMENTO = "29 settembre 1973, n. 600"
RISCOSSIONE = "29 settembre 1973, n. 602"
FORFETTARIO = "23 dicembre 2014, n. 190"
CEDOLARE = "14 marzo 2011, n. 23"
CONTENZIOSO = "n. 546 del 1992"

# testo unico -> {new article: (old article, old act)}
CORRISPONDENZE = {
    "117/2026": {
        **{n: (o, TUIR) for n, o in {10: 10, 11: 11, 12: 12, 13: 13, 14: 15, 16: 16, 19: 17, 21: 19, 36: 34,
                                     39: 37, 47: 45, 53: 51, 76: 67}.items()},
        **{n: (3, CEDOLARE) for n in (203, 204, 205, 206)},
        **{n: (1, FORFETTARIO) for n in range(232, 244)},
    },
    "33/2025": {
        10: (20, "9 luglio 1997, n. 241"),
        36: (11, "18 febbraio 2000, n. 47"),
        38: (25, ACCERTAMENTO), 39: ("25-bis", ACCERTAMENTO), 48: (26, ACCERTAMENTO),
        63: (2, "1° aprile 1996, n. 239"),
        72: (11, "28 giugno 2013, n. 76"),
        74: (4, "2 marzo 1989, n. 69"),
        101: (25, RISCOSSIONE), 171: ("72-ter", RISCOSSIONE),
    },
    "173/2024": {13: (12, "n. 472 del 1997"), 14: (13, "n. 472 del 1997"), 38: (13, "n. 471 del 1997")},
    "10/2026": {n: (o, IVA) for n, o in {4: 5, 29: 15, 34: 16, 37: 10, 68: 35, 72: 21}.items()},
    "175/2024": {n: (o, CONTENZIOSO) for n, o in {52: 7, 65: 19, 67: 21, 96: 47, 99: 48, 116: 62}.items()},
    "141/2026": {
        **{n: (o, ACCERTAMENTO) for n, o in {243: "36-bis", 245: "36-ter", 253: 38, 254: 39, 262: 42, 266: 60,
                                             293: 43}.items()},
        299: (52, REGISTRO), 309: (34, SUCCESSIONI),
    },
    "123/2025": {
        **{n: (o, REGISTRO) for n, o in {21: 17, 44: 40, 45: 41, 50: 46, 52: 48}.items()},
        93: (7, SUCCESSIONI),
        71: (1, IPOCATASTALI), 79: (10, IPOCATASTALI),
        139: (1, "26 ottobre 1972, n. 642"),
        191: (17, "4 marzo 2010, n. 28"),
    },
    "174/2024": {83: (1, "n. 641 del 1972")},
}


def _testo(reference: str) -> str:
    """Text of the article; a second try when Normattiva's structured export did not answer.

    Without the export the HTML page serves art. 1 of the approving decree, and `cite_law`
    reports the article of the annexed testo unico as missing.
    """
    try:
        return _norme_live.testo_vigente(reference)
    except AssertionError:
        return _norme_live.testo_vigente(reference)


def _senza_accenti(testo: str) -> str:
    return re.sub(r"[°º]", "", _norme_live.normalizza(testo))


@pytest.mark.parametrize("atto", CORRISPONDENZE)
def test_ogni_articolo_nuovo_indica_quello_vecchio(atto):
    errori = []
    for nuovo, (vecchio, fonte) in CORRISPONDENZE[atto].items():
        testo = _senza_accenti(_testo(f"art. {nuovo} D.Lgs. {atto}"))
        intestazione = testo.split(" 1. ")[0]
        if _senza_accenti(fonte) not in intestazione or not re.search(rf"\b{vecchio}\b(?!-)", intestazione):
            errori.append(f"art. {nuovo} D.Lgs. {atto}: atteso art. {vecchio} {fonte}; letto: {intestazione[:300]}")
    assert not errori, "\n".join(errori)


@pytest.mark.parametrize(
    "riferimento, frasi",
    [
        ("art. 13 D.Lgs. 117/2026", ("1.955", "1.910", "65 euro|euro 65")),
        ("art. 12 D.Lgs. 117/2026", ("950", "750", "prime quattro cifre decimali")),
        ("art. 14 D.Lgs. 173/2024", ("un decimo del minimo", "un nono del minimo", "un ottavo del minimo")),
        ("art. 38 D.Lgs. 173/2024", ("venticinque per cento|25 per cento",)),
        ("art. 34 D.Lgs. 10/2026", ("22 per cento",)),
        ("art. 171 D.Lgs. 33/2025", ("un decimo", "un settimo", "2.500", "5.000")),
        ("art. 93 D.Lgs. 123/2025", ("1.000.000 di euro: 4 per cento", "100.000 euro: 6 per cento")),
    ],
)
def test_importi_uguali_a_quelli_applicati(riferimento, frasi):
    mancanti = _norme_live.contiene(_testo(riferimento), *frasi)
    assert not mancanti, f"{riferimento}: il testo non contiene {mancanti}"
