# Connettore Claude per Claqo

Da v3.5.0-alpha.172.334 Claqo è un server **MCP** (Model Context Protocol): l'app Claude
può leggere e modificare i dati di Claqo con i permessi dell'utente che si collega.
Stessi strumenti dell'assistente interno (ricerca listino, progetti, preventivi,
pianificazione, booking, finanza…), stessi permessi, stessa azienda.

Due strade, attive insieme (decisione 29/11/2026). L'estensione locale va tolta quando
il connettore remoto basta.

| | Connettore remoto | Estensione locale |
|---|---|---|
| Dove funziona | Claude web, desktop, telefono, Cowork; account personali (Pro/Max) e Team | Solo Claude Desktop / Cowork sul PC dove si installa |
| Cosa serve | Indirizzo HTTPS pubblico di Claqo (dominio aziendale) | Claqo raggiungibile da quel PC (es. `http://localhost:8000`) |
| Accesso | Login Claqo (OAuth) + consenso | Token personale creato in Impostazioni |

Le modifiche (preventivi, booking, anagrafiche…) vengono eseguite subito: è l'app Claude
a chiedere conferma all'utente prima di ogni chiamata. Ognuna resta registrata come azione
AI (`ai_actions`, `tool_use_id = "mcp"`).

## 1. Indirizzo fisso con il dominio aziendale

L'app Claude si collega dai server di Anthropic: serve un indirizzo **HTTPS pubblico sulla
porta 443**. Il tunnel provvisorio `trycloudflare.com` cambia a ogni avvio e non va bene.

1. Il dominio (es. `frame.it`) deve avere il DNS su Cloudflare (piano gratuito). Se il DNS è
   altrove: o si spostano i nameserver su Cloudflare, o si delega solo un sottodominio.
2. Cloudflare → **Zero Trust → Networks → Tunnels → Create tunnel** (tipo *Cloudflared*),
   nome `claqo`. Copia il **token** del tunnel.
3. Nel tunnel, **Public hostname**: `claqo.frame.it` → servizio `http://localhost:8000`.
4. Sul PC di Claqo, nel file `.env`:
   ```
   PUBLIC_BASE_URL=https://claqo.frame.it
   CLOUDFLARE_TUNNEL_TOKEN=<token del punto 2>
   ```
5. Avvia `tunnel.bat` (con il token nel `.env` usa il tunnel con nome) (oppure, una volta sola e da amministratore,
   `cloudflared service install <token>` per farlo partire con Windows).
6. Riavvia Claqo. In **Impostazioni → Connettore Claude** l'indirizzo mostrato deve essere
   `https://claqo.frame.it/mcp` senza avvisi.

Esponendo Claqo su internet, nel `.env` di produzione: `APP_ENV=production` e `SECRET_KEY`
lunga e casuale (Claqo rifiuta di partire in produzione con valori deboli).

## 2. Aggiungere il connettore in Claude

**Account personale (Pro/Max)**: Claude → Personalizza → Connettori → **Aggiungi connettore
personalizzato** → nome `Claqo`, URL `https://claqo.frame.it/mcp` → Continua. Si apre la
pagina di login di Claqo e poi quella di consenso ("Collegare Claude a Claqo?") → Consenti.

**Team**: lo aggiunge un amministratore dell'organizzazione Claude (Impostazioni
organizzazione → Connettori) con lo stesso indirizzo; ogni persona poi si collega con il
proprio account Claqo e vede solo ciò che i suoi permessi consentono.

Nella chat: pulsante **+** → Connettori → attiva Claqo.

## 3. Estensione locale (Claude Desktop / Cowork, senza dominio)

1. Claqo → Impostazioni → **Connettore Claude** → *Crea token* (copialo subito: non viene
   più mostrato) → *Scarica estensione* (`claqo.mcpb`).
2. Apri `claqo.mcpb` con Claude Desktop (Impostazioni → Estensioni → installa), inserisci
   l'indirizzo di Claqo (proposto in automatico) e il token.
3. Il token dura 90 giorni; si revoca da Impostazioni → Connettore Claude.

Sorgenti dell'estensione: `tools/mcpb/claqo-local/` (Node, nessuna dipendenza: inoltra
via HTTP a `/mcp`).

## Sicurezza

- Token salvati solo come SHA-256; prefisso `mcp_` (distinto dalle chiavi API `clq_`).
- OAuth 2.1: registrazione dinamica dei client con redirect ammessi solo verso
  `claude.ai` / `claude.com` (variabile `MCP_REDIRECT_HOSTS`) e localhost; PKCE S256
  obbligatorio; codici monouso da 10 minuti; token di accesso da 1 ora; refresh da 30 giorni
  ruotato a ogni uso (il riuso di un refresh già usato, o di un codice, revoca tutto ciò che
  ne è nato).
- Login Claqo normale, 2FA compresa, prima del consenso; modulo di consenso firmato (anti-CSRF).
- `/mcp` rifiuta richieste da pagine web di altri siti (controllo Origin).
- Consensi e token registrati nel registro sicurezza (`mcp_oauth_consent`,
  `mcp_token_created`, `mcp_token_revoked`).
- Ogni utente vede e revoca i propri accessi in Impostazioni → Connettore Claude.
