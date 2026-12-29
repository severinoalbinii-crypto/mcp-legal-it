"""Consultazione verificabile delle leggi regionali abruzzesi sul BURAT.

Il BURAT è la fonte di pubblicazione ufficiale; la ricerca nel suo indice non
garantisce esaustività né produce automaticamente un testo coordinato vigente.
Le funzioni NON devono essere usate per attestare l'assenza di modifiche.

Struttura del sito, rilevata il 29/12/2026:

- la ricerca (`/cerca`) confronta le parole NELL'ORDINE in cui sono scritte:
  "legge regionale 2024 n. 4" trova il titolo "Legge regionale 25 Gennaio 2024
  n. 4", "legge regionale n. 4 2024" no;
- dal 2023 circa ogni bollettino è una pagina `/node/<id>` con una scheda per
  atto. Il PDF principale di una legge è il solo ATTO DI PROMULGAZIONE: il testo
  sta nell'allegato "Articolato";
- i bollettini precedenti sono pagine `/bollettino/<id>/storico` e i loro PDF
  stanno in `/sites/.../archivio_bura/`, percorso che il robots.txt del sito
  esclude: qui si indica il collegamento, il file non viene mai scaricato.
"""

from __future__ import annotations

import asyncio
from io import BytesIO
import json
import re
from urllib.parse import urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from src.lib._clock import today
from src.lib._http import retry_request
from src.server import mcp

BASE = "https://bura.regione.abruzzo.it"
SEARCH_PATH = "/cerca"
MAX_PDF_BYTES = 15 * 1024 * 1024
MAX_PAGES = 150
MAX_TEXT_CHUNK = 18000
MAX_BULLETINS = 10
MAX_SEARCH_PAGES = 2
_PARALLEL = 3
LAW_HEAD = re.compile(r"\blegge\s+regionale\b", re.I)
LAW_NUMBER = re.compile(r"\bn\s*[.°]?\s*(\d+)\b", re.I)
_ERRATA = re.compile(r"\berrata\s+corrige\b", re.I)
#: An act's own heading in the 2006-2022 search results ("LEGGE REGIONALE
#: 10.12.2019, N. 44 - ..."); laws merely cited there are in lower case.
_LISTED_LAW = re.compile(r"LEGGE REGIONALE \d{1,2}[./]\d{1,2}[./]\d{4}\s*,?\s*[Nn]\s*[.°]\s*\d+")
_BULLETIN_PATH = re.compile(r"/(?:node/\d+|bollettino/\d+/storico|bollettini/[^/]+)/?")
_FILES_PATH = "/sites/bura.regione.abruzzo.it/"
#: Escluso dal robots.txt del sito: si cita, non si scarica.
_ARCHIVE_PATH = "/sites/bura.regione.abruzzo.it/archivio_bura/"
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_ARTICLE = re.compile(
    r"^[ \t]*Art(?:icolo)?\.?[ \t]*(\d+(?:[ \t]*[-/]?[ \t]*(?:bis|ter|quater|quinquies|sexies|septies|octies|novies|decies))?)"
    r"[ \t]*\.?[ \t]*$",
    re.I | re.M,
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _official_url(href: str) -> str | None:
    """An https URL on the BURAT host, whatever its path; None otherwise."""
    url = urljoin(BASE, href)
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "bura.regione.abruzzo.it":
        return None
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        return None
    return url


def _safe_url(href: str, *, allow_search: bool = False) -> str | None:
    """Accept only the BURAT resources this module may request.

    The historical PDF archive is refused: the site's robots.txt excludes it.
    """
    url = _official_url(href)
    if url is None:
        return None
    path = urlparse(url).path
    if ".." in path or path.lower().startswith(_ARCHIVE_PATH):
        return None
    if _BULLETIN_PATH.fullmatch(path) or path.startswith(_FILES_PATH):
        return url
    if allow_search and path == SEARCH_PATH:
        return url
    return None


def _is_historical(url: str) -> bool:
    return urlparse(url).path.rstrip("/").endswith("/storico")


def _search_url(query: str, dal: str = "", al: str = "", pagina: int = 0) -> str:
    params = {"cerca_testo": query}
    if dal:
        params["min"] = dal
    if al:
        params["max"] = al
    if pagina:
        params["page"] = str(pagina)
    return BASE + SEARCH_PATH + "?" + urlencode(params)


def _bulletin_links(html: str) -> list[dict]:
    """Bulletins listed by a search page, one entry per bulletin.

    A historical bulletin is repeated once per matching act, with that act's
    title beside the link: the titles are gathered in `descrizione`, and the
    headings that are regional laws in `leggi`.
    """
    soup = BeautifulSoup(html, "html.parser")
    root = soup.find("main") or soup
    anchors = []
    for a in root.select("a[href]"):
        url = _safe_url(a["href"])
        if url and _BULLETIN_PATH.fullmatch(urlparse(url).path):
            anchors.append((a, url))
    members = {id(a) for a, _ in anchors}
    found: dict[str, dict] = {}
    for a, url in anchors:
        title = _clean(a.get_text(" ", strip=True)) or "Bollettino BURAT"
        # The result card is the widest ancestor holding this link alone, and
        # never the page itself (which also holds the search form).
        card = a
        while card.parent is not None and card.parent is not root:
            wider = card.parent
            if wider.find("form") or "Trovati" in wider.get_text(" ") or any(
                id(other) in members and other is not a for other in wider.select("a[href]")
            ):
                break
            card = wider
        description = _clean(card.get_text(" ", strip=True)).removeprefix(title).strip()
        entry = found.setdefault(url, {"titolo": title, "descrizione": "", "url": url})
        for law in _LISTED_LAW.findall(description):
            if law not in entry.setdefault("leggi", []):
                entry["leggi"].append(law)
        if description and description not in entry["descrizione"]:
            entry["descrizione"] = f'{entry["descrizione"]} {description}'.strip()[:1200]
    return list(found.values())


def _total(html: str) -> int | None:
    match = re.search(r"Trovati\s+(\d+)\s+bollettin", _clean(BeautifulSoup(html, "html.parser").get_text(" ")))
    return int(match.group(1)) if match else None


def _act_entries(html: str, bulletin_url: str) -> list[dict]:
    """Every act of a bulletin page: heading, summary, main PDF and attachments."""
    soup = BeautifulSoup(html, "html.parser")
    root = soup.find("main") or soup
    found: list[dict] = []
    seen = set()
    for heading in root.find_all(["h3", "h4", "h5", "h6"]):
        title = _clean(heading.get_text(" ", strip=True))
        text: list[str] = []
        files: list[dict[str, str]] = []
        for node in heading.next_elements:
            name = getattr(node, "name", None)
            if name in _HEADINGS and node is not heading:
                break
            if name == "p" and node.find("a") is None:
                snippet = _clean(node.get_text(" ", strip=True))
                # The issuing body of the NEXT card precedes its heading.
                if snippet and "category-top" not in (node.get("class") or []):
                    text.append(snippet)
            elif name == "a":
                url = _safe_url(node.get("href", ""))
                if url and urlparse(url).path.startswith(_FILES_PATH):
                    files.append({"titolo": _clean(node.get_text(" ", strip=True)), "url": url})
        if not files and not LAW_HEAD.search(title):
            continue
        # Historical pages print each act twice (card and pop-up window).
        if _is_historical(bulletin_url) and title in seen:
            continue
        seen.add(title)
        found.append({
            "titolo": title,
            "descrizione": " ".join(dict.fromkeys(text))[:1200],
            "url_bollettino": bulletin_url,
            "url_documento": files[0]["url"] if files else "",
            "allegati": files[1:],
        })
    return found


def _is_law(act: dict) -> bool:
    """Its heading names a numbered regional law, and it is not an errata corrige."""
    title = act["titolo"]
    return bool(LAW_HEAD.search(title) and LAW_NUMBER.search(title) and not _ERRATA.search(title))


def _law_entries(html: str, bulletin_url: str) -> list[dict]:
    """Only the acts whose own heading is a numbered regional law."""
    return [act for act in _act_entries(html, bulletin_url) if _is_law(act)]


def _match_law(title: str, numero: int, anno: int) -> bool:
    if not LAW_HEAD.search(title) or not re.search(rf"\b{anno}\b", title):
        return False
    match = LAW_NUMBER.search(title)
    return bool(match and int(match.group(1)) == numero)


def _cites_law(text: str, numero: int, anno: int) -> bool:
    """Whether a text names the L.R. numero/anno, in the forms the BURAT uses."""
    short = rf"\b0*{numero}\s*/\s*(?:{anno}|{anno % 100:02d})\b"
    long = rf"\b{anno}\s*,?\s*n\s*[.°]?\s*0*{numero}\b(?!\s*/)"
    reverse = rf"\b0*{numero}\s+del\s+[\w./ ]{{0,24}}?\b{anno}\b"
    return bool(
        re.search(r"\b(?:legge\s+regionale|leggi\s+regionali|ll?\.?\s*rr?\b)", text, re.I)
        and re.search(f"{short}|{long}|{reverse}", text, re.I)
    )


def _law_text_url(act: dict) -> str:
    """The PDF with the articles: the "Articolato" attachment when there is one.

    The main PDF of a law is the one-page act of promulgation.
    """
    for file in act.get("allegati", []):
        if re.search(r"articolato|testo\s+(?:della\s+)?legge", file["titolo"], re.I):
            return file["url"]
    return act["url_documento"]


def _article(text: str, articolo: str) -> tuple[str, int]:
    """The article's text and how many headings carry that number."""
    def key(value: str) -> str:
        return re.sub(r"[\s/-]+", "", value).lower()

    heads = list(_ARTICLE.finditer(text))
    hits = [i for i, head in enumerate(heads) if key(head.group(1)) == key(articolo)]
    if not hits:
        return "", 0
    first = hits[0]
    end = heads[first + 1].start() if first + 1 < len(heads) else len(text)
    return text[heads[first].start():end].strip(), len(hits)


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response:
    if _safe_url(url, allow_search=True) is None:
        raise ValueError("URL non autorizzato")
    try:
        response = await retry_request(
            client, "GET", url, dataset="bura_abruzzo", max_retries=1
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.is_redirect:
            raise ValueError("Il BURAT ha risposto con un reindirizzamento non verificato") from exc
        raise
    return response


async def _get_html(client: httpx.AsyncClient, url: str) -> str:
    page = await _get(client, url)
    if "html" not in page.headers.get("content-type", "").lower():
        raise ValueError("Risposta non HTML dal BURAT")
    return page.text


async def _lookup(
    queries: list[str], *, dal: str = "", al: str = "", max_bulletins: int = MAX_BULLETINS,
    found=None,
) -> dict:
    """Run the searches in order, then read the acts of the bulletins listed.

    `found(act)` ends the work at the first query whose bulletins hold the act.
    """
    bulletins: dict[str, dict] = {}
    acts: list[dict] = []
    errors: list[str] = []
    read: set[str] = set()
    complete = True
    gate = asyncio.Semaphore(_PARALLEL)

    async with httpx.AsyncClient(timeout=22, follow_redirects=False, headers={
        "User-Agent": "mcp-legal-it (consultazione BURAT)",
        "Accept-Language": "it-IT,it;q=0.9",
    }) as client:

        async def acts_of(url: str) -> list[dict]:
            async with gate:
                try:
                    return _act_entries(await _get_html(client, url), url)
                except (httpx.HTTPError, ValueError) as exc:
                    errors.append(f"{url}: {type(exc).__name__}")
                    return []

        for query in queries:
            listed = 0
            for pagina in range(MAX_SEARCH_PAGES):
                html = await _get_html(client, _search_url(query, dal, al, pagina))
                total = _total(html)
                if total is None:
                    raise ValueError("Pagina dei risultati BURAT non riconosciuta")
                links = _bulletin_links(html)
                listed += len(links)
                for link in links:
                    if link["url"] in bulletins:
                        continue
                    bulletins[link["url"]] = link
                    acts.extend(
                        {"titolo": law, "descrizione": "", "url_bollettino": link["url"],
                         "url_documento": "", "allegati": []}
                        for law in link.get("leggi", [])
                    )
                if not links or listed >= total:
                    break
            else:
                complete = False
            if found is not None and any(found(act) for act in acts):
                break
            todo = [url for url in bulletins if url not in read]
            if len(read) + len(todo) > max_bulletins:
                complete = False
                todo = todo[:max(0, max_bulletins - len(read))]
            read.update(todo)
            for group in await asyncio.gather(*(acts_of(url) for url in todo)):
                acts.extend(group)
            if found is not None and any(found(act) for act in acts):
                break
    return {
        "bollettini": list(bulletins.values()),
        "atti": acts,
        "errori_dettaglio": errors,
        "ricerca_completa": complete and not errors,
        "bollettini_esaminati": len(read),
    }


def _law_queries(numero: int, anno: int) -> list[str]:
    """The three spellings of a law's heading across the BURAT's formats."""
    return [
        f"legge regionale {anno} n. {numero}",
        f"legge regionale {anno}, n. {numero}",
        f"legge regionale {anno} n° {numero}",
    ]


async def _find_law(numero: int, anno: int) -> dict:
    """A law is published within weeks: search its year and the next quarter."""
    return await _lookup(
        _law_queries(numero, anno), dal=f"{anno}-01-01", al=f"{anno + 1}-03-31",
        found=lambda act: _is_law(act) and _match_law(act["titolo"], numero, anno),
    )


def _output(**data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _errata(acts: list[dict], numero: int, anno: int) -> list[dict]:
    return [
        {"titolo": act["titolo"], "descrizione": act["descrizione"],
         "url_bollettino": act["url_bollettino"], "url_documento": act["url_documento"]}
        for act in acts
        if _ERRATA.search(act["titolo"]) and _match_law(act["titolo"], numero, anno)
    ]


def _present(act: dict) -> dict:
    return {**act, "url_testo": _law_text_url(act)}


@mcp.tool(tags={"normativa"})
async def cerca_leggi_regione_abruzzo(
    query: str = "",
    anno: int = 0,
    numero: int = 0,
    max_risultati: int = 10,
) -> str:
    """Cerca leggi regionali dell'Abruzzo nel BURAT ufficiale per estremi o parole.

    Con numero e anno individua la legge; con le parole cerca nei titoli degli atti.
    Il sito confronta le parole nell'ordine scritto: usare poche parole consecutive
    del titolo (es. "governo del territorio").
    Non certifica che la ricerca sia esaustiva e non calcola la vigenza.
    Se il BURAT è irraggiungibile, restituisce un errore, MAI zero risultati.

    Args:
        query: Parole del titolo; facoltative se si indicano numero e anno
        anno: Anno della legge (con le sole parole: anno di pubblicazione)
        numero: Numero della legge; richiede anno
        max_risultati: Numero massimo di leggi restituite (1-10)
    """
    query = _clean(query)
    if not query and not (anno and numero):
        return _output(esito="input_non_valido", errore="Indicare argomento o numero e anno")
    if anno and not 1970 <= anno <= 2100 or numero < 0 or (numero and not anno):
        return _output(esito="input_non_valido", errore="Anno/numero non validi")
    if len(query) > 180:
        return _output(esito="input_non_valido", errore="Ricerca troppo lunga")
    limit = max(1, min(max_risultati, MAX_BULLETINS))
    dal, al = (f"{anno}-01-01", f"{anno}-12-31") if anno else ("", "")
    try:
        if numero:
            hits = await _find_law(numero, anno)
        else:
            hits = await _lookup([query], dal=dal, al=al)
    except (httpx.HTTPError, ValueError) as exc:
        return _output(
            esito="fonte_non_disponibile", fonte=BASE, errore=str(exc) or type(exc).__name__
        )
    laws = [act for act in hits["atti"] if _is_law(act)]
    others: list[dict] = []
    if numero:
        laws = [act for act in laws if _match_law(act["titolo"], numero, anno)]
    else:
        words = query.casefold().split()
        relevant = [
            act for act in laws
            if all(w in f'{act["titolo"]} {act["descrizione"]}'.casefold() for w in words)
        ]
        # A bulletin may match for a resolution while carrying unrelated laws.
        others = [act["titolo"] for act in laws if act not in relevant]
        laws = relevant
    shown = _law_queries(numero, anno)[0] if numero else query
    return _output(
        esito="risultati" if laws else "nessuna_legge_identificata_nel_campione",
        fonte_ufficiale=BASE,
        ricerca=_search_url(shown, dal, f"{anno + 1}-03-31" if numero else al),
        leggi=[_present(act) for act in laws[:limit]],
        errata_corrige=_errata(hits["atti"], numero, anno) if numero else [],
        altre_leggi_negli_stessi_bollettini=others[:20],
        bollettini_da_verificare=hits["bollettini"][:limit],
        bollettini_esaminati=hits["bollettini_esaminati"],
        ricerca_completa=hits["ricerca_completa"],
        errori_dettaglio=hits["errori_dettaglio"],
        avvertenza="L'indice BURAT e il campione di bollettini non garantiscono esaustività o testo vigente; verificare tutte le modifiche pubblicate.",
    )


async def _pdf_text(url: str) -> tuple[str, bool]:
    async with httpx.AsyncClient(timeout=35, follow_redirects=False) as client:
        response = await _get(client, url)
    content = response.content
    if len(content) > MAX_PDF_BYTES:
        raise ValueError("PDF oltre il limite di 15 MB")
    if not content.startswith(b"%PDF-"):
        raise ValueError("Il documento restituito non è un PDF valido")

    def extract() -> tuple[str, bool]:
        reader = PdfReader(BytesIO(content))
        parts = [(page.extract_text() or "") for page in reader.pages[:MAX_PAGES]]
        return "\n\n".join(parts).strip(), len(reader.pages) > MAX_PAGES

    return await asyncio.to_thread(extract)


@mcp.tool(tags={"normativa"})
async def leggi_legge_regione_abruzzo(
    numero: int,
    anno: int,
    articolo: str = "",
    url_documento: str = "",
    da_carattere: int = 1,
) -> str:
    """Legge il testo pubblicato sul BURAT di una legge regionale dell'Abruzzo.

    Individua la legge per estremi e legge l'allegato "Articolato" (il PDF principale
    del BURAT è il solo atto di promulgazione). È il testo ORIGINARIO pubblicato, mai
    il testo coordinato vigente. Per i bollettini anteriori al 2023 circa restituisce
    il collegamento da aprire, perché il sito esclude quei PDF dall'accesso automatico.
    Scansioni prive di testo estraibile sono segnalate, non inventate.

    Args:
        numero: Numero della legge (es. 58)
        anno: Anno della legge (es. 2023)
        articolo: Solo questo articolo (es. "77" o "12 bis"); vuoto = tutta la legge
        url_documento: PDF del BURAT da leggere al posto di quello individuato
        da_carattere: Posizione da cui riprendere la lettura (da 1)
    """
    if not (1970 <= anno <= 2100 and numero > 0 and da_carattere > 0):
        return _output(esito="input_non_valido", errore="Estremi o posizione non validi")
    if len(articolo) > 20:
        return _output(esito="input_non_valido", errore="Articolo non valido")
    act: dict = {}
    errata: list[dict] = []
    if url_documento:
        url = _safe_url(url_documento)
        if not url or not urlparse(url).path.lower().endswith(".pdf"):
            return _output(
                esito="input_non_valido",
                errore="È ammesso solo un PDF ufficiale BURAT fuori dall'archivio storico",
            )
    else:
        try:
            hits = await _find_law(numero, anno)
        except (httpx.HTTPError, ValueError) as exc:
            return _output(esito="fonte_non_disponibile", errore=str(exc) or type(exc).__name__)
        candidates = [
            a for a in hits["atti"] if _is_law(a) and _match_law(a["titolo"], numero, anno)
        ]
        readable = [a for a in candidates if a["url_documento"]]
        if not readable:
            return _output(
                esito="consultare_bollettino" if candidates else "documento_non_individuato",
                riferimento=f"L.R. Abruzzo {numero}/{anno}",
                ricerca=_search_url(_law_queries(numero, anno)[0], f"{anno}-01-01", f"{anno + 1}-03-31"),
                leggi_individuate=candidates,
                bollettini_da_aprire=(
                    [b for b in hits["bollettini"] if b["url"] in {a["url_bollettino"] for a in candidates}]
                    or hits["bollettini"][:MAX_BULLETINS]
                ),
                ricerca_completa=hits["ricerca_completa"],
                errori_dettaglio=hits["errori_dettaglio"],
                avvertenza="Testo non letto: se la legge è individuata, aprire il bollettino indicato; altrimenti i bollettini sono solo da verificare. Il mancato reperimento non dimostra l'inesistenza della norma.",
            )
        act = readable[0]
        errata = _errata(hits["atti"], numero, anno)
        url = _law_text_url(act)
    try:
        text, pages_truncated = await _pdf_text(url)
    except Exception as exc:
        return _output(esito="lettura_non_riuscita", url=url, errore=f"{type(exc).__name__}: {exc}")
    if not text:
        return _output(esito="pdf_senza_testo", url=url, avvertenza="Probabile scansione: estrazione testuale non possibile.")
    occurrences = None
    if articolo.strip():
        text, occurrences = _article(text, articolo)
        if not text:
            return _output(
                esito="articolo_non_individuato", url_documento=url, articolo=articolo,
                pagine_troncate=pages_truncated,
                avvertenza="Rubrica dell'articolo non riconosciuta nel PDF: non dimostra che l'articolo non esista.",
            )
    start = da_carattere - 1
    chunk = text[start:start + MAX_TEXT_CHUNK]
    return _output(
        esito="testo_estratto" if chunk else "fine_testo",
        riferimento_richiesto=f"L.R. Abruzzo {numero}/{anno}",
        titolo=act.get("titolo", ""),
        oggetto=act.get("descrizione", ""),
        url_documento=url,
        url_atto_promulgazione=act.get("url_documento", "") if act.get("url_documento") != url else "",
        url_bollettino=act.get("url_bollettino", ""),
        allegati=[f for f in act.get("allegati", []) if f["url"] != url],
        errata_corrige=errata,
        articolo=articolo or None,
        occorrenze_articolo=occurrences,
        testo=chunk,
        da_carattere=da_carattere,
        caratteri_totali=len(text),
        prossimo_da_carattere=start + len(chunk) + 1 if start + len(chunk) < len(text) else None,
        pagine_troncate=pages_truncated,
        avvertenza="Testo originario estratto dal PDF pubblicato. Non è il testo coordinato vigente; verificare articolo e successive modifiche.",
    )


@mcp.tool(tags={"normativa"})
async def verifica_modifiche_legge_abruzzo(numero: int, anno: int) -> str:
    """Cerca nel BURAT gli atti che citano nel titolo una legge regionale dell'Abruzzo.

    Distingue le leggi successive dagli altri atti (delibere, avvisi). Ricerca
    indicativa: le modifiche contenute negli articoli di altre leggi non compaiono
    nei titoli (es. le leggi omnibus). Un esito vuoto NON significa assenza di modifiche, abrogazioni o
    sentenze costituzionali.

    Args:
        numero: Numero della legge (es. 58)
        anno: Anno della legge (es. 2023)
    """
    if not (numero > 0 and 1970 <= anno <= 2100):
        return _output(esito="input_non_valido", errore="Estremi non validi")
    dal, al = f"{anno}-01-01", today().isoformat()
    queries = [
        f"modific legge regionale {anno}, n. {numero}",
        f"modific l.r. {numero}/{anno}",
        f"legge regionale {anno}, n. {numero}",
        f"l.r. {numero}/{anno}",
    ]
    try:
        hits = await _lookup(queries, dal=dal, al=al, max_bulletins=2 * MAX_BULLETINS)
    except (httpx.HTTPError, ValueError) as exc:
        return _output(esito="fonte_non_disponibile", errore=str(exc) or type(exc).__name__)
    citing = [
        act for act in hits["atti"]
        if _cites_law(f'{act["titolo"]} {act["descrizione"]}', numero, anno)
        and not (_is_law(act) and _match_law(act["titolo"], numero, anno))
    ]
    return _output(
        esito="ricerca_indicativa",
        riferimento=f"L.R. Abruzzo {numero}/{anno}",
        ricerca=_search_url(queries[2], dal, al),
        leggi_che_la_citano=[_present(act) for act in citing if _is_law(act)],
        altri_atti_che_la_citano=[
            {k: act[k] for k in ("titolo", "descrizione", "url_bollettino")}
            for act in citing if not _is_law(act)
        ][:20],
        bollettini_da_esaminare=hits["bollettini"],
        bollettini_esaminati=hits["bollettini_esaminati"],
        ricerca_completa=hits["ricerca_completa"],
        errori_dettaglio=hits["errori_dettaglio"],
        avvertenza="NON è una verifica esaustiva della vigenza: sono esaminati i titoli, non gli articoli delle leggi successive (es. la L.R. 13/2026 modifica la L.R. 58/2023 all'art. 32 senza indicarla nel titolo). Confrontare testi pubblicati sul BURAT e banca dati dei testi vigenti del Consiglio regionale.",
    )
