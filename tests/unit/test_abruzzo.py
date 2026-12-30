"""Unit tests of the BURAT tools, without network access.

The markup is reduced from pages read on 29/12/2026: the search page, the current
bulletin page (Ordinario n. 50/2023) and the two historical formats.
"""

import asyncio
from datetime import date
from io import BytesIO
import json
import os
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pypdf import PdfWriter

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


@pytest.fixture(autouse=True)
def _empty_caches():
    """What a test read must not answer for the next one."""
    for cache in (abruzzo._TEXTS, abruzzo._YEARS, abruzzo._ACTS, abruzzo._READING):
        cache.clear()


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


def _law_card(number: int, date: str, subject: str, *, text: bool = True) -> str:
    year = date[-4:]
    base = FILES.replace("2023-12-20", f"{year}-{number:02d}")
    files = f'<a href="{base}promulgazione.pdf">Scarica il documento</a>' if text else ""
    extra = f'<a href="{base}testo.pdf"><span>Articolato</span></a>' if text else ""
    return (f'<div class="card"><h4>Legge regionale {date} n. {number}</h4>'
            f'<p class="card-text">{subject}</p><p>{files}</p><ul><li>{extra}</li></ul></div>')


LAWS = {
    1: "Art. 1\n(Contributi)\n1. Resta fermo quanto previsto dall'articolo 77 della l.r. 58/2023.",
    # An omnibus law: nothing in its title, whole articles of the amended law quoted.
    2: """Art. 1
(Modifiche alla l.r. 10/2011)
1. All'articolo 77 della l.r. 10/2011 le parole "a" sono soppresse.
Art. 2
(Modifiche alla l.r. 58/2023)
1. Alla legge regionale 20 dicembre 2023, n. 58 (Nuova legge urbanistica) sono apportate
le seguenti modifiche:
a) l'articolo 14 è sostituito dal seguente:
"Art. 14
(Titolo citato)
1. Testo.";
b) all'articolo 77, dopo il comma 5 è aggiunto il seguente: "5-bis. Testo nuovo.".
Art. 3
(Entrata in vigore)
1. La presente legge entra in vigore domani.""",
    # It corrects law 2 by its minutes: law 2 had no number yet.
    3: """Art. 1
(Modifiche alla l.r. approvata con verbale del Consiglio regionale 24/1 dell'11 giugno 2026)
1. All'articolo 2 della legge regionale approvata con verbale del Consiglio regionale
24/1 dell'11 giugno 2026 le parole "Testo nuovo" sono sostituite dalle seguenti: "Altro testo".
Art. 2
(Oneri)
1. Dall'applicazione degli articoli 1 e 2 non derivano oneri.""",
    4: "Art. 1\n(Varie)\n1. All'articolo 77 della l.r. 58/1989 la parola \"a\" è soppressa.",
}


def _burat(laws: str):
    """A BURAT whose 2026 bulletin holds `laws`; the earlier years are empty."""
    def search(request):
        since = request.url.params.get("min", "")
        listed = "legge regionale 2026 n." in request.url.params["cerca_testo"] and since.startswith("2026")
        return _search_page(_card("/node/900", "Ordinario n. 1/2026", ""), 1) if listed else _search_page("", 0)

    return _Site({"/cerca": search, "/node/900": f"<html><body><main>{laws}</main></body></html>"})


async def _pdf(url: str):
    number = int(url.split("/")[-2].split("-")[1])
    if url.endswith("promulgazione.pdf"):
        minutes = {2: "24/1 del 11.6.2026"}.get(number, f"99/{number} del 1.2.2026")
        return f"VISTO il verbale del Consiglio Regionale n. {minutes} IL PRESIDENTE", False
    return LAWS[number], False


@pytest.fixture
def amended(monkeypatch):
    """Laws 1-4/2026 on the BURAT."""
    monkeypatch.setattr(abruzzo, "today", lambda: date(2026, 12, 30))
    monkeypatch.setattr(abruzzo, "_pdf_text", _pdf)
    return "".join(_law_card(n, f"{n} luglio 2026", "Disposizioni varie") for n in LAWS)


@pytest.mark.asyncio
async def test_amendments_are_read_in_the_text_of_later_laws(amended):
    with _burat(amended).active():
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023)
    assert [x["legge"] for x in out["leggi_che_la_modificano"]] == ["2/2026"]
    # The article quoted inside the amendment does not split the amending article.
    assert [p["articolo"] for p in out["leggi_che_la_modificano"][0]["passi"]] == ["2"]
    assert [x["legge"] for x in out["leggi_che_la_citano_soltanto"]] == ["1/2026"]
    assert out["ricerca_completa"] is True and out["riprendi_da"] is None
    assert out["leggi_lette"] == ["1/2026", "2/2026", "3/2026", "4/2026"]


@pytest.mark.asyncio
async def test_amendments_of_one_article_and_of_the_law_that_amended_it(amended):
    with _burat(amended).active():
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, articolo="77")
        other = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, articolo="7")
    passage = out["leggi_che_la_modificano"][0]["passi"][0]["brani_sull_articolo_richiesto"]
    assert len(passage) == 1 and "5-bis. Testo nuovo" in passage[0]
    assert [x["legge"] for x in out["modifiche_indirette"]] == ["3/2026"]
    step = out["modifiche_indirette"][0]["passi"][0]
    assert step["tramite"] == "art. 2 L.R. 2/2026" and "[n. 2/2026]" in step["brani"][0]
    assert other["leggi_che_la_modificano"] == [] and other["modifiche_indirette"] == []
    assert [x["legge"] for x in other["leggi_che_modificano_altri_articoli"]] == ["2/2026"]


@pytest.mark.asyncio
async def test_the_check_resumes_where_it_stopped_with_what_it_had_found(amended, monkeypatch):
    monkeypatch.setattr(abruzzo, "TIME_BUDGET", -1)
    monkeypatch.setattr(abruzzo, "_PARALLEL", 2)
    with _burat(amended).active():
        # Out of time before 2024: the list of a year is never skipped.
        begun = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, articolo="77")
        first = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, articolo="77", riprendi_da="2026/1")
        last = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, articolo="77",
                           riprendi_da=first["riprendi_da"])
    assert begun["riprendi_da"] == "2024/1"
    assert first["riprendi_da"] == "2026/3|2/2026:2" and first["ricerca_completa"] is False
    assert "NON FINITA" in first["avvertenza"]
    assert [x["legge"] for x in last["modifiche_indirette"]] == ["3/2026"]
    assert last["ricerca_completa"] is True


@pytest.mark.asyncio
async def test_a_law_not_read_is_named_and_the_check_is_never_complete(amended, monkeypatch):
    async def broken(url):
        if "2026-04" in url:
            raise ValueError("PDF illeggibile")
        return await _pdf(url)

    monkeypatch.setattr(abruzzo, "_pdf_text", broken)
    with _burat(amended.replace("luglio 2026 n. 1<", "luglio 2026 n. 6<")).active():
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023)
        later = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, riprendi_da="2026/7+")
    assert [(x["legge"], x["motivo"]) for x in out["leggi_non_lette"]] == [("4/2026", "PDF illeggibile")]
    assert out["numeri_non_trovati"] == ["1/2026", "5/2026"] and out["ricerca_completa"] is False
    # The gap of an earlier step is not forgotten by the last one.
    assert later["ricerca_completa"] is False and "tappe precedenti" in later["avvertenza"]


@pytest.mark.asyncio
async def test_minutes_that_match_no_law_are_reported(amended, monkeypatch):
    async def other(url):
        text, cut = await _pdf(url)
        return text.replace("24/1 del 11.6.2026", "24/2 del 11.6.2026"), cut

    monkeypatch.setattr(abruzzo, "_pdf_text", other)
    with _burat(amended).active():
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, articolo="77")
    assert [x["legge"] for x in out["richiami_a_leggi_non_identificate"]] == ["3/2026"]
    assert out["modifiche_indirette"] == [] and out["ricerca_completa"] is False


@pytest.mark.asyncio
async def test_a_slow_reading_is_left_to_the_next_call(amended, monkeypatch):
    release = asyncio.Event()
    started: list[str] = []

    async def slow(url):
        started.append(url)
        if "2026-02" in url:
            await release.wait()
        return await _pdf(url)

    monkeypatch.setattr(abruzzo, "_pdf_text", slow)
    monkeypatch.setattr(abruzzo, "HARD_LIMIT", 0)
    with _burat(amended).active():
        first = await _call(verifica_modifiche_legge_abruzzo, 58, 2023)
        release.set()
        second = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, riprendi_da=first["riprendi_da"])
    assert first["riprendi_da"] == "2026/2" and first["leggi_lette"] == ["1/2026"]
    assert [x["legge"] for x in second["leggi_che_la_modificano"]] == ["2/2026"]
    assert len([u for u in started if u.endswith("2026-02/testo.pdf")]) == 1


@pytest.mark.asyncio
async def test_laws_before_the_readable_bulletins_are_never_declared_complete(amended):
    with _burat(amended).active():
        out = await _call(verifica_modifiche_legge_abruzzo, 10, 2011)
    assert [x["legge"] for x in out["leggi_che_la_modificano"]] == ["2/2026"]
    assert out["periodo_solo_titoli"] == "2011-2022" and out["ricerca_completa"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"numero": 0, "anno": 2023}, {"numero": 58, "anno": 2023, "articolo": "settantasette"},
    {"numero": 58, "anno": 2023, "riprendi_da": "2026"}, {"numero": 58, "anno": 2023, "riprendi_da": "2023/1"},
    {"numero": 58, "anno": 2023, "riprendi_da": "2027/1"},
])
async def test_amendments_invalid_input_makes_no_request(kwargs, amended):
    site = _burat(amended)
    with site.active():
        out = await _call(verifica_modifiche_legge_abruzzo, **kwargs)
    assert out["esito"] == "input_non_valido" and site.requests == []


@pytest.mark.asyncio
async def test_amendments_source_failure_is_an_error(amended):
    with _Site({"/cerca": httpx.Response(503)}).active(), patch("src.lib._http.asyncio.sleep", new=AsyncMock()):
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023)
        resumed = await _call(verifica_modifiche_legge_abruzzo, 58, 2023, riprendi_da="2026/1")
    assert out["esito"] == resumed["esito"] == "fonte_non_disponibile"


def test_citations_of_another_act_with_the_same_number():
    cites = lambda text: len(abruzzo._citations(text, 58, 2023))  # noqa: E731
    assert cites("modifiche alle leggi regionali 15/1989, 58/2023") == 1
    assert cites("legge regionale 20 dicembre 2023, n. 58") == 1
    assert cites("alla l.r. 10/2011 e al decreto legislativo 58/2023") == 0
    assert cites("alla l.r. 158/2023 e alla l.r. 58/2013") == 0


def test_an_amendment_is_shown_to_its_end():
    long = "x " * 1500
    text = (f'Art. 12 (Modifiche alla l.r. 58/2023) 1. Alla l.r. 58/2023: k) all\'articolo 77: 1) la lettera k) è '
            f'sostituita dalla seguente: "k) {long}; a) opere di cui all\'articolo 9;"; 3) dopo il comma 5 è inserito '
            'il seguente: "5-bis. Nuovo comma."; l) all\'articolo 78 le parole "a" sono soppresse.')
    (point,) = abruzzo._article_mentions(text, "77", 58, 2023)
    assert "5-bis. Nuovo comma." in point and "articolo 78" not in point and "TAGLIATO" not in point
    (word,) = abruzzo._article_mentions(
        "a) all'articolo 77 della l.r. 58/2023 le parole \"x\" sono soppresse; b) all'articolo 78 altro", "77", 58, 2023)
    assert word.endswith("sono soppresse")
    (cut,) = abruzzo._article_mentions(text.replace(long, long * 3), "77", 58, 2023)
    assert cut.endswith(abruzzo._CUT)


def test_a_law_named_in_the_title_of_another_is_not_changed():
    text = ("Art. 10 (Modifiche alla l.r. 22/2025) 1. Alla legge regionale 1 agosto 2025, n. 22 "
            "(Disposizioni di modifica delle leggi regionali 24/2005 e 58/2023) la parola è soppressa.")
    assert not abruzzo._declares_change(text, abruzzo._citations(text, 58, 2023))
    assert abruzzo._declares_change(text, abruzzo._citations(text, 22, 2025))


def _pdf_bytes(pages: int, filler: int = 0) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if filler:
        writer.add_attachment("allegato.bin", os.urandom(filler))
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("ranges", [True, False])
async def test_pdf_is_read_whole_or_by_parts(ranges, monkeypatch):
    content = _pdf_bytes(3, 900_000)
    monkeypatch.setattr(abruzzo, "_FIRST_PART", 100_000)

    def serve(request):
        if not ranges:
            return httpx.Response(200, content=content)
        start, end = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
        part = content[start:end + 1]
        return httpx.Response(206, content=part, headers={
            "content-range": f"bytes {start}-{start + len(part) - 1}/{len(content)}"})

    site = _Site({FILES + "a.pdf": serve})
    with site.active():
        whole = await abruzzo._pdf_text(HOST + FILES + "a.pdf")
        monkeypatch.setattr(abruzzo, "MAX_PDF_BYTES", 500_000)
        monkeypatch.setattr(abruzzo, "MAX_LARGE_PAGES", 2)
        monkeypatch.setattr(abruzzo, "_BLOCK", 50_000)
        if not ranges:
            with pytest.raises(ValueError, match="15 MB"):
                await abruzzo._pdf_text(HOST + FILES + "a.pdf")
            return
        site.requests.clear()
        large = await abruzzo._pdf_text(HOST + FILES + "a.pdf")
    assert whole == ("", False) and large == ("", True)
    asked = sum(int(b) - int(a) + 1 for a, b in (
        r.headers["range"].removeprefix("bytes=").split("-") for r in site.requests))
    assert asked < len(content)


@pytest.mark.asyncio
async def test_amendments_separate_laws_from_other_acts_and_never_claim_vigency(amended):
    amending = BULLETIN.replace("20 Dicembre 2023 n. 58", "3 luglio 2026 n. 13").replace(
        "Nuova legge urbanistica sul governo del territorio", "Modifiche alla L.R. 58/2023")
    site = _Site({"/cerca": _search_page(CURRENT, 1), "/node/708": amending})
    with site.active():
        out = await _call(verifica_modifiche_legge_abruzzo, 58, 2023)
        empty = await _call(verifica_modifiche_legge_abruzzo, 7, 2023)
    assert [a["titolo"] for a in out["leggi_che_la_citano"]] == ["Legge regionale 3 luglio 2026 n. 13"]
    assert "Deliberazione n. 752 del 13.11.2023" in [a["titolo"] for a in out["altri_atti_che_la_citano"]]
    assert empty["esito"] == "nessuna_modifica_individuata_nei_testi_letti" and empty["leggi_che_la_citano"] == []
    assert "Non è un testo coordinato" in empty["avvertenza"]
