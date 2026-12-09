"""Ratings from several platforms in one shape, plus the combined pawnfetch rating.

Chess.com comes from the existing client. Lichess has an official JSON API (no key). FIDE has no
API, so its public profile page is read; if FIDE changes that page, only the FIDE card breaks.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

import httpx

from pawnfetch.chesscom.client import USER_AGENT
from pawnfetch.chesscom.models import PlayerProfile, PlayerStats, Streamer
from web.app.leaderboards import Entry

LICHESS_URL = "https://lichess.org/api/user/{name}"
LICHESS_TOP_URL = "https://lichess.org/api/player/top/{count}/{perf}"
LICHESS_STREAMERS_URL = "https://lichess.org/api/streamer/live"
FIDE_URL = "https://ratings.fide.com/profile/{id}"
FIDE_TOP_URL = "https://ratings.fide.com/a_top.php?list={kind}"
FIDE_TOP_ROW_RE = re.compile(
    r'rank_span">(\d+)</span>[\s\S]*?href=/profile/(\d+)>([^<]+)</a>[\s\S]*?</td>[\s\S]*?([A-Z]{3})\s*</td>'
    r'[\s\S]*?rating_column>(\d+)</td>[\s\S]*?bday_column>(\d*)</td>'
)
LICHESS_RE = re.compile(r"[A-Za-z0-9_-]{2,30}")
FIDE_ID_RE = re.compile(r"\d{4,10}")
TIMEOUT = 8.0

# Lichess game types shown, in order, and the ones that count towards the combined rating.
LICHESS_PERFS = (("bullet", "Bullet"), ("blitz", "Blitz"), ("rapid", "Rapid"), ("classical", "Classical"), ("correspondence", "Correspondence"))
FIDE_FORMATS = (("standart", "Standard"), ("rapid", "Rapid"), ("blitz", "Blitz"))  # "standart" is FIDE's spelling
HEADLINE = {"Rapid", "Blitz", "Classical", "Standard"}

FIDE_RATING_RE = re.compile(r'profile-(standart|rapid|blitz) profile-game[\s\S]{0,300}?<p>([^<]*)</p>')
FIDE_TITLE_RE = re.compile(r"<title>\s*(.*?)\s*FIDE Profile\s*</title>", re.DOTALL)
FIDE_FIELD_RE = {
    "federation": re.compile(r'profile-info-country[^>]*>\s*(?:<img[^>]*>)?\s*([^<]+?)\s*</div>'),
    "born": re.compile(r'profile-info-byear[^>]*>\s*(\d{4})'),
    "title": re.compile(r'profile-info-title[^>]*>\s*<p>\s*([^<]+?)\s*</p>'),
}
FIDE_TITLES = {
    "Grandmaster": "GM",
    "International Master": "IM",
    "FIDE Master": "FM",
    "Candidate Master": "CM",
    "Woman Grandmaster": "WGM",
    "Woman International Master": "WIM",
    "Woman FIDE Master": "WFM",
    "Woman Candidate Master": "WCM",
}


class PlatformError(Exception):
    """A platform couldn't be read (down, slow, or its page changed)."""


class PlatformNotFoundError(PlatformError):
    pass


@dataclass
class Rating:
    label: str  # "Rapid", "Standard", ...
    value: int
    games: int | None = None
    provisional: bool = False  # Lichess: too few games for a reliable rating


@dataclass
class PlatformProfile:
    platform: str  # "chess.com", "lichess" or "fide"
    key: str  # username or FIDE ID
    name: str
    url: str
    ratings: list[Rating]
    title: str | None = None
    details: list[str] = field(default_factory=list)  # "Norway", "Born 1990", ...

    @property
    def best(self) -> Rating | None:
        """The highest reliable rapid/blitz/classical/standard rating: what the combined uses."""
        counted = [r for r in self.ratings if r.label in HEADLINE and not r.provisional]
        return max(counted, key=lambda r: r.value, default=None)


@dataclass
class LiveStream:
    """Someone streaming chess right now, from Chess.com's or Lichess's streamer list."""

    name: str
    source: str  # "Chess.com" or "Lichess"
    service: str  # "twitch", "youtube", ...
    url: str | None  # where to watch
    stats_link: str  # their page on pawnfetch
    avatar: str | None = None
    title: str | None = None  # the stream's title (Lichess shares it)
    community: bool = False  # Chess.com community streamer rather than an official one


def live_from_chesscom(streamer: Streamer) -> LiveStream | None:
    platform = streamer.live_platform
    if platform is None:
        return None
    return LiveStream(
        name=streamer.username,
        source="Chess.com",
        service=platform.kind,
        url=platform.stream_url,
        stats_link=f"/player/{streamer.username.lower()}",
        avatar=streamer.avatar,
        community=streamer.is_community,
    )


def parse_lichess_streamers(data: list) -> list[LiveStream]:
    streams = []
    for user in data:
        stream, profile = user.get("stream") or {}, user.get("streamer") or {}
        service = stream.get("service") or "other"
        streams.append(
            LiveStream(
                name=user["name"],
                source="Lichess",
                service=service,
                url=profile.get(service),  # the profile has a "twitch"/"youtube" link per service
                stats_link=f"/ratings?li={user['id']}",
                avatar=profile.get("image"),
                title=stream.get("status") or None,
            )
        )
    return streams


def from_chesscom(profile: PlayerProfile, stats: PlayerStats) -> PlatformProfile:
    ratings = []
    for key, label in (("bullet", "Bullet"), ("blitz", "Blitz"), ("rapid", "Rapid"), ("daily", "Daily")):
        mode = getattr(stats, key)
        if mode and mode.rating:
            ratings.append(Rating(label, mode.rating, mode.total))
    return PlatformProfile(
        platform="chess.com",
        key=profile.username.lower(),
        name=profile.name or profile.username,
        url=profile.url,
        ratings=ratings,
        title=profile.title,
        details=[profile.country_code] if profile.country_code else [],
    )


def parse_lichess(data: dict) -> PlatformProfile:
    if data.get("disabled") or "username" not in data:
        raise PlatformNotFoundError("This Lichess account is closed.")
    perfs = data.get("perfs") or {}
    ratings = [
        Rating(label, perfs[key]["rating"], perfs[key].get("games"), bool(perfs[key].get("prov")))
        for key, label in LICHESS_PERFS
        if key in perfs and perfs[key].get("games")
    ]
    profile = data.get("profile") or {}
    real_name = profile.get("realName") or " ".join(
        part for part in (profile.get("firstName"), profile.get("lastName")) if part
    )
    details = []
    if data.get("tosViolation"):
        details.append("Marked for a terms-of-service violation")
    return PlatformProfile(
        platform="lichess",
        key=data["username"].lower(),
        name=real_name or data["username"],
        url=data.get("url") or f"https://lichess.org/@/{data['username']}",
        ratings=ratings,
        title=data.get("title"),
        details=details,
    )


def parse_fide(fide_id: str, page: str) -> PlatformProfile:
    found = dict(FIDE_RATING_RE.findall(page))
    if not found:
        raise PlatformNotFoundError(f"No FIDE player with ID {fide_id}.")
    ratings = []
    for key, label in FIDE_FORMATS:
        value = found.get(key, "").strip()
        if value.isdigit() and int(value) > 0:
            ratings.append(Rating(label, int(value)))
    name_match = FIDE_TITLE_RE.search(page)
    name = html.unescape(name_match.group(1)) if name_match else f"FIDE {fide_id}"
    if ", " in name:  # "Carlsen, Magnus" -> "Magnus Carlsen"
        last, first = name.split(", ", 1)
        name = f"{first} {last}"
    fields = {key: html.unescape(m.group(1)).strip() for key, rx in FIDE_FIELD_RE.items() if (m := rx.search(page))}
    details = [fields["federation"]] if fields.get("federation") else []
    if fields.get("born"):
        details.append(f"Born {fields['born']}")
    return PlatformProfile(
        platform="fide",
        key=fide_id,
        name=name,
        url=FIDE_URL.format(id=fide_id),
        ratings=ratings,
        title=FIDE_TITLES.get(fields.get("title", "")),
        details=details,
    )


def parse_lichess_top(perf: str, data: dict) -> list[Entry]:
    return [
        Entry(
            rank=rank,
            name=user["username"],
            handle=f"@{user['username']}",
            score=user["perfs"][perf]["rating"],
            link=f"/ratings?li={user['username'].lower()}",
            title=user.get("title"),
            score_change=user["perfs"][perf].get("progress", 0),
        )
        for rank, user in enumerate(data["users"], start=1)
    ]


def parse_fide_top(page: str) -> list[Entry]:
    """Rows of FIDE's top-100 table: rank, profile link and name, federation, rating, birth year."""
    entries = []
    for row in FIDE_TOP_ROW_RE.finditer(page):
        rank, fide_id, name, federation, rating, born = row.groups()
        name = html.unescape(name).strip()
        if ", " in name:
            last, first = name.split(", ", 1)
            name = f"{first} {last}"
        handle = federation + (f" · born {born}" if born else "")
        entries.append(Entry(int(rank), name, handle, int(rating), f"/ratings?fide={fide_id}"))
    return entries


class PlatformClient:
    """Fetches Lichess and FIDE. One shared HTTP client; the caller caches the results."""

    def __init__(self, timeout: float = TIMEOUT):
        self._http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)

    def lichess_top(self, perf: str, count: int = 50) -> list[Entry]:
        response = self._get(LICHESS_TOP_URL.format(count=count, perf=perf), "Lichess")
        self._check(response, "Lichess")
        try:
            return parse_lichess_top(perf, response.json())
        except (KeyError, TypeError, ValueError) as exc:
            raise PlatformError("Lichess returned an unexpected leaderboard.") from exc

    def lichess_streamers(self) -> list[LiveStream]:
        response = self._get(LICHESS_STREAMERS_URL, "Lichess")
        self._check(response, "Lichess")
        try:
            return parse_lichess_streamers(response.json())
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise PlatformError("Lichess returned an unexpected streamer list.") from exc

    def fide_top(self, kind: str) -> list[Entry]:
        response = self._get(FIDE_TOP_URL.format(kind=kind), "FIDE")
        self._check(response, "FIDE")
        entries = parse_fide_top(response.text)
        if not entries:
            raise PlatformError("FIDE's top list couldn't be read.")
        return entries

    def lichess(self, username: str) -> PlatformProfile:
        response = self._get(LICHESS_URL.format(name=username), "Lichess")
        if response.status_code == 404:
            raise PlatformNotFoundError(f"No Lichess player named '{username}'.")
        self._check(response, "Lichess")
        try:
            return parse_lichess(response.json())
        except (KeyError, TypeError, ValueError) as exc:
            raise PlatformError("Lichess returned unexpected data.") from exc

    def fide(self, fide_id: str) -> PlatformProfile:
        response = self._get(FIDE_URL.format(id=fide_id), "FIDE")
        self._check(response, "FIDE")
        return parse_fide(fide_id, response.text)

    def _get(self, url: str, source: str) -> httpx.Response:
        try:
            return self._http.get(url)
        except httpx.HTTPError as exc:
            raise PlatformError(f"Couldn't reach {source}.") from exc

    @staticmethod
    def _check(response: httpx.Response, source: str) -> None:
        if response.status_code == 429:
            raise PlatformError(f"{source} is rate-limiting us. Try again in a minute.")
        if response.status_code >= 400:
            raise PlatformError(f"{source} answered with an error ({response.status_code}).")

    def close(self) -> None:
        self._http.close()


@dataclass
class Combined:
    value: int
    parts: list[tuple[str, Rating]]  # (platform, its best rating) that went into the average


def combine(profiles: list[PlatformProfile]) -> Combined | None:
    """The average of each platform's best reliable rapid/blitz/classical/standard rating."""
    parts = [(p.platform, p.best) for p in profiles if p.best]
    if not parts:
        return None
    return Combined(round(sum(r.value for _, r in parts) / len(parts)), parts)  # type: ignore[union-attr]
