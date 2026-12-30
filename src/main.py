"""Apify orchestrator: input -> IMPI Marcanet 2.0 search per query -> flat trademark records charged per `trademark-lookup`."""

from __future__ import annotations

from apify import Actor
from pydantic import ValidationError

from .models import ActorInput
from .scraper import MarcanetClient, MarcanetError, iter_query, make_client, now_mx, parse_result

EVENT_NAME = "trademark-lookup"


async def main() -> None:
    async with Actor:
        try:
            cfg = ActorInput.model_validate(await Actor.get_input() or {})
        except ValidationError as exc:
            err = exc.errors()[0]
            await Actor.fail(status_message=f"Invalid input ({'.'.join(map(str, err['loc']))}): {err['msg']}")
            return
        if not cfg.queries:
            await Actor.fail(status_message="Input 'queries' is empty: give at least one trademark name, "
                                            "expediente, registration number or owner.")
            return

        pushed = 0
        stopped = False
        errors: list[str] = []
        async with make_client() as http:
            api = MarcanetClient(http, rate=1000 / cfg.request_interval_ms)
            for query in cfg.queries:
                checked_at = now_mx().isoformat()
                found = 0
                try:
                    async for raw in iter_query(api, cfg, query):
                        filing = None
                        if cfg.fill_missing_filing_dates and not (raw.get("DatosGenerales") or {}).get("FechaRecepcion"):
                            try:
                                filing = await api.filing_date(raw)
                            except MarcanetError as exc:
                                Actor.log.warning("Could not read filing date for %s: %s",
                                                  (raw.get("DatosGenerales") or {}).get("Expediente"), exc)
                        item = parse_result(raw, query, cfg.search_mode, checked_at, filing)
                        charge = await Actor.push_data(item.model_dump(mode="json"), charged_event_name=EVENT_NAME)
                        pushed += 1
                        found += 1
                        if charge is not None and charge.event_charge_limit_reached:
                            Actor.log.info("Max charge limit reached after %d records; stopping cleanly.", pushed)
                            stopped = True
                            break
                except MarcanetError as exc:
                    Actor.log.error("Query %r failed: %s", query, exc)
                    errors.append(query)
                Actor.log.info("Query %r: %d records (%d API requests so far).", query, found, api.requests_made)
                if stopped:
                    break

        if errors and pushed == 0:
            await Actor.fail(status_message=f"IMPI Marcanet did not answer for: {', '.join(errors)}")
            return
        msg = f"Done: {pushed} trademark records for {len(cfg.queries)} queries."
        if stopped:
            msg = f"Stopped at charge limit after {pushed} records."
        if errors:
            msg += f" Failed queries: {', '.join(errors)}."
        await Actor.set_status_message(msg, is_terminal=True)
