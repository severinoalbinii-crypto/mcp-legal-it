# Deployment — mcp-legal-it

Guida all'installazione e al deployment del server MCP.
Per la configurazione delle variabili d'ambiente e i profili vedere anche
[architecture.md](architecture.md#3-sistema-dei-profili).

---

## Indice

1. [install.py — setup automatico](#1-installpy----setup-automatico)
2. [Setup manuale](#2-setup-manuale)
3. [Docker](#3-docker)
4. [Variabili d'ambiente](#4-variabili-dambiente)
5. [Accesso GitHub per un server pubblicato](#5-accesso-github-per-un-server-pubblicato)
6. [Troubleshooting](#6-troubleshooting)

---

## 1. install.py — setup automatico

`install.py` è lo strumento consigliato per il primo setup. Gestisce:
venv, dipendenze, directory cache, verifica server, e scrittura delle
configurazioni per i target selezionati.

### Flag CLI

```bash
python3 install.py                              # interattivo (default)
python3 install.py -y                           # non-interactive: full profile, target desktop
python3 install.py --profile sinistro           # preseleziona profilo, chiede i target
python3 install.py --target desktop --target code  # preseleziona target (ripetibile)
python3 install.py --profile full --target plugin  # profilo + target senza interazione
python3 install.py --uninstall                  # rimuove tutte le configurazioni legal-it
```

### Profili disponibili

Conteggi reali (`tests/unit/test_profiles.py` li tiene allineati al codice):

| Profilo | Tool | Descrizione |
|---------|------|-------------|
| `sinistro` | 81 | Danno biologico, rivalutazione, interessi, normativa, giurisprudenza |
| `credito` | 91 | Interessi mora, rivalutazione, decreto ingiuntivo, parcella avvocato |
| `penale` | 53 | Prescrizione, calcolo pena, normativa, giurisprudenza |
| `fiscale` | 65 | IRPEF, detrazioni, TFR, successioni, IMU, CONSOB, crisi d'impresa, societario |
| `normativa` | 69 | Testo leggi, giurisprudenza di tutte le corti, Garante, CONSOB, privacy |
| `privacy` | 66 | GDPR, DPIA, registro, data breach, normativa e giurisprudenza |
| `studio` | 73 | Scadenze, atti giudiziari, parcelle, investimenti, lavoro |
| `redattore` | 86 | Modelli di atti, atti giudiziari, parcelle, scadenze, normativa |
| `cowork` | 79 | Set ridotto (normativa, giurisprudenza, privacy, parcelle) per host con contesto limitato |
| `full` | 232 | Tutti gli strumenti (consigliato per Claude Code, che carica i tool on-demand) |

Prompt guidati (23) e risorse `legal://` (15) restano disponibili in ogni profilo.

### Target di installazione

| Target | Meccanismo | File modificato |
|--------|-----------|----------------|
| `desktop` | stdio — app locale | `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) |
| `code` | stdio — project-scoped | `.mcp.json` nella root del progetto |
| `plugin` | Claude Code plugin | registrato via `claude plugin install` |

### Flusso di install.py

```
1. check_python()         verifica Python >= 3.10
2. detect_existing_install()  rileva venv e config esistenti
3. setup_venv()           crea .venv/ (o aggiorna se esistente)
4. install_deps()         pip install -e .
5. setup_cache()          crea ~/.cache/mcp-legal-it/
6. verify_server()        avvia il server e conta i tool registrati
7. select_profiles()      prompt interattivo (o --profile)
8. select_targets()       prompt interattivo (o --target)
9. install_*()            scrive le configurazioni JSON
10. summary()             istruzioni post-installazione
```

### Uninstall

```bash
python3 install.py --uninstall
```

Rimuove le chiavi `legal-it*` da Claude Desktop e `.mcp.json`, e disinstalla
il plugin se presente. Il venv (`.venv/`) e la cache (`~/.cache/mcp-legal-it/`)
non vengono rimossi automaticamente.

---

## 2. Setup manuale

### Virtual environment e dipendenze

```bash
python3 -m venv .venv
source .venv/bin/activate          # macOS/Linux
# .venv\Scripts\activate           # Windows

pip install -e .
```

### Claude Desktop — `claude_desktop_config.json`

**macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
**Linux**: `~/.config/Claude/claude_desktop_config.json`
**Windows**: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "legal-it": {
      "command": "/path/to/mcp-legal-it/.venv/bin/python",
      "args": ["/path/to/mcp-legal-it/run_server.py"],
      "env": {
        "MCP_CACHE_DIR": "/Users/<user>/.cache/mcp-legal-it"
      }
    },
    "legal-it-privacy": {
      "command": "/path/to/mcp-legal-it/.venv/bin/python",
      "args": ["/path/to/mcp-legal-it/run_server.py"],
      "env": {
        "LEGAL_PROFILE": "privacy",
        "MCP_CACHE_DIR": "/Users/<user>/.cache/mcp-legal-it"
      }
    }
  }
}
```

Riavviare Claude Desktop dopo la modifica.

### Claude Code — `.mcp.json`

Nella root del progetto (`.mcp.json`):

```json
{
  "mcpServers": {
    "legal-it": {
      "command": "/path/to/mcp-legal-it/.venv/bin/python",
      "args": ["/path/to/mcp-legal-it/run_server.py"],
      "env": {
        "MCP_CACHE_DIR": "/Users/<user>/.cache/mcp-legal-it"
      }
    }
  }
}
```

Aprire una nuova sessione Claude Code nella cartella del progetto per attivare.

---

## 3. Docker

### Build e run

```bash
# Build immagine
docker build -t mcp-legal-it .

# Run Streamable HTTP su porta 8000 (endpoint /mcp — default dell'immagine)
docker run -p 127.0.0.1:8000:8000 -e MCP_LOCAL_NO_AUTH=1 mcp-legal-it

# Run legacy SSE (deprecato, retrocompatibilità)
docker run -p 127.0.0.1:8000:8000 -e MCP_LOCAL_NO_AUTH=1 -e MCP_TRANSPORT=sse mcp-legal-it

# Run con profilo specifico
docker run -p 127.0.0.1:8000:8000 -e MCP_LOCAL_NO_AUTH=1 -e LEGAL_PROFILE=privacy mcp-legal-it

# Run con docker-compose (porta 8000, profilo full, volume cache persistente)
docker compose up

# Background
docker compose up -d
```

### Dockerfile — dettagli

```dockerfile
FROM python:3.12-slim AS base
# Installa gcc + libxml2/libxslt per lxml (compilazione C)
RUN apt-get update && apt-get install -y gcc libxml2-dev libxslt1-dev ...

COPY pyproject.toml .
RUN pip install --no-cache-dir ".[remote]"
COPY src/ src/
COPY run_server.py .

ENV LEGAL_PROFILE=full
ENV MCP_TRANSPORT=sse
ENV MCP_HOST=0.0.0.0
ENV MCP_PORT=8000
ENV MCP_CACHE_DIR=/app/.cache/mcp-legal-it

EXPOSE 8000
CMD ["python", "run_server.py"]
```

### docker-compose.yml

```yaml
services:
  mcp-legal-it:
    build: .
    ports:
      - "127.0.0.1:8000:8000"   # solo questo computer, non la rete
    environment:
      - LEGAL_PROFILE=full
      - MCP_TRANSPORT=http
      - MCP_LOCAL_NO_AUTH=1     # vedi sezione 5
    volumes:
      - mcp-cache:/app/.cache/mcp-legal-it
    restart: unless-stopped

volumes:
  mcp-cache:
```

### Configurazione client MCP (Streamable HTTP)

```json
{
  "mcpServers": {
    "legal-it": {
      "url": "http://localhost:8000/mcp",
      "transport": "streamable-http"
    }
  }
}
```

Con `MCP_TRANSPORT=sse` l'endpoint legacy è `http://localhost:8000/sse`.

### Test endpoint

```bash
# Streamable HTTP: un POST di inizializzazione risponde 200 con un JSON-RPC
curl -s -X POST http://localhost:8000/mcp -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```

---

## 4. Variabili d'ambiente

| Variabile | Default | Descrizione |
|-----------|---------|-------------|
| `MCP_TRANSPORT` | `stdio` | Transport: `stdio` (Claude Desktop/Code), `http` (Streamable HTTP — ChatGPT, Manus, qualunque client; default dell'immagine Docker) o `sse` (legacy) |
| `MCP_HOST` | `0.0.0.0` | Bind address — solo `http`/`sse` |
| `MCP_PORT` | `8000` | Porta — solo `http`/`sse` |
| `MCP_PATH` | `/mcp` | Path dell'endpoint Streamable HTTP |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `MCP_PUBLIC_BASE_URL`, `MCP_ALLOWED_GITHUB_USERS` | — | Accesso GitHub: obbligatorie con `http`/`sse` (sezione 5) |
| `MCP_OAUTH_STORAGE_URL` | *(disco del server)* | Redis esterno in cui conservare gli accessi GitHub, cifrati (sezione 5) |
| `MCP_LOCAL_NO_AUTH` | *(spento)* | `1`: `http`/`sse` senza accesso, solo sul proprio computer (sezione 5) |
| `LEGAL_PROFILE` | `full` | Profilo tool: vedi tabella sopra |
| `MCP_CACHE_DIR` | `~/.cache/mcp-legal-it` | Directory delle cache su disco (atti AKN, URL Brocardi, massime Consulta, determinazioni DPA, verbale) |
| `LEGAL_CACHE` | *(attiva)* | `off` (anche `no`, `false`, `0`, `none`, `disabled`): nessuna lettura o scrittura su disco, cache solo in memoria per la vita del processo |
| `LEGAL_TODAY` / `LEGAL_NOW` | *(orologio reale)* | Pinnano la data/ora vista dal server (`YYYY-MM-DD` / ISO 8601): riproducibilità dei calcoli «a oggi», usati dai golden test |
| `LEGAL_REFUSAL_LEDGER` | *(spento)* | `on`: verbale JSONL dei rifiuti/accettazioni della policy di precisione in `MCP_CACHE_DIR/refusals.jsonl` (solo tool, tabelle, stati, timestamp) |
| `AKN_CACHE_MAX_ACTS` | `50` | Atti Normattiva (AKN) tenuti in memoria |
| `AKN_DISABLED` | *(spento)* | `1`: salta l'export Akoma Ntoso di Normattiva e usa il fallback HTML |

`MCP_PATH_PREFIX` non esiste più: per un reverse proxy si imposta `MCP_PATH`.

---

## 5. Accesso GitHub per un server pubblicato

Con `MCP_TRANSPORT=http` o `sse` il server si avvia solo se l'accesso GitHub è
configurato: entrano unicamente gli account elencati, e la verifica vale per
ogni richiesta. In `stdio` (Claude Desktop, Claude Code) non cambia nulla.

1. Su GitHub: *Settings → Developer settings → OAuth Apps → New OAuth App*.
   - Homepage URL: l'indirizzo pubblico del server, es. `https://esempio.onrender.com`
   - Authorization callback URL: lo stesso indirizzo seguito da `/auth/callback`
2. Nelle impostazioni del servizio che ospita il server (mai nel repository):

| Variabile | Valore |
|-----------|--------|
| `GITHUB_CLIENT_ID` | Client ID dell'app OAuth |
| `GITHUB_CLIENT_SECRET` | Client secret dell'app OAuth |
| `MCP_PUBLIC_BASE_URL` | Indirizzo pubblico `https://…`, senza `/mcp` finale |
| `MCP_ALLOWED_GITHUB_USERS` | Account GitHub ammessi, separati da virgole |

3. Nel client MCP indicare `<MCP_PUBLIC_BASE_URL>/mcp`: si apre l'accesso GitHub.

Se manca una variabile il server non parte e il log ne indica il nome, mai il
valore. Chi non ha un token riceve 401; un account GitHub non elencato riceve
«GitHub account is not authorized».

### Conservare gli accessi dopo un riavvio

Senza altra configurazione gli accessi già fatti stanno sul disco del server.
Dove il disco non è persistente vanno persi a ogni riavvio e bisogna
ricollegarsi. È il caso del piano gratuito di Render, che spegne il servizio
dopo 15 minuti senza richieste.

`MCP_OAUTH_STORAGE_URL` li conserva in un Redis esterno:

1. Creare un database Redis che salvi i dati in modo permanente. Il Key Value
   gratuito di Render non va bene (tiene i dati solo in memoria), il suo Postgres
   gratuito nemmeno (scade dopo 30 giorni). Upstash ha un piano gratuito con dati
   persistenti; un database inutilizzato per settimane può essere archiviato.
2. Copiare l'indirizzo `rediss://default:PASSWORD@host:6379` nelle impostazioni
   del servizio che ospita il server, mai nel repository.
3. Ricollegarsi una volta: gli accessi precedenti non vengono trasferiti.

- I dati sono cifrati con una chiave ricavata da `GITHUB_CLIENT_SECRET`. Se il
  secret cambia, gli accessi salvati sono ignorati e bisogna ricollegarsi.
- Su Internet è ammesso solo `rediss://` (TLS); `redis://` solo verso `localhost`
  o un nome della rete privata.
- L'elenco `MCP_ALLOWED_GITHUB_USERS` resta verificato a ogni richiesta: togliere
  un account lo esclude anche se il suo accesso è ancora salvato.
- Se Redis non risponde il server non apre l'accesso a nessuno: risponde 401.
- Fuori da Docker serve l'extra `remote`: `pip install -e ".[remote]"`.

### File creati dal server online

`esporta_atto_docx`, `genera_procura_liti_docx`, `genera_quotazione_docx`,
`genera_report_fornitori` e `download_law_pdf` creano un file sul disco del server,
che l'utente remoto non può aprire. Con `MCP_TRANSPORT=http` o `sse` il file viaggia
quindi nella risposta, e un riquadro mostra il pulsante «Scarica». Non esiste un
indirizzo pubblico del file. I documenti Word ed Excel vengono cancellati dal server
subito dopo la consegna.

- Limite: 100 KB per file, perché Claude non passa al riquadro risposte oltre circa
  150.000 caratteri. Un atto Word di 20 pagine pesa circa 40 KB; per le leggi
  oltre 200.000 caratteri (i codici, il d.P.R. 380/2001, il d.lgs. 36/2023) il PDF
  supererebbe il limite: il server non lo crea e dà subito il link alla fonte ufficiale.
- Dopo l'aggiornamento scollegare e ricollegare il connettore, perché Claude rilegga
  l'elenco degli strumenti.
- Dove il client non mostra riquadri il file resta comunque allegato alla risposta, ma
  dipende dal client se e come lo rende disponibile.

### Uso sul proprio computer

`MCP_LOCAL_NO_AUTH=1` avvia `http`/`sse` senza accesso. Va chiesto in modo
esplicito, con la porta aperta solo su `127.0.0.1` come negli esempi. Il server
rifiuta di partire se la variabile è presente insieme a una di quelle sopra o su
una piattaforma di hosting riconosciuta (Render, Cloud Run, Fly, Railway,
Heroku, Azure, Kubernetes). Su un'altra piattaforma non viene riconosciuto: non
usarla mai per un server pubblicato.

---

## 6. Troubleshooting

### Il server non si avvia

```bash
# Test diretto
.venv/bin/python run_server.py

# Verifica import
.venv/bin/python -c "from src.server import mcp; print('OK')"
```

Errori comuni:
- `Remote MCP authentication is required` → server `http`/`sse` senza accesso GitHub → sezione 5
- `ModuleNotFoundError: fastmcp` → dipendenze non installate → `pip install -e .`
- `ImportError` su `lxml` → librerie C mancanti → `apt install libxml2-dev libxslt1-dev` (Linux)

### Tool non visibili in Claude Code

1. Verificare che `.mcp.json` sia nella root del progetto
2. Verificare il percorso assoluto di `VENV_PYTHON` e `run_server.py`
3. Aprire una **nuova** sessione Claude Code (non ricaricare quella esistente)
4. Controllare i log MCP: in Claude Code usa `/mcp` per vedere lo stato dei server

### Errori SSL con Italgiure

Normale — il sito `italgiure.giustizia.it` ha un certificato SSL non valido.
Il client usa `verify=False` per default. Non è configurabile.

### Cache Brocardi non funziona

Verificare che `MCP_CACHE_DIR` punti a una directory scrivibile:
```bash
ls -la ~/.cache/mcp-legal-it/
# oppure, se configurato diversamente:
ls -la $MCP_CACHE_DIR
```

### Aggiornare i profili senza reinstallare

```bash
python3 install.py --profile full --target desktop
# oppure interattivo:
python3 install.py
```

`install.py` sovrascrive le configurazioni esistenti mantenendo il venv.

### Disinstallare completamente

```bash
python3 install.py --uninstall
rm -rf .venv/
rm -rf ~/.cache/mcp-legal-it/
```
