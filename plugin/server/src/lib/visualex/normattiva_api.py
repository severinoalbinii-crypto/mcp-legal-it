"""Client for the Normattiva OpenData API (``dettaglio-atto-urn``).

The API answers a URN with the article as Normattiva holds it, together with
the period in which that version is in force (``articoloDataInizioVigenza`` /
``articoloDataFineVigenza``). The AKN export gives the text; only the API says
from when to when that text applied. The API is also the only source of an
article's original text (``@originale``).

What the API returns, checked live on 2026-12-20:

- the end date is inclusive (art. 19 L. 241/1990: one version ends 20090703,
  the next one starts 20090704); ``99999999`` means "no end date yet";
- a start date of ``0`` is not an interval: it marks a republication of the act
  (DPR 380/2001, L. 448/2001, L. 160/2019 are listed twice, once for the GU of
  the original publication and once for the republication with notes) or a date
  before the article existed;
- an act published more than once comes back in ``lista`` (``atto`` is null),
  and the entries are not in a fixed order: the first one is not the right one;
- with no ``!vig=`` the API serves the most recent version, which can be one
  that enters into force in the future (art. 1 L. 160/2019 served from
  2027-01-01 on 2026-12-20). Today's version is asked for with ``!vig=<today>``;
- an article the act does not have is HTTP 404.

Every failure here is quiet: the period of validity is information added to a
text that comes from elsewhere, and its absence is never turned into a claim.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

import httpx

from .._http import note_source

API_URL = "https://api.normattiva.it/t/normattiva.api/bff-opendata/v1/api/v1/atto/dettaglio-atto-urn"
_TIMEOUT = httpx.Timeout(15.0, connect=8.0)
_HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
_URN_PREFIX = "normattiva.it/uri-res/N2Ls?"
_OPEN_END = "99999999"


def api_disabled() -> bool:
    """Whether calls to the OpenData API are switched off (``NORMATTIVA_API_DISABLED=1``)."""
    return os.environ.get("NORMATTIVA_API_DISABLED", "").strip().lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class Versione:
    """One version of an article as the API describes it."""

    inizio: str  # ISO date, first day in force
    fine: "str | None"  # ISO date, last day in force (inclusive); None = no end date
    html: str
    titolo: str = ""
    gu: str = ""  # "GU n. 245 del 20/10/2001, S.O. n. 239"

    def contiene(self, giorno: str) -> bool:
        return self.inizio <= giorno and (self.fine is None or giorno <= self.fine)

    def periodo(self) -> dict:
        return {"dal": self.inizio, "al": self.fine}


@dataclass(frozen=True)
class Risposta:
    """The outcome of one API call: the chosen version, or why there is none."""

    versione: "Versione | None" = None
    non_trovato: bool = False  # HTTP 404: the article does not exist at that date/URN
    motivo: str = ""


def urn_from_url(url: str) -> "str | None":
    """The ``urn:nir:...`` of a Normattiva ``uri-res`` URL, without ``!vig=`` or ``@originale``."""
    if _URN_PREFIX not in (url or ""):
        return None
    urn = url.split("?", 1)[1]
    urn = urn.split("!vig=", 1)[0].split("@originale", 1)[0]
    return urn or None


def _iso(raw) -> "str | None":
    """``YYYYMMDD`` to ``YYYY-MM-DD``; None for ``0``, empty, malformed or open-ended values."""
    raw = str(raw or "").strip()
    if not re.fullmatch(r"\d{8}", raw) or raw == _OPEN_END or raw == "00000000":
        return None
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"


def _gu(item: dict) -> str:
    try:
        num = item.get("numeroGU")
        g, m, a = (int(item.get(k)) for k in ("giornoGU", "meseGU", "annoGU"))
    except (TypeError, ValueError):
        return ""
    gu = f"GU n. {num} del {g:02d}/{m:02d}/{a}"
    if (item.get("tipoSupplementoCode") or "").upper() == "SO" and str(item.get("numeroSupplemento") or "0") != "0":
        gu += f", S.O. n. {item['numeroSupplemento']}"
    return gu


def versione_of(item: dict) -> "Versione | None":
    """The version an API entry describes, None if it carries no real interval.

    An entry whose start date is ``0`` (republications, dates before the article
    existed) or whose end precedes its start describes no period in force.
    """
    if not isinstance(item, dict):
        return None
    inizio = _iso(item.get("articoloDataInizioVigenza"))
    if inizio is None:
        return None
    fine_raw = str(item.get("articoloDataFineVigenza") or "").strip()
    fine = None if fine_raw == _OPEN_END else _iso(fine_raw)
    if fine_raw != _OPEN_END and fine is None:
        return None
    if fine is not None and fine < inizio:
        return None
    return Versione(inizio=inizio, fine=fine, html=item.get("articoloHtml") or "",
                    titolo=(item.get("titolo") or "").strip(), gu=_gu(item))


def entries(payload) -> list:
    """The entries of an API answer: ``data.atto`` alone, or the items of ``data.lista``."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    if isinstance(data.get("atto"), dict):
        return [data["atto"]]
    lista = data.get("lista")
    return [x for x in lista if isinstance(x, dict)] if isinstance(lista, list) else []


def scegli(payload, giorno: "str | None") -> Risposta:
    """The one version the answer gives for ``giorno`` (ISO), or why there is none.

    With ``giorno`` the version must contain that day; without it (original text)
    the answer must hold exactly one entry with a real interval. Two candidates
    are an ambiguity, reported as such: picking one would be a guess.
    """
    versioni = [v for v in map(versione_of, entries(payload)) if v is not None]
    if giorno:
        versioni = [v for v in versioni if v.contiene(giorno)]
    if len(versioni) == 1:
        return Risposta(versione=versioni[0])
    if not versioni:
        return Risposta(motivo="nessuna versione con un periodo di vigenza valido"
                        + (f" che comprenda il {giorno}" if giorno else ""))
    distinte = {(v.inizio, v.fine) for v in versioni}
    if len(distinte) == 1:
        return Risposta(versione=versioni[0])
    return Risposta(motivo=f"{len(versioni)} versioni candidate con periodi diversi: ambiguità non risolta")


def _urn_query(urn: str, vigenza: "str | None", originale: bool) -> str:
    if originale:
        return f"{urn}@originale"
    if vigenza:
        return f"{urn}!vig={vigenza}"
    return urn


async def _post(urn: str) -> "tuple[int, object]":
    async with httpx.AsyncClient(headers=_HEADERS, timeout=_TIMEOUT) as client:
        resp = await client.post(API_URL, json={"urn": urn})
    note_source("normattiva", f"{API_URL}#{urn}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    return resp.status_code, body


async def interroga(url: str, *, vigenza: "str | None" = None, originale: bool = False,
                    scelta: "str | None" = None) -> Risposta:
    """Ask the API for the article of ``url`` (in force on ``vigenza``, or original).

    ``scelta`` is the day the chosen version must contain (defaults to
    ``vigenza``); pass "" to accept any single interval (the newest version, or
    the original one). Never raises.
    """
    if api_disabled():
        return Risposta(motivo="API OpenData disattivata (NORMATTIVA_API_DISABLED)")
    urn = urn_from_url(url)
    if not urn or "~art" not in urn:
        return Risposta(motivo="riferimento senza URN di articolo Normattiva")
    try:
        status, body = await _post(_urn_query(urn, vigenza, originale))
    except Exception as exc:  # network, TLS, proxy: the API is optional
        return Risposta(motivo=f"API OpenData non raggiungibile ({type(exc).__name__})")
    if status == 404:
        return Risposta(non_trovato=True, motivo="articolo non presente per quella data (HTTP 404)")
    if status != 200:
        return Risposta(motivo=f"API OpenData: HTTP {status}")
    giorno = vigenza if scelta is None else (scelta or None)
    return scegli(body, giorno)
