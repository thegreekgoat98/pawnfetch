from __future__ import annotations

from dataclasses import dataclass

from pawnfetch.chesscom.models import LeaderboardEntry


@dataclass(frozen=True)
class Board:
    slug: str  # used in our URL: /leaderboards/<slug>, or /leaderboards/<platform>/<slug>
    key: str  # the source's own name: chess.com category, Lichess perf type or FIDE list
    label: str
    chip: str  # Tailwind background class for the colour swatch
    score_label: str = "Rating"
    has_record: bool = True  # whether there are win/loss/draw counts
    platform: str = "chess.com"

    @property
    def path(self) -> str:
        if self.platform == "chess.com":
            return f"/leaderboards/{self.slug}"  # the original URLs, kept for old links
        return f"/leaderboards/{self.platform}/{self.slug}"


@dataclass
class Entry:
    """One row on any platform's leaderboard, in the shape the template draws."""

    rank: int
    name: str
    handle: str  # "@hikaru · US", or "NOR · born 1990" for FIDE
    score: int
    link: str  # where the name goes: a pawnfetch page
    title: str | None = None
    avatar: str | None = None
    rank_change: int = 0
    score_change: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0

    @property
    def win_pct(self) -> float:
        total = self.wins + self.draws + self.losses
        return self.wins / total * 100 if total else 0.0


def from_chesscom(e: LeaderboardEntry) -> Entry:
    return Entry(
        rank=e.rank,
        name=e.name or e.username,
        handle=f"@{e.username}" + (f" · {e.country_code}" if e.country_code else ""),
        score=e.score,
        link=f"/player/{e.username.lower()}",
        title=e.title,
        avatar=e.avatar,
        rank_change=e.rank_change,
        score_change=e.score_change,
        wins=e.wins,
        draws=e.draws,
        losses=e.losses,
    )


# Tactics, three-check and battle are left out: their "scores" aren't comparable ratings
# (the tactics board tops out at a capped 65,540).
CHESSCOM_BOARDS = (
    Board("rapid", "live_rapid", "Rapid", "bg-rapid"),
    Board("blitz", "live_blitz", "Blitz", "bg-blitz"),
    Board("bullet", "live_bullet", "Bullet", "bg-bullet"),
    Board("daily", "daily", "Daily", "bg-daily"),
    Board("blitz960", "live_blitz960", "Chess960", "bg-accent"),
    Board("daily960", "daily960", "Daily 960", "bg-accent"),
    Board("bughouse", "live_bughouse", "Bughouse", "bg-accent"),
    Board("puzzle-rush", "rush", "Puzzle Rush", "bg-accent", "Best score", has_record=False),
)
LICHESS_BOARDS = tuple(
    Board(slug, key, label, chip, has_record=False, platform="lichess")
    for slug, key, label, chip in (
        ("ultrabullet", "ultraBullet", "UltraBullet", "bg-bullet"),
        ("bullet", "bullet", "Bullet", "bg-bullet"),
        ("blitz", "blitz", "Blitz", "bg-blitz"),
        ("rapid", "rapid", "Rapid", "bg-rapid"),
        ("classical", "classical", "Classical", "bg-daily"),
        ("chess960", "chess960", "Chess960", "bg-accent"),
    )
)
FIDE_BOARDS = (
    Board("open", "open", "Open", "bg-bullet", "Standard", has_record=False, platform="fide"),
    Board("women", "women", "Women", "bg-loss", "Standard", has_record=False, platform="fide"),
)
PLATFORMS = {"chess.com": CHESSCOM_BOARDS, "lichess": LICHESS_BOARDS, "fide": FIDE_BOARDS}
PLATFORM_NAMES = {"chess.com": "Chess.com", "lichess": "Lichess", "fide": "FIDE"}
BOARDS_BY_PATH = {(b.platform, b.slug): b for boards in PLATFORMS.values() for b in boards}
DEFAULTS = {"chess.com": "blitz", "lichess": "blitz", "fide": "open"}
