"""Live smoke gate for the BURAT tools: run with `pytest -m live`.

The unit tests use saved markup, and the first version of these tools passed
every one of them while finding nothing on the real site.
"""

import json

import pytest

from src.tools.abruzzo import cerca_leggi_regione_abruzzo, leggi_legge_regione_abruzzo

pytestmark = [pytest.mark.live, pytest.mark.asyncio]


def _fn(tool):
    return getattr(tool, "fn", tool)


async def test_law_is_found_by_number():
    out = json.loads(await _fn(cerca_leggi_regione_abruzzo)(anno=2023, numero=58))
    assert out["leggi"][0]["titolo"].casefold() == "legge regionale 20 dicembre 2023 n. 58"


async def test_article_comes_from_the_law_not_from_the_promulgation():
    out = json.loads(await _fn(leggi_legge_regione_abruzzo)(58, 2023, articolo="77"))
    assert out["esito"] == "testo_estratto"
    assert "Variazione degli strumenti urbanistici" in out["testo"]
