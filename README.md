# Mexico Trademark Search API – IMPI Marcanet (MCP-ready)

Search the official **IMPI (Instituto Mexicano de la Propiedad Industrial) trademark register** by **trademark name (denominación)**, **application number (expediente)**, **registration number (número de registro)** or **owner (titular)**, optionally filtered by **Nice class (Clasificación de Niza 1–45)**. Each IMPI file is returned as one flat JSON record with status, Nice classes, current owner and filing / grant / expiration dates normalized to ISO 8601 (Mexico City time, UTC-6).

Built for **trademark clearance, brand monitoring, IP due diligence, portfolio audits and AI agents** (Claude, ChatGPT, Cursor) through the Apify MCP server.

- ✅ Official source: **Marcanet 2.0** (`marcanet2.impi.gob.mx`), IMPI's public trademark search, via the same JSON API its web app uses. No browser, no captcha, no login.
- ✅ Future-proof: IMPI retires the old **Marcanet / MARCia** systems on **31 December 2026**; this Actor already uses the new platform.
- ✅ Polite by design: sequential requests, default ~1.4 req/s, exponential backoff with jitter on 429/5xx/timeouts, automatic CSRF-token refresh.
- ✅ 1-parameter call: `{"queries": ["BIMBO"]}`.
- ✅ Pay only per trademark record returned.

## Pricing (Pay-Per-Event)

| Event | When it is charged | Price |
|---|---|---|
| `trademark-lookup` | Each trademark file (expediente) returned in the dataset | **$0.02** ($20.00 per 1,000 records) |
| `apify-actor-start` | Once per run (synthetic) | Apify default |

Typical costs: checking 5 brand names with 10 results each = **$1.00**; one expediente lookup = **$0.02**; a weekly watch of 20 brands (exact match, ~3 hits each) = **$1.20**. A query with no matches costs nothing beyond the start event. The Actor stops cleanly as soon as your maximum charge per run is reached (`event_charge_limit_reached`). Platform usage is tiny: plain HTTP JSON, 256–1024 MB memory.

## Input

| Field | Type | Default | Description |
|---|---|---|---|
| `searchMode` | enum | `name` | `name` (contains match on denominación), `application_number` (expediente), `registration_number` (registro), `owner` (titular, contains match) |
| `queries` | string[] | – (required) | Names, expedientes, registration numbers or owners. Text needs ≥ 3 characters. `1735902/2016` and `MX/m/2016/1667002` are accepted. |
| `niceClasses` | int[] | `[]` | Keep only marks covering ANY of these Nice classes (1–45) |
| `maxResultsPerQuery` | int | `10` | Max records (= max billable events) per query, 1–1000 |
| `exactMatch` | bool | `false` | Name/owner must equal the query (case/accent/punctuation-insensitive): `BIMBO` but not `BIMBOLLOS` |
| `fillMissingFilingDates` | bool | `true` | For old paper files without filing date in search results, read it from the expediente detail (no extra charge) |
| `requestIntervalMs` | int | `700` | Minimum delay between requests to IMPI (500–5000 ms) |

### Example input

```json
{
  "searchMode": "name",
  "queries": ["BIMBO", "CEMEX"],
  "niceClasses": [30, 19],
  "exactMatch": true,
  "maxResultsPerQuery": 5
}
```

## Output

One item per IMPI expediente:

```json
{
  "query": "BIMBO",
  "search_mode": "name",
  "application_number": "22700",
  "application_type": "REGISTRO DE MARCA",
  "registration_number": "46460",
  "trademark_name": "BIMBO",
  "mark_type": "MIXTA",
  "status": "En trámite",
  "status_normalized": "pending",
  "nice_class": [2, 5, 29, 30, 31, 32],
  "owner_name": "GRUPO BIMBO, S.A.B. DE C.V.",
  "filing_date": "1943-09-22T00:00:00-06:00",
  "grant_date": "1944-01-15T00:00:00-06:00",
  "expiration_date": "2033-09-22T00:00:00-06:00",
  "source_url": "https://marcanet2.impi.gob.mx/simple?terminoCatalogo=22700&camposCatalogo=%5B%22EXPEDIENTE%22%5D",
  "checked_at": "2026-12-09T14:30:00-06:00"
}
```

### Field notes

- **`status`** is IMPI's raw value (`Concedido`, `En trámite`, `Terminado`, or `null` for special files such as Article 6ter emblems). `status_normalized` maps it to `granted` / `pending` / `ended` / `unknown`. IMPI shows `En trámite` for many old registrations that have a procedure in progress (e.g. renewal or transfer); check `grant_date` and `expiration_date` too.
- **`application_number`**: IMPI expediente numbers repeat across historical series and request types (marks, slogans/avisos comerciales, trade names), so an `application_number` search can return several files; use `application_type` and `trademark_name` to tell them apart.
- **`nice_class`** lists Nice classes 1–45 only. Old Mexican national classes (46–50) are dropped.
- **`owner_name`** is the current owner(s) (`TITULAR`), `; `-separated. Previous owners, licensees, attorneys, addresses, phones and e-mails are **not** output.
- **`filing_date`** = fecha de presentación; **`grant_date`** = fecha de registro (concesión); **`expiration_date`** = fecha de vigencia.
- **`source_url`** opens Marcanet 2.0 with the expediente pre-filled; press *Buscar* to see the file.
- Logos/images, goods & services text and the digital file (documents) are not included.

## Use with AI agents (MCP)

```json
{
  "mcpServers": {
    "apify": {
      "command": "npx",
      "args": ["-y", "@apify/actors-mcp-server", "--actors", "mibaowlaw/mx-impi-trademark-monitor"],
      "env": { "APIFY_TOKEN": "<YOUR_APIFY_TOKEN>" }
    }
  }
}
```

Or the hosted server: `https://mcp.apify.com/?tools=mibaowlaw/mx-impi-trademark-monitor`.

Example prompts: *"Is the trademark 'Luna Azul' already registered in Mexico for restaurants (class 43)?"*, *"List the IMPI trademarks owned by Grupo Bimbo in class 30"*, *"Status and expiration date of IMPI expediente 1735902"*.

## API example

```bash
curl -X POST "https://api.apify.com/v2/acts/mibaowlaw~mx-impi-trademark-monitor/run-sync-get-dataset-items?token=$APIFY_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"queries":["CEMEX"],"niceClasses":[19],"exactMatch":true}'
```

## FAQ

**Is this the official data?** Yes, it is read live from IMPI's public trademark search Marcanet 2.0 at run time. It is not legal advice; confirm critical decisions in the official file.

**Similar-sounding / phonetic or logo searches?** Not in this version. Marcanet 2.0 offers them in its web UI; this Actor covers name, number and owner searches.

**Why might a run fail?** If IMPI's servers are down or block the request, the Actor retries with backoff and then fails with a clear status message. Nothing is charged for records not returned.

**Keywords**: Mexico trademark search, IMPI, Marcanet, MARCia, búsqueda de marcas, registro de marca México, expediente IMPI, número de registro, titular de marca, Clasificación de Niza, Nice class, trademark monitoring, brand protection, IP due diligence, MCP tool.
---

## More Mexico Public Data Actors (MCP-Ready)

All Actors in this suite run on lightweight HTTP (no browser overhead), return flat JSON with ISO 8601 timestamps (`UTC-6`), and support Pay-Per-Event pricing with `Limited permissions` for AI agents via `https://mcp.apify.com`.

| Actor | Official Source | Best For | Pricing (Free Tier) |
| :--- | :--- | :--- | :--- |
| **[Mexico SAT 69-B EFOS Blacklist Checker](https://apify.com/mibaowlaw/mx-sat-69b-checker)** | SAT (Art. 69-B CFF) | RFC compliance, KYC, supplier due diligence | `$5.00 / 1,000` checks |
| **[Mexico DOF Intelligence Scraper](https://apify.com/mibaowlaw/mx-dof-intelligence-scraper)** | Diario Oficial de la Federación | Daily regulatory monitoring & clean Markdown for RAG | `$10.00 / 1,000` documents |
| **[Mexico Gas Prices API (CNE)](https://apify.com/mibaowlaw/mx-fuel-prices-cne)** | CNE (ex-CRE) Open Data | Current Magna, Premium & Diesel prices by GPS radius or state | `$2.00 / 1,000` stations |
| **[Mexico Government Tenders API (ComprasMX)](https://apify.com/mibaowlaw/mx-comprasmx-tenders-scraper)** | ComprasMX Open Data | Federal *licitaciones públicas*, CUCoP codes & deadlines | `$15.00 / 1,000` tenders |
| **[Mexico Trademark Search API (IMPI)](https://apify.com/mibaowlaw/mx-impi-trademark-monitor)** | IMPI Marcanet 2.0 | Brand clearance, Nice class lookup & expiration tracking | `$20.00 / 1,000` records |
| **[Mexico B2B Leads API (INEGI DENUE)](https://apify.com/mibaowlaw/mx-inegi-denue-prospector)** | INEGI DENUE (5M+ businesses) | B2B prospecting by SCIAN activity, state or GPS radius | `$3.00 / 1,000` leads |
| **[Mexico Gas Prices API & MCP Server](https://apify.com/mibaowlaw/mexico-gas-prices-mcp-server-live-cne-fuel-prices-by-station)** | CNE + INEGI DENUE | Price trends, price changes, city rankings and station reports for AI agents | from `$0.01` per tool call |
| **[Home Depot Mexico Scraper & API](https://apify.com/mibaowlaw/home-depot-mexico-mcp-server-prices-stock-by-store-deals)** | homedepot.com.mx public catalog | Prices, promotions and stock by store | `$2.00 / 1,000` products |
## Privacy, Security & Data Handling

* **Zero external data transmission:** Your input RFCs and company names are **never** sent to third-party servers. The Actor downloads the official public SAT Art. 69-B CSV directly from `sat.gob.mx` and performs all matching locally in memory inside your isolated Apify container.
* **No data retention by the developer:** Results are written exclusively to your private Apify Dataset. The Actor developer has zero access to your inputs, RFC lists, or execution outputs.
* **Limited permissions:** Runs with Apify's `Limited permissions` mode (no access to other resources in your Apify account).
