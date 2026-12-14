"""Corte dei conti, Banca dati unificata pubblica."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
from typing import Literal

from src.lib._http import note_source
from src.lib._paging import invalid_start, page
from src.lib.bdu_public import HOME, valid_detail
from src.server import mcp

_LOCK = asyncio.Lock()
_WORKER = Path(__file__).resolve().parents[1] / "lib" / "bdu_public.py"


async def _consult(request: dict) -> dict:
    if _LOCK.locked():
        return {"error": "Consultazione BDU già in corso. Riprovare tra poco."}
    async with _LOCK:
        options = {}
        if sys.platform == "linux" and os.geteuid() == 0:
            options = {"user": "bdu", "group": "bdu", "extra_groups": []}
        env = {key: os.environ[key] for key in ("PATH", "PLAYWRIGHT_BROWSERS_PATH")
               if key in os.environ}
        env.update(HOME="/tmp", LANG="C.UTF-8")
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(_WORKER), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=env, start_new_session=True, **options,
            )
        except (KeyError, OSError):
            return {"error": "Ambiente di consultazione BDU non configurato."}
        try:
            raw, _ = await asyncio.wait_for(
                proc.communicate(json.dumps(request).encode()), timeout=45
            )
            result = json.loads(raw)
        except asyncio.TimeoutError:
            return {"error": "Tempo massimo BDU superato, ricerca incompleta."}
        except (ValueError, OSError):
            return {"error": "Risposta BDU non leggibile."}
        finally:
            if proc.returncode is None:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        if "error" not in result:
            note_source("corte_conti", request.get("url", HOME))
        return result


@mcp.tool(tags={"normativa", "corte_conti"})
async def cerca_corte_conti(
    query: str,
    archivio: Literal["tutti", "giurisdizione", "controllo"] = "tutti",
    max_risultati: int = 3,
) -> str:
    """Cerca per parole (AND) nella BDU pubblica della Corte dei conti.
    Giurisdizione per sentenze, Controllo per pareri e deliberazioni.
    Restituisce i primi 1-5 atti nell'ordine del portale con link per leggi_corte_conti.
    """
    return await search_bdu(query, archivio, max_risultati)


async def search_bdu(query: str, archivio: str, max_risultati: int) -> str:
    query = query.strip()
    if not 2 <= len(query) <= 250 or not 1 <= max_risultati <= 5:
        return "Inserire da 2 a 250 caratteri e da 1 a 5 risultati."
    archives = {"tutti": "Tutte le banche dati", "giurisdizione": "Giurisdizione",
                "controllo": "Controllo"}
    data = await _consult({"query": query, "archive": archives[archivio],
                           "limit": max_risultati})
    if "error" in data:
        return "**Errore BDU**: " + data["error"]
    lines = [f"Corte dei conti — {archives[archivio]} — {data['count']} (caricati / totale)"]
    lines.extend(f"- [{doc['title']}]({doc['url']})" for doc in data["results"])
    return "\n".join(lines)


@mcp.tool(tags={"normativa", "corte_conti"})
async def leggi_corte_conti(url: str, da_carattere: int = 1) -> str:
    """Legge il testo pubblico di un provvedimento Corte dei conti da un link
    https://banchedati.corteconti.it/documentDetail/ restituito da cerca_corte_conti.
    da_carattere è la posizione iniziale, a partire da 1.
    """
    return await read_bdu(url, da_carattere)


async def read_bdu(url: str, da_carattere: int) -> str:
    url = url.strip().rstrip("/")
    if len(url) > 400 or not valid_detail(url):
        return "Indicare il collegamento HTTPS al dettaglio pubblico della BDU."
    error = invalid_start(da_carattere)
    if error:
        return error
    data = await _consult({"url": url})
    if "error" in data:
        return "**Errore BDU**: " + data["error"]
    body, note = page(data["text"], da_carattere, 15000)
    return (f"[Corte dei conti — BDU]({url})\n"
            "Testo pubblicato dalla banca dati, conformità all'originale non garantita.\n\n"
            f"{body}\n\n{note}")
