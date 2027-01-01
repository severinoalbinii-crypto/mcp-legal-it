"""Every hand-maintained table has to say how current it is, and say it out loud.

A reader of this project put the risk plainly: the calculations rest on tables
typed by hand, and one of them will eventually be out of date. These tests hold
the two halves of the answer in place — the declaration on the table, and the
line the tool prints next to the number it derived from it.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from src.lib import _data
from src.lib._data import (
    AUTOMATIC,
    MANUAL,
    UNVERIFIED,
    DATA_DIR,
    all_datasets,
    footer,
    sourced,
    vintage,
)

VERIFICHE = {AUTOMATIC, MANUAL, UNVERIFIED}


@pytest.mark.parametrize("dataset", all_datasets())
def test_every_table_declares_a_vintage(dataset):
    payload = json.loads((DATA_DIR / f"{dataset}.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict), (
        f"{dataset}.json is a bare list and cannot carry `_vintage`; "
        "wrap it in an object as codici_ateco/codici_ruolo are"
    )
    assert "_vintage" in payload, f"{dataset}.json non dichiara `_vintage`"


@pytest.mark.parametrize("dataset", all_datasets())
def test_vintage_fields_are_well_formed(dataset):
    v = vintage(dataset)
    assert v.verifica in VERIFICHE, f"{dataset}: verifica '{v.verifica}' non riconosciuta"
    assert v.fonte and v.fonte != "fonte non dichiarata", f"{dataset}: fonte mancante"
    for campo in (v.aggiornato_al, v.copre_fino_a):
        assert campo is None or isinstance(campo, date)
    assert v.tolleranza_giorni >= 0


@pytest.mark.parametrize("dataset", all_datasets())
def test_declared_coverage_has_not_elapsed(dataset):
    """Mirrors the CI gate: a stated period must still be running.

    A table marked `da_verificare` is a known gap, tracked as a warning by
    `scripts/update-data.py`; it is not this test's business. A table that
    claims a period and has outlived it is a wrong answer waiting to happen.

    One exception, with a deadline: a table whose source has not published the new
    figures yet says so (`in_attesa_entro`), and its tools go on refusing.
    """
    v = vintage(dataset)
    if v.verifica == UNVERIFIED:
        pytest.skip("gap noto, sorvegliato da update-data.py come warning")
    if v.in_attesa():
        pytest.skip(f"atto non ancora pubblicato, atteso entro il {v.in_attesa_entro}")
    assert not v.scaduto(), (
        f"{dataset}: copre fino al {v.copre_fino_a} (tolleranza {v.tolleranza_giorni}gg) "
        "— riconciliare con la fonte"
    )


@pytest.mark.parametrize("dataset", all_datasets())
def test_a_declared_wait_is_short(dataset):
    """The exception above cannot become a way to mute the gate."""
    v = vintage(dataset)
    if v.in_attesa_entro is not None:
        assert v.copre_fino_a is not None and 0 < (v.in_attesa_entro - v.copre_fino_a).days <= 60


def test_waiting_ends_on_its_day_and_never_hides_the_expiry():
    v = _data.Vintage("x", None, date(2026, 12, 31), "fonte", MANUAL, in_attesa_entro=date(2027, 2, 15))
    assert not v.in_attesa(date(2026, 12, 31))  # still covered
    assert v.in_attesa(date(2027, 2, 15)) and v.scaduto(date(2027, 2, 15))
    assert not v.in_attesa(date(2027, 2, 16))


async def test_a_waiting_table_still_refuses_a_figure_about_today(monkeypatch):
    from fastmcp import Client

    from src.server import mcp

    monkeypatch.setenv("LEGAL_TODAY", "2027-01-15")
    assert vintage("inps_parametri").in_attesa()
    async with Client(mcp) as client:
        r = await client.call_tool("calcolo_naspi", {
            "retribuzione_media_mensile": 2000, "settimane_contributive": 100, "eta_anni": 40},
            raise_on_error=False)
    assert "dati_non_affidabili" in r.content[0].text


def test_unverified_table_says_so_instead_of_staying_silent():
    # The reconciliation run of 2026-09-20 (ISTAT catastal codes, DM 32/2012
    # role codes, the three CCNL notice tables) left only two hand-maintained
    # tables without an established source: this pin watches one of them.
    v = vintage("codici_ateco")
    assert v.verifica == UNVERIFIED
    assert "non verificate" in v.to_line()
    assert "prima dell'uso in un atto" in v.to_line()


def test_footer_renders_one_line_per_table():
    out = footer("tassi_legali", "tegm")
    assert out.startswith("\n\n> **Dati applicati**")
    assert out.count("\n> - ") == 2


def test_sourced_appends_to_a_string_return():
    @sourced("tassi_legali")
    def tool() -> str:
        return "Totale: 1.234,56 EUR"

    out = tool()
    assert out.startswith("Totale: 1.234,56 EUR")
    assert "Dati applicati" in out


def test_sourced_adds_a_key_to_a_dict_return_without_disturbing_it():
    @sourced("tegm")
    def tool() -> dict:
        return {"soglia": 12.5}

    out = tool()
    assert out["soglia"] == 12.5
    assert out["dati_applicati"] == [vintage("tegm").to_line()]


def test_sourced_keeps_the_signature_fastmcp_builds_its_schema_from():
    import inspect

    @sourced("tegm")
    def tool(capitale: float, tasso: float = 1.0) -> dict:
        """Docstring che l'LLM deve continuare a vedere."""
        return {}

    sig = inspect.signature(tool)
    assert list(sig.parameters) == ["capitale", "tasso", _data.CONSENT_PARAM], (
        "the tool's own parameters, in order, plus the one by which a caller can "
        "settle for a lower grade instead of being refused"
    )
    assert sig.parameters[_data.CONSENT_PARAM].default is None, (
        "it is optional: a call that says nothing gets the refusal it always got"
    )
    assert tool.__doc__.startswith("Docstring")
    assert f"{_data.CONSENT_PARAM}:" in tool.__doc__, (
        "and documented, because a model reads the schema this docstring builds"
    )
    assert tool.__sourced_datasets__ == ("tegm",)


def test_a_real_tool_carries_its_table_vintage():
    from src.tools.tassi_interessi import interessi_legali

    out = interessi_legali(
        capitale=1000.0, data_inizio="2024-01-01", data_fine="2024-06-30"
    )
    assert "dati_applicati" in out, "il tool non espone la provenienza della tabella"
    assert any("tassi legali" in r for r in out["dati_applicati"])


async def test_costo_lavoro_2027_does_not_wait_for_naspi(monkeypatch):
    """Contribution bands come out in December, NASpI in January: one must not block the other."""
    from fastmcp import Client

    from src.server import mcp

    monkeypatch.setenv("LEGAL_TODAY", "2027-01-15")
    async with Client(mcp) as client:
        r = (await client.call_tool("costo_lavoro", {"retribuzione_lorda_annua": 60000})).data
    # INPS circ. 134/2026 all. 2: 60.000 - 58.023 = 1.977 x 1%; 60.000 x 9,19% = 5.514
    assert r["contributo_aggiuntivo_1_pct"] == 19.77 and r["contributi_dipendente"] == 5533.77


async def test_expired_pension_table_refuses_only_what_depends_on_it(monkeypatch):
    from fastmcp import Client

    from src.server import mcp

    monkeypatch.setenv("LEGAL_TODAY", "2028-01-02")
    async with Client(mcp) as client:
        async def esito(**args):
            r = await client.call_tool("pignoramento_stipendio", {"stipendio_netto_mensile": 1500, **args},
                                       raise_on_error=False)
            return r.content[0].text
        assert "dati_non_affidabili" in await esito(pensione=True)
        assert '"importo_pignorabile":300.0' in (await esito()).replace(" ", "")
        fornito = await esito(pensione=True, assegno_sociale_mensile=580.0)
        assert '"importo_pignorabile":68.0' in fornito.replace(" ", "")
