"""Articles a law in force has just changed and Normattiva has not caught up with.

Normattiva consolidates a large amending act days or weeks after it enters into force; in
the meantime it serves the previous wording as the text in force "a oggi". For a budget law
that is every tax article it touches, with nothing in the page saying so.

The list below is read by hand from the act in the Gazzetta Ufficiale and is not exhaustive:
it covers the texts this server works with. It needs no upkeep: a notice disappears by itself
as soon as the source returns a version that starts on or after the act's own date.
"""

from __future__ import annotations

from .models import split_annex

#: L. 242/2026 (bilancio 2027), art. 1. GU n. 302 of 30/12/2026, S.O. n. 48/L.
DAL = "2027-01-01"
LEGGE = "L. 30 dicembre 2026, n. 242 (legge di bilancio 2027)"
#: How the act names itself in a consolidated text (Normattiva's own update notes).
_NEL_TESTO = "30 dicembre 2026, n. 242"

#: (number, year) -> (type, {article: paragraphs of art. 1 that amend it})
MODIFICATI: dict[tuple[str, str], tuple[str, dict[str, str]]] = {
    ("117", "2026"): ("decreto legislativo", {
        "11": "29", "14": "21, 22, 155, 256, 591", "15": "154", "18": "21", "53": "175", "104": "172",
        "105": "76, 78", "109": "154", "118": "76", "120": "76", "153": "70", "168": "84", "206": "24",
        "221": "385", "228": "32", "232": "30", "235": "30", "238": "30", "304": "167", "362": "79",
        "364": "61", "371": "19", "372": "19", "373": "19", "375": "176", "376": "19, 32, 55",
    }),
    ("123", "2025"): ("decreto legislativo", {"140": "162"}),
    ("33", "2025"): ("decreto legislativo", {"5": "132", "38": "131", "55-bis": "134"}),
    ("141", "2026"): ("decreto legislativo", {"246": "137"}),
    ("173", "2024"): ("decreto legislativo", {"36": "74"}),
    ("174", "2024"): ("decreto legislativo", {"28-ter": "97", "42": "68", "46": "68"}),
    ("115", "2002"): ("decreto del presidente della repubblica", {
        "78": "871", "79": "871", "81": "871", "126": "871",
    }),
    ("14", "2019"): ("decreto legislativo", {"131": "869"}),
    ("117", "2017"): ("decreto legislativo", {"76": "280", "101": "277"}),
    ("446", "1997"): ("decreto legislativo", {"6": "77"}),
    ("23", "2011"): ("decreto legislativo", {"4": "627"}),
    ("148", "2015"): ("decreto legislativo", {"27": "196"}),
    ("165", "2001"): ("decreto legislativo", {"35": "303"}),
    ("42", "2004"): ("decreto legislativo", {"31": "701"}),
    ("773", "1931"): ("regio decreto", {"110": "96"}),
}

#: Articles the act adds: until the source has them, the lookup ends in "not found".
AGGIUNTI: dict[tuple[str, str], tuple[str, dict[str, str]]] = {
    ("117", "2026"): ("decreto legislativo", {
        "118-bis": "76", "304-bis": "167", "307-bis": "73", "307-ter": "73", "360-bis": "19",
        "360-ter": "19", "360-quater": "19", "360-quinquies": "23", "360-sexies": "25",
        "360-septies": "26", "360-octies": "174", "360-novies": "291", "362-bis": "65",
        "363-bis": "55", "364-bis": "62", "364-ter": "63",
    }),
    ("123", "2025"): ("decreto legislativo", {"185-bis": "163"}),
    ("33", "2025"): ("decreto legislativo", {"3-bis": "136"}),
}

#: Same, for the tariffs annexed to D.Lgs. 123/2025: annex -> what changes, paragraphs.
ALLEGATI: dict[tuple[str, str], dict[str, tuple[str, str]]] = {
    ("123", "2025"): {
        "1": ("la nota I all'art. 1 della Tariffa, parte I (prima casa)", "158"),
        "3": ("l'art. 9 della Tariffa, parte I, e l'art. 25, parte II (bollo)", "160 e 162"),
    },
}

_GU = "nella Gazzetta Ufficiale n. 302 del 30/12/2026, S.O. n. 48/L"


def _stesso_atto(atteso: str, tipo: str) -> bool:
    """A code resolves to its own name, any other act to its type."""
    return tipo == atteso or tipo.startswith(("codice", "testo unico"))


def avviso(
    tipo: str, numero: str, data: str, articolo: str, oggi: str, *, trovato: bool,
    testo: str = "", periodo: dict | None = None, prossima: str | None = None,
) -> str | None:
    """The notice for an article whose text predates a law already in force, or None.

    ``oggi`` is the date the text was asked for (ISO). Nothing is said about a date before the
    act, nor about a text that already carries the change.
    """
    if oggi < DAL:
        return None
    chiave = (str(numero or ""), (data or "")[:4])
    art = (articolo or "").strip().lower().replace(" ", "-")
    if not trovato:
        atto, articoli = AGGIUNTI.get(chiave, ("", {}))
        if art in articoli and _stesso_atto(atto, tipo):
            return (f"questo articolo è stato aggiunto dalla {LEGGE}, art. 1 co. {articoli[art]}, in vigore dal "
                    f"01/01/2027, e Normattiva non lo riporta ancora: il testo si legge {_GU}")
        return None
    if prossima or (periodo or {}).get("dal", "") >= DAL or _NEL_TESTO in testo:
        return None
    if annesso := split_annex(articolo or ""):
        cosa, commi = ALLEGATI.get(chiave, {}).get(annesso[0], ("", ""))
    else:
        atto, articoli = MODIFICATI.get(chiave, ("", {}))
        commi = articoli.get(art, "") if _stesso_atto(atto, tipo) else ""
        cosa = "questo articolo"
    if not commi:
        return None
    return (f"la {LEGGE}, art. 1 co. {commi}, ha modificato {cosa} dal 01/01/2027, ma il testo riportato qui "
            f"da Normattiva non risulta ancora aggiornato: prima di citarlo leggere la modifica {_GU}")
