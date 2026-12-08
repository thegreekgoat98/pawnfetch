import json
from pathlib import Path

import httpx
import pytest
import respx

pytest.importorskip("fastapi")

from web.app.platforms import (
    FIDE_URL,
    LICHESS_URL,
    PlatformClient,
    PlatformError,
    PlatformNotFoundError,
    PlatformProfile,
    Rating,
    combine,
    parse_fide,
    parse_fide_top,
    parse_lichess,
    parse_lichess_top,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fide_page() -> str:
    return (FIXTURES / "fide_profile.html").read_text(encoding="utf-8-sig")


def lichess_user() -> dict:
    return json.loads((FIXTURES / "lichess_user.json").read_text(encoding="utf-8-sig"))


def test_fide_profile_page_is_parsed():
    p = parse_fide("1503014", fide_page())
    assert (p.name, p.title, p.details) == ("Magnus Carlsen", "GM", ["Norway", "Born 1990"])
    assert [(r.label, r.value) for r in p.ratings] == [("Standard", 2804), ("Rapid", 2792), ("Blitz", 2867)]
    assert p.best.value == 2867


def test_fide_unrated_formats_are_skipped():
    page = fide_page().replace("<p>2792</p>", "<p>Not rated</p>")
    assert [r.label for r in parse_fide("1503014", page).ratings] == ["Standard", "Blitz"]


def test_fide_unknown_id_page_is_not_found():
    with pytest.raises(PlatformNotFoundError):
        parse_fide("999999999", "<html><title>Chess Players Arbiters Trainers Database FIDE Profile</title></html>")


def test_lichess_provisional_and_bullet_ratings_do_not_count():
    p = parse_lichess(lichess_user())
    assert p.title == "GM" and p.key == "drnykterstein"
    assert ("Blitz", 3196, True) in [(r.label, r.value, r.provisional) for r in p.ratings]
    assert p.best is None  # only bullet and a provisional blitz rating


def test_lichess_closed_account_is_not_found():
    with pytest.raises(PlatformNotFoundError):
        parse_lichess({"id": "gone", "username": "Gone", "disabled": True})


def test_combined_rating_averages_each_platforms_best():
    a = PlatformProfile("chess.com", "a", "A", "", [Rating("Rapid", 2000), Rating("Blitz", 2100), Rating("Bullet", 2500)])
    b = PlatformProfile("fide", "1", "A", "", [Rating("Standard", 1900)])
    combined = combine([a, b])
    assert combined.value == 2000  # (2100 + 1900) / 2; bullet ignored
    assert [(p, r.value) for p, r in combined.parts] == [("chess.com", 2100), ("fide", 1900)]
    assert combine([PlatformProfile("lichess", "x", "X", "", [])]) is None


@respx.mock
def test_client_maps_lichess_and_fide_responses():
    respx.get(LICHESS_URL.format(name="ghost")).mock(return_value=httpx.Response(404))
    respx.get(LICHESS_URL.format(name="busy")).mock(return_value=httpx.Response(429))
    respx.get(FIDE_URL.format(id="1503014")).mock(return_value=httpx.Response(200, text=fide_page()))
    client = PlatformClient()
    with pytest.raises(PlatformNotFoundError):
        client.lichess("ghost")
    with pytest.raises(PlatformError, match="rate-limiting"):
        client.lichess("busy")
    assert client.fide("1503014").name == "Magnus Carlsen"


def test_fide_top_list_rows():
    entries = parse_fide_top((FIXTURES / "fide_top.html").read_text(encoding="utf-8"))
    first = entries[0]
    assert len(entries) == 5
    assert (first.rank, first.name, first.score, first.handle) == (1, "Magnus Carlsen", 2804, "NOR · born 1990")
    assert first.link == "/ratings?fide=1503014"


def test_lichess_top_list():
    data = json.loads((FIXTURES / "lichess_top.json").read_text(encoding="utf-8"))
    entries = parse_lichess_top("blitz", data)
    titled = entries[3]
    assert [e.rank for e in entries] == [1, 2, 3, 4, 5]
    assert (titled.title, titled.handle, titled.link) == ("GM", "@Dr_Tiger", "/ratings?li=dr_tiger")
    assert titled.score_change == data["users"][3]["perfs"]["blitz"]["progress"]

