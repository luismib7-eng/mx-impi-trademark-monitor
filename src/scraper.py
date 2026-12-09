"""Query IMPI's public trademark search (Marcanet 2.0) through the JSON API its own web app uses.

Source inspection (live, 2026-12-09, from a browser in Mexico; the cloud build proxy blocks *.impi.gob.mx):

* https://marcia.impi.gob.mx/ (MARCia) shows a banner: "El sistema actual de Marcanet y Marcia dejará de estar
  disponible a partir del 31 de diciembre de 2026" and points to https://marcanet2.impi.gob.mx/ (Marcanet 2.0).
  MARCia's own API is session-bound (/marcas/search/internal/*), so building on it would break in 3 weeks.
* https://acervomarcas.impi.gob.mx/ did not load (navigation failed) at inspection time.
* Marcanet 2.0 is an Angular SPA backed by a public ASP.NET Core JSON API under /ApiBusquedaMarcas/api/:
    GET  /ApiBusquedaMarcas/antiforgery/token          -> sets cookie XSRF-TOKEN (standard ASP.NET CSRF pattern)
    POST /ApiBusquedaMarcas/api/search/simple          -> paged results (header X-XSRF-TOKEN = cookie value)
    POST /ApiBusquedaMarcas/api/Expediente             -> full file {Type, Year, Expediente}
  No captcha, no login, no encrypted client token. The CSRF cookie/header pair is what any browser sends.
* LargoPagina (page size) must be 1..100 (HTTP 400 otherwise).
* An expediente is identified by (IdTipoSolicitud, AnoSolicitud, Expediente). AnoSolicitud is a series marker
  (1900 / 1966 / 1985), not a year, so the same expediente number can exist in several series/types.
* Search rows have no filing date for old paper files (FechaRecepcion null); the Expediente detail carries
  FechaPresentacion. Statuses seen: "Concedido", "En trámite", "Terminado", null.
* Class text "TxtClases" may repeat numbers and include Mexican national classes 46-50 (pre-Nice); output keeps
  Nice classes 1-45 only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import unicodedata
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

from .models import SEARCH_FIELD, ActorInput, SearchMode, TrademarkRecord

log = logging.getLogger(__name__)

BASE_URL = "https://marcanet2.impi.gob.mx"
API = f"{BASE_URL}/ApiBusquedaMarcas/api/"
TOKEN_URL = f"{BASE_URL}/ApiBusquedaMarcas/antiforgery/token"
MAX_PAGE_SIZE = 100
MAX_PAGES_EXACT = 10  # exact-match mode filters client-side; cap the pages scanned per query
MIN_TEXT_QUERY = 3  # the portal rejects text searches shorter than 3 characters

MX_TZ = timezone(timedelta(hours=-6), name="CST")  # Guadalajara / CDMX (no DST since 2022)

STATUS_MAP = {"concedido": "granted", "en tramite": "pending", "terminado": "ended"}

RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}


class MarcanetError(RuntimeError):
    """The Marcanet API answered with an error we cannot recover from."""


def now_mx() -> datetime:
    return datetime.now(MX_TZ).replace(microsecond=0)


def fold(text: str | None) -> str:
    """Upper-case, accent-free, punctuation-insensitive key for exact comparisons."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = "".join(ch if ch.isalnum() else " " for ch in s.upper())
    return " ".join(s.split())


def to_mx_iso(value: str | None) -> str | None:
    """'1944-01-15T00:00:00' (IMPI local date) -> '1944-01-15T00:00:00-06:00'."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    dt = dt.replace(tzinfo=MX_TZ) if dt.tzinfo is None else dt.astimezone(MX_TZ)
    return dt.isoformat()


def parse_classes(txt: str | None) -> list[int]:
    out: set[int] = set()
    for tok in (txt or "").replace(",", " ").split():
        if tok.isdigit() and 1 <= int(tok) <= 45:
            out.add(int(tok))
    return sorted(out)


def normalize_status(status: str | None) -> str:
    return STATUS_MAP.get(fold(status).lower(), "unknown")


def normalize_query(mode: SearchMode, query: str) -> str | None:
    """Return the value to send, or None if the query is unusable for this mode."""
    if mode in (SearchMode.APPLICATION_NUMBER, SearchMode.REGISTRATION_NUMBER):
        # Accept "1735902", "1,735,902", "1735902/2016" (year suffix dropped) or "MX/m/2016/1735902".
        head = query.split("/")[-1] if query.upper().startswith("MX") else query.split("/")[0]
        digits = "".join(ch for ch in head if ch.isdigit())
        return str(int(digits)) if digits else None
    q = " ".join(query.split())
    return q if len(q) >= MIN_TEXT_QUERY else None


def build_search_payload(field: str, value: str, nice_classes: list[int], page: int, page_size: int) -> dict:
    """Same request body the Marcanet 2.0 'Búsqueda simple' screen sends (createSearchSimpleDynamic)."""
    groups: list[dict] = [{
        "GroupOperator": 1,
        "Conditions": [{"Type": 0, "Field": field, "Operator": 0, "Value": value}],
        "SubGroups": [],
    }]
    if nice_classes:
        groups.append({
            "GroupOperator": 1,
            "Conditions": [{"Type": 0, "Field": "COD_CLASE", "Operator": 0, "Value": str(c)} for c in nice_classes],
            "SubGroups": [],
        })
    return {
        "UseNameSimilarity": False,
        "UseSynonyms": False,
        "SearchGroup": {"SubGroups": groups, "GroupOperator": 0, "Conditions": []},
        "OrderBy": None,
        "NumeroPagina": page,
        "LargoPagina": max(1, min(MAX_PAGE_SIZE, page_size)),
    }


def source_url_for(expediente: int | str) -> str:
    """Marcanet 2.0 simple-search screen pre-filled with this expediente number (press 'Buscar')."""
    fields = quote(json.dumps(["EXPEDIENTE"], separators=(",", ":")))
    return f"{BASE_URL}/simple?terminoCatalogo={quote(str(expediente))}&camposCatalogo={fields}"


def record_key(raw: dict) -> tuple:
    d = raw.get("DatosGenerales") or {}
    return (d.get("IdTipoSolicitud"), d.get("AnoSolicitud"), d.get("Expediente"))


def owners(raw: dict) -> list[str]:
    names: list[str] = []
    for i in raw.get("Interesado") or []:
        if fold(i.get("RelacionDescripcion")) == "TITULAR":
            n = " ".join((i.get("NombreInteresado") or "").split())
            if n and n not in names:
                names.append(n)
    return names


def matches_exact(mode: SearchMode, query: str, raw: dict) -> bool:
    d = raw.get("DatosGenerales") or {}
    if mode is SearchMode.NAME:
        return fold(d.get("Denominacion")) == fold(query)
    if mode is SearchMode.OWNER:
        return any(fold(o) == fold(query) for o in owners(raw))
    return True  # number searches are already exact on the API side


def parse_result(raw: dict, query: str, mode: SearchMode, checked_at: str,
                 filing_date_override: str | None = None) -> TrademarkRecord:
    d = raw.get("DatosGenerales") or {}
    exp = d.get("Expediente")
    reg = d.get("Registro")
    status = (d.get("Estatus") or "").strip() or None
    owner = owners(raw)
    return TrademarkRecord(
        query=query,
        search_mode=mode.value,
        application_number=str(exp),
        application_type=(d.get("TipoSolicitud") or "").strip() or None,
        registration_number=str(reg) if reg not in (None, "", -1) else None,
        trademark_name=(d.get("Denominacion") or "").strip() or None,
        mark_type=(d.get("TipoMarca") or "").strip() or None,
        status=status,
        status_normalized=normalize_status(status),
        nice_class=parse_classes(d.get("TxtClases")),
        owner_name="; ".join(owner) or None,
        filing_date=to_mx_iso(d.get("FechaRecepcion")) or filing_date_override,
        grant_date=to_mx_iso(d.get("FechaRegistro")),
        expiration_date=to_mx_iso(d.get("FechaVigencia")),
        source_url=source_url_for(exp),
        checked_at=checked_at,
    )


class RateLimiter:
    """Serialises requests so that at most `rate` requests start per second."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self.interval = 1.0 / rate
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = self._clock()
            if now < self._next:
                await self._sleep(self._next - now)
                now = self._next
            self._next = now + self.interval


class MarcanetClient:
    def __init__(self, client: httpx.AsyncClient, rate: float = 1.5, max_retries: int = 5,
                 backoff_base: float = 1.0, sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self.client = client
        self.limiter = RateLimiter(rate, sleep=sleep)
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._sleep = sleep
        self._token: str | None = None
        self.requests_made = 0

    async def _send(self, method: str, url: str, **kw) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            await self.limiter.wait()
            try:
                self.requests_made += 1
                resp = await self.client.request(method, url, **kw)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_exc = exc
                resp = None
            if resp is not None and resp.status_code not in RETRY_STATUS:
                return resp
            if attempt == self.max_retries:
                break
            delay = self.backoff_base * (2 ** attempt) + random.uniform(0, 0.5)
            if resp is not None and resp.headers.get("Retry-After", "").isdigit():
                delay = max(delay, float(resp.headers["Retry-After"]))
            log.warning("Marcanet %s %s failed (%s); retry %d/%d in %.1fs", method, url,
                        resp.status_code if resp is not None else repr(last_exc), attempt + 1,
                        self.max_retries, delay)
            await self._sleep(delay)
        if resp is not None:
            raise MarcanetError(f"Marcanet {url} answered HTTP {resp.status_code} after {self.max_retries} retries")
        raise MarcanetError(f"Marcanet {url} unreachable after {self.max_retries} retries: {last_exc!r}")

    async def ensure_token(self, refresh: bool = False) -> str:
        if self._token and not refresh:
            return self._token
        resp = await self._send("GET", TOKEN_URL)
        if resp.status_code != 200:
            raise MarcanetError(f"Antiforgery token request failed: HTTP {resp.status_code}")
        token = self.client.cookies.get("XSRF-TOKEN")
        if not token:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            if isinstance(body, dict):
                token = body.get("token") or body.get("Token") or body.get("requestToken")
        if not token:
            raise MarcanetError("Marcanet did not return an XSRF-TOKEN cookie")
        self._token = token
        return token

    async def post_api(self, path: str, body: dict) -> dict:
        for attempt in range(2):
            token = await self.ensure_token(refresh=attempt > 0)
            resp = await self._send("POST", API + path, json=body, headers={"X-XSRF-TOKEN": token})
            if resp.status_code in (400, 401, 403) and attempt == 0 and "LargoPagina" not in resp.text:
                log.info("Marcanet rejected the CSRF token (HTTP %s); refreshing it once.", resp.status_code)
                continue
            if resp.status_code != 200:
                raise MarcanetError(f"Marcanet {path} answered HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            result = data.get("Result") or {}
            if result.get("Status") is False:
                raise MarcanetError(f"Marcanet {path} error: {result.get('Error')}")
            return data.get("Data") or {}
        raise MarcanetError(f"Marcanet {path} kept rejecting the CSRF token")

    async def search_page(self, field: str, value: str, nice_classes: list[int], page: int, size: int) -> dict:
        return await self.post_api("search/simple", build_search_payload(field, value, nice_classes, page, size))

    async def filing_date(self, raw: dict) -> str | None:
        d = raw.get("DatosGenerales") or {}
        if d.get("IdTipoSolicitud") is None or d.get("AnoSolicitud") is None or d.get("Expediente") is None:
            return None
        data = await self.post_api("Expediente", {"Type": d["IdTipoSolicitud"], "Year": d["AnoSolicitud"],
                                                  "Expediente": d["Expediente"]})
        return to_mx_iso(data.get("FechaPresentacion") or data.get("FechaRecepcionKf") or data.get("FechaRecepcion"))


async def iter_query(api: MarcanetClient, cfg: ActorInput, query: str) -> AsyncIterator[dict]:
    """Yield raw result rows for one query, de-duplicated, honouring exactMatch and maxResultsPerQuery."""
    value = normalize_query(cfg.search_mode, query)
    if value is None:
        log.warning("Skipping query %r: not valid for searchMode=%s", query, cfg.search_mode.value)
        return
    field = SEARCH_FIELD[cfg.search_mode]
    want = cfg.max_results_per_query
    size = MAX_PAGE_SIZE if cfg.exact_match else min(MAX_PAGE_SIZE, want)
    max_pages = MAX_PAGES_EXACT if cfg.exact_match else (want + size - 1) // size
    seen: set[tuple] = set()
    sent = 0
    for page in range(1, max_pages + 1):
        data = await api.search_page(field, value, cfg.nice_classes, page, size)
        rows = data.get("Results") or []
        for raw in rows:
            key = record_key(raw)
            if key in seen or (cfg.exact_match and not matches_exact(cfg.search_mode, query, raw)):
                continue
            seen.add(key)
            yield raw
            sent += 1
            if sent >= want:
                return
        if not rows or not data.get("HasNextPage"):
            return


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(30.0, connect=15.0),
        follow_redirects=True,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/131.0 Safari/537.36 mx-impi-trademark-monitor/1.0",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
            "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/simple",
        },
    )
