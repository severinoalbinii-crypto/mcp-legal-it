"""Collegamenti ufficiali ai provvedimenti della Corte dei conti.

Il robots.txt della banca dati pubblica (https://banchedati.corteconti.it/robots.txt,
letto il 30/12/2026) esclude ogni accesso automatico: "User-agent: *", "Disallow: /".
Questo modulo quindi NON interroga il portale: costruisce dagli estremi il
collegamento che l'utente apre nel proprio browser.

Il formato dei collegamenti e' ricavato da fonti terze, verificate il 30/12/2026:

- giurisdizione: archivio ISTAT "court-rulings-coi" (1.343 decisioni, 2012-2025,
  26 sezioni, licenza Apache 2.0), che riporta il collegamento di ogni decisione;
- controllo: pubblicazioni di settore che citano le deliberazioni degli anni
  2019-2026. Le sezioni di cui non e' stato trovato un esempio non hanno codice
  qui: indovinarlo produrrebbe un collegamento sbagliato.
"""

from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import quote

from src.lib._clock import today
from src.server import mcp

HOME = "https://banchedati.corteconti.it/"

#: Regioni come compaiono nei collegamenti delle sezioni giurisdizionali.
_REGIONS = (
    "ABRUZZO", "BASILICATA", "CALABRIA", "CAMPANIA", "EMILIA ROMAGNA", "FRIULI VENEZIA GIULIA",
    "LAZIO", "LIGURIA", "LOMBARDIA", "MARCHE", "MOLISE", "PIEMONTE", "PUGLIA", "SARDEGNA",
    "SICILIA", "TOSCANA", "UMBRIA", "VALLE D'AOSTA", "VENETO",
    "TRENTINO ALTO ADIGE - TN", "TRENTINO ALTO ADIGE - BZ",
)
_APPEAL = {
    "PRIMA SEZIONE CENTRALE DI APPELLO": r"\b(?:prima|i|1)\b",
    "SECONDA SEZIONE CENTRALE DI APPELLO": r"\b(?:seconda|ii|2)\b",
    "TERZA SEZIONE CENTRALE DI APPELLO": r"\b(?:terza|iii|3)\b",
}
_CONTROL = {
    "ABRUZZO": "SRCABR", "CALABRIA": "SRCCAL", "CAMPANIA": "SRCCAM", "EMILIA ROMAGNA": "SRCERO",
    "LAZIO": "SRCLAZ", "LIGURIA": "SRCLIG", "LOMBARDIA": "SRCLOM", "MARCHE": "SRCMAR",
    "MOLISE": "SRCMOL", "PIEMONTE": "SRCPIE", "PUGLIA": "SRCPUG", "SICILIA": "SRCSIC",
    "TOSCANA": "SRCTOS", "UMBRIA": "SRCUMB", "VENETO": "SRCVEN",
}
#: Il codice in coda agli estremi di una deliberazione: "n. 141/2025/PAR".
_ACT_CODE = re.compile(r"[A-Z]{1,5}")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _region(section: str) -> str | None:
    if re.search(r"\b(?:bolzano|bozen|bz)\b", section):
        return "TRENTINO ALTO ADIGE - BZ"
    if re.search(r"\b(?:trento|tn)\b", section):
        return "TRENTINO ALTO ADIGE - TN"
    hits = [r for r in _REGIONS if " - " not in r and re.search(rf"\b{_plain(r)}\b", section)]
    return hits[0] if len(hits) == 1 else None


def _court(section: str) -> str | None:
    """The jurisdictional section as the portal names it."""
    if "riunite" in section:
        return "SEZIONI RIUNITE"
    if "appello" in section or "centrale" in section:
        if "sicilia" in section:
            return "SEZIONE DI APPELLO PER LA SICILIA"
        hits = [name for name, pattern in _APPEAL.items() if re.search(pattern, section)]
        return hits[0] if len(hits) == 1 else None
    return _region(section)


def _control(section: str) -> str | None:
    if "autonomie" in section or "sezaut" in section:
        return "SEZAUT"
    if "riunite" in section or "ssrrco" in section:
        return "SSRRCO"
    codes = [code for code in _CONTROL.values() if code.lower() in section.split()]
    return codes[0] if codes else _CONTROL.get(_region(section) or "")


def _output(**data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool(tags={"giurisprudenza"})
def link_corte_conti(numero: int, anno: int, sezione: str, tipo: str = "SENTENZA") -> str:
    """Dà il collegamento ufficiale a un provvedimento della Corte dei conti, dagli estremi.

    Per sentenze delle sezioni giurisdizionali e deliberazioni o pareri delle
    sezioni di controllo. NON cerca per parole, NON legge il testo e NON verifica
    che l'atto esista: il portale vieta gli accessi automatici, quindi il
    collegamento va aperto dall'utente nel browser. Non riferire mai il contenuto
    del provvedimento sulla base di questo risultato.

    Args:
        numero: Numero del provvedimento (es. 95)
        anno: Anno (es. 2026)
        sezione: Regione o sezione (es. "Abruzzo", "Prima sezione centrale di appello", "Sezioni riunite", "Autonomie"; per il Trentino-Alto Adige "Trento" o "Bolzano")
        tipo: "SENTENZA", oppure la sigla finale della deliberazione di controllo (es. "PAR", "PRSP", "QMIG")
    """
    year = today().year
    if not (0 < numero < 100000 and 1994 <= anno <= year):
        return _output(esito="input_non_valido", errore=f"Numero non valido o anno fuori dal periodo 1994-{year}")
    kind = tipo.strip().upper()
    section = _plain(sezione)
    if kind == "SENTENZA":
        name = _court(section)
        path = f"{name}/SENTENZA/{numero}/{anno}"
        allowed = [*_REGIONS, *_APPEAL, "SEZIONE DI APPELLO PER LA SICILIA", "SEZIONI RIUNITE"]
        reference = f"Corte dei conti, {name}, sentenza n. {numero}/{anno}"
    elif _ACT_CODE.fullmatch(kind):
        name = _control(section)
        path = f"{name}/{numero}/{anno}/{kind}"
        allowed = [*_CONTROL, "SEZIONE DELLE AUTONOMIE", "SEZIONI RIUNITE"]
        reference = f"Corte dei conti, deliberazione n. {numero}/{anno}/{kind} ({name})"
    else:
        return _output(
            esito="input_non_valido",
            errore='tipo: "SENTENZA" oppure la sigla della deliberazione (es. "PAR")',
        )
    if name is None:
        return _output(
            esito="sezione_non_riconosciuta", sezione=sezione, sezioni_ammesse=allowed,
            portale=HOME,
            avvertenza="Nessun collegamento prodotto: la sezione è ambigua o il suo codice non è stato verificato. "
            "Cercare il provvedimento dal portale.",
        )
    return _output(
        esito="collegamento_costruito",
        riferimento=reference,
        url=f"{HOME}documentDetail/{quote(path)}",
        portale=HOME,
        esistenza_verificata=False,
        avvertenza="Collegamento costruito dagli estremi, da aprire nel browser: il testo non è stato letto e "
        "l'esistenza dell'atto non è verificata. Se la pagina è vuota, controllare numero, anno e sezione o "
        "cercare dal portale, che esclude gli accessi automatici.",
    )
