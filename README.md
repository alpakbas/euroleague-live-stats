# EuroLeague Live Stats

A standalone Python package for retrieving schedules, game scores, and player statistics from the EuroLeague Media Game Center. The package provides read-only access and requires Python 3.9 or later.

## Installation

From the project directory, run:

```sh
python -m pip install .
```

## Usage

Get the games in a season and round:

```python
from euroleague_live_stats import get_games

games = get_games(season="E2026", round=1)
for game in games:
    print(game["game_code"], game["home"]["name"], game["away"]["name"])
```

Get a game's score and player statistics:

```python
from euroleague_live_stats import get_boxscore

boxscore = get_boxscore(game_code=8, season="E2026")
game = boxscore["game"]
print(game["home"]["name"], game["home_score"], "-", game["away_score"], game["away"]["name"])
for player in boxscore["players"]:
    if "shorts" in player["name"].casefold():
        print(player["name"], player["points"], "points,", player["pir"], "PIR")
```

Expected output:

```text
Besiktas Fuzul Istanbul 94 - 96 Valencia Basket
SHORTS, TJ 26 points, 20 PIR
```

This completed-game example was verified against the EuroLeague Media Game Center. Live-game behavior is covered by automated tests.

Get player statistics and the PIR leader from the same box score:

```python
from euroleague_live_stats import get_boxscore

result = get_boxscore(game_code=150, season="E2026")
for player in result["players"]:
    print(player["name"], player["jersey_number"], player["is_starter"],
          player["did_play"], player["two_points_made"],
          player["two_points_attempted"], player["plus_minus"], player["pir"])
    # The player dictionary also contains the other statistics listed below.
mvp = result["mvp"]
if mvp is not None:
    print("Highest PIR:", mvp["pir"])
    for leader in mvp["players"]:
        print(leader["id"], leader["name"], leader["team"])
else:
    print("No eligible PIR leader yet")
```

Each player includes `id`, `name`, `team`, `jersey_number` (text or `None`), `is_starter` (boolean), `did_play`, `minutes`, `points`, `rebounds`, `assists`, and `pir`. Additional numeric fields are `two_points_made`, `two_points_attempted`, `three_points_made`, `three_points_attempted`, `free_throws_made`, `free_throws_attempted`, `offensive_rebounds`, `defensive_rebounds`, `steals`, `turnovers`, `blocks`, `blocks_against`, `personal_fouls`, `fouls_drawn`, and `plus_minus`. Missing numeric values are `None`; zero and negative values are preserved. Each player is matched to the home or away team by the team code or name in the box score; if those are missing, the order of the teams in the box score is used. Players with `Minutes` marked `DNP` have `did_play=False`, `minutes=None`, and `None` for the additional numeric fields.

`mvp` is either `None` or a dictionary such as `{"pir": 28, "players": [{"id": "...", "name": "FOURNIER, EVAN", "team": {...}}]}`. It contains every player tied for the highest PIR across both teams, excluding DNP players and players without PIR. It is `None` before the game or when no player is eligible. In live games it reflects the leader whenever the box score refreshes; after the game it reflects the final result.

## Errors

- `SourceError` (a `ConnectionError`): the EuroLeague source could not be reached, returned an HTTP error, or returned invalid data.
- `GameNotFound` (a `LookupError` and `ValueError`): `get_boxscore()` was given a game code that does not exist in the season.
- `ValueError`: `season` is not in the `E2026` format, or `round` / `game_code` is not a positive integer.

`get_boxscore()` requires `game_code`; `season` defaults to `E2026`.

## Game states and caching

`get_boxscore()` returns `scheduled`, `live`, or `final` as the game state. A scheduled game has `None` scores and an empty player list. If the state cannot be determined, the package raises `SourceError`. Schedule entries from `get_games()` can also have a `pending` state when a game has started but is not marked as played.

Only HTTP 429 and 5xx responses pause further requests, for the `Retry-After` time (at most 5 minutes, 30 seconds if not given); other HTTP errors raise `SourceError` for that request only. Data is cached in process memory and the cache is safe to use from several threads: simultaneous calls for the same data share one request, and cached data is returned without waiting for requests for other data. Expired entries are removed automatically. Live box scores and schedules are cached for up to 30 seconds; completed box scores are cached for 6 hours. A scheduled game's box score and the schedule expire at its start time if that is sooner than 30 seconds.

## Tests

The package uses a `src/` layout, so install it in editable mode before running the tests. From the project directory, run:

```sh
python -m pip install -e .
python -m unittest discover -s tests
```
