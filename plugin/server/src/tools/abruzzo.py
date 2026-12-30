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
from collections import OrderedDict
from io import BufferedReader, BytesIO, RawIOBase
import json
import re
import time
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
#: Budget laws are published with their annexes, up to 180 MB: only the parts
#: that hold the first pages are requested, never the whole file.
MAX_LARGE_PAGES = 60
_FIRST_PART = 2 * 1024 * 1024
_BLOCK = 512 * 1024
_MAX_BLOCKS = 24
_MAX_PARTIAL_BYTES = 40 * 1024 * 1024
MAX_TEXT_CHUNK = 18000
MAX_BULLETINS = 10
MAX_SEARCH_PAGES = 2
_PARALLEL = 3
#: From this year on the bulletins are pages whose PDFs may be read.
FIRST_READABLE_YEAR = 2023
#: Seconds after which the amendment check stops and returns a cursor: the
#: clients give up on a call after about a minute.
TIME_BUDGET = 30
#: A law still being read after this long is left to the next call.
HARD_LIMIT = 45
MAX_YEAR_PAGES = 12
_LIST_TTL = 3600
_MAX_CACHED_TEXTS = 200
#: Published PDFs never change, the list of the current year does.
_TEXTS: OrderedDict[str, tuple[str, bool]] = OrderedDict()
#: Readings a call left unfinished: the next one waits for them.
_READING: dict[str, asyncio.Task] = {}
_YEARS: dict[int, tuple[float, dict]] = {}
_ACTS: OrderedDict[str, tuple[float, list[dict]]] = OrderedDict()
_HTTP = {"follow_redirects": False, "headers": {
    "User-Agent": "mcp-legal-it (consultazione BURAT)",
    "Accept-Language": "it-IT,it;q=0.9",
}}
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


async def _get(client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
    if _safe_url(url, allow_search=True) is None:
        raise ValueError("URL non autorizzato")
    try:
        response = await retry_request(
            client, "GET", url, dataset="bura_abruzzo", max_retries=1, **kwargs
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


async def _bulletin_acts(client: httpx.AsyncClient, url: str) -> list[dict]:
    """The acts of a bulletin page, kept for an hour."""
    cached = _ACTS.get(url)
    if cached and time.monotonic() - cached[0] < _LIST_TTL:
        return cached[1]
    acts = _act_entries(await _get_html(client, url), url)
    _ACTS[url] = (time.monotonic(), acts)
    while len(_ACTS) > _MAX_CACHED_TEXTS:
        _ACTS.popitem(last=False)
    return acts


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

    async with httpx.AsyncClient(timeout=22, **_HTTP) as client:

        async def acts_of(url: str) -> list[dict]:
            async with gate:
                try:
                    return await _bulletin_acts(client, url)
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


class _RemotePdf(RawIOBase):
    """A large PDF read by parts, from the thread that extracts its text."""

    def __init__(self, url: str, size: int, client: httpx.AsyncClient, loop: asyncio.AbstractEventLoop):
        self._url, self._size, self._client, self._loop = url, size, client, loop
        self._position = 0
        self._fetched = 0
        self._blocks: OrderedDict[int, bytes] = OrderedDict()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._position, 2: self._size}[whence]
        self._position = max(0, base + offset)
        return self._position

    def _block(self, index: int) -> bytes:
        if index in self._blocks:
            self._blocks.move_to_end(index)
            return self._blocks[index]
        if self._fetched > _MAX_PARTIAL_BYTES:
            raise ValueError("PDF troppo grande da leggere anche per parti")
        start = index * _BLOCK
        end = min(start + _BLOCK, self._size) - 1
        data = asyncio.run_coroutine_threadsafe(
            _get_part(self._client, self._url, start, end), self._loop
        ).result(timeout=90)[0]
        if len(data) != end - start + 1:
            raise ValueError("Il BURAT non ha restituito la parte di PDF richiesta")
        self._fetched += len(data)
        self._blocks[index] = data
        while len(self._blocks) > _MAX_BLOCKS:
            self._blocks.popitem(last=False)
        return data

    def readinto(self, buffer) -> int:
        if self._position >= self._size:
            return 0
        index, offset = divmod(self._position, _BLOCK)
        data = self._block(index)[offset:offset + len(buffer)]
        buffer[:len(data)] = data
        self._position += len(data)
        return len(data)


async def _get_part(client: httpx.AsyncClient, url: str, start: int, end: int) -> tuple[bytes, int]:
    """Bytes start-end of a file and its full size (a server may send it whole)."""
    response = await _get(client, url, headers={"Range": f"bytes={start}-{end}"})
    if response.status_code != 206:
        return response.content, len(response.content)
    size = re.fullmatch(r"bytes \d+-\d+/(\d+)", response.headers.get("content-range", "").strip())
    if not size:
        raise ValueError("Risposta parziale del BURAT non riconosciuta")
    return response.content, int(size.group(1))


async def _pdf_text(url: str) -> tuple[str, bool]:
    """The text of a PDF and whether some pages were left out."""
    async with httpx.AsyncClient(timeout=35, follow_redirects=False) as client:
        content, size = await _get_part(client, url, 0, _FIRST_PART - 1)
        if not content.startswith(b"%PDF-"):
            raise ValueError("Il documento restituito non è un PDF valido")
        if len(content) < size <= MAX_PDF_BYTES:
            content += (await _get_part(client, url, len(content), size - 1))[0]
        if len(content) > MAX_PDF_BYTES:
            raise ValueError("PDF oltre il limite di 15 MB")
        if size <= MAX_PDF_BYTES:
            if len(content) != size:
                raise ValueError("PDF ricevuto incompleto dal BURAT")
            stream, limit = BytesIO(content), MAX_PAGES
        else:
            remote = _RemotePdf(url, size, client, asyncio.get_running_loop())
            stream, limit = BufferedReader(remote, buffer_size=64 * 1024), MAX_LARGE_PAGES

        def extract() -> tuple[str, bool]:
            reader = PdfReader(stream)
            total = len(reader.pages)
            parts = [(reader.pages[i].extract_text() or "") for i in range(min(limit, total))]
            return "\n\n".join(parts).strip(), total > limit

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


_SUFFIX = r"(?:\s*-?\s*(?:bis|ter|quater|quinquies|sexies|septies|octies|novies|decies)\b)?"
_REGIONAL = r"legg[ei]\s+regional[ei]|\bll?\s*\.?\s*rr?\b\.?"
#: The kind of act a number belongs to is the last one named before it.
_ACT_KIND = re.compile(
    rf"(?P<reg>{_REGIONAL})|decret|\bd\.?\s*(?:l|p|m|g)\b|\blegg[ei]\b|\bl\.\s|regolament|deliber|\bdgr\b",
    re.I,
)
_CHANGES = re.compile(
    r"sostituit|soppress|abrogat|aggiunt|inserit|modificat|prorogat|apportat[ae]\s+le\s+seguenti", re.I
)
_CHANGE_TITLE = re.compile(r"modific|integrazion|abrogazion|prorog|sostituzion|interpretazion", re.I)


async def _laws_of_year(client: httpx.AsyncClient, year: int) -> dict:
    """Every law of a year, by number, with what the BURAT did not let us list."""
    cached = _YEARS.get(year)
    if cached and time.monotonic() - cached[0] < _LIST_TTL:
        return cached[1]
    bulletins: dict[str, dict] = {}
    complete = False
    for pagina in range(MAX_YEAR_PAGES):
        html = await _get_html(client, _search_url(
            f"legge regionale {year} n.", f"{year}-01-01", f"{year + 1}-03-31", pagina))
        total = _total(html)
        if total is None:
            raise ValueError("Pagina dei risultati BURAT non riconosciuta")
        before = len(bulletins)
        bulletins.update((link["url"], link) for link in _bulletin_links(html))
        if len(bulletins) >= total:
            complete = True
            break
        if len(bulletins) == before:
            break
    errors: list[str] = []
    gate = asyncio.Semaphore(_PARALLEL)

    async def acts_of(url: str) -> list[dict]:
        async with gate:
            try:
                return await _bulletin_acts(client, url)
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"{url}: {type(exc).__name__}")
                return []

    laws: dict[int, dict] = {}
    for group in await asyncio.gather(*(acts_of(url) for url in bulletins)):
        for act in group:
            if not _is_law(act):
                continue
            number = int(LAW_NUMBER.search(act["titolo"]).group(1))
            if _match_law(act["titolo"], number, year) and (
                number not in laws or not laws[number]["url_documento"]
            ):
                laws[number] = act
    result = {
        "leggi": dict(sorted(laws.items())),
        # The laws of a year are numbered without gaps: a gap is one not found.
        "mancanti": [n for n in range(1, max(laws, default=0) + 1) if n not in laws],
        "completo": complete and not errors,
        "errori": errors,
    }
    if result["completo"]:
        _YEARS[year] = (time.monotonic(), result)
    return result


async def _law_text(url: str) -> tuple[str, bool]:
    if not url:
        raise ValueError("nessun PDF leggibile nella pagina del bollettino")
    if url in _TEXTS:
        _TEXTS.move_to_end(url)
        return _TEXTS[url]
    task = _READING.get(url)
    if task is None or task.get_loop() is not asyncio.get_running_loop():
        task = _READING[url] = asyncio.create_task(_pdf_text(url))
    try:
        result = await asyncio.shield(task)
    finally:
        if task.done():
            _READING.pop(url, None)
    _TEXTS[url] = result
    while len(_TEXTS) > _MAX_CACHED_TEXTS:
        _TEXTS.popitem(last=False)
    return result


async def _law_texts(urls: list[str], seconds: float) -> list:
    """The text, the exception, or None when the time ran out, for each PDF."""
    tasks = [asyncio.create_task(_law_text(url)) for url in urls]
    await asyncio.wait(tasks, timeout=max(1.0, seconds))
    out: list = []
    for task in tasks:
        if not task.done():
            task.cancel()
            out.append(None)
        else:
            out.append(task.exception() or task.result())
    return out


_MONTHS = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
           "settembre", "ottobre", "novembre", "dicembre")
#: A law amended before its promulgation has no number yet: it is named by the
#: Council minutes, "legge regionale approvata con verbale n. 24/1 dell'11 giugno 2025".
_MINUTES = re.compile(
    r"\b(?:legge\s+regionale|l\.\s*r\.)\s+(approvata\s+con\s+(?:verbale|deliberazione)[^.;()\"]{0,45}?"
    r"(?:\bn\.\s*)?(\d{1,3}\s*/\s*\d{1,2})\s+del(?:l['’])?\s*(\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}°?\s+[a-z]+\s+\d{4}))",
    re.I,
)
_PROMULGATED = re.compile(
    r"\bverbale\s+del\s+Consiglio\s+Regionale\s+n\.\s*(\d{1,3}\s*/\s*\d{1,2})\s+del(?:l['’])?\s*"
    r"(\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}°?\s+[a-z]+\s+\d{4})", re.I,
)


def _minutes_key(number: str, date: str) -> tuple | None:
    """("24/1", "11 giugno 2025") and ("24/1", "11.6.2025") are the same minutes."""
    parts = re.split(r"[./\s]+", date.lower().replace("°", ""))
    if len(parts) != 3:
        return None
    month = _MONTHS.index(parts[1]) + 1 if parts[1] in _MONTHS else parts[1]
    try:
        return tuple(int(x) for x in number.split("/")), (int(parts[2]), int(month), int(parts[0]))
    except ValueError:
        return None


async def _name_unnumbered(
    client: httpx.AsyncClient, text: str, numero: int, anno: int,
) -> tuple[str, list[str]]:
    """The text with "[n. 19/2025]" beside the laws cited by their minutes.

    The act of promulgation states the minutes of the law it promulgates: the
    match is read there. Those not found are returned apart, never guessed.
    """
    text = _clean_lines(text)
    wanted: dict[tuple, str] = {}
    for match in _MINUTES.finditer(text):
        key = _minutes_key(match.group(2), match.group(3))
        if key:
            wanted.setdefault(key, match.group(1))
    names: dict[tuple, str] = {}
    unknown: list[str] = []
    for key, words in wanted.items():
        (a, b), (approved, _, _) = key
        pool = []
        for year in range(anno, max(approved, FIRST_READABLE_YEAR) - 1, -1):
            laws = (await _laws_of_year(client, year))["leggi"]
            pool += [(n, year, laws[n]) for n in sorted(laws, reverse=True)
                     if laws[n]["url_documento"] and (year < anno or n < numero)]
        # The file of the text is often named after the minutes: "v024-01-signed.pdf".
        hint = re.compile(rf"(?<!\d)0*{a}[-_]0*{b}(?!\d)")
        hinted = [c for c in pool if any(hint.search(f["url"].rsplit("/", 1)[-1]) for f in c[2]["allegati"])]
        for n, year, act in (hinted + [c for c in pool if c not in hinted][:4])[:7]:
            try:
                promulgation, _ = await _law_text(act["url_documento"])
            except Exception:  # one unreadable act: the others may still match
                continue
            stated = _PROMULGATED.search(_clean(promulgation))
            if stated and _minutes_key(stated.group(1), stated.group(2)) == key:
                names[key] = f"{n}/{year}"
                break
        else:
            unknown.append(words)
    if names:
        def mark(match: re.Match) -> str:
            name = names.get(_minutes_key(match.group(2), match.group(3)))
            return match.group(0).replace(match.group(1), f"[n. {name}] {match.group(1)}") if name else match.group(0)

        text = _MINUTES.sub(mark, text)
    return text, unknown


def _clean_lines(text: str) -> str:
    """Join the lines of a citation, leaving the headings of the articles alone."""
    return _MINUTES.sub(lambda m: _clean(m.group(0)), text)


def _own_articles(text: str) -> list[tuple[str, str]]:
    """The law split into its own articles.

    An amending law quotes whole articles of the amended one ("Art. 14-bis"):
    only headings that go on from the previous number open a new article, so a
    doubtful heading leaves a longer passage and never hides one.
    """
    cuts: list[tuple[int, int]] = []
    last = 0
    for head in _ARTICLE.finditer(text):
        if head.group(1).isdigit() and last < int(head.group(1)) <= last + 2:
            last = int(head.group(1))
            cuts.append((last, head.start()))
    if not cuts:
        return [("", _clean(text))]
    parts = [("", _clean(text[:cuts[0][1]]))]
    for i, (number, start) in enumerate(cuts):
        end = cuts[i + 1][1] if i + 1 < len(cuts) else len(text)
        parts.append((str(number), _clean(text[start:end])))
    return parts


def _citations(text: str, numero: int, anno: int) -> list[re.Match]:
    """Where a text names the L.R. numero/anno, and not another act so numbered."""
    pattern = re.compile(
        rf"(?<![\d/])0*{numero}\s*/\s*(?:{anno}|{anno % 100:02d})\b(?!/)"
        rf"|\b{anno}\s*,?\s*n\s*[.°]?\s*0*{numero}\b(?!\s*/)"
        rf"|\bn\s*[.°]?\s*0*{numero}\s+del\s+[\w./ ]{{0,24}}?\b{anno}\b",
        re.I,
    )
    found = []
    for match in pattern.finditer(text):
        kinds = list(_ACT_KIND.finditer(text[max(0, match.start() - 200):match.start()]))
        if kinds and kinds[-1].group("reg"):
            found.append(match)
    return found


def _sentence(text: str) -> str:
    """Up to the end of the sentence; "n. 10" and "art. 5" do not end it."""
    return re.split(r"[;:]|(?<!\bn)(?<!\bnn)(?<!\bart)(?<!\bartt)\.\s+[A-Z0-9]", text, maxsplit=1)[0]


def _in_other_title(text: str, position: int) -> bool:
    """Whether a citation is inside the title of another act: "n. 22 (Modifiche alla l.r. ..."."""
    depth = 0
    for i in range(position - 1, max(-1, position - 1500), -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            if depth:
                depth -= 1
            elif re.search(r"(?:\bn\s*[.°]?\s*\d+|\d+\s*/\s*\d{2,4})\s*$", text[max(0, i - 25):i], re.I):
                return True
    return False


def _declares_change(passage: str, cites: list[re.Match]) -> bool:
    """Whether the article says it changes the law, rather than merely citing it."""
    cites = [m for m in cites if not _in_other_title(passage, m.start())]
    if not cites:
        return False
    first_paragraph = re.search(r"\)?\s1\.\s", passage[:900])
    end = first_paragraph.start() + 1 if first_paragraph else 300
    if _CHANGE_TITLE.search(passage[:end]) and any(m.start() < end for m in cites):
        return True
    for match in cites:
        before = passage[max(0, match.start() - 200):match.start()]
        # Up to the words "legge regionale": the dots of "l.r." and "art." are
        # not ends of sentence.
        before = re.sub(r"\bartt?\.", "art", before[:list(_ACT_KIND.finditer(before))[-1].start()], flags=re.I)
        # "Alla/All'articolo 5 della l.r. ... sono apportate / e' sostituito":
        # the change follows the citation, before the sentence ends.
        opening = re.search(r"(?:\ball[aeo'’]|\bagli\b|\bal\b|\bdel\b|\bdell[aeo'’]|\bdopo\b|\bnell[aeo'’])[^.;:]*$", before, re.I)
        sentence = _sentence(passage[match.end():match.end() + 600])
        if opening and _CHANGES.search(sentence):
            return True
        if re.search(r"(?:abrogat[aoie]|modificat[aoie])\b(?!\s+(?:dal|da)\b)(?!\s+dall)[^.;]*$", before, re.I):
            return True
    return False


#: The next point of an amending article: '...".; m) all'articolo 78 ...'.
_NEXT_POINT = re.compile(
    r"(?P<close>[\"”»]\s*\.?|soppress[aeio]|abrogat[aeio])\s*[;.]\s*[a-z]{1,2}(?:-[a-z]+)?\)\s+[^\"“«;]{0,120}?\barticol[oi]\s+\d", re.I
)
_MAX_PASSAGE = 6000
_CUT = "… [BRANO TAGLIATO: leggere l'articolo intero con leggi_legge_regione_abruzzo]"


def _article_mentions(passage: str, articolo: str, numero: int, anno: int, changed: bool = False) -> list[str]:
    """The points of a passage that speak of an article, without those of other acts.

    With `changed`, only where the same sentence changes that article.
    """
    base = re.match(r"\s*(\d+)\s*[-/ ]?\s*([a-z]*)\s*$", articolo, re.I)
    if not base:
        return []
    number, suffix = base.group(1), base.group(2)
    tail = rf"\s*-?\s*{suffix}\b" if suffix else (
        r"(?!\d)(?!\s*-?\s*(?:bis|ter|quater|quinquies|sexies|septies|octies|novies|decies)\b)"
    )
    wanted = re.compile(
        rf"\bart(?:icol[oi]|t?\.)\s*(?:\d+{_SUFFIX}\s*(?:,|ed?)\s*)*{number}{tail}", re.I
    )
    points: list[str] = []
    end = 0
    for match in wanted.finditer(passage):
        after = passage[match.end():match.end() + 90]
        owner = re.match(r"[^;:.]{0,30}?\b(?:della\s|dello\s|del\s|dell['’])\s*(.{0,60})", after, re.I)
        if owner:
            kind = _ACT_KIND.match(owner.group(1))
            if kind and (not kind.group("reg") or not _citations("l.r. " + owner.group(1), numero, anno)):
                continue
        if changed:
            sentence = _sentence(passage[match.end():match.end() + 600])
            source = re.search(r"\b(?:modificat|introdott|inserit|sostituit)[aoie]\s+dall['’]\s*$",
                               passage[max(0, match.start() - 40):match.start()], re.I)
            if source or not _CHANGES.search(sentence):
                continue
        if match.start() < end:
            continue
        # The whole amendment, up to the point about another article: one cut
        # short would hide the paragraphs it adds at its end.
        following = _NEXT_POINT.search(passage, match.end())
        stop = following.end("close") if following else len(passage)
        end = min(stop, match.start() + _MAX_PASSAGE)
        text = passage[max(0, match.start() - 60):end]
        points.append(("…" if match.start() > 60 else "") + text + (_CUT if end < stop else ""))
    return points


def _amendments(
    text: str, numero: int, anno: int, articolo: str = "", via: tuple[tuple[int, int, str], ...] = (),
) -> dict:
    """The articles of a later law that change, or just cite, the L.R. numero/anno.

    `via` are the provisions (number, year, article) already found to change it:
    a law that corrects one of them changes the L.R. indirectly.
    """
    changes, indirect, quotes = [], [], []
    for number, passage in _own_articles(text):
        if not number and len(passage) < 1500 and not _CHANGES.search(passage):
            continue
        label = number or "titolo o testo non diviso in articoli"
        cites = _citations(passage, numero, anno)
        direct = bool(cites) and _declares_change(passage, cites)
        points = _article_mentions(passage, articolo, numero, anno) if cites and articolo else []
        if cites:
            item: dict = {"articolo": label}
            if articolo:
                item["brani_sull_articolo_richiesto"] = points[:6]
            if not points:
                start = max(0, cites[0].start() - 200)
                item["brano"] = passage[start:start + 500] + (_CUT if start + 500 < len(passage) else "")
            (changes if direct else quotes).append(item)
        if direct and (points or not articolo):
            continue
        for n, y, article in via:
            again = _citations(passage, n, y)
            if not again or not _declares_change(passage, again):
                continue
            places = _article_mentions(passage, article, n, y, changed=True) if article else [passage[:500] + (_CUT if len(passage) > 500 else "")]
            if places:
                indirect.append({
                    "articolo": label, "tramite": f"art. {article} L.R. {n}/{y}" if article else f"L.R. {n}/{y}",
                    "brani": places[:3],
                })
    return {"modifiche": changes, "indirette": indirect, "citazioni": quotes}


_CURSOR = re.compile(r"(\d{4})/(\d{1,3})(\+?)(?:\|((?:\d{1,3}/\d{4}:\d*)(?:,\d{1,3}/\d{4}:\d*)*))?")
_MAX_VIA = 80


@mcp.tool(tags={"normativa"})
async def verifica_modifiche_legge_abruzzo(
    numero: int, anno: int, articolo: str = "", riprendi_da: str = "",
) -> str:
    """Cerca quali leggi regionali successive modificano una legge dell'Abruzzo.

    Legge il testo delle leggi pubblicate sul BURAT dal 2023 in poi, comprese le
    leggi omnibus che non indicano la modifica nel titolo e quelle che correggono
    una precedente legge di modifica. Lavora a tappe: finché la risposta contiene
    `riprendi_da`, RIPETERE la chiamata con quel valore, copiato per intero, e
    riunire i risultati. Per gli anni precedenti al 2023 esamina i soli titoli. Non produce il testo coordinato. Un esito vuoto NON
    significa assenza di modifiche, abrogazioni o sentenze costituzionali.

    Args:
        numero: Numero della legge (es. 58)
        anno: Anno della legge (es. 2023)
        articolo: Solo le modifiche a questo articolo (es. "77" o "12 bis"); vuoto = tutta la legge
        riprendi_da: Valore restituito dalla chiamata precedente, copiato per intero; vuoto = dall'inizio
    """
    oggi = today()
    if not (numero > 0 and 1970 <= anno <= 2100):
        return _output(esito="input_non_valido", errore="Estremi non validi")
    if articolo and not re.fullmatch(rf"\s*\d+{_SUFFIX}\s*", articolo, re.I):
        return _output(esito="input_non_valido", errore="Articolo non valido")
    first_year, first_number = max(anno, FIRST_READABLE_YEAR), 1
    if anno >= FIRST_READABLE_YEAR:
        first_number = numero + 1
    gaps_before = False
    via: list[tuple[int, int, str]] = []
    if riprendi_da:
        cursor = _CURSOR.fullmatch(riprendi_da.strip())
        if not cursor or not (first_year, first_number) <= (int(cursor[1]), int(cursor[2])) or int(cursor[1]) > oggi.year:
            return _output(esito="input_non_valido", errore="riprendi_da non valido: usare il valore restituito dalla chiamata precedente")
        year, start = int(cursor[1]), int(cursor[2])
        gaps_before = bool(cursor[3])
        for entry in (cursor[4] or "").split(",")[:_MAX_VIA]:
            if entry:
                law, article = entry.split(":")
                via.append((*map(int, law.split("/")), article))
    else:
        year, start = first_year, first_number

    opened = year
    began = time.monotonic()
    deadline = began + TIME_BUDGET
    errors: list[str] = []
    others: list[dict] = []
    title_laws: list[dict] = []
    titles_complete = True
    titles = None
    dal, al = f"{anno}-01-01", oggi.isoformat()
    if not riprendi_da:
        queries = [
            f"modific legge regionale {anno}, n. {numero}",
            f"modific l.r. {numero}/{anno}",
            f"legge regionale {anno}, n. {numero}",
            f"l.r. {numero}/{anno}",
            # "Modifiche alle leggi regionali 15/1989, ..., 58/2023"
            f"{numero}/{anno}",
        ]
        try:
            titles = await _lookup(queries, dal=dal, al=al, max_bulletins=2 * MAX_BULLETINS)
        except (httpx.HTTPError, ValueError) as exc:
            return _output(esito="fonte_non_disponibile", errore=str(exc) or type(exc).__name__)
        citing = [
            act for act in titles["atti"]
            if _cites_law(f'{act["titolo"]} {act["descrizione"]}', numero, anno)
            and not (_is_law(act) and _match_law(act["titolo"], numero, anno))
        ]
        title_laws = [act for act in citing if _is_law(act)]
        others = [
            {k: act[k] for k in ("titolo", "descrizione", "url_bollettino")}
            for act in citing if not _is_law(act)
        ]
        errors.extend(titles["errori_dettaglio"])
        titles_complete = titles["ricerca_completa"]

    known_before = len(via)
    changed: list[dict] = []
    indirect: list[dict] = []
    cited: list[dict] = []
    partial: list[dict] = []
    unnumbered: list[dict] = []
    unread: list[dict] = []
    read: list[str] = []
    missing: list[str] = []
    listing_complete = True
    cursor_out = ""
    async with httpx.AsyncClient(timeout=22, **_HTTP) as client:
        while year <= oggi.year and not cursor_out:
            if year > opened and time.monotonic() > deadline:
                cursor_out = f"{year}/{start}"
                break
            try:
                listing = await _laws_of_year(client, year)
            except (httpx.HTTPError, ValueError) as exc:
                if not read and not titles:
                    return _output(esito="fonte_non_disponibile", errore=str(exc) or type(exc).__name__)
                errors.append(f"elenco {year}: {str(exc) or type(exc).__name__}")
                cursor_out = f"{year}/{start}"
                break
            errors.extend(listing["errori"])
            listing_complete = listing_complete and listing["completo"]
            missing.extend(f"{n}/{year}" for n in listing["mancanti"] if n >= start)
            todo = [(n, act) for n, act in listing["leggi"].items() if n >= start]
            for i in range(0, len(todo), _PARALLEL):
                if (read or unread) and time.monotonic() > deadline:
                    cursor_out = f"{year}/{todo[i][0]}"
                    break
                batch = todo[i:i + _PARALLEL]
                texts = await _law_texts(
                    [_law_text_url(act) if act["url_documento"] else "" for _, act in batch],
                    began + HARD_LIMIT - time.monotonic(),
                )
                for (n, act), outcome in zip(batch, texts):
                    if outcome is None:
                        cursor_out = f"{year}/{n}"
                        break
                    label = {"legge": f"{n}/{year}", "titolo": act["titolo"], "oggetto": act["descrizione"][:300],
                             "url_testo": _law_text_url(act) or act["url_bollettino"]}
                    if isinstance(outcome, BaseException) or not outcome[0]:
                        reason = "PDF senza testo" if not isinstance(outcome, BaseException) else (
                            str(outcome) or type(outcome).__name__)
                        unread.append({**label, "motivo": reason[:200]})
                        continue
                    text, truncated = outcome
                    read.append(f"{n}/{year}")
                    if _MINUTES.search(text):
                        try:
                            text, unknown = await asyncio.wait_for(
                                _name_unnumbered(client, text, n, year),
                                max(5.0, began + HARD_LIMIT - time.monotonic()),
                            )
                        except asyncio.TimeoutError:
                            # What was read stays in memory for the next call.
                            read.pop()
                            cursor_out = f"{year}/{n}"
                            break
                        except (httpx.HTTPError, ValueError) as exc:
                            unknown = [str(exc) or type(exc).__name__]
                        unnumbered.extend({"legge": f"{n}/{year}", "richiamo": words} for words in unknown)
                    if truncated:
                        # Past the closing article only the annexes are left.
                        whole = re.search(r"\bart(?:icolo)?\.?\s*\d+\s*\(\s*entrata in vigore", _clean(text), re.I)
                        (partial if whole else unread).append({
                            "legge": label["legge"], "titolo": act["titolo"], "url_testo": label["url_testo"],
                            "motivo": "letti gli articoli, non tutti gli allegati" if whole
                            else "lette solo le prime pagine",
                        })
                    result = _amendments(text, numero, anno, articolo, tuple(via))
                    if result["modifiche"]:
                        changed.append({**label, "passi": result["modifiche"]})
                    if result["indirette"]:
                        indirect.append({**label, "passi": result["indirette"]})
                    for step in result["modifiche"] + result["indirette"]:
                        if articolo and "tramite" not in step and not step.get("brani_sull_articolo_richiesto"):
                            continue
                        entry = (n, year, step["articolo"] if step["articolo"].isdigit() else "")
                        if entry not in via and len(via) < _MAX_VIA:
                            via.append(entry)
                    if result["citazioni"]:
                        cited.append({**label, "passi": result["citazioni"][:5]})
                if cursor_out:
                    break
            if not cursor_out:
                year, start = year + 1, 1

    if articolo:
        on_article = [law for law in changed if any(p.get("brani_sull_articolo_richiesto") for p in law["passi"])]
        elsewhere = [law for law in changed if law not in on_article]
        on_article = [
            {**law, "passi": [p for p in law["passi"] if p.get("brani_sull_articolo_richiesto")]} for law in on_article
        ]
        # A bare citation may still speak of the article: show those too.
        cited = [
            {**law, "passi": [p for p in law["passi"] if p.get("brani_sull_articolo_richiesto")]} for law in cited
            if any(p.get("brani_sull_articolo_richiesto") for p in law["passi"])
        ]
        changed = on_article
    else:
        elsewhere = []
    finished = not cursor_out
    gaps = gaps_before or bool(unread or missing or errors or unnumbered) or not listing_complete
    if cursor_out:
        cursor_out += "+" if gaps else ""
        if via:
            cursor_out += "|" + ",".join(f"{n}/{y}:{article}" for n, y, article in via)
    return _output(
        esito=(
            "modifiche_individuate" if changed or indirect
            else "nessuna_ulteriore_modifica_in_questa_tappa" if known_before
            else "nessuna_modifica_individuata_nei_testi_letti" if finished
            else "nessuna_modifica_individuata_finora"
        ),
        riferimento=f"L.R. Abruzzo {numero}/{anno}" + (f", art. {articolo.strip()}" if articolo else ""),
        ricerca_completa=finished and not gaps and anno >= FIRST_READABLE_YEAR,
        riprendi_da=cursor_out or None,
        leggi_che_la_modificano=changed,
        modifiche_indirette=indirect,
        leggi_che_modificano_altri_articoli=[
            {k: law[k] for k in ("legge", "titolo", "oggetto", "url_testo")} for law in elsewhere
        ],
        leggi_che_la_citano_soltanto=cited,
        leggi_che_la_citano=[_present(act) for act in title_laws],
        altri_atti_che_la_citano=others[:20],
        leggi_lette=read,
        leggi_non_lette=unread,
        leggi_lette_senza_allegati=partial,
        numeri_non_trovati=missing,
        richiami_a_leggi_non_identificate=unnumbered,
        periodo_solo_titoli=f"{anno}-{FIRST_READABLE_YEAR - 1}" if anno < FIRST_READABLE_YEAR else None,
        ricerca=_search_url(f"{numero}/{anno}", dal, al),
        bollettini_da_esaminare=titles["bollettini"] if titles else [],
        bollettini_esaminati=titles["bollettini_esaminati"] if titles else 0,
        ricerca_titoli_completa=titles_complete if not riprendi_da else None,
        errori_dettaglio=errors,
        avvertenza=(
            "VERIFICA NON FINITA: ripetere la chiamata con riprendi_da, copiato per intero. " if cursor_out else ""
        ) + (
            "Nelle tappe precedenti alcune leggi non sono state lette: vedere leggi_non_lette, numeri_non_trovati e richiami_a_leggi_non_identificate. "
            if gaps_before else ""
        ) + "Esito ricavato dai testi pubblicati, da controllare sugli articoli indicati: la distinzione tra modifica e "
        "citazione è automatica. Non è un testo coordinato e non comprende sentenze costituzionali, leggi statali "
        "sopravvenute, né la data di entrata in vigore delle singole modifiche.",
    )
