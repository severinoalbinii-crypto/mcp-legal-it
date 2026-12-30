"""Unit tests of the Court of Auditors links: every expected address is quoted by a third party."""

import json
from urllib.parse import unquote

import pytest

from src.tools import corte_conti
from src.tools.corte_conti import link_corte_conti

DETAIL = "https://banchedati.corteconti.it/documentDetail/"


def _call(*args, **kwargs) -> dict:
    return json.loads(getattr(link_corte_conti, "fn", link_corte_conti)(*args, **kwargs))


@pytest.mark.parametrize("args, path", [
    ((95, 2026, "Abruzzo"), "ABRUZZO/SENTENZA/95/2026"),
    ((787, 2012, "Sezione giurisdizionale per la Regione Puglia"), "PUGLIA/SENTENZA/787/2012"),
    ((14, 2012, "Trento"), "TRENTINO ALTO ADIGE - TN/SENTENZA/14/2012"),
    ((798, 2012, "Terza sezione centrale di appello"), "TERZA SEZIONE CENTRALE DI APPELLO/SENTENZA/798/2012"),
    ((798, 2012, "Sez. III centrale d'appello"), "TERZA SEZIONE CENTRALE DI APPELLO/SENTENZA/798/2012"),
    ((280, 2012, "Sezione di appello per la Sicilia"), "SEZIONE DI APPELLO PER LA SICILIA/SENTENZA/280/2012"),
    ((131, 2026, "Sicilia"), "SICILIA/SENTENZA/131/2026"),
    ((141, 2025, "Abruzzo", "PAR"), "SRCABR/141/2025/PAR"),
    ((101, 2019, "controllo Calabria", "prsp"), "SRCCAL/101/2019/PRSP"),
    ((10, 2026, "Sezione delle Autonomie", "QMIG"), "SEZAUT/10/2026/QMIG"),
    ((16, 2019, "Sezioni riunite in sede di controllo", "RQ"), "SSRRCO/16/2019/RQ"),
    ((1, 2023, "Emilia-Romagna", "PAR"), "SRCERO/1/2023/PAR"),
    ((289, 2026, "SRCLOM", "PAR"), "SRCLOM/289/2026/PAR"),
])
def test_link_from_the_references_of_an_act(args, path):
    out = _call(*args)
    assert unquote(out["url"]) == DETAIL + path and " " not in out["url"]
    assert out["esistenza_verificata"] is False and "non è stato letto" in out["avvertenza"]


@pytest.mark.parametrize("args", [
    (5, 2024, "Sardegna", "PAR"),          # no verified code
    (5, 2024, "sezione centrale di appello"),  # which of the three
    (5, 2024, "Trentino Alto Adige"),      # Trento or Bolzano
    (5, 2024, "Abruzzo e Molise"), (5, 2024, ""),
])
def test_a_doubtful_section_gives_no_link(args):
    out = _call(*args)
    assert out["esito"] == "sezione_non_riconosciuta" and "url" not in out


@pytest.mark.parametrize("args", [
    (0, 2024, "Abruzzo"), (5, 1980, "Abruzzo"), (5, 2999, "Abruzzo"), (5, 2024, "Abruzzo", "PAR/../x"),
])
def test_invalid_input(args):
    assert _call(*args)["esito"] == "input_non_valido"


def test_every_region_is_recognised_by_its_own_name():
    for region in corte_conti._REGIONS:
        assert corte_conti._court(corte_conti._plain(region)) == region


def test_the_portal_is_never_contacted():
    """Its robots.txt excludes automated access."""
    source = open(corte_conti.__file__, encoding="utf-8").read()
    assert not any(word in source for word in ("httpx", "requests", "urlopen", "playwright"))
    from src.lib import _egress
    assert not _egress.is_allowed(corte_conti.HOME)
