"""What happens when Italgiure cannot be reached.

The site drops connections from cloud data centres, so a published server never gets an
answer: the error has to say so, an outage must never read as "no decisions", and a tax
decision is read from CeRDEF instead, with the source stated.
"""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.lib._result import SearchResult
from src.lib.cerdef.client import EsitoRicerca, ProvvedimentoDetail, ProvvedimentoResult
from src.lib.italgiure.client import SolrSession, describe_failure
from src.tools import italgiure

TOOL = "src.tools.italgiure."
DOWN = httpx.ConnectTimeout("")


def _doc(numero: str = "9800", data: str = "11/04/2024", ente: str = "Corte di Cassazione"):
    return ProvvedimentoResult(
        guid="{6D768D25-E938-49E3-80F7-6A54CE56DF20}",
        estremi=f"Sentenza del {data} n. {numero} - {ente} - Sezione/Collegio 5",
        titoli="", ente=ente, data=data,
    )


def _cerdef(*docs):
    detail = ProvvedimentoDetail(guid="g", estremi="Sentenza n. 9800", massima="", testo_integrale="TESTO CERDEF")
    return (
        patch(TOOL + "search_giurisprudenza", AsyncMock(return_value=EsitoRicerca(list(docs), len(docs), len(docs)))),
        patch(TOOL + "fetch_provvedimento", AsyncMock(return_value=detail)),
    )


def _italgiure_down():
    return patch.object(SolrSession, "__aenter__", AsyncMock(side_effect=DOWN))


async def _leggi(**kwargs) -> str:
    fn = getattr(italgiure.leggi_sentenza, "fn", italgiure.leggi_sentenza)
    return await fn(9800, 2024, **kwargs)


def test_a_timeout_with_no_text_is_still_explained():
    text = describe_failure(DOWN)
    assert "ConnectTimeout" in text and "Non equivale a zero risultati" in text


async def test_unreachable_italgiure_reads_the_decision_from_cerdef_and_says_so():
    search, fetch = _cerdef(_doc())
    with _italgiure_down(), search as asked, fetch:
        out = await _leggi()
    assert "TESTO CERDEF" in out and "Fonte: CeRDEF" in out and "non è raggiungibile" in out
    assert asked.await_args.kwargs["ente"] == "corte_suprema"


@pytest.mark.parametrize("doc", [
    _doc(numero="19800"), _doc(numero="98001"), _doc(data="11/04/2023"), _doc(ente="Corte Costituzionale"),
])
async def test_a_different_decision_is_never_served(doc):
    search, fetch = _cerdef(doc)
    with _italgiure_down(), search, fetch as read:
        out = await _leggi()
    read.assert_not_awaited()
    assert out.startswith("**Errore**") and "non prova che la decisione non esista" in out


@pytest.mark.parametrize("filtro", [{"archivio": "penale"}, {"sezione": "L"}, {"sezione": "3"}])
async def test_decisions_cerdef_cannot_hold_are_not_looked_up_there(filtro):
    search, fetch = _cerdef(_doc())
    with _italgiure_down(), search as asked, fetch:
        out = await _leggi(**filtro)
    asked.assert_not_awaited()
    assert "ConnectTimeout" in out


async def test_both_sources_down_is_an_error():
    with _italgiure_down(), patch(TOOL + "search_giurisprudenza", AsyncMock(side_effect=httpx.ReadTimeout(""))):
        out = await _leggi()
    assert out.startswith("**Errore**") and "Anche la ricerca su CeRDEF non è riuscita (ReadTimeout)" in out


async def test_a_decision_older_than_the_archive_is_read_from_cerdef():
    search, fetch = _cerdef(_doc())
    missing = SearchResult(success=False, source="italgiure", error_type="no_results", results_text="non trovata")
    with patch(TOOL + "_leggi_sentenza_impl", AsyncMock(return_value=missing)), search, fetch:
        out = await _leggi()
    assert "Non è su Italgiure" in out and "TESTO CERDEF" in out


async def test_search_outage_points_to_cerdef():
    with patch(TOOL + "solr_query", AsyncMock(side_effect=DOWN)):
        result = await italgiure._cerca_giurisprudenza_impl("IMU alloggi sociali")
        esplora = await italgiure._esplora_impl("IMU")
    assert "cerca_giurisprudenza_tributaria" in result.to_str() and "ConnectTimeout" in result.to_str()
    assert "ConnectTimeout" in esplora


async def test_article_search_during_an_outage_is_not_no_results():
    class Massima:
        testo = "responsabilità extracontrattuale"

    brocardi = type("B", (), {"error": "", "massime": [Massima()]})()
    with (
        patch(TOOL + "fetch_brocardi", AsyncMock(return_value=brocardi)),
        patch(TOOL + "parse_massime_references", return_value=[{"numero": 9800, "anno": 2024}]),
        patch(TOOL + "solr_query", AsyncMock(side_effect=DOWN)),
        _italgiure_down(),
    ):
        result = await italgiure._giurisprudenza_articolo_impl("art. 2043 c.c.")
    assert result.error_type == "source_down"


async def test_a_failed_session_closes_its_client():
    with patch.object(httpx.AsyncClient, "get", AsyncMock(side_effect=DOWN)):
        session = SolrSession()
        with pytest.raises(httpx.ConnectTimeout):
            await session.__aenter__()
    assert session._client is None
