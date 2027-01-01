"""The structured export of an act cannot be read: the article is still the right one.

On 2026-12-31 ``cite_law("art. 13 D.Lgs. 117/2026")`` answered now and then "l'articolo non
esiste". A dropped connection had lost the Akoma Ntoso export; the page read in its place,
that of the approving decree, serves the decree's art. 1 for an article of the annexed testo
unico. The same fallback served art. 13 TUIR as "PROVVEDIMENTO ABROGATO", the version in
force from the next day. Real pages in ``tests/fixtures/normattiva/``. No network.
"""

import json
from pathlib import Path

import httpx
import pytest

import src.server  # noqa: F401  (registers every tool module first: avoids a circular import)
from src.lib.visualex import akn_fetch, scraper
from src.lib.visualex.akn_fetch import clear_akn_cache, fetch_act_akn
from src.lib.visualex.models import Norma, NormaVisitata
from src.lib.visualex.scraper import ARTICLE_NOT_FOUND, CHECK_UNAVAILABLE, fetch_article
from src.tools import legal_citations as lc

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
OGGI = "2026-12-31"
DLGS117 = "decreto.legislativo:2026-06-19;117"
TUIR = "decreto.del.presidente.della.repubblica:1986-12-22;917"
L241 = "legge:1990-08-07;241"
_CLIENT = httpx.AsyncClient


def _pagina(nome: str) -> str:
    return (FIXTURES / "normattiva" / nome).read_text(encoding="utf-8")


DECRETO = _pagina("dlgs117_2026_art13_serve_art1.html")
ARTICOLO = _pagina("dlgs117_2026_testo_unico_art13.html")


@pytest.fixture(autouse=True)
def _ambiente(monkeypatch, tmp_path):
    monkeypatch.setenv("LEGAL_TODAY", OGGI)
    monkeypatch.setenv("MCP_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("AKN_DISABLED", raising=False)
    clear_akn_cache()
    yield
    clear_akn_cache()


def _rete(monkeypatch, risposte: dict) -> list[str]:
    """Answer each URL (its part after ``urn:nir:stato:``, or ``caricaAKN``) from ``risposte``:
    a page, an exception, or a list of them consumed one per request."""
    chieste: list[str] = []

    def handler(request):
        url = str(request.url)
        chiave = "caricaAKN" if "caricaAKN" in url else url.split("urn:nir:stato:")[-1]
        chieste.append(chiave)
        assert chiave in risposte, f"unexpected request: {url}"
        risposta = risposte[chiave]
        if isinstance(risposta, list):
            risposta = risposta.pop(0)
        if isinstance(risposta, Exception):
            raise risposta
        return httpx.Response(200, text=risposta)

    def factory(*args, **kwargs):
        return _CLIENT(*args, **{**kwargs, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(scraper.httpx, "AsyncClient", factory)
    return chieste


def _senza_export(monkeypatch):
    async def nessuno(norma, data_vigenza=None):
        return None

    monkeypatch.setattr(akn_fetch, "fetch_act_akn", nessuno)


def _art(tipo: str, data: str, numero: str, articolo: str) -> NormaVisitata:
    return NormaVisitata(norma=Norma(tipo_atto=tipo, data=data, numero_atto=numero), numero_articolo=articolo)


def _dlgs117(articolo: str) -> NormaVisitata:
    return _art("decreto legislativo", "2026-06-19", "117", articolo)


class TestSecondoTentativo:
    NORMA = Norma(tipo_atto="legge", data="1990-08-07", numero_atto="241")

    def _risposte(self, landing, export):
        akn = FIXTURES / "akn"
        return {
            L241: [*landing, (akn / "landing_legge_241_1990.html").read_text(encoding="utf-8")],
            "caricaAKN": [*export, (akn / "legge_241_1990.xml").read_text(encoding="utf-8")],
        }

    @pytest.mark.parametrize("landing, export", [
        ([httpx.ConnectError("")], []),
        ([], [httpx.RemoteProtocolError("")]),
    ])
    async def test_connessione_caduta_si_riprova(self, monkeypatch, landing, export):
        chieste = _rete(monkeypatch, self._risposte(landing, export))
        act = await fetch_act_akn(self.NORMA)
        assert act is not None and act.article_count == 51
        assert len(chieste) == 3

    async def test_fonte_lenta_non_si_riprova(self, monkeypatch):
        chieste = _rete(monkeypatch, self._risposte([httpx.ReadTimeout("")], []))
        assert await fetch_act_akn(self.NORMA) is None
        assert chieste == [L241]


class TestTestoUnicoAnnesso:
    async def test_l_articolo_si_legge_dalla_parte_annessa(self, monkeypatch):
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{DLGS117}~art13!vig={OGGI}": DECRETO, f"{DLGS117}~art13": DECRETO,
                            f"{DLGS117}:1~art13!vig={OGGI}": ARTICOLO})
        r = await fetch_article(_dlgs117("13"))
        assert "Altre detrazioni" in r["text"] and "1.955" in r["text"], r
        assert r["allegato"] == "Testo unico imposte sui redditi" and not r.get("error")

    async def test_cite_law(self, monkeypatch):
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{DLGS117}~art13!vig={OGGI}": DECRETO, f"{DLGS117}~art13": DECRETO,
                            f"{DLGS117}:1~art13!vig={OGGI}": ARTICOLO})
        out = json.loads(await lc._cite_law_impl("art. 13 D.Lgs. 19 giugno 2026, n. 117", formato="json"))
        assert "Altre detrazioni" in out["testo"] and not out.get("errore"), out

    @pytest.mark.parametrize("risposta", [httpx.ConnectError(""), DECRETO])
    async def test_in_indice_ma_non_letto_non_e_inesistente(self, monkeypatch, risposta):
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{DLGS117}~art13!vig={OGGI}": DECRETO, f"{DLGS117}~art13": DECRETO,
                            f"{DLGS117}:1~art13!vig={OGGI}": risposta, f"{DLGS117}:1~art13": risposta})
        r = await fetch_article(_dlgs117("13"))
        assert r["text"] == "" and r["esito"] == CHECK_UNAVAILABLE, r
        assert "non esiste" not in r["error"] and "Testo unico imposte sui redditi" in r["error"]

    async def test_assente_anche_dall_indice(self, monkeypatch):
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{DLGS117}~art9999!vig={OGGI}": DECRETO, f"{DLGS117}~art9999": DECRETO})
        r = await fetch_article(_dlgs117("9999"))
        assert r["text"] == "" and r["esito"] == ARTICLE_NOT_FOUND, r

    def test_un_allegato_minore_non_e_il_testo_dell_atto(self):
        """Body of three articles, annex of two: art. 5 is not looked for in the annex."""
        voce = '<li><a class="numero_articolo" onclick="x?art.flagTipoArticolo={}&amp;">{}</a></li>'
        corpo = "".join(voce.format(0, n) for n in (1, 2, 3))
        annesso = '<li class="box_allegati"><span>Allegato A</span></li>'
        due = "".join(voce.format(1, f"art. {n}") for n in (1, 5))
        versioni = voce.format(1, "agg.1") + voce.format(1, "orig.") + voce.format(1, "Allegato A")
        html = '<div id="albero"><ul>{}</ul></div>'
        assert scraper._testo_annesso(html.format(corpo + annesso + due + versioni)) is None
        quattro = "".join(voce.format(1, f"art. {n}") for n in ("1", "2", "3", "3 bis"))
        assert scraper._testo_annesso(html.format(corpo + annesso + quattro)) == (
            1, "Allegato A", {("1", ""), ("2", ""), ("3", ""), ("3", "bis")})
        assert scraper._testo_annesso("<html></html>") is None


class TestVersioneInVigoreOggi:
    async def test_non_la_versione_futura(self, monkeypatch):
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{TUIR}~art13!vig={OGGI}": _pagina("tuir_art13_vigente_2026_12_31.html"),
                            f"{TUIR}~art13": _pagina("tuir_art13_senza_data.html")})
        r = await fetch_article(_art("decreto del presidente della repubblica", "1986-12-22", "917", "13"))
        assert "1.955 euro" in r["text"] and "PROVVEDIMENTO ABROGATO" not in r["text"], r["text"][:300]

    async def test_articolo_introdotto_a_una_data_successiva(self, monkeypatch):
        """Today's page lacks it (art. 1 in its place): the undated one has it, as before."""
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{L241}~art3!vig={OGGI}": _pagina("l241_n2ls_art999.html"),
                            f"{L241}~art3": _pagina("l241_n2ls_art3.html")})
        r = await fetch_article(_art("legge", "1990-08-07", "241", "3"))
        assert "Motivazione del provvedimento" in r["text"], r

    L240 = "legge:2026-12-28;240~art1"

    def _l240(self, monkeypatch, senza_data):
        monkeypatch.setenv("LEGAL_TODAY", "2027-01-01")
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{self.L240}!vig=2027-01-01": _pagina("l240_2026_art1_non_ancora_vigente.html"),
                            self.L240: senza_data})

    async def test_legge_pubblicata_non_ancora_in_vigore(self, monkeypatch):
        """Today's page has the article's number and no text: the text is served, with a note."""
        self._l240(monkeypatch, _pagina("l240_2026_art1_senza_data.html"))
        out = await lc._cite_law_impl("art. 1 L. 28 dicembre 2026, n. 240")
        assert "Registro nazionale degli orfani" in out and "NON ANCORA ESISTENTE" not in out, out[:600]
        assert "non ancora in vigore al 2027-01-01" in out

    async def test_articolo_in_vigore_senza_la_nota(self, monkeypatch):
        _senza_export(monkeypatch)
        _rete(monkeypatch, {f"{L241}~art3!vig={OGGI}": _pagina("l241_n2ls_art3.html")})
        r = await fetch_article(_art("legge", "1990-08-07", "241", "3"))
        assert "Motivazione" in r["text"] and "nota_vigenza" not in r, r


@pytest.mark.parametrize("testa, numero", [
    ("ART. 13 Altre detrazioni", "13"),
    ("ART. 72-ter Limiti", "72-ter"),
    ("Art. 2043. (Risarcimento per fatto illecito)", "2043"),
    ("((ARTICOLO ABROGATO DALL'ART. 106 DEL D.LGS. 1/2020))", None),
])
def test_numero_dell_articolo_servito(testa, numero):
    html = f'<div class="bodyTesto"><div class="attachment-just-text">{testa}</div></div>'
    assert scraper._normattiva_article_page(html)[1] == numero
