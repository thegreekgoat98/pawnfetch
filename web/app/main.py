from __future__ import annotations

import random
import re
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from pawnfetch.chesscom.client import (
    ChessComError,
    ChessComRateLimitError,
    PlayerNotFoundError,
)
from web.app import cards, filters
from web.app.cache import TTLCache
from web.app.compare import Side, build_groups, odds_rows, tally
from web.app.leaderboards import BOARDS_BY_PATH, DEFAULTS, PLATFORM_NAMES
from web.app.leaderboards import PLATFORMS as BOARD_PLATFORMS
from web.app.leaderboards import from_chesscom as chesscom_entry
from web.app.platforms import (
    FIDE_ID_RE,
    LICHESS_RE,
    PlatformError,
    PlatformNotFoundError,
    PlatformProfile,
    combine,
    from_chesscom,
    live_from_chesscom,
)
from web.app.puzzles import (
    DEFAULT_LEVEL,
    ID_RE,
    LEVELS,
    LEVELS_BY_SLUG,
    PuzzleBank,
    PuzzlesUnavailableError,
)
from web.app.quotes import random_quote
from web.app.service import PlayerService, ServiceBusyError

BASE_DIR = Path(__file__).parent
USERNAME_RE = re.compile(r"[A-Za-z0-9_-]{3,25}")
# When chess.com or the game downloader is busy, sections built from recent games (openings,
# head-to-head) retry themselves this many times, a few seconds apart, then give up.
DEFERRED_ATTEMPTS = 8
IMAGE_TTL = 30 * 60
FALLBACK_IMAGE_TTL = 60

templates = Jinja2Templates(directory=BASE_DIR / "templates")
for _name in ("intcomma", "date_short", "date_long", "duration", "ago"):
    templates.env.filters[_name] = getattr(filters, _name)


def asset_version(path: str) -> int:
    return int((BASE_DIR / "static" / path).stat().st_mtime)


# Appended to asset URLs so browsers refetch CSS/JS after a rebuild.
templates.env.globals["asset_version"] = asset_version
templates.env.globals["support_url"] = "https://buymeacoffee.com/chinmoykhadgaray"


def render_error(request: Request, status_code: int, heading: str, message: str) -> Response:
    context = {"status_code": status_code, "heading": heading, "message": message}
    return templates.TemplateResponse(request, "error.html", context, status_code=status_code)


def lookup_error(request: Request, exc: ChessComError) -> Response:
    if isinstance(exc, PlayerNotFoundError):
        return render_error(request, 404, "No such player", str(exc))
    if isinstance(exc, ChessComRateLimitError):
        return render_error(
            request, 429, "chess.com is busy", "Too many requests right now. Try again in a minute."
        )
    return render_error(request, 502, "chess.com didn't answer", str(exc))


def deferred(
    request: Request, template: str, load: Callable[[], dict], retry_path: str, attempt: int
) -> Response:
    """An htmx fragment built from a player's recent games: the content, an error, or a
    placeholder that retries. Always 200, because htmx only swaps successful responses."""
    context: dict = {"error": None, "retry_url": None}
    try:
        context.update(load())
    except (ServiceBusyError, ChessComRateLimitError):
        if 0 < attempt < DEFERRED_ATTEMPTS:
            context["retry_url"] = f"{retry_path}?attempt={attempt + 1}"
            context["retry_delay"] = round(random.uniform(2, 5), 1)  # spread the retries out
        else:
            context["error"] = "Lots of people are looking up players right now. Reload the page in a minute."
    except PlayerNotFoundError:
        context["error"] = "chess.com has no games for this player."
    except ChessComError:
        context["error"] = "Couldn't load this player's games from chess.com."
    return templates.TemplateResponse(request, template, context)


@lru_cache(maxsize=1)
def default_image() -> bytes:
    return cards.default_card()


def png(data: bytes, max_age: int = IMAGE_TTL) -> Response:
    return Response(data, media_type="image/png", headers={"Cache-Control": f"public, max-age={max_age}"})


PLATFORMS = ("chess.com", "lichess", "fide")
QUERY_KEYS = {"chess.com": "cc", "lichess": "li", "fide": "fide"}


def ratings_query(ids: dict[str, str]) -> str:
    """The canonical query string for /ratings, so one set of IDs has one URL."""
    return urlencode([(QUERY_KEYS[p], ids[p]) for p in PLATFORMS if p in ids])


def create_app(service: PlayerService | None = None, puzzles: PuzzleBank | None = None) -> FastAPI:
    player_service = service or PlayerService()
    puzzle_bank = puzzles or PuzzleBank()
    images = TTLCache(max_entries=200)  # drawn share images, ~50-100 KB each

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        player_service.close()

    app = FastAPI(title="pawnfetch", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> Response:
        return templates.TemplateResponse(request, "home.html", {"quote": random_quote()})

    @app.get("/search", response_model=None)
    def search(request: Request, u: str = "") -> Response:
        username = u.strip()
        if not USERNAME_RE.fullmatch(username):
            context = {
                "query": username[:25],
                "error": "Usernames are 3-25 characters: letters, numbers, - or _.",
                "quote": random_quote(),
            }
            return templates.TemplateResponse(request, "home.html", context, status_code=422)
        return RedirectResponse(f"/player/{username.lower()}", status_code=303)

    # Sync handler: FastAPI runs it in a worker thread, so the blocking client is fine.
    @app.get("/player/{username}", response_class=HTMLResponse, response_model=None)
    def player(request: Request, username: str) -> Response:
        if not USERNAME_RE.fullmatch(username):
            raise StarletteHTTPException(status_code=404)
        if username != username.lower():
            return RedirectResponse(f"/player/{username.lower()}", status_code=308)
        try:
            data = player_service.get_player(username)
        except ChessComError as exc:
            return lookup_error(request, exc)
        return templates.TemplateResponse(
            request, "player.html", {"profile": data.profile, "stats": data.stats}
        )

    def valid(*names: str) -> None:
        if not all(USERNAME_RE.fullmatch(name) for name in names):
            raise StarletteHTTPException(status_code=404)

    # Sections built from recent games are loaded by htmx after the page appears, because
    # reading up to 3 months of games takes seconds (see `deferred`).
    @app.get("/player/{username}/openings", response_class=HTMLResponse, response_model=None)
    def player_openings(request: Request, username: str, attempt: int = 1) -> Response:
        valid(username)
        name = username.lower()
        load = lambda: {"summary": player_service.get_openings(name)}
        return deferred(request, "_openings.html", load, f"/player/{name}/openings", attempt)

    def lookup_all(ids: dict[str, str]) -> tuple[list[PlatformProfile], dict[str, Exception]]:
        """Each linked platform's profile, looked up side by side; a failure only affects its own card."""

        def one(platform: str, key: str) -> PlatformProfile:
            if platform == "chess.com":
                data = player_service.get_player(key)
                return from_chesscom(data.profile, data.stats)
            return player_service.get_platform(platform, key)

        found: dict[str, PlatformProfile] = {}
        errors: dict[str, Exception] = {}
        with ThreadPoolExecutor(max_workers=len(ids) or 1) as pool:
            futures = {platform: pool.submit(one, platform, key) for platform, key in ids.items()}
            for platform, future in futures.items():
                try:
                    found[platform] = future.result()
                except (ChessComError, PlatformError) as exc:
                    errors[platform] = exc
        return [found[p] for p in PLATFORMS if p in found], errors

    def ratings_ids(cc: str, li: str, fide: str) -> tuple[dict[str, str], str | None]:
        """The cleaned IDs to look up, or an error message for the form."""
        cc, li, fide = cc.strip().lower(), li.strip().lower(), fide.strip()
        if cc and not USERNAME_RE.fullmatch(cc):
            return {}, "Chess.com usernames are 3-25 characters: letters, numbers, - or _."
        if li and not LICHESS_RE.fullmatch(li):
            return {}, "Lichess usernames are 2-30 characters: letters, numbers, - or _."
        if fide and not FIDE_ID_RE.fullmatch(fide):
            return {}, "A FIDE ID is a number, like 1503014. Find yours on ratings.fide.com."
        ids = {"chess.com": cc, "lichess": li, "fide": fide}
        return {platform: key for platform, key in ids.items() if key}, None

    @app.get("/ratings", response_class=HTMLResponse, response_model=None)
    def ratings(request: Request, cc: str = "", li: str = "", fide: str = "") -> Response:
        form = {"cc": cc.strip()[:25], "li": li.strip()[:30], "fide": fide.strip()[:10]}
        ids, error = ratings_ids(cc, li, fide)
        if error or not ids:
            submitted = bool(request.query_params)  # the form was sent, rather than just opened
            if not error and submitted:
                error = "Enter at least one username or ID."
            status = 422 if error else 200
            return templates.TemplateResponse(request, "ratings.html", {"form": form, "error": error}, status_code=status)
        canonical = ratings_query(ids)
        if request.url.query != canonical:
            return RedirectResponse(f"/ratings?{canonical}", status_code=308)
        profiles, errors = lookup_all(ids)
        context = {
            "form": {"cc": ids.get("chess.com", ""), "li": ids.get("lichess", ""), "fide": ids.get("fide", "")},
            "profiles": profiles,
            "errors": errors,
            "combined": combine(profiles),
            "query": canonical,
        }
        return templates.TemplateResponse(request, "ratings.html", context)

    @app.get("/og/ratings.png", response_model=None)
    def og_ratings(request: Request, cc: str = "", li: str = "", fide: str = "") -> Response:
        ids, error = ratings_ids(cc, li, fide)
        if error or not ids:
            return png(default_image(), FALLBACK_IMAGE_TTL)
        key = f"ratings:{ratings_query(ids)}"
        image = images.get(key)
        if image is None:
            profiles, _ = lookup_all(ids)
            combined = combine(profiles)
            if combined is None:
                return png(default_image(), FALLBACK_IMAGE_TTL)
            image = cards.ratings_card(profiles, combined)
            images.set(key, image, IMAGE_TTL)
        return png(image)  # type: ignore[arg-type]

    # The roast was removed; old shared links land on the player's profile instead.
    @app.get("/roast", response_model=None)
    async def old_roast_form(u: str = "") -> Response:
        username = u.strip()
        target = f"/player/{username.lower()}" if USERNAME_RE.fullmatch(username) else "/"
        return RedirectResponse(target, status_code=301)

    @app.get("/roast/{username}", response_model=None)
    async def old_roast(username: str) -> Response:
        valid(username)
        return RedirectResponse(f"/player/{username.lower()}", status_code=301)

    def compare_ids(params: dict[str, str]) -> tuple[dict[str, str], dict[str, str], str | None]:
        """Both players' cleaned IDs from a_cc, a_li, a_fide, b_cc... (a and b alone mean
        Chess.com usernames, as the player page's "Compare with" box sends), or an error."""
        sides = []
        for side in ("a", "b"):
            cc = params.get(f"{side}_cc") or params.get(side, "")
            ids, error = ratings_ids(cc, params.get(f"{side}_li", ""), params.get(f"{side}_fide", ""))
            if error:
                return {}, {}, error
            sides.append(ids)
        if not (sides[0] and sides[1]):
            return {}, {}, "Enter at least one username or ID for each player."
        if sides[0] == sides[1]:
            return {}, {}, "Pick two different players."
        return sides[0], sides[1], None

    def vs_path(a: dict[str, str], b: dict[str, str]) -> str:
        """Chess.com-only comparisons keep the short /vs/a/b URL; anything else uses a query."""
        if set(a) == set(b) == {"chess.com"}:
            return f"/vs/{a['chess.com']}/{b['chess.com']}"
        pairs = [(f"{side}_{QUERY_KEYS[p]}", ids[p]) for side, ids in (("a", a), ("b", b)) for p in PLATFORMS if p in ids]
        return f"/vs?{urlencode(pairs)}"

    def compare_form_fields(params: dict[str, str]) -> dict[str, str]:
        return {
            f"{side}_{key}": (params.get(f"{side}_{key}") or (params.get(side, "") if key == "cc" else "")).strip()[:30]
            for side in ("a", "b")
            for key in ("cc", "li", "fide")
        }

    def load_side(ids: dict[str, str]) -> Side:
        profiles, errors = lookup_all(ids)
        chesscom = None
        if any(p.platform == "chess.com" for p in profiles):
            chesscom = player_service.get_player(ids["chess.com"])  # cached by lookup_all
        return Side(ids, profiles, errors, chesscom)

    @app.get("/compare", response_class=HTMLResponse, response_model=None)
    def compare_form(request: Request) -> Response:
        params = dict(request.query_params)
        form = compare_form_fields(params)
        if not any(form.values()):
            return templates.TemplateResponse(request, "compare.html", {"form": form})
        a, b, error = compare_ids(params)
        if error:
            return templates.TemplateResponse(request, "compare.html", {"form": form, "error": error}, status_code=422)
        return RedirectResponse(vs_path(a, b), status_code=303)

    @app.get("/compare/{a}/{b}", response_model=None)
    async def old_compare_url(a: str, b: str) -> Response:
        valid(a, b)
        return RedirectResponse(f"/vs/{a.lower()}/{b.lower()}", status_code=301)

    def render_vs(request: Request, a_ids: dict[str, str], b_ids: dict[str, str]) -> Response:
        left, right = load_side(a_ids), load_side(b_ids)
        for side in (left, right):
            if not side.profiles:  # nothing found for this player at all
                exc = next(iter(side.errors.values()))
                if isinstance(exc, ChessComError):
                    return lookup_error(request, exc)
                status = 404 if isinstance(exc, PlatformNotFoundError) else 502
                return render_error(request, status, "No such player" if status == 404 else "Couldn't load that player", str(exc))
        groups = build_groups(left, right)
        path = vs_path(a_ids, b_ids)
        context = {
            "left": left,
            "right": right,
            "groups": groups,
            "score": tally([section for group in groups for section in group.sections]),
            "odds": odds_rows(left, right),
            "form": {f"{s}_{QUERY_KEYS[p]}": ids[p] for s, ids in (("a", a_ids), ("b", b_ids)) for p in ids},
            "image": path.replace("/vs/", "/og/vs/", 1) + ".png" if path.startswith("/vs/") else "/og/vs.png?" + path.split("?", 1)[1],
            "h2h": f"/vs/{a_ids['chess.com']}/{b_ids['chess.com']}/h2h" if "chess.com" in a_ids and "chess.com" in b_ids else None,
        }
        return templates.TemplateResponse(request, "compare.html", context)

    @app.get("/vs", response_class=HTMLResponse, response_model=None)
    def vs_any(request: Request) -> Response:
        a, b, error = compare_ids(dict(request.query_params))
        if error:
            form = compare_form_fields(dict(request.query_params))
            return templates.TemplateResponse(request, "compare.html", {"form": form, "error": error}, status_code=422)
        path = vs_path(a, b)
        if path != f"/vs?{request.url.query}":
            return RedirectResponse(path, status_code=308)
        return render_vs(request, a, b)

    @app.get("/vs/{a}/{b}", response_class=HTMLResponse, response_model=None)
    def vs(request: Request, a: str, b: str) -> Response:
        valid(a, b)
        if a.lower() == b.lower():
            return RedirectResponse(f"/player/{a.lower()}", status_code=303)
        if (a, b) != (a.lower(), b.lower()):
            return RedirectResponse(f"/vs/{a.lower()}/{b.lower()}", status_code=308)
        return render_vs(request, {"chess.com": a}, {"chess.com": b})

    @app.get("/vs/{a}/{b}/h2h", response_class=HTMLResponse, response_model=None)
    def vs_head_to_head(request: Request, a: str, b: str, attempt: int = 1) -> Response:
        valid(a, b)
        a, b = a.lower(), b.lower()
        load = lambda: {"h2h": player_service.get_head_to_head(a, b), "a": a, "b": b}
        return deferred(request, "_h2h.html", load, f"/vs/{a}/{b}/h2h", attempt)

    # Share images. Link previews (Discord, X, WhatsApp...) fetch these without running
    # JavaScript, so they're drawn on the server. If a site is slow or busy, the generic
    # image is served briefly instead of an error.
    @app.get("/og/default.png", response_model=None)
    async def og_default() -> Response:
        return png(default_image())

    def vs_image(a_ids: dict[str, str], b_ids: dict[str, str]) -> Response:
        key = f"vs:{vs_path(a_ids, b_ids)}"
        image = images.get(key)
        if image is None:
            left, right = load_side(a_ids), load_side(b_ids)
            if not (left.profiles and right.profiles):
                return png(default_image(), FALLBACK_IMAGE_TTL)
            image = cards.vs_card(left, right, odds_rows(left, right))
            images.set(key, image, IMAGE_TTL)
        return png(image)  # type: ignore[arg-type]

    @app.get("/og/vs/{a}/{b}.png", response_model=None)
    def og_vs(a: str, b: str) -> Response:
        valid(a, b)
        return vs_image({"chess.com": a.lower()}, {"chess.com": b.lower()})

    @app.get("/og/vs.png", response_model=None)
    def og_vs_any(request: Request) -> Response:
        a, b, error = compare_ids(dict(request.query_params))
        if error:
            return png(default_image(), FALLBACK_IMAGE_TTL)
        return vs_image(a, b)

    @app.get("/leaderboards", response_model=None)
    async def leaderboards_index() -> Response:
        return RedirectResponse(f"/leaderboards/{DEFAULTS['chess.com']}", status_code=307)

    def render_board(request: Request, platform: str, slug: str) -> Response:
        board = BOARDS_BY_PATH.get((platform, slug))
        if board is None:
            raise StarletteHTTPException(status_code=404)
        try:
            if platform == "chess.com":
                entries = [chesscom_entry(e) for e in player_service.get_leaderboards().get(board.key)]
            else:
                entries = player_service.get_top(platform, board.key)
        except ChessComError as exc:
            return lookup_error(request, exc)
        except PlatformError as exc:
            return render_error(request, 502, f"{PLATFORM_NAMES[platform]} didn't answer", str(exc))
        context = {
            "platforms": PLATFORM_NAMES,
            "boards": BOARD_PLATFORMS[platform],
            "board": board,
            "podium": entries[:3],
            "rest": entries[3:],
        }
        return templates.TemplateResponse(request, "leaderboards.html", context)

    @app.get("/leaderboards/{slug}", response_class=HTMLResponse, response_model=None)
    def leaderboard(request: Request, slug: str) -> Response:
        if slug in ("lichess", "fide"):
            return RedirectResponse(f"/leaderboards/{slug}/{DEFAULTS[slug]}", status_code=307)
        return render_board(request, "chess.com", slug)

    @app.get("/leaderboards/{platform}/{slug}", response_class=HTMLResponse, response_model=None)
    def platform_leaderboard(request: Request, platform: str, slug: str) -> Response:
        if platform not in ("lichess", "fide"):
            raise StarletteHTTPException(status_code=404)
        return render_board(request, platform, slug)

    @app.get("/streamers", response_class=HTMLResponse, response_model=None)
    def streamers(request: Request) -> Response:
        live, offline, missing = [], [], []
        try:
            everyone = player_service.get_streamers()
        except ChessComError as exc:
            chesscom_error, everyone = exc, []
            missing.append("Chess.com")
        # Official chess.com streamers first, then community streamers; otherwise chess.com's order.
        for streamer in sorted(everyone, key=lambda s: s.is_community):
            stream = live_from_chesscom(streamer)
            if stream:
                live.append(stream)
            else:
                offline.append(streamer)
        offline.sort(key=lambda s: s.username.lower())
        try:
            live += player_service.get_lichess_streamers()
        except PlatformError:
            missing.append("Lichess")
        if len(missing) == 2:
            return lookup_error(request, chesscom_error)
        # Someone listed on both sites shows up once: their chess.com entry.
        seen, unique = set(), []
        for stream in live:
            key = (stream.url or stream.stats_link).lower().removeprefix("https://").removeprefix("www.").rstrip("/")
            if key not in seen:
                seen.add(key)
                unique.append(stream)
        return templates.TemplateResponse(
            request, "streamers.html", {"live": unique, "offline": offline, "missing": missing}
        )

    def puzzles_unavailable(request: Request) -> Response:
        return render_error(
            request, 503, "Puzzles aren't set up yet.", "The puzzle collection is being prepared. Check back soon."
        )

    @app.get("/puzzle", response_model=None)
    async def old_puzzle_url() -> Response:
        return RedirectResponse("/puzzles", status_code=301)

    @app.get("/puzzles", response_model=None)
    def random_puzzle(request: Request, level: str = DEFAULT_LEVEL.slug) -> Response:
        chosen = LEVELS_BY_SLUG.get(level, DEFAULT_LEVEL)
        try:
            puzzle = puzzle_bank.random(chosen)
        except PuzzlesUnavailableError:
            return puzzles_unavailable(request)
        if puzzle is None:
            return puzzles_unavailable(request)
        response = RedirectResponse(f"/puzzles/{puzzle.id}?level={chosen.slug}", status_code=303)
        response.headers["Cache-Control"] = "no-store"  # every visit should get a new puzzle
        return response

    @app.get("/puzzles/{puzzle_id}", response_class=HTMLResponse, response_model=None)
    def puzzle_page(request: Request, puzzle_id: str, level: str = "") -> Response:
        if not ID_RE.fullmatch(puzzle_id):
            raise StarletteHTTPException(status_code=404)
        try:
            puzzle = puzzle_bank.get(puzzle_id)
        except PuzzlesUnavailableError:
            return puzzles_unavailable(request)
        if puzzle is None:
            raise StarletteHTTPException(status_code=404)
        # "Next puzzle" keeps the level the visitor picked; a shared link uses the puzzle's own.
        chosen = LEVELS_BY_SLUG.get(level, puzzle.level)
        context = {
            "puzzle": puzzle,
            "levels": LEVELS,
            "level": chosen,
            "board_data": {"fen": puzzle.fen, "moves": list(puzzle.moves), "solver": puzzle.solver},
        }
        return templates.TemplateResponse(request, "puzzle.html", context)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404:
            return render_error(
                request, 404, "That square doesn't exist.", "We couldn't find the page you were looking for."
            )
        return render_error(request, exc.status_code, "Something went wrong.", "Please try again in a moment.")

    return app


app = create_app()
