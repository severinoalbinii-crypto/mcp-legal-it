"""Read the public Corte dei conti BDU via the rendered search form."""
import json
import re
import sys
from urllib.parse import urlsplit

HOME = "https://banchedati.corteconti.it/"
DETAIL = HOME + "documentDetail/"
ROW = 'tr:has(button[title="Vai al dettaglio"])'


def valid_detail(url: str) -> bool:
    return bool(url.startswith(DETAIL) and re.fullmatch(
        r"[\w-]+(?:/[\w-]+){2,6}", url[len(DETAIL):]
    ))


class Unavailable(Exception):
    pass


def restrict(route):
    url = urlsplit(route.request.url)
    resource = route.request.resource_type
    portal = url.netloc == "banchedati.corteconti.it" and resource not in {
        "image", "font", "media"
    }
    # The public BDU page loads search results and document data from this origin.
    data = url.netloc == "corteconti-iit.almawave.cloud" and resource in {"xhr", "fetch"}
    if url.scheme == "https" and (portal or data):
        route.continue_()
    else:
        route.abort()


def check_access(tab):
    if tab.title().lower() == "access denied":
        raise Unavailable("Accesso negato dalla BDU.")


def read_detail(tab, url):
    if not valid_detail(url):
        raise Unavailable("Link di dettaglio BDU non riconosciuto.")
    content = tab.locator("#documentDetailDiv")
    content.wait_for(state="visible")
    tab.wait_for_function(
        "() => document.querySelector('#documentDetailDiv')?.innerText.trim().length > 100"
    )
    if tab.url.rstrip("/") != url:
        raise Unavailable("La BDU ha aperto una pagina diversa dal documento richiesto.")
    return {"text": content.inner_text().strip(), "url": url}


def search(tab, request):
    field = tab.get_by_role("textbox", name="Inserire un testo per la ricerca")
    tab.get_by_text("Provvedimenti della Corte dei conti", exact=True).wait_for()
    tab.wait_for_function(r"() => /[1-9][0-9.]*\s+documenti Giurisdizione/i.test(document.body.innerText)")
    field.wait_for()
    if request["archive"] != "Tutte le banche dati":
        tab.get_by_text("Tutte le banche dati", exact=True).click()
        tab.get_by_role("option", name=request["archive"], exact=True).click()
    field.fill(request["query"])
    preview = tab.get_by_text("VAI AI RISULTATI DELLA RICERCA", exact=True)
    if len(request["query"].split()) > 1:
        from playwright.sync_api import TimeoutError as PreviewTimeout
        try:
            preview.wait_for(timeout=6000)
        except PreviewTimeout:
            pass
    if preview.is_visible():
        preview.click()
    else:
        field.press("Enter")
    if tab.get_by_text("Caricamento...", exact=True).first.is_visible():
        tab.get_by_text("Caricamento...", exact=True).first.wait_for(state="hidden")
    rows = tab.locator(ROW)
    rows.first.wait_for()
    counts = next((title for title in tab.get_by_role("heading").all_inner_texts()
                   if title.strip().startswith("Provvedimenti:")), "Totale non disponibile")
    results = []
    size = min(request["limit"], rows.count())
    for index in range(size):
        row = rows.nth(index)
        cells = row.locator("td").all_inner_texts()
        title = " | ".join(" ".join(v.split()) for v in cells[1:5] if v.strip())
        if not title:
            raise Unavailable("Metadati dei risultati BDU non leggibili.")
        row.get_by_role("button", name="Vai al dettaglio").click()
        tab.wait_for_url(DETAIL + "**")
        url = tab.url.rstrip("/")
        if not valid_detail(url):
            raise Unavailable("Formato dei collegamenti BDU cambiato.")
        results.append({"title": title, "url": url})
        if len(results) >= size:
            break
        tab.get_by_role("link", name="Risultati ricerca testuale").click()
        tab.wait_for_url(HOME + "searchResults")
        rows.nth(index + 1).wait_for()
    return {"count": counts, "results": results}


def run(request):
    from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout

    url = request.get("url", HOME)
    if url != HOME and not valid_detail(url):
        raise Unavailable("URL BDU non valido.")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            tab = browser.new_page(service_workers="block", accept_downloads=False)
            tab.context.route("**/*", restrict)
            tab.set_default_timeout(18000)
            tab.on("response", lambda r: print("BDU HTTP", r.request.resource_type,
                   r.status, file=sys.stderr) if r.status >= 400 else None)
            tab.on("pageerror", lambda e: print("BDU page error", e.name, file=sys.stderr))
            tab.on("requestfailed", lambda r: print("BDU load error", r.resource_type,
                   r.failure, file=sys.stderr) if r.resource_type in
                   {"document", "script", "xhr", "fetch"} else None)
            response = tab.goto(url, wait_until="domcontentloaded")
            if response is None or not response.ok:
                status = response.status if response else "assente"
                raise Unavailable(f"Risposta HTTP BDU: {status}.")
            check_access(tab)
            if url == HOME:
                return search(tab, request)
            return read_detail(tab, url)
        except BrowserTimeout as timeout:
            print("BDU wait", str(timeout).splitlines()[0][:70], file=sys.stderr)
            check_access(tab)
            if request.get("query") == "danno erariale" and sys.argv[1:] == ["--check"]:
                print("BDU form", tab.get_by_role("textbox").first.input_value() == "danno erariale",
                      tab.get_by_role("button", name="Vai al dettaglio").count(),
                      tab.locator("main").inner_text()[:140], file=sys.stderr)
            if tab.url == HOME:
                phase = "apertura modulo" if not tab.get_by_role("textbox").count() else "invio ricerca"
            elif tab.url.startswith(DETAIL):
                phase = "apertura testo"
            else:
                phase = "caricamento elenco"
            raise Unavailable(f"Tempo scaduto BDU: {phase}.") from None
        finally:
            browser.close()


if __name__ == "__main__":
    try:
        result = run(json.load(sys.stdin))
    except Unavailable as exc:
        result = {"error": str(exc)}
    except Exception as exc:
        result = {"error": "BDU non disponibile: " + type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False))
