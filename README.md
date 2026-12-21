# pawnfetch

**Your whole chess life, in one place.** See your Chess.com, Lichess and FIDE ratings side by side
at **[pawnfetch.com](https://pawnfetch.com)**. Free, no sign-up.

## Features

- **Ratings:** Chess.com, Lichess and FIDE in one view, combined into a single pawnfetch rating
- **Compare:** any two players, even on different sites, with Elo win odds
- **Player pages:** ratings, win/loss records and favourite openings
- **Leaderboards:** top players on Chess.com, Lichess and FIDE
- **Puzzles:** 150,000 puzzles from the Lichess database, in three levels
- **Live streamers:** who's streaming chess right now

## Run it locally

Needs [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/thegreekgoat98/pawnfetch.git
cd pawnfetch
uv sync --all-groups
uv run uvicorn web.app.main:app --reload
```

Then open http://127.0.0.1:8000. To use the puzzles, build their database once (about 30 MB):

```bash
uv run --group web python -m web.app.puzzles import
```

Run the tests and linter with `uv run pytest` and `uv run ruff check .`

Built with Python, FastAPI, HTMX and Tailwind, and deployed with Docker on AWS.

## Disclaimer

pawnfetch is an independent project, not affiliated with Chess.com, Lichess or FIDE. Data comes from
the Chess.com and Lichess public APIs and FIDE's public rating pages. Puzzles are from the
[Lichess open database](https://database.lichess.org/#puzzles).

## License

MIT
