"""The title «Avv.» appears once in the documents, however the caller writes the name."""

import pytest

from src.lib._nomi import Legale, con_titolo_avv, senza_titolo_avv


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
    ("Avvocati Rossi e Bianchi", "Avv.ti Rossi e Bianchi"),
    ("Avv.ssa Anna Bianchi", "Avv.ssa Anna Bianchi"),
    ("avv. ssa Anna Bianchi", "Avv.ssa Anna Bianchi"),
    ("Avv. Avv.ssa Anna Bianchi", "Avv.ssa Anna Bianchi"),
    ("Avv. Tiziana Ssali", "Avv. Tiziana Ssali"),
    ("Avv. Tito Tiberi", "Avv. Tito Tiberi"),
    ("Avvantaggiato Luigi", "Avv. Avvantaggiato Luigi"),
    ("Drago Avvenuti", "Avv. Drago Avvenuti"),
    ("[AVVOCATO]", "Avv. [AVVOCATO]"),
])
def test_titolo_una_sola_volta(nome, atteso):
    assert con_titolo_avv(nome) == atteso


def test_senza_titolo():
    assert senza_titolo_avv("Avv. Mario Rossi") == senza_titolo_avv("Mario Rossi") == "Mario Rossi"


@pytest.mark.parametrize("nome, articolo, a, da, sottoscritto", [
    ("Mario Rossi", "l'Avv. Mario Rossi", "all'Avv. Mario Rossi", "dall'Avv. Mario Rossi", "Il sottoscritto"),
    ("Anna Bianchi", "l'Avv. Anna Bianchi", "all'Avv. Anna Bianchi", "dall'Avv. Anna Bianchi", "Il sottoscritto"),
    ("Avvocata Anna Bianchi", "l'Avv. Anna Bianchi", "all'Avv. Anna Bianchi", "dall'Avv. Anna Bianchi", "La sottoscritta"),
    ("Avv.ssa Anna Bruni", "l'Avv.ssa Anna Bruni", "all'Avv.ssa Anna Bruni", "dall'Avv.ssa Anna Bruni", "La sottoscritta"),
    ("Prof. Avv. M. Rossi", "il Prof. Avv. M. Rossi", "al Prof. Avv. M. Rossi", "dal Prof. Avv. M. Rossi", "Il sottoscritto"),
    ("Dott. Avv. M. Rossi", "il Dott. Avv. M. Rossi", "al Dott. Avv. M. Rossi", "dal Dott. Avv. M. Rossi", "Il sottoscritto"),
    ("On. Avv. M. Rossi", "l'On. Avv. M. Rossi", "all'On. Avv. M. Rossi", "dall'On. Avv. M. Rossi", "Il sottoscritto"),
    ("Prof.ssa Avv. A. Bo", "la Prof.ssa Avv. A. Bo", "alla Prof.ssa Avv. A. Bo", "dalla Prof.ssa Avv. A. Bo", "La sottoscritta"),
    ("Avv. Prof.ssa A. Bo", "l'Avv. Prof.ssa A. Bo", "all'Avv. Prof.ssa A. Bo", "dall'Avv. Prof.ssa A. Bo", "La sottoscritta"),
    ("Avv.ti Rossi e Bo", "gli Avv.ti Rossi e Bo", "agli Avv.ti Rossi e Bo", "dagli Avv.ti Rossi e Bo", "I sottoscritti"),
    ("Proff. Avv.ti Rossi e Bo", "i Proff. Avv.ti Rossi e Bo", "ai Proff. Avv.ti Rossi e Bo", "dai Proff. Avv.ti Rossi e Bo", "I sottoscritti"),
    ("[AVVOCATO]", "l'Avv. [AVVOCATO]", "all'Avv. [AVVOCATO]", "dall'Avv. [AVVOCATO]", "Il sottoscritto"),
])
def test_articoli_e_accordo(nome, articolo, a, da, sottoscritto):
    legale = Legale(nome)
    assert (legale.con(), legale.con("a"), legale.con("da"), legale.sottoscritto) == (articolo, a, da, sottoscritto)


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
        **{f"procura_{t}": chiama(ag.procura_alle_liti, **procura, tipo=t) for t in ag._TIPI_PROCURA},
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


@pytest.mark.parametrize("nome, attesi", [
    ("Prof. Avv. Mario Rossi", {
        "fascicolo": ["difesa dal Prof. Avv. Mario Rossi"], "procura": ["DELEGA\\n\\nil Prof. Avv. Mario Rossi, C.F."],
        "procura_mediazione": ["al Prof. Avv. Mario Rossi, C.F."], "attestazione": ["Il sottoscritto Prof. Avv. Mario Rossi"],
    }),
    ("Avv.ssa Anna Bruni", {
        "fascicolo": ["difesa dall'Avv.ssa Anna Bruni"], "procura_mediazione_sostanziale": ["l'Avv.ssa Anna Bruni", "e le conferisce"],
        "attestazione": ["La sottoscritta Avv.ssa Anna Bruni"], "istanza": ["La sottoscritta Avv.ssa Anna Bruni"],
        "relata": ["La sottoscritta Avv.ssa Anna Bruni", "PEC della sottoscritta"], "notula": ["Avv.ssa Anna Bruni"],
    }),
    ("Avv.ti Rossi e Bianchi", {
        "fascicolo": ["difesa dagli Avv.ti Rossi e Bianchi"],
        "procura": ["gli Avv.ti Rossi e Bianchi", "studio dei predetti difensori", "PEC degli stessi"],
        "procura_mediazione": ["agli Avv.ti Rossi e Bianchi", "affinché lo/la assistano", "sottoscrivere come avvocati", "delega i difensori"],
        "procura_mediazione_sostanziale": ["i delegati sono a conoscenza", "e conferisce loro tutti"],
        "procura_negoziazione": ["affinché lo/la assistano", "NON conferisce ai difensori"],
        "procura_arbitrato": ["agli Avv.ti Rossi e Bianchi"],
        "attestazione": ["I sottoscritti Avv.ti Rossi e Bianchi, in qualità di difensori", "ATTESTANO"],
        "relata": ["quali difensori di", "CERTIFICANO", "DICHIARANO", "PEC dei sottoscritti"],
        "note": ["I sottoscritti difensori", "depositano le seguenti"],
        "istanza": ["ESPONGONO", "in qualità di difensori", "ai sottoscritti difensori", "ancora costituiti", "CHIEDONO"],
    }),
])
def test_frasi_intere(nome, attesi):
    testi = _testi(nome)
    for documento, frasi in attesi.items():
        for frase in frasi:
            assert frase in testi[documento], (documento, frase)
    for documento, testo in testi.items():
        for errore in ("l'Prof", "l'Avv.ti", "Avv. ssa", "avv. ti", "Avv. Prof. Avv.", "Avv. Avv."):
            assert errore not in testo, (documento, errore)


def _parole_docx(monkeypatch, strumento, **kwargs):
    from src.tools import procure_quotazioni as pq

    salvati = []
    monkeypatch.setattr(pq, "_salva", lambda doc, nome: salvati.append(doc) or nome)
    fn = getattr(pq, strumento)
    getattr(fn, "fn", fn)(**kwargs)
    doc = salvati[0]
    return "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])


@pytest.mark.parametrize("nomi, attese", [
    (["Avv. Mario Rossi"], ["all’avv. Mario Rossi (Cod.", "al difensore ogni", "presso il nominato difensore", "\nAvv. Mario Rossi\t"]),
    (["Mario Rossi", "Prof. Avv. Ugo D'Amico"], ["all’avv. Mario Rossi (Cod. Fisc. X) e al Prof. Avv. Ugo D'Amico (Cod.", "tra loro"]),
    (["Avv.ssa Anna Bruni"], ["all’avv.ssa Anna Bruni (Cod.", "\nAvv.ssa Anna Bruni\t"]),
    (["Avv.ti Rossi e Bianchi"], ["agli avv.ti Rossi e Bianchi", "congiuntamente e disgiuntamente", "i nominati difensori", "antistatari."]),
])
def test_procura_word(monkeypatch, nomi, attese):
    testo = _parole_docx(
        monkeypatch, "genera_procura_liti_docx", mandante_denominazione="Alfa", mandante_sede="Teramo", mandante_cf_piva="1",
        firmatario_nome="Luca Neri", firmatario_cf="Y", controparte="Beta", difensori=[{"nome": n, "cf": "X"} for n in nomi],
        domicilio_studio="Teramo", pec="a@pec.esempio.it",
    )
    for frase in attese:
        assert frase in testo, frase


def test_firme_quotazione_word(monkeypatch):
    testo = _parole_docx(
        monkeypatch, "genera_quotazione_docx", tipo="monitorio", valore_causa=8000, debitore="Beta", cliente_denominazione="Alfa",
        cliente_indirizzo="Teramo", difensori=["Avv. Mario Rossi", "Giulia Bianchi"],
    )
    assert "Avv. Mario Rossi\nAvv. Giulia Bianchi" in testo


def test_nessun_titolo_scritto_a_mano_negli_strumenti():
    import pathlib
    import re

    import src.tools

    for file in pathlib.Path(src.tools.__path__[0]).glob("*.py"):
        assert not re.search(r"Avv\. \{", file.read_text(encoding="utf-8")), file.name
