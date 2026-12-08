"""Chess quotes for the home page: widely attributed lines from players past and present, plus a
few community jokes credited as proverbs or folklore rather than to a made-up author."""

from __future__ import annotations

import random

QUOTES: tuple[tuple[str, str], ...] = (
    ("Tactics flow from a superior position.", "Bobby Fischer"),
    ("I don't believe in psychology. I believe in good moves.", "Bobby Fischer"),
    (
        (
            "You must take your opponent into a deep dark forest where 2+2=5, "
            "and the path leading out is only wide enough for one."
        ),
        "Mikhail Tal",
    ),
    (
        "In order to improve your game, you must study the endgame before everything else.",
        "José Raúl Capablanca",
    ),
    ("Help your pieces so they can help you.", "Paul Morphy"),
    ("The pawns are the soul of chess.", "François-André Danican Philidor"),
    ("When you see a good move, look for a better one.", "Emanuel Lasker"),
    ("The hardest game to win is a won game.", "Emanuel Lasker"),
    ("Every chess master was once a beginner.", "Irving Chernev"),
    (
        "The winner of the game is the player who makes the next-to-last mistake.",
        "Savielly Tartakower",
    ),
    ("Even a poor plan is better than no plan at all.", "Mikhail Chigorin"),
    ("Chess is everything: art, science and sport.", "Anatoly Karpov"),
    (
        (
            "Play the opening like a book, the middlegame like a magician, "
            "and the endgame like a machine."
        ),
        "Rudolf Spielmann",
    ),
    (
        (
            "Some people think that if their opponent plays a beautiful game, it's OK to lose. "
            "I don't. You have to be merciless."
        ),
        "Magnus Carlsen",
    ),
    ("Chess is a sea in which a gnat may drink and an elephant may bathe.", "Indian proverb"),
    # The lighter side: well-known one-liners, and community jokes labelled as such.
    ("No one ever won a game by resigning.", "Savielly Tartakower"),
    ("The blunders are all there on the board, waiting to be made.", "Savielly Tartakower"),
    ("It's always better to sacrifice your opponent's men.", "Savielly Tartakower"),
    ("All rook endings are drawn.", "Savielly Tartakower"),
    ("Chess is a fairy tale of 1001 blunders.", "Savielly Tartakower"),
    ("The passed pawn is a criminal, who should be kept under lock and key.", "Aron Nimzowitsch"),
    ("Even the laziest king flees wildly in the face of a double check.", "Aron Nimzowitsch"),
    ("Chess is mental torture.", "Garry Kasparov"),
    ("Without the element of enjoyment, it is not worth trying to excel at anything.", "Magnus Carlsen"),
    ("Nowadays, when you're not a grandmaster at 14, you can forget about it.", "Viswanathan Anand"),
    ("Never play f6!", "Ben Finegold"),
    ("One bad move nullifies forty good ones.", "I. A. Horowitz"),
    ("Patzer sees a check, patzer gives a check.", "Chess proverb"),
    ("A knight on the rim is dim.", "Chess proverb"),
    ("When in doubt, blame the mouse slip.", "Internet chess folklore"),
    ("Google en passant.", "Internet chess folklore"),
    ("Just one more game.", "Every chess player, 2 a.m."),
)


def random_quote() -> tuple[str, str]:
    return random.choice(QUOTES)
