"""Unit tests of the BURAT tools, without network access.

The markup is reduced from pages read on 29/12/2026: the search page, the current
bulletin page (Ordinario n. 50/2023) and the two historical formats.
"""

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.tools import abruzzo
from src.tools.abruzzo import (
    _act_entries, _article, _bulletin_links, _cites_law, _is_law, _law_entries,
    _law_text_url, _match_law, _safe_url, _search_url, _total,
    cerca_leggi_regione_abruzzo, leggi_legge_regione_abruzzo,
    verifica_modifiche_legge_abruzzo,
)

HOST = "https://bura.regione.abruzzo.it"
FILES = "/sites/bura.regione.abruzzo.it/files/bollettini/2023-12-20/"
ARCHIVE = "/sites/bura.regione.abruzzo.it/archivio_bura/2019/Speciale_167_23_12.pdf"


def _search_page(cards: str, total: int) -> str:
    return f"""<html><body><main><div>
    <a href="/">Home</a><form action="/cerca"><input name="cerca_testo"/></form>
    <div>Trovati {total} bollettini</div><div class="rows">{cards}</div></div></main>
    <footer><a href="/node/999">Note legali</a></footer></body></html>"""


def _card(href: str, title: str, extra: str) -> str:
    return f'<div class="card"><p><a href="{href}">{title}</a></p><p>{extra}</p></div>'


CURRENT = _card("/node/708", "Ordinario n. 50/2023", "Data: 20/12/2023")
HISTORICAL = _card(
    "/bollettino/75827/storico", "Speciale\n\t n. 167/2019",
    "LEGGE REGIONALE 10.12.2019, N. 44 - Modifiche ed integrazioni alla legge regionale 31 gennaio 2019, n. 2",
) + _card("/bollettino/75827/storico", "Speciale n. 167/2019", "LEGGE REGIONALE 10.12.2019, N. 45 - Altro")

BULLETIN = f"""<html><body><main>
<h3>Leggi Regionali</h3>
<div class="card"><p class="category-top">Presidente della Giunta Regionale</p>
<h4>Legge regionale 20 Dicembre 2023 n. 58</h4>
<p class="card-text">Nuova legge urbanistica sul governo del territorio</p>
<p><a href="{FILES}atto-promulg-l-r-n-58.pdf">Scarica il documento</a></p>
<ul><li><a href="{FILES}v100-01-signed.pdf"><span>Articolato</span></a></li></ul></div>
<h3>Atti della Giunta Regionale</h3>
<div class="card"><p class="category-top">Giunta Regionale</p>
<h4>Deliberazione n. 752 del 13.11.2023</h4>
<p class="card-text">Variante ex art. 77 della L.R. 58/2023</p>
<p><a href="{FILES}dgr-752.pdf">Scarica il documento</a></p></div>
<h4>Errata Corrige - Legge regionale 20 dicembre 2023 n. 58</h4>
<p><a href="{FILES}errata.pdf">Scarica il documento</a></p>
</main></body></html>"""

BULLETIN_2005 = """<html><body><main><h1>Ordinario n. 65/2005</h1>
<h4>PARTE I - LEGGE REGIONALE 16/12/2005 n° 38)</h4><p>Modifiche alla L.R. 33/2005</p>
<h2>PARTE I - LEGGE REGIONALE 16/12/2005 n° 38)</h2>
<h4>PARTE I - LEGGE REGIONALE 16/12/2005 n° 38)</h4></main></body></html>"""


def _fn(tool):
    return getattr(tool, "fn", tool)


class _Site:
    """The BURAT as a transport: path -> HTML, every request recorded."""

    def __init__(self, pages: dict[str, object]):
        self.pages = pages
        self.requests: list[httpx.Request] = []

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = self.pages.get(request.url.path)
        if callable(body):
            body = body(request)
        if body is None:
            return httpx.Response(404, text="")
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=UTF-8"})

    def active(self):
        real = httpx.AsyncClient

        def client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(self._answer)
            return real(*args, **kwargs)

        return patch("src.tools.abruzzo.httpx.AsyncClient", side_effect=client)


async def _call(tool, *args, **kwargs) -> dict:
    return json.loads(await _fn(tool)(*args, **kwargs))


# --- URLs -------------------------------------------------------------------

def test_search_url_query_is_encoded():
    url = _search_url("zona agricola", "2023-01-01", "2023-12-31", 1)
    assert "cerca_testo=zona+agricola" in url and "min=2023-01-01" in url and "page=1" in url


@pytest.mark.parametrize("href", [
    "/node/708", "/bollettino/75827/storico", FILES + "lr58.pdf", "/bollettini/ordinario-50-2023",
])
def test_accepted_resources(href):
    assert _safe_url(href) == HOST + href


@pytest.mark.parametrize("href", [
    "https://evil.example/documento.pdf", "//evil.example/node/1", "http://bura.regione.abruzzo.it/node/1",
    HOST + ":8443/node/1", "https://u:p@bura.regione.abruzzo.it/node/1", "/admin", "/node/1/edit",
    "/search/node", "/cerca",
])
def test_refused_resources(href):
    assert _safe_url(href) is None


@pytest.mark.parametrize("href", [ARCHIVE, ARCHIVE.replace("archivio_bura", "ARCHIVIO_BURA"),
                                  FILES + "../../../archivio_bura/2019/x.pdf"])
def test_archive_excluded_by_robots_is_never_requested(href):
    assert _safe_url(href) is None


# --- parsing ----------------------------------------------------------------

def test_search_page_lists_only_the_result_bulletins():
    links = _bulletin_links(_search_page(CURRENT, 1))
    assert links == [{"titolo": "Ordinario n. 50/2023", "descrizione": "Data: 20/12/2023",
                      "url": HOST + "/node/708"}]
    assert _total(_search_page(CURRENT, 1)) == 1


def test_historical_results_are_merged_and_their_laws_identified():
    (link,) = _bulletin_links(_search_page(HISTORICAL, 2))
    # The law cited inside a title (n. 2/2019) is not a law of the bulletin.
    assert link["leggi"] == ["LEGGE REGIONALE 10.12.2019, N. 44", "LEGGE REGIONALE 10.12.2019, N. 45"]


def test_law_entry_and_its_text_attachment():
    (law,) = _law_entries(BULLETIN, HOST + "/node/708")
    assert law["titolo"] == "Legge regionale 20 Dicembre 2023 n. 58"
    assert law["descrizione"] == "Nuova legge urbanistica sul governo del territorio"
    assert law["url_documento"].endswith("atto-promulg-l-r-n-58.pdf")
    assert _law_text_url(law).endswith("v100-01-signed.pdf")


def test_law_without_attachment_falls_back_to_the_main_pdf():
    assert _law_text_url({"url_documento": "x.pdf", "allegati": [{"titolo": "Cartografia", "url": "y"}]}) == "x.pdf"


def test_other_acts_and_errata_are_not_laws():
    acts = _act_entries(BULLETIN, HOST + "/node/708")
    assert [_is_law(a) for a in acts] == [True, False, False]
    assert acts[1]["descrizione"] == "Variante ex art. 77 della L.R. 58/2023"


def test_historical_page_prints_each_act_twice():
    acts = _law_entries(BULLETIN_2005, HOST + "/bollettino/17629/storico")
    assert len(acts) == 1 and _match_law(acts[0]["titolo"], 38, 2005)
    assert acts[0]["url_documento"] == ""


def test_match_law_is_exact():
    title = "Legge regionale 20 Dicembre 2023 n. 58"
    assert _match_law(title, 58, 2023)
    assert not _match_law(title, 5, 2023)
    assert not _match_law(title, 58, 2024)
    assert not _match_law("Deliberazione n. 58 del 2023", 58, 2023)


@pytest.mark.parametrize("text,expected", [
    ("Modifiche alla legge regionale 20 dicembre 2023, n. 58", True),
    ("art. 77 della L.R. 58/2023", True),
    ("LEGGE REGIONALE 58 DEL 20 DICEMBRE 2023 ART. 77", True),
    ("L.R. n. 58 del 20.12.2023", True),
    ("modifica delle leggi regionali 2/2003, 58/2023 e 20/2025", True),
    ("L.R. 158/2023", False),
    ("L.R. 58/2022", False),
    ("Determinazione 58/2023", False),
])
def test_citation_forms(text, expected):
    assert _cites_law(text, 58, 2023) is expected


def test_article_extraction():
    text = "Art. 7 \n(Uno)\n1. Si rinvia all'art. 77 .\nArt. 77 \n(Varianti)\n1. Testo\nArt. 77-bis\n(Altro)\n2. Fine"
    assert _article(text, "77") == ("Art. 77 \n(Varianti)\n1. Testo", 1)
    assert _article(text, "77 bis")[0].endswith("2. Fine")
    assert _article(text, "99") == ("", 0)


# --- tools ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_search_by_number_uses_the_order_the_site_matches():
    site = _Site({"/cerca": _search_page(CURRENT, 1), "/node/708": BULLETIN})
    with site.active():
        out = await _call(cerca_leggi_regione_abruzzo, anno=2023, numero=58)
    assert out["esito"] == "risultati" and out["ricerca_completa"] is True
    assert out["leggi"][0]["url_testo"].endswith("v100-01-signed.pdf")
    assert [e["titolo"] for e in out["errata_corrige"]] == ["Errata Corrige - Legge regionale 20 dicembre 2023 n. 58"]
    params = site.requests[0].url.params
    assert params["cerca_testo"] == "legge regionale 2023 n. 58"
    assert (params["min"], params["max"]) == ("2023-01-01", "2024-03-31")
    assert len(site.requests) == 2


@pytest.mark.asyncio
async def test_search_by_words_separates_unrelated_laws():
    site = _Site({"/cerca": _search_page(CURRENT, 1), "/node/708": BULLETIN})
    with site.active():
        related = await _call(cerca_leggi_regione_abruzzo, "governo del territorio")
        unrelated = await _call(cerca_leggi_regione_abruzzo, "contratti di fiume")
    assert len(related["leggi"]) == 1
    assert unrelated["leggi"] == []
    assert unrelated["altre_leggi_negli_stessi_bollettini"] == ["Legge regionale 20 Dicembre 2023 n. 58"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {}, {"numero": 58}, {"anno": 2023}, {"anno": 1800, "numero": 1}, {"query": "x" * 181},
])
async def test_search_invalid_input_makes_no_request(kwargs):
    site = _Site({})
    with site.active():
        out = await _call(cerca_leggi_regione_abruzzo, **kwargs)
    assert out["esito"] == "input_non_valido" and site.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("page", [
    lambda request: httpx.Response(302, headers={"location": "https://evil.example/"}),
    lambda request: httpx.Response(404, text=""),
    "<html><body>Sito in manutenzione</body></html>",
])
async def test_source_failure_is_never_reported_as_zero_results(page):
    with _Site({"/cerca": page}).active():
        out = await _call(cerca_leggi_regione_abruzzo, "urbanistica")
    assert out["esito"] == "fonte_non_disponibile" and out["errore"]


@pytest.mark.asyncio
async def test_unreachable_source():
    with patch("src.tools.abruzzo._lookup", new=AsyncMock(side_effect=httpx.ConnectTimeout(""))):
        out = await _call(cerca_leggi_regione_abruzzo, "urbanistica")
    assert out["esito"] == "fonte_non_disponibile" and out["errore"] == "ConnectTimeout"


@pytest.mark.asyncio
async def test_unread_bulletin_makes_the_search_incomplete():
    with _Site({"/cerca": _search_page(CURRENT, 1)}).active():
        out = await _call(cerca_leggi_regione_abruzzo, "urbanistica")
    assert out["ricerca_completa"] is False and out["errori_dettaglio"]


@pytest.mark.asyncio
async def test_reader_opens_the_text_not_the_promulgation():
    site = _Site({"/cerca": _search_page(CURRENT, 1), "/node/708": BULLETIN})
    reader = AsyncMock(return_value=("Art. 1\n(Oggetto)\n1. A\nArt. 2\n(Altro)\n2. B", False))
    with site.active(), patch("src.tools.abruzzo._pdf_text", new=reader):
        out = await _call(leggi_legge_regione_abruzzo, 58, 2023, articolo="2")
        missing = await _call(leggi_legge_regione_abruzzo, 58, 2023, articolo="9")
    assert reader.await_args_list[0].args[0].endswith("v100-01-signed.pdf")
    assert out["testo"] == "Art. 2\n(Altro)\n2. B" and out["errata_corrige"]
    assert out["url_atto_promulgazione"].endswith("atto-promulg-l-r-n-58.pdf")
    assert "Non è il testo coordinato vigente" in out["avvertenza"]
    assert missing["esito"] == "articolo_non_individuato"


@pytest.mark.asyncio
async def test_reader_pagination():
    text = "x" * (abruzzo.MAX_TEXT_CHUNK + 5)
    with patch("src.tools.abruzzo._pdf_text", new=AsyncMock(return_value=(text, False))):
        first = await _call(leggi_legge_regione_abruzzo, 58, 2023, url_documento=FILES + "a.pdf")
        last = await _call(leggi_legge_regione_abruzzo, 58, 2023, url_documento=FILES + "a.pdf",
                           da_carattere=first["prossimo_da_carattere"])
    assert len(last["testo"]) == 5 and last["prossimo_da_carattere"] is None


@pytest.mark.asyncio
async def test_historical_law_is_pointed_to_not_downloaded():
    site = _Site({"/cerca": _search_page(HISTORICAL, 2)})
    with site.active():
        found = await _call(leggi_legge_regione_abruzzo, 44, 2019)
        absent = await _call(leggi_legge_regione_abruzzo, 2, 2019)
    assert found["esito"] == "consultare_bollettino"
    assert found["bollettini_da_aprire"][0]["url"] == HOST + "/bollettino/75827/storico"
    assert absent["esito"] == "documento_non_individuato"
    assert not any("archivio_bura" in r.url.path for r in site.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://bad.example/doc.pdf", ARCHIVE, "/node/708"])
async def test_reader_rejects_other_documents(url):
    out = await _call(leggi_legge_regione_abruzzo, 58, 2023, url_documento=url)
    assert out["esito"] == "input_non_valido"


@pytest.mark.asyncio
async def test_pdf_must_be_a_pdf():
    page = httpx.Response(200, text="<html>errore</html>")
    with _Site({FILES + "a.pdf": page}).active():
        out = await _call(leggi_legge_regione_abruzzo, 58, 2023, url_documento=FILES + "a.pdf")
    assert out["esito"] == "lettura_non_riuscita"


@pytest.mark.asyncio
async def test_amendments_separate_laws_from_other_acts_and_never_claim_vigency():
    amending = BULLETIN.replace("20 Dicembre 2023 n. 58", "3 luglio 2026 n. 13").replace(
        "Nuova legge urbanistica sul governo del territorio", "Modifiche alla L.R. 58/2023")
    site = _Site({"/cerca": _search_page(CURRENT, 1), "/node/708": amending})
    with site.active():
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023)
        empty = await _call(verifica_modifiche_legge_abruzzo, 7, 2023)
    assert [a["titolo"] for a in out["leggi_che_la_citano"]] == ["Legge regionale 3 luglio 2026 n. 13"]
    assert "Deliberazione n. 752 del 13.11.2023" in [a["titolo"] for a in out["altri_atti_che_la_citano"]]
    assert empty["esito"] == "ricerca_indicativa" and empty["leggi_che_la_citano"] == []
    assert "NON" in empty["avvertenza"]
