"""The notice on articles a law in force changed and Normattiva still serves in the old wording."""

from unittest.mock import AsyncMock, patch

import pytest

from src.lib.visualex.modifiche_recenti import AGGIUNTI, MODIFICATI, avviso
from src.lib.visualex.scraper import ARTICLE_NOT_FOUND
from src.tools import legal_citations as lc

DPR = "decreto del presidente della repubblica"
VECCHIO = {"text": "### Art. 78.\n\n2. La sottoscrizione e' autenticata", "url": "https://www.normattiva.it/x",
           "source": "normattiva-akn", "periodo_vigenza": {"dal": "2002-07-01", "al": None}}
ASSENTE = {"error": "articolo 360-quinquies non trovato", "url": "https://www.normattiva.it/x",
           "esito": ARTICLE_NOT_FOUND}


@pytest.fixture(autouse=True)
def _oggi(monkeypatch):
    monkeypatch.setenv("LEGAL_TODAY", "2027-01-02")
    monkeypatch.setenv("LEGAL_NOW", "2027-01-02T10:00:00")


def _avviso(**extra):
    base = {"trovato": True, "testo": "vecchio", "periodo": {"dal": "2002-07-01", "al": None}}
    return avviso(DPR, "115", "2002-05-30", "78", "2027-01-02", **{**base, **extra})


def test_testo_precedente_segnalato():
    assert "co. 871" in _avviso() and "Gazzetta Ufficiale n. 302" in _avviso()
    assert "co. 871" in _avviso(periodo=None)


@pytest.mark.parametrize("extra", [
    {"periodo": {"dal": "2027-01-01", "al": None}},  # the source caught up
    {"prossima": "2027-01-01"},
    {"testo": "comma sostituito dalla L. 30 dicembre 2026, n. 242"},
])
def test_testo_aggiornato_senza_avviso(extra):
    assert _avviso(**extra) is None


def test_fuori_elenco_o_prima_della_legge():
    assert avviso(DPR, "115", "2002", "76", "2027-01-02", trovato=True) is None
    assert avviso(DPR, "115", "2002", "78", "2026-12-31", trovato=True) is None
    # L. 14/2019 is not the Codice della crisi, D.Lgs. 14/2019
    assert avviso("legge", "14", "2019", "131", "2027-01-02", trovato=True) is None
    assert avviso("codice della crisi d'impresa e dell'insolvenza", "14", "2019-01-12", "131", "2027-01-02",
                  trovato=True)


def test_allegato_non_confuso_con_l_articolo():
    args = ("decreto legislativo", "123", "2025")
    assert "bollo" in avviso(*args, "allegato 3", "2027-01-02", trovato=True)
    assert avviso(*args, "1", "2027-01-02", trovato=True) is None


def test_un_articolo_e_modificato_o_aggiunto():
    for atto, (_, articoli) in AGGIUNTI.items():
        assert not set(articoli) & set(MODIFICATI[atto][1]), atto


async def test_cite_law_markdown_e_json():
    with patch.object(lc, "fetch_article", AsyncMock(return_value=dict(VECCHIO))):
        md = await lc._cite_law_impl("art. 78 DPR 115/2002")
        js = await lc._cite_law_struct("art. 78 DPR 115/2002")
        prima = await lc._cite_law_struct("art. 78 DPR 115/2002", "2020-01-01")
    assert md.index("**Attenzione**") < md.index("### Art. 78.")
    assert "co. 871" in js["modifica_non_recepita"] and js["errore"] is None
    assert prima["modifica_non_recepita"] is None


async def test_articolo_aggiunto_non_e_inesistente():
    with patch.object(lc, "fetch_article", AsyncMock(return_value=dict(ASSENTE))):
        assert "aggiunto dalla" in await lc._cite_law_impl("art. 360-quinquies D.Lgs. 117/2026")
        assert (await lc._verifica_norma("art. 360-quinquies D.Lgs. 117/2026"))[0] == "non verificata"
        assert (await lc._verifica_norma("art. 999 D.Lgs. 117/2026"))[0] == "inesistente"
