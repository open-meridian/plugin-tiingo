"""A reading plugin for the e2e, on the Python SDK: the deployment's view of
what this plugin recorded, as a `reporting` plugin entitled to its dataset
reads it (W10.6). Not the plugin, and never shipped: the e2e runs it from
this directory in the plugin's own image, which carries the SDK.

It answers its page as JSON, so the harness's runner can read it
(`page --instance reader --level read PATH`):

  /prices?subject=ID&date=D[&kind=K][&dataset=D]
      one read by business date: each price's dataset, row key, version,
      business date, kind, amount as text and the instrument it is in; and
      what the lake left unanswered, with why;
  /datasets
      the datasets it may read;
  /resolve?fund=TICKER
      the deployment's record of VIGIX or VTSAX as a custodian's book holds
      it (W3.1): by the custodian's symbol and the fund's FIGI -- VTSAX by its
      CUSIP too -- with the custodian's description and currency, what a
      source must state from contract v24 (W3.7). The FIGI is the open
      identifier the platform's master matches: the harness's stand-in
      platform is told the two invented FIGIs (`HARNESS_PLATFORM_MINTS`, set
      by the Makefile's e2e) and mints each fund's INS- record, so its NAVs are
      priced and wanted -- a provisional local record never is (W10.6). The
      reader holds `custody` beside `reporting` only to name them so.

Standard library and the SDK only; every amount stays text, never a float.
"""
import asyncio
import http.server
import json
import threading
import urllib.parse

import meridian
from meridian import Interface, Page, SourceChoice
from meridian.operations import as_money
from meridian.plugin.v1 import operations_pb2 as ops
from meridian.roles import custody, reporting

PORT = 8088
LOOP = asyncio.new_event_loop()
#: The two funds as a custodian's book holds them, never resolved by Tiingo's
#: plugin: each FIGI invented for the e2e, the one the stand-in platform is
#: told it holds (the Makefile's E2E_MINTS).
CUSTODIANS = {
    "VIGIX": (
        [
            ops.Identifier(scheme="figi", value="BBG00E2EVIGX"),
            ops.Identifier(scheme="symbol", value="VIGIX", source="e2e-custodian"),
        ],
        "Vanguard Growth Index Fund Institutional Shares",
    ),
    "VTSAX": (
        [
            ops.Identifier(scheme="cusip", value="922908728"),
            ops.Identifier(scheme="figi", value="BBG00E2EVTSX"),
            ops.Identifier(scheme="symbol", value="VTSAX", source="e2e-custodian"),
        ],
        "Vanguard Total Stock Market Index Fund Admiral Shares",
    ),
}


def price_json(price):
    meta = price.meta
    money = as_money(price.price)
    return {
        "dataset": meta.source.dataset,
        "row_key": meta.row_key,
        "version": meta.version,
        "business_date": meta.business_date,
        "subject": meta.subjects[0].entity_id if meta.subjects else "",
        "kind": ops.PriceKind.Name(price.kind),
        "amount": str(money.amount),
        "instrument_id": money.instrument_id,
        "valid_until_ns": meta.valid_until_ns,
        "published": [t.at_ns for t in meta.source_times if t.kind == ops.SOURCE_TIME_KIND_PUBLISHED],
    }


class Reader:
    """What the stand-in answers, through its two role classes (SDK 0.35:
    each role one class, its acts made through it). It hears nothing: each
    read is asked when the runner asks."""

    def __init__(self):
        self.custody = Custody()
        self.reporting = Reporting()

    async def prices(self, query):
        one = lambda name: query.get(name, [""])[0]  # noqa: E731
        asked = {"subjects": [meridian.SubjectRef(entity_id=s) for s in query.get("subject", [])]}
        if query.get("dataset"):
            asked["sources"] = SourceChoice(named_datasets=query["dataset"])
        if one("kind"):
            asked["kinds"] = [one("kind")]
        if one("date"):
            asked["business_date"] = one("date")
        answer = await self.reporting.list_prices(**asked)
        return {
            "prices": [price_json(p) for p in answer.prices],
            "unanswered": [
                {"subject": u.subject.entity_id, "dataset": u.dataset,
                 "reason": ops.UnansweredReason.Name(u.reason)}
                for u in answer.unanswered
            ],
        }

    async def resolve(self, query):
        fund = query.get("fund", [""])[0].upper()
        if fund not in CUSTODIANS:
            raise RuntimeError(f"the custodian holds no {fund!r}")
        identifiers, description = CUSTODIANS[fund]
        found = await self.custody.resolve_identifier(
            identifiers=identifiers,
            stated_asset_class="fund",
            stated_currency="USD",
            stated_description=description,
        )
        if not found.instrument_id:
            raise RuntimeError(f"the custodian's {fund} did not resolve: {found}")
        return {"instrument_id": found.instrument_id,
                "provisional": getattr(found, "provisional", False)}

    async def answer(self, path, query):
        if path == "/resolve":
            return await self.resolve(query)
        if path == "/prices":
            return await self.prices(query)
        if path == "/datasets":
            listed = await self.reporting.list_datasets()
            return {"datasets": [d.dataset for d in listed.datasets]}
        return {"page": "the e2e's reader"}


class Custody(custody.Role):
    """`custody`: names the funds as a custodian's book would, by resolving
    their identifiers."""


class Reporting(reporting.Role):
    """`reporting`: reads the NAVs and the datasets it may read."""


def serve(reader):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            future = asyncio.run_coroutine_threadsafe(
                reader.answer(parsed.path, urllib.parse.parse_qs(parsed.query)), LOOP)
            try:
                body, status = json.dumps(future.result(timeout=60), sort_keys=True), 200
            except Exception as failed:  # said on the page, for the run to quote
                body, status = json.dumps({"failed": f"{type(failed).__name__}: {failed}"}), 500
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


#: What the stand-in registers, its whole declaration (contract v25): the
#: e2e prints it with meridian-declaration and the harness holds the
#: stand-in's registration to it.
DECLARATION = meridian.Declaration(
    interface=Interface(
        PORT,
        "The e2e's reader",
        pages=[Page("/", "Prices", levels=["read"], roles=["reporting"])],
    )
)


def main():
    reader = Reader()
    threading.Thread(target=serve, args=(reader,), daemon=True).start()
    # SDK 0.35: its role classes registered on one connection, until the
    # harness stops it.
    LOOP.run_until_complete(meridian.run_async(
        # Contract v25: what the stand-in registers is its declaration.
        declaration=DECLARATION,
        roles=[reader.custody, reader.reporting],
    ))


if __name__ == "__main__":
    asyncio.set_event_loop(LOOP)
    main()
