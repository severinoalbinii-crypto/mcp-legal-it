"""The title «Avv.» appears once in the documents, however the caller writes the name."""

import pytest

from src.lib._nomi import con_titolo_avv, senza_titolo_avv


@pytest.mark.parametrize("nome, atteso", [
    ("Mario Rossi", "Avv. Mario Rossi"),
    ("Avv. Mario Rossi", "Avv. Mario Rossi"),
    (" avv Mario Rossi ", "Avv. Mario Rossi"),
    ("AVV.MARIO ROSSI", "Avv. MARIO ROSSI"),
    ("Avv. Avv. Mario Rossi", "Avv. Mario Rossi"),
    ("Avvocato Mario Rossi", "Avv. Mario Rossi"),
    ("Avvocata Anna Bianchi", "Avv. Anna Bianchi"),
    ("Avv.to Mario Rossi", "Avv. Mario Rossi"),
    ("Avv. Tommaso Totti", "Avv. Tommaso Totti"),
    ("Avv. Prof. Mario Rossi", "Avv. Prof. Mario Rossi"),
    ("Prof. Avv. Mario Rossi", "Prof. Avv. Mario Rossi"),
    ("Prof.ssa Avv. Anna Bianchi", "Prof.ssa Avv. Anna Bianchi"),
    ("Avv.ti Mario Rossi e Anna Bianchi", "Avv.ti Mario Rossi e Anna Bianchi"),
    ("Avvantaggiato Luigi", "Avv. Avvantaggiato Luigi"),
    ("Drago Avvenuti", "Avv. Drago Avvenuti"),
    ("[AVVOCATO]", "Avv. [AVVOCATO]"),
])
def test_titolo_una_sola_volta(nome, atteso):
    assert con_titolo_avv(nome) == atteso


def test_senza_titolo():
    assert senza_titolo_avv("Avv. Mario Rossi") == senza_titolo_avv("Mario Rossi") == "Mario Rossi"


def _testi(nome):
    import src.server  # noqa: F401  (registers every tool module)
    from src.tools import atti_giudiziari as ag
    from src.tools import fatturazione_avvocati as fa

    def chiama(fn, **kwargs):
        return str(getattr(fn, "fn", fn)(**kwargs))

    causa = dict(avvocato=nome, parte="Alfa Srl", tribunale="Tribunale di Teramo", rg_numero="1/2026")
    procura = dict(parte="Alfa Srl", avvocato=nome, cf_avvocato="RSSMRA80A01L103K", foro="Teramo", oggetto_causa="credito")
    return {
        "fascicolo": chiama(ag.fascicolo_di_parte, **causa, controparte="Beta Srl"),
        "procura": chiama(ag.procura_alle_liti, **procura),
        "procura_mediazione": chiama(ag.procura_alle_liti, **procura, tipo="mediazione"),
        "attestazione": chiama(
            ag.attestazione_conformita, avvocato=nome, tipo_documento="sentenza", estremi_originale="n. 1/2026"
        ),
        "relata": chiama(
            ag.relata_notifica_pec, avvocato=nome, destinatario="Beta Srl", pec_destinatario="beta@pec.esempio.it",
            atto_notificato="atto di citazione", data_invio="2026-09-01",
        ),
        "note": chiama(ag.note_trattazione_scritta, **causa, giudice="dott. Verdi", conclusioni="accoglimento"),
        "istanza": chiama(ag.istanza_visibilita_fascicolo, **causa),
        "notula": chiama(fa.modello_notula, tipo_procedimento="precetto", avvocato=nome, cliente="Alfa", valore_causa=20000),
    }


def test_documenti_identici_con_o_senza_titolo():
    con, senza = _testi("Avv. Mario Rossi"), _testi("Mario Rossi")
    for documento, testo in con.items():
        assert "Avv. Mario Rossi" in testo and "Avv. Avv." not in testo, documento
        # Only the echoed argument may differ
        assert testo.replace("'avvocato': 'Avv. Mario", "'avvocato': 'Mario") == senza[documento], documento


def test_nessun_titolo_scritto_a_mano_negli_strumenti():
    import pathlib
    import re

    import src.tools

    for file in pathlib.Path(src.tools.__path__[0]).glob("*.py"):
        assert not re.search(r"Avv\. \{", file.read_text(encoding="utf-8")), file.name
