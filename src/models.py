"""Pydantic v2 models: Actor input and flat output item (one IMPI trademark file / expediente)."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SearchMode(str, Enum):
    NAME = "name"
    APPLICATION_NUMBER = "application_number"
    REGISTRATION_NUMBER = "registration_number"
    OWNER = "owner"


# Marcanet 2.0 field keys (GET /ApiBusquedaMarcas/api/search-config/simple-fields, verified 2026-12-09).
SEARCH_FIELD = {
    SearchMode.NAME: "NOM_DENOMINACION",
    SearchMode.APPLICATION_NUMBER: "EXPEDIENTE",
    SearchMode.REGISTRATION_NUMBER: "REGISTRO",
    SearchMode.OWNER: "NOMBRE_TITULAR",
}


class ActorInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    search_mode: SearchMode = Field(default=SearchMode.NAME, alias="searchMode")
    queries: list[str] = Field(default_factory=list)
    nice_classes: list[int] = Field(default_factory=list, alias="niceClasses")
    max_results_per_query: int = Field(default=10, alias="maxResultsPerQuery", ge=1, le=1000)
    exact_match: bool = Field(default=False, alias="exactMatch")
    fill_missing_filing_dates: bool = Field(default=True, alias="fillMissingFilingDates")
    request_interval_ms: int = Field(default=700, alias="requestIntervalMs", ge=500, le=5000)

    @field_validator("queries", mode="before")
    @classmethod
    def _clean_queries(cls, v: object) -> object:
        if isinstance(v, (str, int)):
            v = [v]
        if isinstance(v, list):
            out: list[str] = []
            for s in v:
                s = " ".join(str(s).split())
                if s and s not in out:
                    out.append(s)
            return out
        return v

    @field_validator("nice_classes", mode="before")
    @classmethod
    def _clean_classes(cls, v: object) -> object:
        if v is None:
            return []
        if isinstance(v, (str, int)):
            v = [v]
        if not isinstance(v, list):
            return v
        out: set[int] = set()
        for raw in v:
            try:
                n = int(str(raw).strip())
            except ValueError as exc:
                raise ValueError(f"niceClasses: '{raw}' is not an integer between 1 and 45") from exc
            if not 1 <= n <= 45:
                raise ValueError(f"niceClasses: {n} is outside the Nice Classification range 1-45")
            out.add(n)
        return sorted(out)


class TrademarkRecord(BaseModel):
    """One IMPI trademark file (expediente) as published by Marcanet 2.0. Flat, MCP-friendly."""

    query: str
    search_mode: str
    application_number: str
    application_type: str | None  # REGISTRO DE MARCA | REGISTRO DE AVISO COMERCIAL | ...
    registration_number: str | None
    trademark_name: str | None
    mark_type: str | None  # NOMINATIVA | MIXTA | INNOMINADA | TRIDIMENSIONAL | ...
    status: str | None  # raw IMPI status: Concedido | En trámite | Terminado
    status_normalized: str  # granted | pending | ended | unknown
    nice_class: list[int]
    owner_name: str | None
    filing_date: str | None
    grant_date: str | None
    expiration_date: str | None
    source_url: str
    checked_at: str
