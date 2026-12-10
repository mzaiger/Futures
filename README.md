# Futures Board

A static board of the biggest **futures** (prediction-market events) on **Kalshi** and **Polymarket**, in the same style as the Stock & Crypto Board. A Google Apps Script timer triggers a GitHub Actions workflow every 15 minutes, around the clock. The workflow reads both platforms, rebuilds `data/board.json` and commits it. The page (`index.html`) and Trendslope read that file.

**No API keys.** Polymarket's Gamma API (events and markets) and CLOB API (price history) and Kalshi's market-data API are all public.

## What a tile shows

| Part | What it is |
|---|---|
| **Graph** (where the image would be) | How the **chance (%)** of the first two bets has moved, for up to 30 days (a young future only goes back to the day it opened). If there is no graph yet, the tile shows the event photo (Polymarket) or the platform's logo. |
| **Title** | The future (one event). Tap it to open it on Kalshi or Polymarket. |
| **Bets** | The 4 bets with the highest chance, each with its **chance in percent** (63% = the market gives it a 63% chance). The shaded bar behind a row is that chance. "top 4 of 14 bets" says how many there are. A bet's chance is the market's last trade, or the middle of its bid and ask when nothing has traded yet. |
| **All time** | Total volume since the future opened, with its rank on that platform (`50+` = not in the top 50). |
| **24 hours** | Volume in the last 24 hours, with its rank on that platform. |
| **Due** | When trading closes (with how far away that is; blue when it is within a week). |
| **Open:** | The day the future opened, and how long ago that was. |
| **View on Kalshi / Polymarket** | Link, with the site's favicon. |

Polymarket volume is in **US dollars**. Kalshi counts **contracts**, each of which pays $1 if it wins, so the two numbers are not directly comparable (that is why Kalshi's has no `$`).

## The page

- **Tabs:** Kalshi and Polymarket. Pick one; the page remembers which.
- **Sort:** **Volume** (all time), **24h Volume**, or **Newest** (the day each opened). Volume and 24h Volume show that platform's top 50 by that number; Newest shows every future of that platform on the board. The number on each tab is how many it is showing.
- **Favorites:** the star on a tile; the Favorites button shows the stars of the platform you are on. Stars are stored in the browser (`futures_favs`); Trendslope uses the same list. A favorite that has left the board shows greyed out.
- It re-reads `data/board.json` every 5 minutes, or when you press Refresh.

## How the futures are picked

Each platform's list is its **top 50 by total volume plus its top 50 by volume in the last 24 hours**. The two overlap, so there are between 50 and 100 futures per platform on the board. Every future carries its rank on each list (`rv`, `r24`); a rank is left out when the future is not in that top 50.

- **Sports games are left out** (the Sports site has them): single games, their spreads, totals and player props, fights, tennis matches. The rest of each platform moves up, so each top 50 is still full. **Sports futures stay** (Super Bowl winner, NBA champion, MVP, a golf tournament, a team's season wins). To keep them, set `EXCLUDE_GAMES` to `0` in the workflow.
  - Polymarket: an event counts as a game when it has a game id, its markets carry a sports market type or a game start time, it has Polymarket's own "Games" tag, or it is sports-tagged and its title is a match-up ("A vs. B") or its address ends in the game date.
  - Kalshi: an event counts as a game when it is sports and its series ends in GAME, MATCH, FIGHT, SPREAD, TOTAL, MENTION or PROP, its ticker has a game date and teams (`KXNFLGAME-25DEC08DALPHI`), or its title is a match-up ("Dallas at Philadelphia").
  - Kalshi's combo (multivariate) events are always left out.
- **Polymarket** can sort for itself, so it is read twice (by volume, by 24-hour volume), 100 events per page, until there are enough events that are not games. **Kalshi** cannot sort, so every open event is read (about 20 to 30 pages) and ranked here.
- If one platform does not answer, its last good list stays on the board and the page says so.

## The graph

The price history of the first two bets of every future (`CHART_BETS`) is read once an hour: Polymarket's CLOB `prices-history`, Kalshi's hourly candlesticks. Between those runs the graph uses the saved history plus the live chance, and nothing is written, so the repo is not changed by a big file every 15 minutes. If a history call fails, the live chance of each hourly run is added to what was saved, so a graph still builds up by itself. The saved history is `state/history.json`.

## Files

```
index.html              the page (all CSS and JS inside)
futures.py              reads both platforms, ranks, builds data/board.json
requirements.txt        requests, curl_cffi
data/board.json         the board (written by the workflow)
state/history.json      saved price histories for the graphs (written hourly)
apps-scripts/Code.gs     the Google Apps Script timer
.github/workflows/futures.yml   the workflow
```

## First run

1. Create a GitHub repo named **Futures** and upload these files.
2. **Settings > Pages**: deploy from the `main` branch, root folder.
3. **Settings > Actions > General > Workflow permissions**: Read and write.
4. **Actions > Update futures > Run workflow**. The first run writes `data/board.json` and `state/history.json`. Open the log: you should see lines like `polymarket: 246 events read, 96 usable, 130 sports games left out` and `kalshi: ... usable ...`, then `Wrote board.json: ...`.
5. Open `https://marcitech.is-a.dev/Futures/`.
6. Set up the timer (next section).

To try things on your own computer: `pip install -r requirements.txt`, then `python futures.py check` (calls both APIs and prints what came back, writes nothing), `python futures.py run` (writes the files), or `python futures.py demo` (writes **made-up** data so you can look at the page; run `python -m http.server` and open http://localhost:8000; delete `data/board.json` or run the workflow before the real site goes live).

## Timing (Google Apps Script)

GitHub's own cron is not reliable, so a Google Apps Script sends the workflow a `repository_dispatch` event every 15 minutes (the same pattern as the Stock & Crypto Board). Kalshi and Polymarket never close, so it sends on every tick.

1. Go to [script.google.com](https://script.google.com). Use your existing project or create one, and add the contents of `apps-scripts/Code.gs`.
2. **Project Settings > Script properties**: add `GITHUB_TOKEN` (the same token your other boards use). If it is a fine-grained token, give it access to the **Futures** repo (Contents: read and write). A classic token needs the `repo` scope.
3. **Triggers > Add trigger**: function `triggerFutures`, event source **Time-driven**, **Minutes timer**, **Every 15 minutes**.
4. Run `testFutures` once by hand. The log says `Futures workflow dispatched.` (HTTP 204); 401 or 403 means the token, 404 means the repo name or the token's access.

The interval is also written in the workflow (`INTERVAL_MIN`, only shown on the page); keep it equal to the trigger.

## Settings

Set in the workflow file (`env:`), or as environment variables when running locally.

| Name | Default | What it does |
|---|---|---|
| `TOP_N` | 50 | The top N by volume and the top N by 24-hour volume are kept, per platform |
| `EXCLUDE_GAMES` | 1 | 1 leaves out sports games, 0 keeps them |
| `CHART_BETS` | 2 | Bets drawn as lines on each graph (0 = no graphs and no history calls) |
| `CHART_DAYS` | 30 | How far back the graph reaches |
| `HIST_REFRESH_MIN` | 60 | How often all price histories are re-read and `state/history.json` saved |
| `INTERVAL_MIN` | 15 | Shown on the page; keep equal to the Apps Script trigger |
| `KALSHI_BASE` | (none) | Use another Kalshi API host first. Two are tried by default (`api.elections.kalshi.com` and `external-api.kalshi.com`, both in Kalshi's docs) |
| `KS_MAX_PAGES`, `KS_BUDGET_SEC` | 80, 300 | Limits for reading Kalshi's events (pages, seconds) |

## If something looks wrong

- Run **`python futures.py check`**. It prints, per platform, how many futures it found, the first few with their bets, chances, volumes and dates, and whether a price history came back.
- `0 usable` or `FAILED` for a platform: the line above it shows the HTTP answer. The platforms' public endpoints and field names are described in their docs ([Polymarket](https://docs.polymarket.com/), [Kalshi](https://docs.kalshi.com/)); `futures.py` reads both the old and the newer Kalshi price fields.
- A graph is missing on every tile: the history calls are failing (the log says `history calls ok 0 / failed N`). The tiles show the event photo or logo, and the graph fills in from the live chances over the following hours.
- A sports game got through, or a sports future was dropped: the rules are `pm_is_game` and `ks_is_game` in `futures.py` (a few lines each).
- Each run changes `data/board.json` (about 100 to 200 KB); `state/history.json` changes about once an hour.

## Notes

- A future is one event. Kalshi and Polymarket both group several bets under one event (the candidates in an election, the ranges of a number); an event with a single yes/no question shows Yes and No.
- Information only, not betting or financial advice. Not affiliated with Polymarket or Kalshi.
