import json
from pathlib import Path

import httpx
import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient
from markupsafe import escape

from pawnfetch.chesscom.client import (
    ChessComConnectionError,
    ChessComRateLimitError,
    PlayerNotFoundError,
)
from pawnfetch.chesscom.models import (
    Game,
    Leaderboards,
    PlayerProfile,
    PlayerStats,
    Streamer,
)
from web.app import cards
from web.app.main import create_app
from web.app.openings import summarize
from web.app.platforms import (
    PlatformError,
    parse_fide,
    parse_fide_top,
    parse_lichess,
    parse_lichess_streamers,
    parse_lichess_top,
)
from web.app.puzzles import PuzzleBank, build, read_rows
from web.app.quotes import QUOTES
from web.app.rivals import head_to_head, index_meetings
from web.app.service import PlayerData, ServiceBusyError

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeService:
    def __init__(self):
        self.error: Exception | None = None
        self.platform_errors: dict[str, Exception] = {}

    def get_top(self, platform: str, key: str):
        if platform in self.platform_errors:
            raise self.platform_errors[platform]
        if platform == "fide":
            return parse_fide_top((FIXTURES / "fide_top.html").read_text(encoding="utf-8"))
        return parse_lichess_top(key, fixture("lichess_top.json"))

    def get_platform(self, platform: str, key: str):
        if platform in self.platform_errors:
            raise self.platform_errors[platform]
        if platform == "fide":
            return parse_fide(key, (FIXTURES / "fide_profile.html").read_text(encoding="utf-8-sig"))
        return parse_lichess(fixture("lichess_user.json"))

    def get_player(self, username: str) -> PlayerData:
        if self.error:
            raise self.error
        profile = json.loads((FIXTURES / "profile_hikaru.json").read_text())
        stats = json.loads((FIXTURES / "stats_hikaru.json").read_text())
        return PlayerData(
            PlayerProfile.from_api(profile), PlayerStats.from_api("hikaru", stats)
        )

    def get_leaderboards(self) -> Leaderboards:
        if self.error:
            raise self.error
        return Leaderboards.from_api(fixture("leaderboards.json"))

    def get_streamers(self) -> list[Streamer]:
        if self.error:
            raise self.error
        return [Streamer.from_api(s) for s in fixture("streamers.json")["streamers"]]

    def get_lichess_streamers(self):
        if "lichess" in self.platform_errors:
            raise self.platform_errors["lichess"]
        return parse_lichess_streamers(fixture("lichess_streamers.json"))

    def get_openings(self, username: str):
        if self.error:
            raise self.error
        games = [Game.from_api(g) for g in fixture("games_month.json")["games"]]
        return summarize(username, games, min_games=2)

    def get_head_to_head(self, username: str, opponent: str):
        if self.error:
            raise self.error
        games = [Game.from_api(g) for g in fixture("games_month.json")["games"]]
        return head_to_head(index_meetings("testplayer", games).get(opponent, []))

    def close(self) -> None:
        pass


service = FakeService()
puzzle_bank = PuzzleBank(Path("set-by-the-puzzle_db-fixture"))
client = TestClient(create_app(service, puzzle_bank))


@pytest.fixture(autouse=True, scope="module")
def _puzzle_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("puzzles") / "puzzles.sqlite"
    with (FIXTURES / "puzzles.csv").open(encoding="utf-8", newline="") as text:
        build(read_rows(text), path)
    puzzle_bank.path = path


@pytest.fixture(autouse=True)
def _reset_service(monkeypatch):
    service.error = None
    service.platform_errors = {}

    def offline(*args, **kwargs):  # share images must not fetch real avatars in tests
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(cards.httpx, "get", offline)


def test_home_renders_search_form():
    response = client.get("/")
    assert response.status_code == 200
    assert 'id="search-form"' in response.text
    assert 'data-theme="dark"' in response.text


def test_home_shows_a_chess_quote():
    text = client.get("/").text
    assert any(str(escape(quote)) in text for quote, _author in QUOTES)


def test_search_redirects_to_lowercase_player():
    response = client.get("/search", params={"u": " Hikaru "}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/player/hikaru"


@pytest.mark.parametrize("bad", ["", "ab", "has space", "a" * 26, "<script>"])
def test_search_rejects_invalid_usernames(bad):
    response = client.get("/search", params={"u": bad}, follow_redirects=False)
    assert response.status_code == 422
    assert "3-25 characters" in response.text


def test_search_does_not_reflect_markup():
    response = client.get("/search", params={"u": "<script>x</script>"})
    assert "<script>x" not in response.text


def test_player_page_shows_profile_and_stats():
    response = client.get("/player/hikaru")
    assert response.status_code == 200
    text = response.text
    assert "Hikaru Nakamura" in text
    assert "GM" in text
    assert "3400" in text and "3443" in text and "2838" in text
    assert "2814" in text  # FIDE
    assert "https://www.chess.com/member/Hikaru" in text


def test_player_page_canonicalizes_username_case():
    response = client.get("/player/HIKARU", follow_redirects=False)
    assert response.status_code == 308
    assert response.headers["location"] == "/player/hikaru"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (PlayerNotFoundError("ghost"), 404),
        (ChessComRateLimitError("slow down"), 429),
        (ChessComConnectionError("offline"), 502),
    ],
)
def test_player_errors_render_error_page(error, status):
    service.error = error
    response = client.get("/player/ghost")
    assert response.status_code == status
    assert "Back to search" in response.text


def test_unknown_page_uses_error_template():
    response = client.get("/nope")
    assert response.status_code == 404
    assert "That square" in response.text


def test_invalid_player_username_is_404():
    assert client.get("/player/a%20b").status_code == 404


def test_player_page_loads_openings_separately():
    text = client.get("/player/hikaru").text
    assert 'hx-get="/player/hikaru/openings"' in text
    assert 'hx-trigger="load"' in text
    assert "Reading recent games" in text


def test_openings_fragment():
    response = client.get("/player/testplayer/openings")
    assert response.status_code == 200
    text = response.text
    assert "<html" not in text  # a fragment, not a full page
    assert "From the last 8 games" in text
    assert "Italian Game" in text and "Mostly Two Knights Defense" in text
    assert "Caro-Kann Defense" in text and "Sicilian Defense" in text
    assert "Most played" in text and "Best results" in text and "Needs work" in text
    assert "hx-get" not in text  # finished: no further loading


def test_openings_for_a_player_without_games():
    assert "No standard chess games" in client.get("/player/nobodyhere/openings").text


def test_openings_retry_while_busy():
    service.error = ServiceBusyError()
    text = client.get("/player/testplayer/openings").text
    assert 'hx-get="/player/testplayer/openings?attempt=2"' in text
    assert "delay:" in text and "trying again" in text


@pytest.mark.parametrize("error", [ServiceBusyError(), ChessComRateLimitError("slow down")])
def test_openings_stop_retrying_after_the_last_attempt(error):
    service.error = error
    text = client.get("/player/testplayer/openings", params={"attempt": 8}).text
    assert "hx-get" not in text
    assert "Reload the page in a minute" in text


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (PlayerNotFoundError("ghost"), "no games for this player"),
        (ChessComConnectionError("offline"), "load this player"),
    ],
)
def test_openings_errors(error, message):
    service.error = error
    response = client.get("/player/ghost/openings")
    assert response.status_code == 200  # htmx only swaps successful responses
    assert message in response.text


def test_openings_invalid_username_is_404():
    assert client.get("/player/a%20b/openings").status_code == 404


def test_static_assets_served():
    assert client.get("/static/favicon.svg").status_code == 200
    assert client.get("/static/js/app.js").status_code == 200


def test_home_links_to_leaderboards():
    assert 'href="/leaderboards"' in client.get("/").text


def test_leaderboards_redirects_to_default_board():
    response = client.get("/leaderboards", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/leaderboards/blitz"


def test_leaderboard_page_shows_podium_and_table():
    response = client.get("/leaderboards/blitz")
    assert response.status_code == 200
    text = response.text
    assert "Hikaru Nakamura" in text and "Magnus Carlsen" in text
    assert "Ediz Gürel" in text
    assert "3,450" in text
    assert 'href="/player/hikaru"' in text  # links use our lowercase player URLs
    assert 'href="/player/chesswarrior7197"' in text
    assert "1<span class=\"sr-only\"> places up</span>" in text  # ChessWarrior7197 moved up one place
    assert "W / D / L" in text
    assert 'aria-current="page"' in text


def test_leaderboard_marks_only_the_current_tab():
    text = client.get("/leaderboards/bughouse").text
    assert 'href="/leaderboards/bughouse" aria-current="page"' in text
    assert 'href="/leaderboards/blitz" aria-current' not in text


def test_player_without_name_shows_username():
    text = client.get("/leaderboards/bughouse").text
    assert "ShadowThinker1" in text


def test_puzzle_rush_board_has_no_win_loss_columns():
    text = client.get("/leaderboards/puzzle-rush").text
    assert "Best score" in text
    assert "W / D / L" not in text
    assert "Matthias Bluebaum" in text


def test_empty_board_shows_message():
    text = client.get("/leaderboards/daily").text  # not in the fixture
    assert "didn't send any players" in text


def test_hidden_boards_are_not_routes():
    assert client.get("/leaderboards/tactics").status_code == 404
    assert client.get("/leaderboards/nope").status_code == 404


@pytest.mark.parametrize(
    ("path", "active"),
    [
        ("/", "/"),
        ("/player/hikaru", "/"),
        ("/compare", "/compare"),
        ("/vs/hikaru/fabianocaruana", "/compare"),
        ("/ratings", "/ratings"),
        ("/leaderboards/blitz", "/leaderboards"),
        ("/puzzles/00008", "/puzzles"),
        ("/streamers", "/streamers"),
    ],
)
def test_header_nav_on_every_page_marks_current_section(path, active):
    text = client.get(path).text
    for href in ("/", "/ratings", "/compare", "/leaderboards", "/puzzles", "/streamers"):
        marked = f'href="{href}" aria-current="page"' in text
        assert marked == (href == active), href
    assert 'aria-label="Main"' in text


def test_header_nav_is_on_error_pages():
    text = client.get("/nope").text
    assert 'href="/leaderboards"' in text
    assert 'aria-current="page"' not in text


def test_home_links_to_every_live_feature():
    text = client.get("/").text
    for href in ("/ratings", "/compare", "/leaderboards", "/puzzles", "/streamers"):
        assert f'href="{href}" class="after:absolute' in text, href


def test_streamers_page_lists_live_streamers_first():
    text = client.get("/streamers").text
    live_section, _, offline_section = text.partition("All other chess.com streamers")
    assert "Live now" in live_section
    # official streamers before community ones
    assert live_section.index("annacramling") < live_section.index("kingnb") < live_section.index("Msb2")
    assert "Watch on YouTube" in live_section and "Watch on Twitch" in live_section
    assert "Community" in live_section
    assert 'href="https://twitch.tv/annacramling"' in live_section
    assert 'href="/player/msb2"' in live_section
    assert "RoadtoGMNEPAL" in offline_section and "liveflagonly" in offline_section


def test_streamers_page_drops_unsafe_stream_links():
    text = client.get("/streamers").text
    assert "javascript:" not in text
    assert "sneakylink" in text  # still listed, just without a Watch link


def test_streamers_page_merges_lichess_streamers():
    live = client.get("/streamers").text.partition("All other chess.com streamers")[0]
    assert live.index("Msb2") < live.index("Sissa-Chess")  # chess.com first, then Lichess
    assert 'href="https://www.youtube.com/channel/UChYUSBLmIMhRpujm4rsvN9g/live"' in live
    assert 'href="/ratings?li=sissa-chess"' in live
    assert "watching gukesh vs sindarov" in live  # Lichess shares the stream title
    # Anna streams once, listed on both sites: shown once, with her chess.com entry.
    assert live.count("twitch.tv/annacramling") == 1 and "/ratings?li=annacramling" not in live


def test_streamers_page_survives_one_site_failing():
    service.platform_errors["lichess"] = PlatformError("down")
    text = client.get("/streamers").text
    assert "Couldn't reach Lichess" in text and "annacramling" in text
    service.platform_errors.clear()
    service.error = ChessComConnectionError("offline")
    text = client.get("/streamers").text
    assert "Couldn't reach Chess.com" in text and "Sissa-Chess" in text


def test_streamers_page_when_nobody_is_live(monkeypatch):
    monkeypatch.setattr(service, "get_streamers", list)
    monkeypatch.setattr(service, "get_lichess_streamers", list)
    assert "Nobody is live" in client.get("/streamers").text


def puzzle_data(text: str) -> dict:
    return json.loads(text.split('id="puzzle-data">', 1)[1].split("</script>", 1)[0])


def test_old_puzzle_url_redirects():
    response = client.get("/puzzle", follow_redirects=False)
    assert response.status_code == 301
    assert response.headers["location"] == "/puzzles"


@pytest.mark.parametrize(
    ("level", "ids"), [("easy", {"001wr", "003S3", "00BCa"}), ("hard", {"006om", "00WTN"})]
)
def test_random_puzzle_redirects_within_the_level(level, ids):
    for _ in range(10):
        response = client.get("/puzzles", params={"level": level}, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["cache-control"] == "no-store"
        puzzle_id, _, query = response.headers["location"].removeprefix("/puzzles/").partition("?")
        assert puzzle_id in ids
        assert query == f"level={level}"


def test_unknown_level_falls_back_to_medium():
    location = client.get("/puzzles", params={"level": "nope"}, follow_redirects=False).headers["location"]
    assert location.split("?")[0] in {"/puzzles/00008", "/puzzles/0000D"}
    assert location.endswith("?level=medium")


def test_puzzle_page_sends_the_board_data():
    response = client.get("/puzzles/00008", params={"level": "hard"})
    assert response.status_code == 200
    text = response.text
    assert puzzle_data(text) == {
        "fen": "r6k/pp2r2p/4Rp1Q/3p4/8/1N1P2R1/PqP2bPP/7K b - - 0 24",
        "moves": ["f2g3", "e6e7", "b2b1", "b3c1", "b1c1", "h6c1"],
        "solver": "w",
    }
    assert "White to move" in text
    assert 'Rating <span class="tabular-nums">1811</span>' in text
    assert 'href="/puzzles?level=hard" data-next' in text  # "Next" keeps the chosen level
    assert 'href="/puzzles?level=hard" aria-current="true"' in text
    assert "Hanging piece" in text
    assert 'href="https://lichess.org/787zsVup/black#48"' in text
    assert 'type="module"' in text and "/static/js/puzzle.js" in text


def test_shared_puzzle_link_uses_the_puzzles_own_level():
    text = client.get("/puzzles/00008").text
    assert 'href="/puzzles?level=medium" data-next' in text


def test_puzzle_page_for_black():
    text = client.get("/puzzles/001wr").text  # white moves first in the FEN
    assert "Black to move" in text
    assert puzzle_data(text)["solver"] == "b"


@pytest.mark.parametrize("bad", ["zzzzz", "a", "has%20space", "x" * 11])
def test_unknown_or_invalid_puzzle_ids_are_404(bad):
    assert client.get(f"/puzzles/{bad}").status_code == 404


def test_puzzles_without_a_database(monkeypatch, tmp_path):
    monkeypatch.setattr(puzzle_bank, "path", tmp_path / "missing.sqlite")
    for path in ("/puzzles", "/puzzles/00008"):
        response = client.get(path)
        assert response.status_code == 503
        assert "set up yet" in response.text


@pytest.mark.parametrize(
    ("error", "status"),
    [(ChessComRateLimitError("slow down"), 429), (ChessComConnectionError("offline"), 502)],
)
def test_streamer_errors_render_error_page(error, status):
    service.error = error
    service.platform_errors["lichess"] = PlatformError("down")  # error page only when both sites fail
    assert client.get("/streamers").status_code == status


def test_board_assets_and_licences_are_served():
    sprite = client.get("/static/pieces/cburnett.svg")
    assert sprite.status_code == 200
    assert all(f'id="{c}{k}"' in sprite.text for c in "wb" for k in "kqrbnp")
    assert "Burnett" in client.get("/static/pieces/LICENSE.txt").text
    for path in (
        "vendor/cm-chessboard/src/Chessboard.js",
        "vendor/cm-chessboard/src/extensions/markers/Markers.js",
        "vendor/cm-chessboard/assets/extensions/markers/markers.svg",
        "vendor/cm-chessboard/src/extensions/right-click-annotator/RightClickAnnotator.js",
        "vendor/cm-chessboard/src/extensions/arrows/Arrows.js",
        "vendor/cm-chessboard/assets/extensions/arrows/arrows.svg",
        "vendor/cm-chessboard/assets/extensions/arrows/arrows.css",
        "vendor/chess.js/chess.js",
        "js/puzzle.js",
    ):
        assert client.get(f"/static/{path}").status_code == 200, path
    assert client.get("/static/vendor/cm-chessboard/assets/pieces/staunty.svg").status_code == 404


PNG_MAGIC = b"\x89PNG"


def test_old_roast_links_go_to_the_profile():
    for path in ("/roast/Hikaru", "/roast?u=Hikaru"):
        response = client.get(path, follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (301, "/player/hikaru")
    assert client.get("/roast?u=<b>", follow_redirects=False).headers["location"] == "/"


def test_share_image_falls_back_to_the_generic_card_when_chess_com_fails():
    service.error = ChessComConnectionError("offline")
    response = client.get("/og/vs/somebody/someone.png")
    assert response.content.startswith(PNG_MAGIC)
    assert response.headers["cache-control"] == "public, max-age=60"


def test_old_compare_urls_move_to_vs():
    response = client.get("/compare/Hikaru/fabianocaruana", follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (301, "/vs/hikaru/fabianocaruana")


def test_vs_page_shows_odds_share_bar_and_deferred_head_to_head():
    text = client.get("/vs/hikaru/fabianocaruana").text
    assert "Tale of the tape" in text
    assert "Dead even" in text  # the fake service returns the same player twice
    assert 'data-image="/og/vs/hikaru/fabianocaruana.png"' in text
    assert 'hx-get="/vs/hikaru/fabianocaruana/h2h"' in text
    assert 'content="http://testserver/og/vs/hikaru/fabianocaruana.png"' in text


def test_head_to_head_fragment():
    text = client.get("/vs/testplayer/opp4/h2h").text
    assert "opp4 won" in text
    assert "https://www.chess.com/game/live/1004" in text
    assert "Someone send a challenge" in client.get("/vs/testplayer/stranger/h2h").text


def test_vs_image_is_a_png():
    response = client.get("/og/vs/hikaru/fabianocaruana.png")
    assert response.content.startswith(PNG_MAGIC)


def test_ratings_form_page():
    response = client.get("/ratings")
    assert response.status_code == 200
    assert 'name="fide"' in response.text


@pytest.mark.parametrize(
    ("params", "message"),
    [({"cc": "x"}, "Chess.com usernames"), ({"fide": "abc"}, "FIDE ID is a number"), ({"cc": " ", "li": ""}, "at least one")],
)
def test_ratings_rejects_bad_input(params, message):
    response = client.get("/ratings", params=params)
    assert response.status_code == 422
    assert message in response.text


def test_ratings_url_is_canonical():
    response = client.get("/ratings", params={"fide": "1503014", "cc": " Hikaru ", "li": ""}, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (308, "/ratings?cc=hikaru&fide=1503014")


def test_ratings_page_combines_platforms():
    text = client.get("/ratings", params={"cc": "hikaru", "li": "drnykterstein", "fide": "1503014"}).text
    assert "pawnfetch rating" in text
    assert "Magnus Carlsen" in text and "DrNykterstein" in text
    # chess.com fixture best (blitz 3443) and FIDE blitz 2867; Lichess has no reliable rating
    assert ">3155<" in text
    assert 'data-image="/og/ratings.png?cc=hikaru&amp;li=drnykterstein&amp;fide=1503014"' in text


def test_one_failing_platform_does_not_break_the_page():
    service.platform_errors = {"lichess": PlatformError("Couldn't reach Lichess.")}
    response = client.get("/ratings", params={"li": "drnykterstein", "fide": "1503014"})
    assert response.status_code == 200
    assert "Couldn&#39;t reach Lichess." in response.text
    assert "Magnus Carlsen" in response.text


def test_ratings_share_image():
    response = client.get("/og/ratings.png", params={"fide": "1503014"})
    assert response.content.startswith(PNG_MAGIC)
    assert response.headers["cache-control"] == "public, max-age=1800"


def test_compare_with_lichess_and_fide_uses_a_query_url():
    response = client.get("/compare", params={"a_fide": "1503014", "b_cc": "Hikaru", "b_li": ""}, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/vs?a_fide=1503014&b_cc=hikaru")


def test_chess_com_only_comparisons_keep_the_short_url():
    assert client.get("/compare", params={"a": "Alpha", "b": "bravo"}, follow_redirects=False).headers["location"] == "/vs/alpha/bravo"
    response = client.get("/vs", params={"a_cc": "alpha", "b_cc": "bravo"}, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (308, "/vs/alpha/bravo")


def test_mixed_comparison_page():
    text = client.get("/vs", params={"a_cc": "hikaru", "a_fide": "1503014", "b_li": "drnykterstein", "b_fide": "1503014"}).text
    assert "FIDE Blitz" in text  # both have FIDE, so FIDE odds are shown
    assert "Chess.com Blitz" not in text  # only one of them has Chess.com: no odds
    assert "Lichess" in text and "Magnus Carlsen" in text
    assert 'id="h2h"' not in text  # head-to-head needs Chess.com on both sides
    assert 'data-image="/og/vs.png?a_cc=hikaru&amp;a_fide=1503014&amp;b_li=drnykterstein&amp;b_fide=1503014"' in text


def test_comparison_without_a_shared_platform_explains_the_missing_odds():
    text = client.get("/vs", params={"a_cc": "hikaru", "b_li": "drnykterstein"}).text
    assert "no fair odds" in text


@pytest.mark.parametrize(
    ("params", "message"),
    [({"a_cc": "alpha"}, "for each player"), ({"a_fide": "1503014", "b_cc": "x"}, "Chess.com usernames"), ({"a_li": "same", "b_li": "Same"}, "two different")],
)
def test_compare_form_errors(params, message):
    response = client.get("/compare", params=params)
    assert response.status_code == 422
    assert message in response.text


def test_mixed_comparison_share_image():
    response = client.get("/og/vs.png", params={"a_fide": "1503014", "b_cc": "hikaru"})
    assert response.content.startswith(PNG_MAGIC)


def test_lichess_and_fide_leaderboards():
    lichess = client.get("/leaderboards/lichess/blitz").text
    assert "Dr_Tiger" in lichess and 'href="/ratings?li=dr_tiger"' in lichess
    assert 'href="/leaderboards/lichess/chess960"' in lichess
    fide = client.get("/leaderboards/fide/open").text
    assert "Magnus Carlsen" in fide and "NOR · born 1990" in fide
    assert 'href="/leaderboards/fide/women"' in fide


def test_platform_leaderboard_urls():
    assert client.get("/leaderboards/lichess", follow_redirects=False).headers["location"] == "/leaderboards/lichess/blitz"
    assert client.get("/leaderboards/fide", follow_redirects=False).headers["location"] == "/leaderboards/fide/open"
    assert client.get("/leaderboards/fide/juniors").status_code == 404
    assert client.get("/leaderboards/chess.com/blitz").status_code == 404


def test_platform_leaderboard_error_page():
    service.platform_errors = {"fide": PlatformError("Couldn't reach FIDE.")}
    response = client.get("/leaderboards/fide/open")
    assert response.status_code == 502
    assert "Couldn&#39;t reach FIDE." in response.text

