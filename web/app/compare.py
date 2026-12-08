from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from web.app.filters import intcomma
from web.app.platforms import Combined, PlatformProfile, Rating, combine
from web.app.service import PlayerData

MODES = (("rapid", "Rapid"), ("blitz", "Blitz"), ("bullet", "Bullet"), ("daily", "Daily"))


@dataclass
class CompareRow:
    label: str
    left: str
    right: str
    winner: str | None  # "left", "right" or None


@dataclass
class CompareSection:
    key: str
    title: str
    rows: list[CompareRow]


def _row(
    label: str,
    left: float | None,
    right: float | None,
    fmt: Callable[[float], str] = intcomma,
    competitive: bool = True,
) -> CompareRow:
    winner = None
    if competitive and left is not None and right is not None and left != right:
        winner = "left" if left > right else "right"
    return CompareRow(
        label,
        "—" if left is None else fmt(left),
        "—" if right is None else fmt(right),
        winner,
    )


def _pct(value: float) -> str:
    return f"{value:.0f}%"


def build_sections(a: PlayerData, b: PlayerData) -> list[CompareSection]:
    sections: list[CompareSection] = []
    for key, title in MODES:
        sa, sb = getattr(a.stats, key), getattr(b.stats, key)
        if sa is None and sb is None:
            continue
        sections.append(
            CompareSection(
                key,
                title,
                [
                    _row("Rating", sa and sa.rating, sb and sb.rating),
                    _row("Peak", sa and sa.best_rating, sb and sb.best_rating),
                    _row(
                        "Win rate",
                        sa.win_pct if sa and sa.total else None,
                        sb.win_pct if sb and sb.total else None,
                        _pct,
                    ),
                    _row("Games", sa and sa.total, sb and sb.total, competitive=False),
                ],
            )
        )

    sections.append(
        CompareSection(
            "more",
            "More",
            [
                _row("FIDE", a.stats.fide, b.stats.fide),
                _row(
                    "Puzzle Rush",
                    a.stats.puzzle_rush and a.stats.puzzle_rush.score,
                    b.stats.puzzle_rush and b.stats.puzzle_rush.score,
                ),
                _row("Tactics peak", a.stats.tactics_highest, b.stats.tactics_highest),
                _row("Followers", a.profile.followers, b.profile.followers),
            ],
        )
    )
    return sections


def tally(sections: list[CompareSection]) -> tuple[int, int]:
    rows = [row for section in sections for row in section.rows]
    return (
        sum(row.winner == "left" for row in rows),
        sum(row.winner == "right" for row in rows),
    )


def elo_odds(rating: int, opponent: int) -> float:
    """The expected score (0-100) for `rating` against `opponent`, by the Elo formula."""
    return 100 / (1 + 10 ** ((opponent - rating) / 400))


# Ratings from these time controls get odds; daily/correspondence games are too different.
ODDS_LABELS = ("Bullet", "Blitz", "Rapid", "Classical", "Standard")
CHIPS = {"Bullet": "bullet", "Blitz": "blitz", "Rapid": "rapid", "Classical": "daily", "Standard": "daily", "Daily": "daily", "Correspondence": "daily"}
PLATFORM_NAMES = {"chess.com": "Chess.com", "lichess": "Lichess", "fide": "FIDE"}


@dataclass
class Side:
    """One player in a comparison: whichever of their accounts were given and found."""

    ids: dict[str, str]  # platform -> username or FIDE ID
    profiles: list[PlatformProfile]
    errors: dict[str, Exception]
    chesscom: PlayerData | None  # the full chess.com data, for the detailed rows

    def get(self, platform: str) -> PlatformProfile | None:
        return next((p for p in self.profiles if p.platform == platform), None)

    @property
    def combined(self) -> Combined | None:
        return combine(self.profiles)

    @property
    def name(self) -> str:
        """The FIDE name if linked (always a real name), else the first account's name."""
        return (self.get("fide") or self.profiles[0]).name

    @property
    def title(self) -> str | None:
        return next((p.title for p in self.profiles if p.title), None)

    @property
    def avatar(self) -> str | None:
        return self.chesscom.profile.avatar if self.chesscom else None

    @property
    def handle(self) -> str:
        platform, key = next(iter(self.ids.items()))
        return f"FIDE {key}" if platform == "fide" else f"@{key}"


@dataclass
class PlatformGroup:
    platform: str  # "chess.com", ...
    name: str  # "Chess.com", ...
    sections: list[CompareSection]


def _rating_text(rating: Rating | None) -> str:
    if rating is None:
        return "—"
    return f"{rating.value}?" if rating.provisional else str(rating.value)


def _ratings_section(platform: str, a: PlatformProfile | None, b: PlatformProfile | None) -> CompareSection:
    """One row per rating either player has on `platform`. Provisional ratings never win."""
    ra = {r.label: r for r in a.ratings} if a else {}
    rb = {r.label: r for r in b.ratings} if b else {}
    labels = [r.label for r in (a.ratings if a else [])] + [r.label for r in (b.ratings if b else []) if r.label not in ra]
    rows = []
    for label in labels:
        left, right = ra.get(label), rb.get(label)
        winner = None
        if left and right and not left.provisional and not right.provisional and left.value != right.value:
            winner = "left" if left.value > right.value else "right"
        rows.append(CompareRow(label, _rating_text(left), _rating_text(right), winner))
    return CompareSection(platform, "Ratings", rows)


def build_groups(a: Side, b: Side) -> list[PlatformGroup]:
    """The numbers, grouped by platform, for every platform either player has."""
    groups = []
    for platform, name in PLATFORM_NAMES.items():
        pa, pb = a.get(platform), b.get(platform)
        if not (pa or pb):
            continue
        if platform == "chess.com" and a.chesscom and b.chesscom:
            sections = build_sections(a.chesscom, b.chesscom)  # peaks, win rates, games and more
        else:
            sections = [_ratings_section(platform, pa, pb)]
        groups.append(PlatformGroup(platform, name, sections))
    return groups


@dataclass
class Odds:
    key: str  # colour chip: "rapid", "blitz", ...
    title: str  # "FIDE Blitz"
    left: int
    right: int
    left_pct: float


def odds_rows(a: Side, b: Side) -> list[Odds]:
    """Elo odds wherever both players have a reliable rating on the same platform and time
    control. Ratings from different platforms aren't on the same scale, so they're never mixed."""
    rows = []
    for platform, name in PLATFORM_NAMES.items():
        pa, pb = a.get(platform), b.get(platform)
        if not (pa and pb):
            continue
        theirs = {r.label: r for r in pb.ratings}
        for mine in pa.ratings:
            other = theirs.get(mine.label)
            if mine.label in ODDS_LABELS and other and not (mine.provisional or other.provisional):
                rows.append(Odds(CHIPS[mine.label], f"{name} {mine.label}", mine.value, other.value, elo_odds(mine.value, other.value)))
    return rows
