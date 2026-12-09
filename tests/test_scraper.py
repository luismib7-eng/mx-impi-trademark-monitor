"""Offline tests replay real Marcanet 2.0 API responses captured on 2026-12-09 from a browser in Mexico
(search by name 'BIMBO' + class 30, expediente 22700, owner 'GRUPO BIMBO' page 60 trimmed to 5 rows, an empty
search, and the expediente detail with contact fields redacted). They cover every status seen (Concedido,
En trámite, Terminado, null), a file without registration, national classes 46+, and paging.

Live tests (`pytest -m live`) call https://marcanet2.impi.gob.mx (run them on a machine that can reach impi.gob.mx):
BIMBO (Grupo Bimbo) and CEMEX (Cemex) are well-known registered Mexican trademarks."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from src.models import ActorInput, SearchMode, TrademarkRecord
from src.scraper import (
    API,
    TOKEN_URL,
    MarcanetClient,
    MarcanetError,
    RateLimiter,
    build_search_payload,
    fold,
    iter_query,
    make_client,
    normalize_query,
    normalize_status,
    parse_classes,
    parse_result,
    to_mx_iso,
)

FIX = Path(__file__).parent / "fixtures"
CHECKED = "2026-12-09T14:30:00-06:00"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


async def no_sleep(_s: float) -> None:
    return None


class FakeIMPI:
    """httpx MockTransport that behaves like Marcanet: CSRF cookie + header, paged search, detail."""

    def __init__(self, pages: dict[int, dict] | None = None, detail: dict | None = None,
                 fail_first: int = 0, reject_token_once: bool = False) -> None:
        self.pages = pages or {1: load("search_empty.json")}
        self.detail = detail or load("expediente_1_1900_22700_redacted.json")
        self.fail_first = fail_first
        self.reject_token_once = reject_token_once
        self.calls: list[tuple[str, str, dict | None]] = []
        self.tokens = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, str(request.url), body))
        if self.fail_first > 0:
            self.fail_first -= 1
            return httpx.Response(503, text="busy")
        if str(request.url) == TOKEN_URL:
            self.tokens += 1
            return httpx.Response(200, json={}, headers={"set-cookie": f"XSRF-TOKEN=tok{self.tokens}; Path=/"})
        if request.headers.get("X-XSRF-TOKEN") is None:
            return httpx.Response(400, text="antiforgery")
        if self.reject_token_once:
            self.reject_token_once = False
            return httpx.Response(400, text="The antiforgery token could not be decrypted.")
        if str(request.url) == API + "search/simple":
            if body["LargoPagina"] > 100:
                return httpx.Response(400, text='{"errors":{"LargoPagina":["must be between 1 and 100"]}}')
            return httpx.Response(200, json=self.pages.get(body["NumeroPagina"], load("search_empty.json")))
        if str(request.url) == API + "Expediente":
            return httpx.Response(200, json=self.detail)
        return httpx.Response(404)


def client_for(fake: FakeIMPI) -> MarcanetClient:
    http = make_client(httpx.MockTransport(fake))
    return MarcanetClient(http, rate=1000, sleep=no_sleep, backoff_base=0.0)


async def collect(api, cfg, q):
    return [r async for r in iter_query(api, cfg, q)]


# --------------------------------------------------------------------------- input


def test_minimal_input_defaults():
    cfg = ActorInput.model_validate({"queries": ["BIMBO"]})
    assert cfg.search_mode is SearchMode.NAME
    assert cfg.max_results_per_query == 10 and cfg.nice_classes == [] and cfg.request_interval_ms == 700


def test_input_cleans_queries_and_classes():
    cfg = ActorInput.model_validate({"queries": [" bimbo ", "bimbo", "", "Cemex"], "niceClasses": ["30", 30, 9]})
    assert cfg.queries == ["bimbo", "Cemex"]
    assert cfg.nice_classes == [9, 30]


@pytest.mark.parametrize("bad", [0, 46, "x"])
def test_input_rejects_bad_nice_class(bad):
    with pytest.raises(ValueError):
        ActorInput.model_validate({"queries": ["a"], "niceClasses": [bad]})


@pytest.mark.parametrize("mode,q,expected", [
    (SearchMode.APPLICATION_NUMBER, "1735902", "1735902"),
    (SearchMode.APPLICATION_NUMBER, "1,735,902", "1735902"),
    (SearchMode.APPLICATION_NUMBER, "1735902/2016", "1735902"),
    (SearchMode.REGISTRATION_NUMBER, "MX/m/2016/1667002", "1667002"),
    (SearchMode.APPLICATION_NUMBER, "abc", None),
    (SearchMode.NAME, "  sol  de  mayo ", "sol de mayo"),
    (SearchMode.NAME, "ab", None),
])
def test_normalize_query(mode, q, expected):
    assert normalize_query(mode, q) == expected


# --------------------------------------------------------------------------- parsing


def test_payload_matches_portal_shape():
    p = build_search_payload("NOM_DENOMINACION", "BIMBO", [30, 9], page=2, page_size=500)
    assert p["LargoPagina"] == 100 and p["NumeroPagina"] == 2
    main, classes = p["SearchGroup"]["SubGroups"]
    assert main["Conditions"] == [{"Type": 0, "Field": "NOM_DENOMINACION", "Operator": 0, "Value": "BIMBO"}]
    assert [c["Value"] for c in classes["Conditions"]] == ["30", "9"] and classes["GroupOperator"] == 1
    assert p["SearchGroup"]["GroupOperator"] == 0
    assert len(build_search_payload("REGISTRO", "1", [], 1, 10)["SearchGroup"]["SubGroups"]) == 1


def test_helpers():
    assert parse_classes("2 5 29 30 31 32 2 5 29 30 31 32 46") == [2, 5, 29, 30, 31, 32]
    assert parse_classes(None) == []
    assert to_mx_iso("1944-01-15T00:00:00") == "1944-01-15T00:00:00-06:00"
    assert to_mx_iso(None) is None and to_mx_iso("garbage") is None
    assert fold("Escudería, S.A.B. de C.V.") == "ESCUDERIA S A B DE C V"
    assert [normalize_status(s) for s in ("Concedido", "En trámite", "Terminado", None, "Otro")] == \
        ["granted", "pending", "ended", "unknown", "unknown"]


def test_parse_name_result_full_record():
    raw = load("search_name_bimbo_c30.json")["Data"]["Results"][0]
    rec = parse_result(raw, "BIMBO", SearchMode.NAME, CHECKED)
    assert rec.model_dump() == {
        "query": "BIMBO", "search_mode": "name", "application_number": "22700",
        "application_type": "REGISTRO DE MARCA", "registration_number": "46460", "trademark_name": "BIMBO",
        "mark_type": "MIXTA", "status": "En trámite", "status_normalized": "pending",
        "nice_class": [2, 5, 29, 30, 31, 32], "owner_name": "GRUPO BIMBO, S.A.B. DE C.V.",
        "filing_date": None, "grant_date": "1944-01-15T00:00:00-06:00",
        "expiration_date": "2033-09-22T00:00:00-06:00",
        "source_url": "https://marcanet2.impi.gob.mx/simple?terminoCatalogo=22700&camposCatalogo=%5B%22EXPEDIENTE%22%5D",
        "checked_at": CHECKED,
    }


def test_parse_covers_all_statuses_and_missing_registration():
    rows = load("search_titular_bimbo_p60_trimmed.json")["Data"]["Results"]
    rows += load("search_expediente_22700.json")["Data"]["Results"]
    recs = [parse_result(r, "q", SearchMode.OWNER, CHECKED) for r in rows]
    assert {r.status for r in recs} == {"Concedido", "En trámite", "Terminado", None}
    ended = next(r for r in recs if r.trademark_name == "HAWAIIAN BUNS")
    assert ended.status_normalized == "ended" and ended.registration_number is None and ended.grant_date is None
    assert ended.filing_date == "2016-07-06T00:00:00-06:00"
    granted = recs[0]
    assert granted.status_normalized == "granted" and granted.trademark_name == "B BARCEL ESCUDERÍA RUNNERS"
    sixter = next(r for r in recs if r.application_type == "ARTICULO 6TER (CONVENIO DE PARIS)")
    assert sixter.status_normalized == "unknown"
    # owner_name only keeps current TITULAR, not previous owners or licensees
    assert next(r for r in recs if r.trademark_name == "JULITAS LIGHT").owner_name == "GRUPO BIMBO, S.A.B. DE C.V."
    for r in recs:
        TrademarkRecord.model_validate(r.model_dump())


# --------------------------------------------------------------------------- HTTP flow


async def test_name_search_sends_csrf_and_respects_max_results():
    fake = FakeIMPI(pages={1: load("search_name_bimbo_c30.json")})
    api = client_for(fake)
    cfg = ActorInput.model_validate({"queries": ["BIMBO"], "niceClasses": [30], "maxResultsPerQuery": 4})
    rows = await collect(api, cfg, "BIMBO")
    assert [r["DatosGenerales"]["Expediente"] for r in rows] == [22700, 71482, 504576, 191784]
    methods = [(m, u) for m, u, _ in fake.calls]
    assert methods[0] == ("GET", TOKEN_URL)
    search_body = fake.calls[1][2]
    assert search_body["LargoPagina"] == 4
    assert search_body["SearchGroup"]["SubGroups"][1]["Conditions"][0]["Value"] == "30"
    await api.client.aclose()


async def test_exact_match_filters_client_side_and_pages():
    page1 = load("search_name_bimbo_c30.json")  # HasNextPage true
    fake = FakeIMPI(pages={1: page1, 2: load("search_empty.json")})
    api = client_for(fake)
    cfg = ActorInput.model_validate({"queries": ["bimbo"], "exactMatch": True, "maxResultsPerQuery": 50})
    rows = await collect(api, cfg, "bimbo")
    assert {r["DatosGenerales"]["Denominacion"] for r in rows} == {"BIMBO"}
    assert len(rows) == 3
    assert [c[2]["NumeroPagina"] for c in fake.calls if c[2]] == [1, 2]
    assert fake.calls[1][2]["LargoPagina"] == 100
    await api.client.aclose()


async def test_owner_exact_match():
    fake = FakeIMPI(pages={1: load("search_titular_bimbo_p60_trimmed.json") | {}})
    fake.pages[1]["Data"]["HasNextPage"] = False
    api = client_for(fake)
    cfg = ActorInput.model_validate({"searchMode": "owner", "queries": ["Grupo Bimbo SAB de CV"], "exactMatch": True})
    rows = await collect(api, cfg, "Grupo Bimbo SAB de CV")
    assert len(rows) == 0  # "GRUPO BIMBO S A B DE C V" folds differently from "GRUPO BIMBO SAB DE CV"
    rows = await collect(api, cfg, "GRUPO BIMBO, S.A.B. DE C.V.")
    assert len(rows) == 5
    await api.client.aclose()


async def test_not_found_returns_nothing():
    fake = FakeIMPI()
    api = client_for(fake)
    cfg = ActorInput.model_validate({"queries": ["ZQXWVJKPLM"]})
    assert await collect(api, cfg, "ZQXWVJKPLM") == []
    await api.client.aclose()


async def test_invalid_query_makes_no_request():
    fake = FakeIMPI()
    api = client_for(fake)
    cfg = ActorInput.model_validate({"searchMode": "application_number", "queries": ["n/a"]})
    assert await collect(api, cfg, "n/a") == []
    assert fake.calls == []
    await api.client.aclose()


async def test_expediente_search_and_filing_date_from_detail():
    fake = FakeIMPI(pages={1: load("search_expediente_22700.json")})
    api = client_for(fake)
    cfg = ActorInput.model_validate({"searchMode": "application_number", "queries": ["22700"]})
    rows = await collect(api, cfg, "22700")
    assert len(rows) == 3 and fake.calls[1][2]["SearchGroup"]["SubGroups"][0]["Conditions"][0]["Field"] == "EXPEDIENTE"
    filing = await api.filing_date(rows[0])
    assert filing == "1943-09-22T00:00:00-06:00"
    assert fake.calls[-1][2] == {"Type": 1, "Year": 1900, "Expediente": 22700}
    rec = parse_result(rows[0], "22700", SearchMode.APPLICATION_NUMBER, CHECKED, filing)
    assert rec.filing_date == "1943-09-22T00:00:00-06:00"
    await api.client.aclose()


async def test_retries_with_backoff_on_503():
    fake = FakeIMPI(pages={1: load("search_empty.json")}, fail_first=2)
    sleeps: list[float] = []

    async def rec_sleep(s: float) -> None:
        sleeps.append(s)

    api = MarcanetClient(make_client(httpx.MockTransport(fake)), rate=1000, sleep=rec_sleep, backoff_base=1.0)
    await api.search_page("NOM_DENOMINACION", "BIMBO", [], 1, 10)
    backoffs = [s for s in sleeps if s >= 1.0]
    assert len(backoffs) == 2 and backoffs[1] > backoffs[0]
    await api.client.aclose()


async def test_gives_up_after_max_retries():
    fake = FakeIMPI(fail_first=99)
    api = MarcanetClient(make_client(httpx.MockTransport(fake)), rate=1000, sleep=no_sleep, max_retries=2,
                         backoff_base=0.0)
    with pytest.raises(MarcanetError):
        await api.search_page("NOM_DENOMINACION", "BIMBO", [], 1, 10)
    assert len(fake.calls) == 3
    await api.client.aclose()


async def test_refreshes_rejected_csrf_token_once():
    fake = FakeIMPI(reject_token_once=True)
    api = client_for(fake)
    await api.search_page("NOM_DENOMINACION", "BIMBO", [], 1, 10)
    assert fake.tokens == 2
    await api.client.aclose()


async def test_rate_limiter_spaces_requests():
    t = [0.0]
    waits: list[float] = []

    async def fake_sleep(s: float) -> None:
        waits.append(round(s, 3))
        t[0] += s

    lim = RateLimiter(2.0, clock=lambda: t[0], sleep=fake_sleep)
    for _ in range(3):
        await lim.wait()
    assert waits == [0.5, 0.5]


# --------------------------------------------------------------------------- live


@pytest.mark.live
@pytest.mark.parametrize("name,nice,owner_hint", [("BIMBO", 30, "BIMBO"), ("CEMEX", 19, "CEMEX")])
async def test_live_known_trademarks(name, nice, owner_hint):
    cfg = ActorInput.model_validate({"queries": [name], "niceClasses": [nice], "exactMatch": True,
                                     "maxResultsPerQuery": 5})
    async with make_client() as http:
        api = MarcanetClient(http, rate=1.4)
        rows = await collect(api, cfg, name)
        assert rows, f"IMPI returned nothing for {name}"
        recs = [parse_result(r, name, cfg.search_mode, CHECKED) for r in rows]
        assert all(r.trademark_name == name and nice in r.nice_class for r in recs)
        assert any(owner_hint in (r.owner_name or "") for r in recs)
        assert any(r.registration_number for r in recs)


@pytest.mark.live
async def test_live_number_modes_and_not_found():
    async with make_client() as http:
        api = MarcanetClient(http, rate=1.4)
        exp = await collect(api, ActorInput.model_validate({"searchMode": "application_number", "queries": ["22700"]}), "22700")
        assert any(r["DatosGenerales"]["Denominacion"] == "BIMBO" for r in exp)
        assert await api.filing_date(next(r for r in exp if r["DatosGenerales"]["Denominacion"] == "BIMBO")) \
            == "1943-09-22T00:00:00-06:00"
        reg = await collect(api, ActorInput.model_validate({"searchMode": "registration_number", "queries": ["1667002"]}), "1667002")
        assert any(r["DatosGenerales"]["Expediente"] == 1735902 for r in reg)
        none = await collect(api, ActorInput.model_validate({"queries": ["ZQXWVJKPLM"]}), "ZQXWVJKPLM")
        assert none == []
