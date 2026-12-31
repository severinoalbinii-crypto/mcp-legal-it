"""Consegna dei file creati quando il server è remoto (src/lib/_consegna.py)."""

import asyncio
import base64
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from docx import Document
from fastmcp import Client, FastMCP
from openpyxl import load_workbook

from src.lib import _consegna
from src.server import mcp
from src.tool_annotations import CACHE_WRITES, WRITES_FILES
from src.tools import analisi_fornitori, legal_citations, procure_quotazioni
from tests.unit.test_analisi_fornitori import _riga_ok

STRUMENTI = WRITES_FILES - CACHE_WRITES
SERVER_DIR = Path(__file__).resolve().parents[2] / "plugin" / "server"

PROCURA = {
    "mandante_denominazione": "Esempio S.r.l.",
    "mandante_sede": "via Roma n. 1, 20100 Milano (MI)",
    "mandante_cf_piva": "01234567890",
    "firmatario_nome": "Mario Rossi",
    "firmatario_cf": "RSSMRA70A01F205X",
    "controparte": "Delta S.r.l., con sede in Torino, P.IVA 09876543210",
    "difensori": [{"nome": "Giulia Bianchi", "cf": "BNCGLI80A41F205Y"}],
    "domicilio_studio": "corso Esempio n. 10, 20100 Milano (MI)",
    "pec": "g.bianchi@pec.esempio.it",
}
QUOTAZIONE = {
    "tipo": "monitorio", "valore_causa": 10000, "debitore": "Gamma S.r.l.",
    "cliente_denominazione": "Esempio S.r.l.", "cliente_indirizzo": "via Roma n. 1, Milano",
    "difensori": ["Avv. Giulia Bianchi"],
}


@pytest.fixture
def remoto():
    """Lo stesso server, con la consegna attiva come su http/sse."""
    server = FastMCP("remoto")
    server.mount(mcp)
    _consegna.attiva_consegna(server, STRUMENTI)
    return server


async def _chiama(server, nome, argomenti):
    async with Client(server) as client:
        return await client.call_tool(nome, argomenti)


def _allegati(result):
    return [b.resource for b in result.content if b.type == "resource"]


def _nomi_nella_cartella():
    cartella = Path("/tmp/mcp-legal-it")
    return {p.name for p in cartella.iterdir()} if cartella.is_dir() else set()


def test_gli_strumenti_collegati_sono_quelli_che_creano_documenti():
    assert STRUMENTI == {
        "download_law_pdf", "esporta_atto_docx", "genera_procura_liti_docx",
        "genera_quotazione_docx", "genera_report_fornitori",
    }


async def test_word_allegato_leggibile_e_nessuna_copia_sul_server(remoto):
    prima = _nomi_nella_cartella()
    r = await _chiama(remoto, "esporta_atto_docx", {
        "testo": "PREMESSO\n\nche l'attore è creditore.", "titolo": "Atto di prova"})
    (file,) = _allegati(r)
    assert file.mimeType == _consegna._MIME[".docx"]
    doc = Document(io.BytesIO(base64.b64decode(file.blob)))
    assert any("l'attore è creditore" in p.text for p in doc.paragraphs)

    testo = r.content[0].text
    nome = str(file.uri).rsplit("/", 1)[1]
    assert nome.endswith(".docx") and testo.startswith(f"File salvato: {nome} (")
    assert "/tmp" not in testo and _consegna.NOTA_ALLEGATO in testo
    assert r.structured_content["result"] == testo
    assert _nomi_nella_cartella() == prima


async def test_excel_allegato_con_nome_scelto_dall_utente(remoto, tmp_path, monkeypatch):
    monkeypatch.setattr(analisi_fornitori, "_OUTPUT_DIR", str(tmp_path))
    r = await _chiama(remoto, "genera_report_fornitori", {
        "fornitori": [_riga_ok()], "cliente": "Società Beta", "nome_file": "analisi società 2026"})
    (file,) = _allegati(r)
    assert file.mimeType == _consegna._MIME[".xlsx"]
    assert str(file.uri).endswith("/analisi%20societ%C3%A0%202026.xlsx")
    assert "Avvertenze" in load_workbook(io.BytesIO(base64.b64decode(file.blob))).sheetnames
    assert list(tmp_path.iterdir()) == []


async def test_procura_word_allegata(remoto, tmp_path, monkeypatch):
    monkeypatch.setattr(procure_quotazioni, "_OUTPUT_DIR", str(tmp_path))
    (file,) = _allegati(await _chiama(remoto, "genera_procura_liti_docx", PROCURA))
    testo = "\n".join(p.text for p in Document(io.BytesIO(base64.b64decode(file.blob))).paragraphs)
    assert "Mario Rossi" in testo and list(tmp_path.iterdir()) == []


async def test_errore_dello_strumento_invariato(remoto):
    r = await _chiama(remoto, "genera_report_fornitori", {"fornitori": [], "cliente": " "})
    assert not _allegati(r)
    assert "consegnato" not in r.content[0].text and "allegato" not in r.content[0].text


async def test_pdf_piccolo_allegato_e_pdf_grande_con_fonte(remoto, tmp_path, monkeypatch):
    monkeypatch.setattr(legal_citations, "_PDF_OUTPUT_DIR", str(tmp_path))
    dimensione = _consegna.MAX_BYTES

    async def scarica(_norma):
        return b"%PDF" + b"x" * (dimensione - 4)

    monkeypatch.setattr(legal_citations, "download_eurlex_pdf", scarica)
    r = await _chiama(remoto, "download_law_pdf", {"reference": "GDPR"})
    (file,) = _allegati(r)
    assert file.mimeType == "application/pdf"
    assert len(base64.b64decode(file.blob)) == _consegna.MAX_BYTES
    # Entro il limite di Claude (circa 150.000 caratteri) con testo e contorno.
    assert len(r.content[0].text) * 2 + len(file.blob) < 145_000

    dimensione += 1
    r = await _chiama(remoto, "download_law_pdf", {"reference": "GDPR"})
    testo = r.content[0].text
    assert not _allegati(r)
    assert "NON consegnato" in testo and "100 KB" in testo
    assert "https://eur-lex.europa.eu/" in testo and str(tmp_path) not in testo


def _legge_finta(monkeypatch, tmp_path, caratteri):
    monkeypatch.setattr(legal_citations, "_PDF_OUTPUT_DIR", str(tmp_path))
    frase = "Art. 1. Testo di prova della legge. "

    async def testo(_norma):
        return {"text": (frase * (caratteri // len(frase) + 1))[:caratteri],
                "title": "Legge di prova", "url": "https://www.normattiva.it/prova"}

    monkeypatch.setattr(legal_citations, "fetch_normattiva_full_text", testo)


async def test_legge_lunga_online_da_il_link_senza_creare_il_pdf(remoto, tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    _legge_finta(monkeypatch, tmp_path, legal_citations._PDF_MAX_CARATTERI_REMOTO + 1)
    monkeypatch.setattr(legal_citations, "_generate_pdf_from_text",
                        lambda *a: pytest.fail("il PDF non va creato"))
    r = await _chiama(remoto, "download_law_pdf", {"reference": "codice civile"})
    testo = r.content[0].text
    assert not _allegati(r) and testo.startswith("**PDF non generato** (Legge di prova)")
    assert "https://www.normattiva.it/prova" in testo and "200.001 caratteri" in testo
    assert "allegato a questa risposta" not in testo


@pytest.mark.parametrize("trasporto, in_piu", [("http", 0), ("stdio", 1)])
async def test_pdf_ancora_creato_entro_la_soglia_e_sempre_in_locale(trasporto, in_piu, tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", trasporto)
    _legge_finta(monkeypatch, tmp_path, legal_citations._PDF_MAX_CARATTERI_REMOTO + in_piu)
    r = await _chiama(mcp, "download_law_pdf", {"reference": "codice civile"})
    assert r.content[0].text.startswith("**PDF generato**")
    # Un solo file, intero: il provvisorio non resta sul disco.
    (pdf,) = tmp_path.iterdir()
    assert pdf.name == "codice_civile.pdf"
    assert pdf.read_bytes().startswith(b"%PDF") and b"%%EOF" in pdf.read_bytes()[-16:]


async def test_creare_un_pdf_non_ferma_le_altre_richieste(remoto, tmp_path, monkeypatch):
    _legge_finta(monkeypatch, tmp_path, 1000)

    def lento(_titolo, _testo, _url, percorso):
        time.sleep(1.5)
        Path(percorso).write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(legal_citations, "_generate_pdf_from_text", lento)
    pdf = asyncio.create_task(_chiama(remoto, "download_law_pdf", {"reference": "codice civile"}))
    await asyncio.sleep(0.3)
    r = await _chiama(remoto, "esporta_atto_docx", {"testo": "Prova", "titolo": "Prova"})
    assert _allegati(r) and not pdf.done()
    assert len(_allegati(await pdf)) == 1


async def test_file_sparito_prima_della_consegna(remoto, monkeypatch):
    originale = Path.stat

    def stat(self, **kw):
        if self.suffix == ".docx" and self.parent.name == "mcp-legal-it":
            raise FileNotFoundError(self)
        return originale(self, **kw)

    monkeypatch.setattr(Path, "stat", stat)
    r = await _chiama(remoto, "esporta_atto_docx", {"testo": "Prova", "titolo": "Prova"})
    assert not _allegati(r) and _consegna.NOTA_ASSENTE in r.content[0].text


async def test_meta_del_registro_tabelle_conservati(remoto, tmp_path, monkeypatch):
    monkeypatch.setattr(procure_quotazioni, "_OUTPUT_DIR", str(tmp_path))
    locale = await _chiama(mcp, "genera_quotazione_docx", QUOTAZIONE)
    r = await _chiama(remoto, "genera_quotazione_docx", QUOTAZIONE)
    assert len(_allegati(r)) == 1
    assert locale.meta["mcp-legal-it/opened_tables"] == r.meta["mcp-legal-it/opened_tables"]


async def test_uso_locale_restituisce_ancora_il_percorso():
    r = await _chiama(mcp, "esporta_atto_docx", {"testo": "Prova", "titolo": "Prova"})
    m = re.fullmatch(r"File salvato: (/.+\.docx) \([\d.]+ KB\)", r.content[0].text)
    assert m and len(r.content) == 1
    assert Path(m.group(1)).is_file()
    Path(m.group(1)).unlink()


async def test_riquadro_collegato_solo_agli_strumenti_giusti(remoto):
    async with Client(remoto) as client:
        collegati = {t.name for t in await client.list_tools()
                     if (t.meta or {}).get("ui", {}).get("resourceUri") == _consegna.VISTA_URI}
        (vista,) = await client.read_resource(_consegna.VISTA_URI)
    assert collegati == STRUMENTI
    assert vista.mimeType == "text/html;profile=mcp-app"
    # Isolato: nessun codice, stile o indirizzo da siti esterni.
    assert "http" not in vista.text and "src=" not in vista.text


@pytest.mark.parametrize("trasporto, attesa", [("http", True), ("sse", True), ("stdio", False), ("", False)])
def test_attiva_solo_in_rete(trasporto, attesa, monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", trasporto)
    assert _consegna.remoto() is attesa


@pytest.mark.parametrize("trasporto", ["http", "stdio"])
def test_server_avviato_come_in_produzione(trasporto):
    """Un processo nuovo: la scelta avviene all'avvio, come su Render."""
    codice = (
        "import asyncio, json\n"
        "from src.server import mcp\n"
        "uri = [str(r.uri) for r in asyncio.run(mcp.list_resources(run_middleware=False))]\n"
        "print(json.dumps(uri))\n"
    )
    ambiente = {
        **os.environ, "MCP_TRANSPORT": trasporto,
        "GITHUB_CLIENT_ID": "id-di-prova", "GITHUB_CLIENT_SECRET": "valore-di-prova",
        "MCP_PUBLIC_BASE_URL": "https://example.com", "MCP_ALLOWED_GITHUB_USERS": "utente-di-prova",
    }
    ambiente.pop("MCP_OAUTH_STORAGE_URL", None)
    esito = subprocess.run([sys.executable, "-c", codice], cwd=SERVER_DIR, env=ambiente,
                           capture_output=True, text=True, timeout=120)
    assert esito.returncode == 0, esito.stderr[-2000:]
    risorse = json.loads(esito.stdout.strip().splitlines()[-1])
    assert (_consegna.VISTA_URI in risorse) is (trasporto == "http")
