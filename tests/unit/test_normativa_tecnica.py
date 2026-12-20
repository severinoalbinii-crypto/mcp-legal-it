"""Normativa per lo studio tecnico: anni a due cifre, alias di edilizia/appalti/catasto,
testo vigente a una data (multivigenza).

Tutto offline: la rete (Normattiva) è sostituita da mock. La verifica degli estremi
degli alias contro Normattiva è in test_atti_denominati_live.py (-m live).
"""

import json
from unittest.mock import AsyncMock, patch

import pytest

import src.server  # noqa: F401 — registers the tools (breaks the import cycle)
from src.lib.visualex.akn_parser import ParsedAct
from src.lib.visualex.models import Norma, NormaVisitata
from src.lib.visualex.scraper import (
    ARTICLE_NOT_FOUND,
    CHECK_UNAVAILABLE,
    fetch_article,
    vigenza_url,
)
from src.tools.legal_citations import (
    _cite_law_impl,
    _cite_law_struct,
    _expand_year,
    _fetch_law_article_impl,
    _parse_reference,
    _parse_vigenza,
    _resolve_act,
)


def _resolve(reference: str) -> dict | None:
    return _resolve_act(_parse_reference(reference)[1])


# ---------------------------------------------------------------------------
# Anni a due cifre
# ---------------------------------------------------------------------------

class TestAnniDueCifre:
    @pytest.fixture(autouse=True)
    def _today(self, monkeypatch):
        monkeypatch.setenv("LEGAL_TODAY", "2026-12-20")

    @pytest.mark.parametrize("reference, tipo, anno, numero", [
        ("art. 89 D.Lgs. 81/08", "decreto legislativo", "2008", "81"),
        ("art. 19 L. 241/90", "legge", "1990", "241"),
        ("art. 34-bis DPR 380/01", "decreto del presidente della repubblica", "2001", "380"),
        ("art. 7 D.Lgs. n. 546/92", "decreto legislativo", "1992", "546"),
        ("art. 13 D.L. 201/11", "decreto legge", "2011", "201"),
        ("art. 1 L. 160/19", "legge", "2019", "160"),
        ("art. 31 legge 47/85", "legge", "1985", "47"),
    ])
    def test_risolti(self, reference, tipo, anno, numero):
        info = _resolve(reference)
        assert info == {"tipo_atto": tipo, "data": anno, "numero_atto": numero}

    def test_quattro_cifre_invariato(self):
        assert _resolve("art. 6 D.Lgs. 192/2005")["data"] == "2005"
        assert _resolve("art. 19 legge n. 241 del 1990")["data"] == "1990"

    def test_soglia_anno_corrente(self):
        assert _expand_year("26") == "2026"
        assert _expand_year("27") == "1927"
        assert _expand_year("00") == "2000"
        assert _expand_year("2008") == "2008"

    def test_tre_cifre_non_e_un_anno(self):
        # "81/200" non è un anno: non va letto come 2020 o 1920.
        assert _resolve("art. 1 D.Lgs. 81/200") is None


# ---------------------------------------------------------------------------
# Alias di edilizia, urbanistica, appalti, catasto, fiscalità immobiliare
# ---------------------------------------------------------------------------

class TestAliasTecnici:
    @pytest.mark.parametrize("reference, data, numero", [
        ("art. 41-sexies legge urbanistica", "1942-08-17", "1150"),
        ("art. 6 legge sul cemento armato", "1971-11-05", "1086"),
        ("art. 2 legge sismica", "1974-02-02", "64"),
        ("art. 31 legge sul condono edilizio", "1985-02-28", "47"),
        ("art. 1 legge sulle barriere architettoniche", "1989-01-09", "13"),
        ("art. 26 legge sul risparmio energetico", "1991-01-09", "10"),
        ("art. 2 decreto SCIA 2", "2016-11-25", "222"),
        ("art. 3 regolamento catasto edilizio urbano", "1949-12-01", "1142"),
        ("art. 1 decreto salva casa", "2024-05-29", "69"),
        ("art. 1 del decreto Salva-casa", "2024-05-29", "69"),
        ("art. 5 decreto sisma 2016", "2016-10-17", "189"),
        ("art. 3 decreto Abruzzo", "2009-04-28", "39"),
        ("art. 10 decreto semplificazioni 2020", "2020-07-16", "76"),
        ("art. 1 decreto sblocca cantieri", "2019-04-18", "32"),
        ("art. 95 codice appalti 2016", "2016-04-18", "50"),
        ("art. 216 regolamento appalti", "2010-10-05", "207"),
        ("art. 47 testo unico documentazione amministrativa", "2000-12-28", "445"),
        ("art. 1 legge di bilancio 2020", "2019-12-27", "160"),
        ("art. 8 decreto ICI", "1992-12-30", "504"),
        ("art. 13 decreto salva Italia", "2011-12-06", "201"),
        ("art. 37 testo unico espropri", "2001-06-08", "327"),
        ("art. 36 T.U. edilizia", "2001-06-06", "380"),
    ])
    def test_alias_atti(self, reference, data, numero):
        info = _resolve(reference)
        assert info is not None, reference
        assert (info["data"], info["numero_atto"]) == (data, numero)

    @pytest.mark.parametrize("reference", [
        "art. 146 codice dei beni culturali",
        "art. 146 codice del paesaggio",
        "art. 167 Codice Urbani",
    ])
    def test_codice_beni_culturali(self, reference):
        assert _resolve(reference)["tipo_atto"] == "codice dei beni culturali e del paesaggio"

    def test_codice_dei_contratti(self):
        assert _resolve("art. 120 codice dei contratti")["tipo_atto"] == "codice dei contratti pubblici"

    @pytest.mark.parametrize("reference", ["art. 5 decreto sisma", "art. 49 DPR 380"])
    def test_ambigui_non_risolti(self, reference):
        # Più decreti "sisma"; un DPR senza anno: mai indovinare l'atto.
        assert _resolve(reference) is None


# ---------------------------------------------------------------------------
# Data di vigenza: validazione
# ---------------------------------------------------------------------------

class TestParseVigenza:
    @pytest.fixture(autouse=True)
    def _today(self, monkeypatch):
        monkeypatch.setenv("LEGAL_TODAY", "2026-12-20")

    def test_vuota_e_oggi(self):
        assert _parse_vigenza("") == ("", None)

    @pytest.mark.parametrize("raw", ["2019-01-01", "2019-1-1", "01/01/2019", "1.1.2019"])
    def test_formati(self, raw):
        assert _parse_vigenza(raw) == ("2019-01-01", None)

    @pytest.mark.parametrize("raw, frammento", [
        ("ieri", "non valida"),
        ("2019-02-30", "inesistente"),
        ("2027-01-01", "futura"),
    ])
    def test_errori(self, raw, frammento):
        iso, err = _parse_vigenza(raw)
        assert iso == "" and frammento in err

    def test_anteriore_all_atto(self):
        _, err = _parse_vigenza("2000-01-01", "2001-06-06")
        assert "anteriore" in err
        _, err = _parse_vigenza("2000-12-31", "2001")
        assert "anteriore" in err
        assert _parse_vigenza("2001-06-06", "2001-06-06") == ("2001-06-06", None)


# ---------------------------------------------------------------------------
# Data di vigenza: recupero del testo
# ---------------------------------------------------------------------------

def _act(articles: dict[str, str]) -> ParsedAct:
    return ParsedAct(title="DPR 380/2001", articles=articles, order=list(articles))


_TU_EDILIZIA = NormaVisitata(
    norma=Norma(tipo_atto="decreto del presidente della repubblica", data="2001-06-06", numero_atto="380"),
    numero_articolo="36",
)


class _NoHTML:
    """httpx.AsyncClient that fails the test if the HTML (today's text) is fetched."""

    def __init__(self, *a, **k):
        raise AssertionError("con una data di vigenza non si deve leggere la pagina HTML")


class TestFetchVigenza:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        monkeypatch.setenv("LEGAL_TODAY", "2026-12-20")
        monkeypatch.delenv("AKN_DISABLED", raising=False)

    def test_vigenza_url(self):
        url = "https://www.normattiva.it/uri-res/N2Ls?urn:nir:stato:legge:1990-08-07;241~art19"
        assert vigenza_url(url, "2010-01-01") == url + "!vig=2010-01-01"
        assert vigenza_url("https://eur-lex.europa.eu/x", "2010-01-01") == "https://eur-lex.europa.eu/x"

    async def test_testo_storico(self):
        fake = AsyncMock(return_value=_act({"36": "Art. 36. (Accertamento di conformità) testo 2019"}))
        with patch("src.lib.visualex.akn_fetch.fetch_act_akn", fake), \
             patch("src.lib.visualex.scraper.httpx.AsyncClient", _NoHTML):
            res = await fetch_article(_TU_EDILIZIA, data_vigenza="2019-01-01")
        assert fake.await_args.kwargs["data_vigenza"] == "20190101"
        assert res["text"].endswith("testo 2019")
        assert res["vigenza"] == "2019-01-01"
        assert res["source"] == "normattiva-akn"
        assert res["url"].endswith("~art36!vig=2019-01-01")

    async def test_export_non_disponibile_nessun_ripiego(self):
        with patch("src.lib.visualex.akn_fetch.fetch_act_akn", AsyncMock(return_value=None)), \
             patch("src.lib.visualex.scraper.httpx.AsyncClient", _NoHTML):
            res = await fetch_article(_TU_EDILIZIA, data_vigenza="2019-01-01")
        assert res["text"] == ""
        assert res["esito"] == CHECK_UNAVAILABLE
        assert "NON viene presentato" in res["error"]

    async def test_articolo_assente_a_quella_data(self):
        nv = NormaVisitata(norma=_TU_EDILIZIA.norma, numero_articolo="36-bis")
        with patch("src.lib.visualex.akn_fetch.fetch_act_akn", AsyncMock(return_value=_act({"36": "x"}))), \
             patch("src.lib.visualex.scraper.httpx.AsyncClient", _NoHTML):
            res = await fetch_article(nv, data_vigenza="2019-01-01")
        assert res["text"] == "" and res["esito"] == ARTICLE_NOT_FOUND
        assert "36-bis" in res["error"] and "2019-01-01" in res["error"]

    async def test_akn_disattivato(self, monkeypatch):
        monkeypatch.setenv("AKN_DISABLED", "1")
        with patch("src.lib.visualex.scraper.httpx.AsyncClient", _NoHTML):
            res = await fetch_article(_TU_EDILIZIA, data_vigenza="2019-01-01")
        assert res["text"] == "" and res["esito"] == CHECK_UNAVAILABLE

    async def test_eurlex_non_supportato(self):
        nv = NormaVisitata(norma=Norma(tipo_atto="regolamento ue", data="2016", numero_atto="679"),
                           numero_articolo="5")
        res = await fetch_article(nv, data_vigenza="2019-01-01")
        assert res["text"] == "" and "EUR-Lex" in res["error"]

    async def test_allegato_non_supportato(self):
        nv = NormaVisitata(norma=Norma(tipo_atto="decreto legislativo", data="2023-03-31", numero_atto="36"),
                           numero_articolo="allegato I.7 art. 30")
        res = await fetch_article(nv, data_vigenza="2024-01-01")
        assert res["text"] == "" and "allegati" in res["error"]


class TestToolVigenza:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        monkeypatch.setenv("LEGAL_TODAY", "2026-12-20")
        monkeypatch.delenv("AKN_DISABLED", raising=False)

    async def test_cite_law_markdown(self):
        fake = AsyncMock(return_value=_act({"36": "Art. 36. testo storico"}))
        with patch("src.lib.visualex.akn_fetch.fetch_act_akn", fake):
            out = await _cite_law_impl("art. 36 TU edilizia", vigenza="01/01/2019")
        assert "Testo vigente al 01/01/2019" in out
        assert "testo storico" in out
        assert "!vig=2019-01-01" in out

    async def test_cite_law_json(self):
        fake = AsyncMock(return_value=_act({"36": "Art. 36. testo storico"}))
        with patch("src.lib.visualex.akn_fetch.fetch_act_akn", fake):
            out = json.loads(await _cite_law_impl("art. 36 TU edilizia", formato="json", vigenza="2019-01-01"))
        assert out["vigenza"] == "2019-01-01"
        assert out["urn"] == ("urn:nir:stato:decreto.del.presidente.della.repubblica:"
                              "2001-06-06;380~art36")
        assert out["url"].endswith("!vig=2019-01-01")
        assert out["errore"] is None

    async def test_cite_law_json_senza_vigenza(self):
        async def fake_fetch_article(nv):  # the one-argument call of today's text
            return {"text": "testo", "url": "", "source": "normattiva"}

        with patch("src.tools.legal_citations.fetch_article", side_effect=fake_fetch_article):
            out = await _cite_law_struct("art. 36 TU edilizia")
        assert out["vigenza"] is None and out["testo"] == "testo"

    async def test_data_anteriore_all_atto(self):
        out = await _cite_law_impl("art. 36 TU edilizia", vigenza="2000-01-01")
        assert out.startswith("**Errore**") and "anteriore" in out

    async def test_fetch_law_article_data_futura(self):
        out = await _fetch_law_article_impl("legge", "19", "1990-08-07", "241", vigenza="2030-01-01")
        assert out.startswith("**Errore**") and "futura" in out
