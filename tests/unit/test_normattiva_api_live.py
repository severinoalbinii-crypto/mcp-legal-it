"""Live check of the Normattiva OpenData API against known periods in force.

Run with ``pytest -m live tests/unit/test_normattiva_api_live.py`` (needs
api.normattiva.it and www.normattiva.it). The expected periods were read on
Normattiva on 2026-12-20; a later amendment can move the open-ended ones.
"""

import json

import pytest

import src.server  # noqa: F401
from src.tools.legal_citations import _cite_law_impl

pytestmark = pytest.mark.live


async def _json(ref, vigenza=""):
    return json.loads(await _cite_law_impl(ref, formato="json", vigenza=vigenza))


async def test_art19_l241_on_2009_is_the_dia_version():
    j = await _json("art. 19 L. 241/1990", "2009-01-01")
    assert j["periodo_vigenza"] == {"dal": "2005-05-15", "al": "2009-07-03"}
    assert "Dichiarazione di inizio attivita" in j["testo"]


async def test_art19_l241_original_text():
    j = await _json("art. 19 L. 241/1990", "originale")
    assert j["fonte"] == "normattiva-api"
    assert j["periodo_vigenza"] == {"dal": "1990-09-02", "al": "1992-06-10"}
    assert "Con regolamento adottato" in j["testo"]


async def test_tu_edilizia_republication_is_not_picked():
    # DPR 380/2001 is listed twice (GU 245 and the republication in GU 266):
    # only the publication with a real interval may be used.
    j = await _json("art. 36 DPR 380/2001", "2019-01-01")
    assert j["periodo_vigenza"] == {"dal": "2016-12-11", "al": "2024-05-29"}


async def test_article_absent_from_original_text():
    j = await _json("art. 36-bis DPR 380/2001", "originale")
    assert not j["testo"] and "non presente nel testo originale" in j["errore"]
