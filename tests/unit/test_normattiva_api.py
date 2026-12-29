"""Normattiva OpenData API: periods in force, original text, multiple publications.

The payload shapes are those the API returned on 2026-12-20 (see the module
docstring of ``src.lib.visualex.normattiva_api``); the network is never reached.
"""

import json

import pytest

import src.server  # noqa: F401  (registers the tools; avoids an import cycle)
from src.lib.visualex import normattiva_api as api
from src.lib.visualex import scraper
from src.lib.visualex.models import Norma, NormaVisitata
from src.tools import legal_citations as lc


URL_241 = "https://www.normattiva.it/uri-res/N2Ls?urn:nir:stato:legge:1990-08-07;241~art19"
URL_380 = ("https://www.normattiva.it/uri-res/N2Ls?urn:nir:stato:"
           "decreto.del.presidente.della.repubblica:2001-06-06;380~art36")


def _html(num: str, testo: str = "Testo dell'articolo.") -> str:
    return (f'<div class="bodyTesto"><h2 class="article-num-akn" id="art_{num}">Art. {num}</h2>'
            '<div class="art-commi-div-akn"><div class="art-comma-div-akn">'
            f'<span class="comma-num-akn">1. </span><span class="art_text_in_comma">{testo}</span>'
            '</div></div></div>')


def _item(inizio, fine, num="19", gu=("192", "18", "8", "1990"), so=("NO", "0"), testo="Testo."):
    return {"titolo": "LEGGE", "articoloHtml": _html(num, testo),
            "articoloDataInizioVigenza": inizio, "articoloDataFineVigenza": fine,
            "numeroGU": gu[0], "giornoGU": gu[1], "meseGU": gu[2], "annoGU": gu[3],
            "tipoSupplementoCode": so[0], "numeroSupplemento": so[1]}


def _atto(item):
    return {"code": None, "message": None, "success": True,
            "data": {"atto": item, "lista": None, "message": "ricerca effettuata con successo"}}


def _lista(*items):
    return {"code": None, "message": None, "success": True,
            "data": {"atto": None, "lista": list(items), "message": "ricerca effettuata con successo"}}


# DPR 380/2001 art. 36 as served for !vig=2019-01-01: the republication (GU 266,
# vigenza "0") comes first, the original publication (GU 245) second.
LISTA_380 = _lista(
    _item("0", "99999999", num="36", gu=("266", "15", "11", "2001"), so=("SO", "246")),
    _item("20161211", "20240529", num="36", gu=("245", "20", "10", "2001"), so=("SO", "239"),
          testo="Accertamento di conformità."),
)


@pytest.fixture
def api_on(monkeypatch):
    monkeypatch.delenv("NORMATTIVA_API_DISABLED", raising=False)
    monkeypatch.setenv("LEGAL_TODAY", "2026-12-20")


def _fake_post(monkeypatch, answers: dict):
    """Serve ``answers[urn] = (status, body)``; record the URNs asked for."""
    asked = []

    async def fake(urn):
        asked.append(urn)
        if urn not in answers:
            raise AssertionError(f"URN non atteso: {urn}")
        answer = answers[urn]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(api, "_post", fake)
    return asked


# --- parsing ----------------------------------------------------------------

class TestVersione:
    def test_open_end_is_none(self):
        v = api.versione_of(_item("20260220", "99999999"))
        assert v.inizio == "2026-02-20" and v.fine is None
        assert v.periodo() == {"dal": "2026-02-20", "al": None}

    def test_end_date_is_inclusive(self):
        v = api.versione_of(_item("20050515", "20090703"))
        assert v.contiene("2009-07-03")
        assert not v.contiene("2009-07-04")
        assert v.contiene("2005-05-15") and not v.contiene("2005-05-14")

    @pytest.mark.parametrize("inizio,fine", [("0", "99999999"), ("0", "19900901"), ("", "99999999"),
                                             ("20100101", "20090101"), ("20100101", "abc")])
    def test_no_real_interval(self, inizio, fine):
        assert api.versione_of(_item(inizio, fine)) is None

    def test_gazzetta(self):
        v = api.versione_of(LISTA_380["data"]["lista"][1])
        assert v.gu == "GU n. 245 del 20/10/2001, S.O. n. 239"
        assert api.versione_of(_item("19900902", "19920610")).gu == "GU n. 192 del 18/08/1990"


class TestScegli:
    def test_lista_never_takes_the_first_entry(self):
        r = api.scegli(LISTA_380, "2019-01-01")
        assert r.versione is not None
        assert r.versione.periodo() == {"dal": "2016-12-11", "al": "2024-05-29"}
        assert "Accertamento" in r.versione.html

    def test_day_outside_every_interval(self):
        r = api.scegli(LISTA_380, "2025-01-01")
        assert r.versione is None and "2025-01-01" in r.motivo

    def test_two_different_candidates_are_ambiguous(self):
        payload = _lista(_item("20100101", "99999999"), _item("20150101", "99999999"))
        r = api.scegli(payload, "2020-01-01")
        assert r.versione is None and "ambiguità" in r.motivo

    def test_same_interval_twice_is_not_ambiguous(self):
        payload = _lista(_item("20100101", "99999999"), _item("20100101", "99999999"))
        assert api.scegli(payload, "2020-01-01").versione is not None

    def test_without_day_one_valid_entry(self):
        assert api.scegli(LISTA_380, None).versione.inizio == "2016-12-11"

    @pytest.mark.parametrize("payload", [None, {}, {"data": None}, {"data": {"atto": None, "lista": None}},
                                         {"data": {"lista": "x"}}, [1, 2]])
    def test_malformed_payloads(self, payload):
        r = api.scegli(payload, "2020-01-01")
        assert r.versione is None


class TestUrn:
    def test_strips_vigenza_and_originale(self):
        assert api.urn_from_url(URL_241 + "!vig=2009-01-01") == "urn:nir:stato:legge:1990-08-07;241~art19"
        assert api.urn_from_url(URL_241 + "@originale") == "urn:nir:stato:legge:1990-08-07;241~art19"

    def test_not_normattiva(self):
        assert api.urn_from_url("https://eur-lex.europa.eu/eli/reg/2016/679/oj/ita") is None
        assert api.urn_from_url("") is None

    def test_query_forms(self):
        urn = "urn:nir:stato:legge:1990-08-07;241~art19"
        assert api._urn_query(urn, "2009-01-01", False) == urn + "!vig=2009-01-01"
        assert api._urn_query(urn, None, True) == urn + "@originale"
        assert api._urn_query(urn, None, False) == urn


# --- interroga --------------------------------------------------------------

class TestInterroga:
    async def test_disabled(self, monkeypatch):
        monkeypatch.setenv("NORMATTIVA_API_DISABLED", "1")
        r = await api.interroga(URL_241, vigenza="2009-01-01")
        assert r.versione is None and "disattivata" in r.motivo

    async def test_needs_an_article_urn(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {})
        url = "https://www.normattiva.it/uri-res/N2Ls?urn:nir:stato:legge:1990-08-07;241"
        assert (await api.interroga(url)).versione is None

    async def test_dated_query(self, api_on, monkeypatch):
        asked = _fake_post(monkeypatch, {
            "urn:nir:stato:legge:1990-08-07;241~art19!vig=2009-01-01":
                (200, _atto(_item("20050515", "20090703"))),
        })
        r = await api.interroga(URL_241, vigenza="2009-01-01")
        assert asked == ["urn:nir:stato:legge:1990-08-07;241~art19!vig=2009-01-01"]
        assert r.versione.periodo() == {"dal": "2005-05-15", "al": "2009-07-03"}

    async def test_version_not_containing_the_day_is_refused(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {
            "urn:nir:stato:legge:1990-08-07;241~art19!vig=2009-01-01":
                (200, _atto(_item("20260220", "99999999"))),
        })
        assert (await api.interroga(URL_241, vigenza="2009-01-01")).versione is None

    async def test_404(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19!vig=1995-01-01": (404, None)})
        r = await api.interroga(URL_241, vigenza="1995-01-01")
        assert r.non_trovato and r.versione is None

    async def test_other_status(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19": (400, {"code": 1003})})
        r = await api.interroga(URL_241, scelta="")
        assert r.versione is None and not r.non_trovato and "400" in r.motivo

    async def test_network_error_is_quiet(self, api_on, monkeypatch):
        import httpx
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19":
                                 httpx.ConnectError("proxy")})
        r = await api.interroga(URL_241, scelta="")
        assert r.versione is None and "ConnectError" in r.motivo


# --- scraper ----------------------------------------------------------------

def _nv(art="19"):
    return NormaVisitata(norma=Norma("legge", "1990-08-07", "241"), numero_articolo=art)


class TestConPeriodo:
    async def test_today_adds_period_and_scheduled_change(self, api_on, monkeypatch):
        asked = _fake_post(monkeypatch, {
            "urn:nir:stato:legge:1990-08-07;241~art19!vig=2026-12-20": (200, _atto(_item("20260220", "99999999"))),
            # without !vig the API serves the newest version, here not yet in force
            "urn:nir:stato:legge:1990-08-07;241~art19": (200, _atto(_item("20270101", "99999999"))),
        })
        base = {"text": "x", "url": URL_241, "source": "normattiva-akn"}
        out = await scraper._con_periodo(base, _nv(), None)
        assert out["periodo_vigenza"] == {"dal": "2026-02-20", "al": None}
        assert out["prossima_versione_dal"] == "2027-01-01"
        assert sorted(asked) == sorted(["urn:nir:stato:legge:1990-08-07;241~art19!vig=2026-12-20",
                                        "urn:nir:stato:legge:1990-08-07;241~art19"])
        assert "periodo_vigenza" not in base  # the input is not mutated

    async def test_no_scheduled_change_when_newest_is_current(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {
            "urn:nir:stato:legge:1990-08-07;241~art19!vig=2026-12-20": (200, _atto(_item("20260220", "99999999"))),
            "urn:nir:stato:legge:1990-08-07;241~art19": (200, _atto(_item("20260220", "99999999"))),
        })
        out = await scraper._con_periodo({"text": "x", "url": URL_241, "source": "normattiva"}, _nv(), None)
        assert "prossima_versione_dal" not in out

    async def test_dated_text_gets_its_period(self, api_on, monkeypatch):
        asked = _fake_post(monkeypatch, {
            "urn:nir:stato:legge:1990-08-07;241~art19!vig=2009-01-01": (200, _atto(_item("20050515", "20090703"))),
        })
        base = {"text": "x", "url": URL_241 + "!vig=2009-01-01", "source": "normattiva-akn",
                "vigenza": "2009-01-01"}
        out = await scraper._con_periodo(base, _nv(), "2009-01-01")
        assert out["periodo_vigenza"] == {"dal": "2005-05-15", "al": "2009-07-03"}
        assert len(asked) == 1

    async def test_api_404_against_a_served_text_is_reported(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {
            "urn:nir:stato:legge:1990-08-07;241~art19!vig=2026-12-20": (404, None),
            "urn:nir:stato:legge:1990-08-07;241~art19": (404, None),
        })
        out = await scraper._con_periodo({"text": "x", "url": URL_241, "source": "normattiva"}, _nv(), None)
        assert "periodo_vigenza" not in out and "verifica" in out["nota_vigenza"]

    @pytest.mark.parametrize("result", [
        {"text": "", "url": URL_241, "source": "normattiva"},
        {"text": "x", "url": URL_241, "source": "normattiva", "error": "boom"},
        {"text": "x", "url": "https://eur-lex.europa.eu/x", "source": "eurlex"},
    ])
    async def test_untouched(self, api_on, monkeypatch, result):
        _fake_post(monkeypatch, {})
        assert await scraper._con_periodo(result, _nv(), None) == result

    async def test_disabled_makes_no_call(self, monkeypatch):
        _fake_post(monkeypatch, {})
        r = {"text": "x", "url": URL_241, "source": "normattiva"}
        assert await scraper._con_periodo(r, _nv(), None) == r


class TestOriginale:
    async def test_original_text(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19@originale":
                                 (200, _atto(_item("19900902", "19920610", testo="Testo del 1990.")))})
        out = await scraper.fetch_article(_nv(), data_vigenza=scraper.ORIGINALE)
        assert out["source"] == "normattiva-api"
        assert "Testo del 1990." in out["text"]
        assert out["vigenza"] == "originale"
        assert out["url"].endswith("~art19@originale")
        assert out["periodo_vigenza"] == {"dal": "1990-09-02", "al": "1992-06-10"}

    async def test_original_from_a_lista(self, api_on, monkeypatch):
        nv = NormaVisitata(norma=Norma("decreto del presidente della repubblica", "2001-06-06", "380"),
                           numero_articolo="36")
        _fake_post(monkeypatch, {
            "urn:nir:stato:decreto.del.presidente.della.repubblica:2001-06-06;380~art36@originale":
                (200, _lista(_item("0", "99999999", num="36"), _item("20020101", "20030204", num="36"))),
        })
        out = await scraper.fetch_article(nv, data_vigenza=scraper.ORIGINALE)
        assert out["periodo_vigenza"] == {"dal": "2002-01-01", "al": "2003-02-04"}

    async def test_article_not_in_original(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19bis@originale": (404, None)})
        out = await scraper.fetch_article(_nv("19-bis"), data_vigenza=scraper.ORIGINALE)
        assert out["esito"] == scraper.ARTICLE_NOT_FOUND and not out["text"]

    async def test_other_article_served_is_refused(self, api_on, monkeypatch):
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19@originale":
                                 (200, _atto(_item("19900902", "19920610", num="1")))})
        out = await scraper.fetch_article(_nv(), data_vigenza=scraper.ORIGINALE)
        assert out["esito"] == scraper.CHECK_UNAVAILABLE and not out["text"]
        assert "NON" in out["error"]

    async def test_unreachable_never_serves_current_text(self, api_on, monkeypatch):
        import httpx
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19@originale":
                                 httpx.ConnectError("x")})
        out = await scraper.fetch_article(_nv(), data_vigenza=scraper.ORIGINALE)
        assert out["esito"] == scraper.CHECK_UNAVAILABLE and not out["text"]

    async def test_eurlex_refused(self, api_on):
        nv = NormaVisitata(norma=Norma("regolamento ue", "2016", "679"), numero_articolo="4")
        out = await scraper.fetch_article(nv, data_vigenza=scraper.ORIGINALE)
        assert out["error"] and not out["text"]


class TestVigenzaFallback:
    async def test_api_serves_dated_text_when_akn_is_unavailable(self, api_on, monkeypatch):
        async def no_akn(*a, **k):
            return None

        monkeypatch.setattr("src.lib.visualex.akn_fetch.fetch_act_akn", no_akn)
        monkeypatch.delenv("AKN_DISABLED", raising=False)
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19!vig=2009-01-01":
                                 (200, _atto(_item("20050515", "20090703", testo="Testo DIA.")))})
        out = await scraper.fetch_article(_nv(), data_vigenza="2009-01-01")
        assert out["source"] == "normattiva-api" and "Testo DIA." in out["text"]
        assert out["periodo_vigenza"] == {"dal": "2005-05-15", "al": "2009-07-03"}
        assert out["vigenza"] == "2009-01-01"

    async def test_both_unavailable_is_an_error(self, api_on, monkeypatch):
        async def no_akn(*a, **k):
            return None

        monkeypatch.setattr("src.lib.visualex.akn_fetch.fetch_act_akn", no_akn)
        monkeypatch.delenv("AKN_DISABLED", raising=False)
        _fake_post(monkeypatch, {"urn:nir:stato:legge:1990-08-07;241~art19!vig=2009-01-01": (500, None)})
        out = await scraper.fetch_article(_nv(), data_vigenza="2009-01-01")
        assert out["esito"] == scraper.CHECK_UNAVAILABLE and not out["text"]


# --- tool level -------------------------------------------------------------

class TestTool:
    @pytest.mark.parametrize("raw", ["originale", "Originale", "@originale", "testo originale"])
    def test_parse_originale(self, raw):
        assert lc._parse_vigenza(raw, "1990-08-07") == ("originale", None)

    def test_markdown_period_and_warning(self):
        md = lc._format_result({"text": "Testo.", "url": URL_241, "source": "normattiva-akn",
                                "periodo_vigenza": {"dal": "2026-02-20", "al": None},
                                "prossima_versione_dal": "2027-01-01"})
        assert "Versione in vigore dal 20/02/2026 senza termine finale (a oggi)" in md
        assert "in vigore dal 01/01/2027" in md

    def test_markdown_closed_period(self):
        md = lc._format_result({"text": "Testo.", "url": URL_241, "source": "normattiva-akn",
                                "vigenza": "2009-01-01",
                                "periodo_vigenza": {"dal": "2005-05-15", "al": "2009-07-03"}})
        assert "Testo vigente al 01/01/2009" in md
        assert "Versione in vigore dal 15/05/2005 al 03/07/2009" in md

    def test_markdown_originale(self):
        md = lc._format_result({"text": "Testo.", "url": URL_241 + "@originale",
                                "source": "normattiva-api", "vigenza": "originale"})
        assert "**Testo originale**" in md

    def test_markdown_without_period(self):
        md = lc._format_result({"text": "Testo.", "url": URL_241, "source": "normattiva-akn"})
        assert "Versione in vigore" not in md

    async def test_json_fields(self, monkeypatch):
        async def fake_fetch(nv, data_vigenza=None):
            return {"text": "Testo.", "url": URL_241 + "@originale", "source": "normattiva-api",
                    "vigenza": "originale", "data_atto": "1990-08-07",
                    "periodo_vigenza": {"dal": "1990-09-02", "al": "1992-06-10"}}

        monkeypatch.setattr(lc, "fetch_article", fake_fetch)
        out = json.loads(await lc._cite_law_impl("art. 19 L. 241/1990", formato="json", vigenza="originale"))
        assert out["vigenza"] == "originale"
        assert out["urn"] == "urn:nir:stato:legge:1990-08-07;241~art19"
        assert out["periodo_vigenza"] == {"dal": "1990-09-02", "al": "1992-06-10"}
        assert out["prossima_versione_dal"] is None and out["nota_vigenza"] is None

    async def test_json_fields_default_null(self, monkeypatch):
        async def fake_fetch(nv, data_vigenza=None):
            return {"text": "Testo.", "url": URL_241, "source": "normattiva-akn", "data_atto": "1990-08-07"}

        monkeypatch.setattr(lc, "fetch_article", fake_fetch)
        out = json.loads(await lc._cite_law_impl("art. 19 L. 241/1990", formato="json"))
        assert out["periodo_vigenza"] is None and out["vigenza"] is None
