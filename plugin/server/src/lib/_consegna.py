"""Consegna dei file creati (Word, Excel, PDF) quando il server è remoto.

In uso locale (stdio) il percorso del file basta: il disco è quello dell'utente.
Su http/sse il file nasce sul disco del server e quel percorso non apre nulla.
Qui il file viaggia nella risposta stessa, come risorsa incorporata, e un
riquadro (MCP App) offre il pulsante "Scarica": nessun indirizzo pubblico, quindi
nessun link che esponga i dati di un cliente.

Perché non altro (documentazione Anthropic letta il 30/12/2026):

* i trasferimenti di file dei connettori valgono solo per quelli dell'elenco
  pubblico, non per i connettori aggiunti con l'indirizzo
  (claude.com/docs/connectors/building/files);
* il riquadro è isolato: `<a download>`, `blob:` e `data:` non scaricano nulla,
  serve la richiesta `ui/download-file`
  (claude.com/docs/connectors/building/mcp-apps/download-files);
* oltre circa 150.000 caratteri la risposta non raggiunge il riquadro
  (claude.com/docs/connectors/building/mcp-apps/troubleshooting): da qui
  `MAX_BYTES`, visto che il base64 allunga di un terzo.

Gli strumenti chiamano `file_pronto(percorso)`; il resto lo fa il middleware,
installato da `src/server.py` solo su http/sse.
"""

from __future__ import annotations

import base64
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import quote

from fastmcp.server.middleware import Middleware
from mcp.types import BlobResourceContents, EmbeddedResource, TextContent

VISTA_URI = "ui://mcp-legal-it/scarica-file.html"
VISTA_MIME = "text/html;profile=mcp-app"
#: 100.000 byte diventano 133.336 caratteri di base64, più il testo.
MAX_BYTES = 100_000

_MIME = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
}

NOTA_ALLEGATO = (
    "Il file è allegato a questa risposta: l'utente lo salva con il pulsante "
    "«Scarica» del riquadro. Se il riquadro non compare e il file non è stato "
    "salvato altrove, dirlo all'utente e riportare il contenuto nella chat."
)
NOTA_TROPPO_GRANDE = (
    "File NON consegnato: supera il limite di {limite} KB per gli allegati. Dirlo "
    "all'utente; se qui sopra è indicata una fonte ufficiale, dargli quel link."
)
NOTA_ASSENTE = "File NON consegnato: non è più disponibile sul server. Ripetere la richiesta."

# Una lista e non un valore: gli strumenti sincroni girano in un altro thread,
# che vede l'oggetto ma non una nuova assegnazione della variabile.
_PRONTI: ContextVar[list[str] | None] = ContextVar("mcp_legal_it_file_pronti", default=None)


def remoto() -> bool:
    """Vero se il server risponde in rete: il suo disco non è quello dell'utente."""
    return os.environ.get("MCP_TRANSPORT", "").strip().lower() in ("http", "sse")


def file_pronto(percorso: str) -> None:
    """Segnala un file creato per l'utente; senza consegna attiva non fa nulla."""
    pronti = _PRONTI.get()
    if pronti is not None:
        pronti.append(percorso)


@contextmanager
def _raccolta():
    pronti: list[str] = []
    token = _PRONTI.set(pronti)
    try:
        yield pronti
    finally:
        _PRONTI.reset(token)


def _allegato(percorso: Path) -> tuple[EmbeddedResource | None, str]:
    """Il file come risorsa incorporata e la nota da dare a Claude."""
    try:
        if percorso.stat().st_size > MAX_BYTES:
            return None, NOTA_TROPPO_GRANDE.format(limite=MAX_BYTES // 1000)
        dati = percorso.read_bytes()
    except OSError as exc:
        print(f"[_consegna] file non leggibile: {type(exc).__name__}", file=sys.stderr)
        return None, NOTA_ASSENTE
    risorsa = BlobResourceContents(
        uri=f"file:///{quote(percorso.name)}",
        mimeType=_MIME.get(percorso.suffix.lower(), "application/octet-stream"),
        blob=base64.b64encode(dati).decode("ascii"),
    )
    return EmbeddedResource(type="resource", resource=risorsa), NOTA_ALLEGATO


class ConsegnaFileMiddleware(Middleware):
    """Allega alla risposta i file creati e collega gli strumenti al riquadro."""

    def __init__(self, strumenti: frozenset[str]) -> None:
        self.strumenti = strumenti

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        for tool in tools:
            if tool.name in self.strumenti:
                # La seconda chiave è quella dei client meno recenti.
                tool.meta = {
                    **(tool.meta or {}),
                    "ui": {"resourceUri": VISTA_URI},
                    "ui/resourceUri": VISTA_URI,
                }
        return tools

    async def on_call_tool(self, context, call_next):
        with _raccolta() as pronti:
            result = await call_next(context)
        for nome in pronti:
            percorso = Path(nome)
            allegato, nota = _allegato(percorso)

            def riscrivi(testo: str) -> str:
                # Il percorso sul server non serve a nessuno: resta il nome.
                return f"{testo.replace(nome, percorso.name)}\n\n{nota}"

            for blocco in result.content:
                if isinstance(blocco, TextContent):
                    blocco.text = riscrivi(blocco.text)
                    break
            strutturato = result.structured_content
            if isinstance(strutturato, dict) and isinstance(strutturato.get("result"), str):
                strutturato["result"] = riscrivi(strutturato["result"])
            if allegato is not None:
                result.content.append(allegato)
            # Atti e report contengono dati di clienti: non restano sul server.
            # I PDF di legge sono pubblici e li pulisce già chi li crea.
            if percorso.suffix.lower() != ".pdf":
                percorso.unlink(missing_ok=True)
        return result


def attiva_consegna(server, strumenti: frozenset[str]) -> None:
    """Registra il riquadro e installa il middleware."""

    @server.resource(
        VISTA_URI,
        name="Scarica file",
        description="Riquadro con il pulsante per salvare il file creato",
        mime_type=VISTA_MIME,
    )
    def scarica_file() -> str:
        return VISTA_HTML

    server.add_middleware(ConsegnaFileMiddleware(strumenti))


# Il riquadro parla da sé il protocollo MCP Apps (JSON-RPC su postMessage): poche
# righe al posto di una libreria caricata da un sito terzo.
VISTA_HTML = """<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Scarica file</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; padding: 12px; background: transparent;
    font: 14px/1.4 var(--font-sans, system-ui, sans-serif);
    color: var(--color-text-primary, light-dark(#1a1a19, #f5f4ef)); }
  main { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
  #info { flex: 1 1 180px; min-width: 0; }
  #nome { font-weight: 600; overflow-wrap: anywhere; }
  #stato { color: var(--color-text-secondary, light-dark(#5c5b57, #b8b6ae)); }
  button { font: inherit; font-weight: 600; min-height: 44px; padding: 0 20px;
    border: 0; border-radius: 8px; cursor: pointer;
    background: light-dark(#1a1a19, #f5f4ef); color: light-dark(#ffffff, #1a1a19); }
  button:disabled { opacity: .55; cursor: default; }
  button:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
  [hidden] { display: none; }
</style></head>
<body><main>
  <div id="info"><div id="nome"></div><div id="stato" role="status">Preparo il file…</div></div>
  <button id="scarica" type="button" hidden>Scarica</button>
</main>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const attese = new Map();
  let prossimo = 1, puoScaricare = false, pronto = false, file = null, esito = null;

  const invia = (m) => window.parent.postMessage({ jsonrpc: "2.0", ...m }, "*");
  const chiedi = (method, params) => new Promise((ok, no) => {
    const id = prossimo++;
    attese.set(id, { ok, no });
    invia({ id, method, params });
  });
  const altezza = () => pronto && invia({ method: "ui/notifications/size-changed",
    params: { height: Math.ceil(document.documentElement.getBoundingClientRect().height) } });
  const stato = (testo) => { $("stato").textContent = testo; altezza(); };

  const tema = (c) => {
    if (c?.theme) document.documentElement.style.colorScheme = c.theme;
    for (const [k, v] of Object.entries(c?.styles?.variables ?? {}))
      if (v) document.documentElement.style.setProperty(k, v);
  };

  const mostra = () => {
    if (!pronto || !esito) return;
    const r = (esito.content ?? []).find((b) => b.type === "resource" && b.resource?.blob)?.resource;
    if (!r) return stato("Nessun file da scaricare: leggi la risposta di Claude.");
    const nome = decodeURIComponent(r.uri.split("/").pop());
    // Claude non decodifica il nome: va mandato con spazi e accenti in chiaro.
    file = { uri: "file:///" + nome, mimeType: r.mimeType, blob: r.blob };
    $("nome").textContent = nome;
    if (!puoScaricare)
      return stato("Qui il download non è disponibile: apri la conversazione in Claude sul web o sul computer.");
    $("scarica").hidden = false;
    stato(Math.max(1, Math.round(r.blob.length * 0.75 / 1024)) + " KB, pronto");
  };

  $("scarica").onclick = async () => {
    $("scarica").disabled = true;
    stato("Conferma nella finestra di Claude…");
    try {
      const r = await chiedi("ui/download-file", { contents: [{ type: "resource", resource: file }] });
      stato(r?.isError ? "Download non completato. Puoi riprovare." : "Download avviato.");
    } catch {
      stato("Download non confermato. Puoi riprovare.");
    }
    $("scarica").disabled = false;
  };

  window.addEventListener("message", (ev) => {
    const m = ev.data;
    if (ev.source !== window.parent || m?.jsonrpc !== "2.0") return;
    if (m.method === undefined) {
      const a = attese.get(m.id);
      if (!a) return;
      attese.delete(m.id);
      return m.error ? a.no(m.error) : a.ok(m.result);
    }
    if (m.method === "ui/notifications/tool-result") { esito = m.params; mostra(); }
    else if (m.method === "ui/notifications/tool-cancelled") stato("Operazione annullata.");
    else if (m.method === "ui/notifications/host-context-changed") tema(m.params);
    else if (m.id !== undefined) {
      if (m.method === "ping" || m.method === "ui/resource-teardown") invia({ id: m.id, result: {} });
      else invia({ id: m.id, error: { code: -32601, message: "Method not found" } });
    }
  });

  chiedi("ui/initialize", {
    appInfo: { name: "mcp-legal-it-scarica-file", version: "1.0.0" },
    appCapabilities: {},
    protocolVersion: "2026-01-26",
  }).then((r) => {
    puoScaricare = Boolean(r.hostCapabilities?.downloadFile);
    tema(r.hostContext);
    pronto = true;
    invia({ method: "ui/notifications/initialized", params: {} });
    altezza();
    mostra();
  }, () => stato("Riquadro non disponibile qui."));
})();
</script></body></html>
"""
