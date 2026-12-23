"""Tests for the FEMA IPAWS public alert feed client (made-up alerts only)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.pelican import ipaws

NOW = datetime(2030, 3, 1, 18, 0, tzinfo=timezone.utc)
HOME = (40.0, -100.0)  # a made-up point
SQUARE = "39.5,-100.5 39.5,-99.5 40.5,-99.5 40.5,-100.5 39.5,-100.5"  # around HOME
FAR_SQUARE = "45.0,-90.0 45.0,-89.0 46.0,-89.0 46.0,-90.0 45.0,-90.0"


def cap(
    identifier: str,
    *,
    msg_type: str = "Alert",
    status: str = "Actual",
    scope: str = "Public",
    event: str = "Civil Emergency Message",
    same: tuple[str, ...] = ("099001",),
    polygon: str | None = None,
    circle: str | None = None,
    expires: datetime | None = None,
    sent: datetime | None = None,
    references: str = "",
    spanish: bool = False,
) -> str:
    sent = sent or NOW - timedelta(minutes=5)
    expires = expires or NOW + timedelta(hours=1)
    geo = "".join(f"<geocode><valueName>SAME</valueName><value>{c}</value></geocode>" for c in same)
    shape = (f"<polygon>{polygon}</polygon>" if polygon else "") + (f"<circle>{circle}</circle>" if circle else "")
    es = (
        "<info><language>es-US</language><event>Mensaje</event><headline>Titular</headline>"
        f"<expires>{expires.isoformat()}</expires><area><areaDesc>Zona</areaDesc></area></info>"
        if spanish
        else ""
    )
    refs = f"<references>{references}</references>" if references else ""
    return (
        f'<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>{identifier}</identifier>'
        f"<sender>test@example.org</sender><sent>{sent.isoformat()}</sent><status>{status}</status>"
        f"<msgType>{msg_type}</msgType><scope>{scope}</scope>{refs}{es}"
        f"<info><language>en-US</language><event>{event}</event><responseType>Shelter</responseType>"
        "<eventCode><valueName>SAME</valueName><value>spw</value></eventCode><severity>Extreme</severity>"
        f"<urgency>Immediate</urgency><certainty>Observed</certainty><senderName>Example County</senderName>"
        f"<headline>{event} for {identifier}</headline><description>What happened.</description>"
        f"<instruction>Stay inside.</instruction><expires>{expires.isoformat()}</expires>"
        f"<area><areaDesc>Example area</areaDesc>{shape}{geo}</area></info></alert>"
    )


def feed(*alerts: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><ns1:alerts xmlns:ns1="http://gov.fema.ipaws.services/feed">'
        + "".join(alerts)
        + "</ns1:alerts>"
    )


def test_parse_reads_english_info_and_area():
    (a,) = ipaws.parse_alerts(feed(cap("A1", polygon=SQUARE, spanish=True)))
    assert a["identifier"] == "A1"
    assert a["event"] == "Civil Emergency Message"  # the English block, not the Spanish one first in the file
    assert a["instruction"] == "Stay inside."
    assert a["areas"][0]["same"] == ["099001"]
    assert len(a["areas"][0]["polygons"][0]) == 5
    assert a["expires"] == NOW + timedelta(hours=1)
    assert a["response_types"] == ["Shelter"] and a["event_codes"] == ["SPW"]


def test_parse_rejects_non_xml():
    with pytest.raises(ipaws.IpawsError):
        ipaws.parse_alerts("<html>oops")


def test_parse_skips_alert_without_identifier_and_bad_shapes():
    bad = cap("B1", polygon="not,a polygon", circle="x").replace("<identifier>B1</identifier>", "<identifier></identifier>")
    good = cap("B2", polygon="1,2 3,4", circle="40,-100 abc")
    alerts = ipaws.parse_alerts(feed(bad, good))
    assert [a["identifier"] for a in alerts] == ["B2"]
    assert alerts[0]["areas"][0]["polygons"] == [] and alerts[0]["areas"][0]["circles"] == []


def test_parse_codes():
    assert ipaws.parse_codes("048201, 6075;12345 abc 1234567") == ["048201", "006075", "012345"]
    assert ipaws.parse_codes("") == []


def test_feed_url():
    assert ipaws.feed_url("production", NOW).endswith("/rest/public/recent/2030-03-01T18:00:00Z")
    assert ipaws.feed_url("test", NOW).startswith("https://tdl.apps.fema.gov/")


@pytest.mark.parametrize(
    ("kwargs", "codes", "home", "expected"),
    [
        ({"polygon": SQUARE}, [], HOME, (True, True)),  # shape covers home
        ({"polygon": FAR_SQUARE, "same": ("099001",)}, ["099001"], HOME, (True, False)),  # in the county, elsewhere
        ({"same": ("099001",)}, ["099001"], HOME, (True, True)),  # whole county, no shape
        ({"same": ("399001",)}, ["099001"], HOME, (True, True)),  # part of the county; whole county wanted
        ({"same": ("399001",)}, ["299001"], HOME, (False, False)),  # another part of the county
        ({"same": ("099002",)}, ["099001"], HOME, (False, False)),  # another county
        ({"circle": "40.0,-100.1 10"}, [], HOME, (True, True)),  # ~8.5 km away, 10 km circle
        ({"circle": "40.0,-100.5 10"}, [], HOME, (False, False)),  # ~43 km away
        ({"polygon": SQUARE}, ["099001"], None, (True, False)),  # no home location: county only
    ],
)
def test_coverage(kwargs, codes, home, expected):
    (a,) = ipaws.parse_alerts(feed(cap("C", **kwargs)))
    assert ipaws.coverage(a, codes, home) == expected


def test_merge_filters_and_dedupes():
    active: dict = {}
    incoming = ipaws.parse_alerts(
        feed(
            cap("IN", polygon=SQUARE),
            cap("OUT", same=("011001",)),
            cap("EXERCISE", status="Exercise", polygon=SQUARE),
            cap("PRIVATE", scope="Private", polygon=SQUARE),
            cap("OLD", polygon=SQUARE, expires=NOW - timedelta(minutes=1)),
        )
    )
    added = ipaws.merge(active, incoming, [], HOME, NOW)
    assert [a["identifier"] for a in added] == ["IN"]
    assert active["IN"]["at_home"] is True
    assert ipaws.merge(active, incoming, [], HOME, NOW) == []  # seen already: no second event


def test_merge_update_and_cancel_retire_references():
    active: dict = {}
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("A", polygon=SQUARE), cap("B", polygon=SQUARE))), [], HOME, NOW)
    later = NOW + timedelta(minutes=2)
    newer = ipaws.parse_alerts(
        feed(
            cap("A2", msg_type="Update", polygon=SQUARE, references="test@example.org,A,2030-03-01T17:55:00+00:00", sent=later),
            cap("BX", msg_type="Cancel", polygon=SQUARE, references="test@example.org,B,2030-03-01T17:55:00+00:00", sent=later),
        )
    )
    added = ipaws.merge(active, newer, [], HOME, later)
    assert [a["identifier"] for a in added] == ["A2"]
    assert set(active) == {"A2"}


def test_merge_drops_expired():
    active: dict = {}
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("A", polygon=SQUARE))), [], HOME, NOW)
    ipaws.merge(active, [], [], HOME, NOW + timedelta(hours=2))
    assert active == {}


def test_merge_test_feed_lists_everything():
    active: dict = {}
    added = ipaws.merge(active, ipaws.parse_alerts(feed(cap("T", same=("011001",)))), ["099001"], HOME, NOW, everything=True)
    assert [a["identifier"] for a in added] == ["T"]
    assert added[0]["at_home"] is False and added[0]["in_area"] is False


def test_store_round_trip_and_summary():
    active: dict = {}
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("A", polygon=SQUARE, circle="40,-100 5"))), [], HOME, NOW)
    restored = ipaws.from_store(ipaws.to_store(active))
    assert restored["A"]["expires"] == active["A"]["expires"]
    assert ipaws.coverage(restored["A"], [], HOME) == (True, True)
    s = ipaws.summary(restored["A"])
    assert s["response_types"] == ["Shelter"] and s["event_codes"] == ["SPW"]
    assert s["at_building"] is True and s["area"] == "Example area" and s["expires"].startswith("2030-03-01T19:00")
    assert ipaws.from_store([{"broken": True}]) == {}


async def test_fetch_from_local_server():
    seen: list[str] = []

    async def recent(request: web.Request) -> web.Response:
        seen.append(request.match_info["since"])
        return web.Response(text=feed(cap("F", polygon=SQUARE)), content_type="application/xml")

    async def broken(request: web.Request) -> web.Response:
        return web.Response(status=503)

    app = web.Application()
    app.router.add_get("/IPAWSOPEN_EAS_SERVICE/rest/public/recent/{since}", recent)
    app.router.add_get("/broken/{since}", broken)
    server = TestServer(app)
    await server.start_server()
    base = f"http://{server.host}:{server.port}"
    original = dict(ipaws.FEED_URLS)
    try:
        ipaws.FEED_URLS["production"] = base + "/IPAWSOPEN_EAS_SERVICE/rest/public/recent/{since}"
        ipaws.FEED_URLS["test"] = base + "/broken/{since}"
        async with aiohttp.ClientSession() as session:
            alerts = await ipaws.fetch(session, "production", NOW)
            assert [a["identifier"] for a in alerts] == ["F"]
            assert seen == ["2030-03-01T18:00:00Z"]
            with pytest.raises(ipaws.IpawsError, match="503"):
                await ipaws.fetch(session, "test", NOW)
    finally:
        ipaws.FEED_URLS.update(original)
        await server.close()


def test_distance_to_drawn_area():
    def dist(**kwargs):
        (a,) = ipaws.parse_alerts(feed(cap("D", **kwargs)))
        return ipaws.distance_km(a, HOME)

    assert dist(polygon=SQUARE) == 0.0  # inside
    # A square whose west edge is 0.05 degrees of longitude east of home: about 4.26 km at 40 N.
    east = "39.5,-99.95 39.5,-99.0 40.5,-99.0 40.5,-99.95 39.5,-99.95"
    assert dist(polygon=east) == pytest.approx(4.26, abs=0.05)
    assert dist(circle="40.0,-100.1 5") == pytest.approx(3.53, abs=0.05)  # ~8.53 km to centre, 5 km radius
    assert dist(same=("099001",)) is None  # no shape: whole county
    (a,) = ipaws.parse_alerts(feed(cap("D", polygon=SQUARE)))
    assert ipaws.distance_km(a, None) is None


def test_summary_reports_miles():
    active: dict = {}
    east = "39.5,-99.95 39.5,-99.0 40.5,-99.0 40.5,-99.95 39.5,-99.95"
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("N", polygon=east))), ["099001"], HOME, NOW)
    s = ipaws.summary(active["N"])
    assert s["at_building"] is False and s["distance_mi"] == pytest.approx(2.65, abs=0.05)
    assert ipaws.summary({**active["N"], "distance_km": None})["distance_mi"] is None


def test_merge_reports_updates_and_cancels_once():
    active: dict = {}
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("A", polygon=SQUARE), cap("B", polygon=SQUARE))), [], HOME, NOW)
    later = NOW + timedelta(minutes=2)
    newer = ipaws.parse_alerts(
        feed(
            cap("A2", msg_type="Update", polygon=SQUARE, references="test@example.org,A,2030-03-01T17:55:00+00:00", sent=later),
            cap("BX", msg_type="Cancel", polygon=SQUARE, references="test@example.org,B,2030-03-01T17:55:00+00:00", sent=later),
        )
    )
    ended: list = []
    added = ipaws.merge(active, newer, [], HOME, later, ended=ended)
    assert ipaws.summary(added[0])["msg_type"] == "Update"
    assert [r["identifier"] for r in added[0]["replaces"]] == ["A"]
    assert [(e["identifier"], e["msg_type"], [r["identifier"] for r in e["replaces"]]) for e in ended] == [("BX", "Cancel", ["B"])]
    assert ipaws.summary(ended[0])["at_building"] is False  # a cancel has no area check of its own
    # Seen again in the next poll's overlap: nothing new, nothing ended twice.
    ended2: list = []
    assert ipaws.merge(active, newer, [], HOME, later, ended=ended2) == [] and ended2 == []


def test_merge_update_leaving_the_area_is_reported():
    active: dict = {}
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("A", polygon=SQUARE))), [], HOME, NOW)
    moved = ipaws.parse_alerts(
        feed(cap("A2", msg_type="Update", polygon=FAR_SQUARE, references="test@example.org,A,2030-03-01T17:55:00+00:00"))
    )
    ended: list = []
    assert ipaws.merge(active, moved, [], HOME, NOW, ended=ended) == []
    assert [(e["identifier"], e["in_area"]) for e in ended] == [("A2", False)]


def test_expiry_is_never_reported():
    active: dict = {}
    ipaws.merge(active, ipaws.parse_alerts(feed(cap("A", polygon=SQUARE))), [], HOME, NOW)
    ended: list = []
    ipaws.merge(active, [], [], HOME, NOW + timedelta(hours=2), ended=ended)
    assert active == {} and ended == []
