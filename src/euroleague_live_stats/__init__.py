"""EuroLeague Media Game Center client."""
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

__version__ = "0.2.0"

BASE = "https://mediagamecenter.euroleague.net/api/"
TTL = 30
FINAL_TTL = 6 * 60 * 60
INTERVAL = 0.25
TIMEOUT = 7
DEFAULT_RETRY_AFTER = 30
MAX_RETRY_AFTER = 300

# _request_lock serialises network calls so they respect INTERVAL and the
# Retry-After pause. _cache_lock only guards the cache dictionaries and is
# never held during a network call, so cache hits are never delayed by a
# slow request. Each cache key has its own lock, so simultaneous calls for
# the same key share one request while other keys are not blocked.
_request_lock = threading.Lock()
_cache_lock = threading.Lock()
_cache = {}
_key_locks = {}
_next_request = 0.0
_blocked_until = 0.0

_QUARTERS = ("FirstQuarter", "SecondQuarter", "ThirdQuarter", "ForthQuarter", "ExtraTime")
_STAT_FIELDS = {
    "two_points_made": "FieldGoalsMade2", "two_points_attempted": "FieldGoalsAttempted2",
    "three_points_made": "FieldGoalsMade3", "three_points_attempted": "FieldGoalsAttempted3",
    "free_throws_made": "FreeThrowsMade", "free_throws_attempted": "FreeThrowsAttempted",
    "offensive_rebounds": "OffensiveRebounds", "defensive_rebounds": "DefensiveRebounds",
    "steals": "Steals", "turnovers": "Turnovers", "blocks": "BlocksFavour",
    "blocks_against": "BlocksAgainst", "personal_fouls": "FoulsCommited",
    "fouls_drawn": "FoulsReceived", "plus_minus": "Plusminus",
}


class SourceError(ConnectionError):
    """The EuroLeague data source is unavailable or returned invalid data."""


class GameNotFound(LookupError, ValueError):
    """No game with the requested code exists in the season.

    It also subclasses ValueError, which earlier versions raised in this case.
    """


def _retry_delay(header):
    if not header:
        return DEFAULT_RETRY_AFTER
    try:
        delay = int(header)
    except ValueError:
        try:
            delay = (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = DEFAULT_RETRY_AFTER
    return min(max(0, delay), MAX_RETRY_AFTER)


def _request(path, params):
    global _next_request, _blocked_until
    with _request_lock:
        now = time.monotonic()
        if now < _blocked_until:
            raise SourceError("The EuroLeague source is temporarily unavailable; "
                              f"try again in {int(_blocked_until - now) + 1} seconds.")
        time.sleep(max(0, _next_request - now))
        _next_request = time.monotonic() + INTERVAL
        request = Request(BASE + path + "?" + urlencode(params), headers={"Accept": "application/json"})
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code != 429 and exc.code < 500:
                # Client errors (e.g. 404 for an unknown game) concern only this request.
                raise SourceError(f"The EuroLeague source returned HTTP {exc.code}.") from exc
            delay = _retry_delay(exc.headers.get("Retry-After") if exc.headers else None)
            _blocked_until = time.monotonic() + delay
            raise SourceError(f"The EuroLeague source returned HTTP {exc.code}; "
                              f"try again in {delay:.0f} seconds.") from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise SourceError("The EuroLeague source could not be reached or returned invalid data.") from exc


def _cache_get(key):
    with _cache_lock:
        entry = _cache.get(key)
        if entry and entry[0] > time.monotonic():
            return True, entry[1]
    return False, None


def _cache_put(key, value, ttl):
    with _cache_lock:
        now = time.monotonic()
        for old in [k for k, (expires, _) in _cache.items() if expires <= now]:
            del _cache[old]
        _cache[key] = (now + ttl, value)
        for old in [k for k, lock in _key_locks.items() if k not in _cache and not lock.locked()]:
            del _key_locks[old]


def _cached(key, loader, ttl_for_value=None):
    hit, value = _cache_get(key)
    if hit:
        return deepcopy(value)
    with _cache_lock:
        key_lock = _key_locks.setdefault(key, threading.Lock())
    with key_lock:
        # Another thread may have loaded this key while we waited.
        hit, value = _cache_get(key)
        if not hit:
            value = loader()
            _cache_put(key, value, ttl_for_value(value) if ttl_for_value else TTL)
        return deepcopy(value)


def _number(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _club(side):
    club = (side or {}).get("club") or {}
    return {"id": club.get("code"), "name": club.get("name"), "code": club.get("tvCode") or club.get("code")}


def _parse_date(date):
    """Parse an ISO date; a value without a time zone is treated as UTC."""
    try:
        parsed = datetime.fromisoformat(date.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _seconds_until_start(date):
    start = _parse_date(date)
    return None if start is None else (start - datetime.now(timezone.utc)).total_seconds()


def _game(raw):
    date = raw.get("utcDate")
    start = _parse_date(date)
    scheduled = start is not None and start > datetime.now(timezone.utc)
    return {"game_code": _number(raw.get("gameCode")), "round": _number(raw.get("round")), "date": date,
            "home": _club(raw.get("local")), "away": _club(raw.get("road")),
            "state": "final" if raw.get("played") is True else "scheduled" if scheduled else "pending",
            "home_score": _number((raw.get("local") or {}).get("score")),
            "away_score": _number((raw.get("road") or {}).get("score"))}


def _games(season):
    def load():
        data = _request("games", {"seasonCode": season})
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise SourceError("The EuroLeague schedule data is invalid.")
        return [game for raw in data["data"] if (game := _game(raw))["game_code"] is not None]

    def games_ttl(games):
        starts = [_seconds_until_start(g["date"]) for g in games if g["state"] == "scheduled"]
        return min([TTL] + [max(0, seconds) for seconds in starts if seconds is not None])

    return _cached(("games", season), load, games_ttl)


def _validate(season, number, name):
    if not isinstance(season, str) or not re.fullmatch(r"E20\d{2}", season):
        raise ValueError("season must look like E2026.")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ValueError(f"{name} must be a positive integer.")


def _same_team(label, club):
    if label is None:
        return False
    label = str(label).strip().casefold()
    return bool(label) and any(label == str(club.get(k) or "").strip().casefold() for k in ("id", "code", "name"))


def _team_for(team_stats, player, index, game):
    """Find a player's team by its code or name, falling back to the box score order."""
    for label in (player.get("Team"), team_stats.get("Team")):
        for side in ("home", "away"):
            if _same_team(label, game[side]):
                return game[side]
    return game["home"] if index == 0 else game["away"]


def _pick(player, *keys):
    return next((player[k] for k in keys if player.get(k) is not None and str(player[k]).strip()), None)


def _parse_player(player, team):
    minutes = player.get("Minutes")
    did_play = not (isinstance(minutes, str) and minutes.strip().upper() == "DNP")
    jersey = player.get("Dorsal")
    return {"id": player.get("Player_ID"), "name": player["Player"], "team": team,
            "jersey_number": str(jersey) if jersey is not None else None,
            "is_starter": str(player.get("IsStarter")).strip().lower() in ("true", "1"),
            "did_play": did_play, "minutes": minutes if did_play else None,
            "points": _number(_pick(player, "Points", "PTS")),
            "rebounds": _number(_pick(player, "TotalRebounds", "TotalRebound", "Rebounds", "REB")),
            "assists": _number(_pick(player, "Assistances", "Assists", "AST")),
            "pir": _number(_pick(player, "Valuation", "PIR")),
            **{key: _number(player.get(source)) if did_play else None for key, source in _STAT_FIELDS.items()}}


def _mvp(players):
    eligible = [player for player in players if player["did_play"] and player["pir"] is not None]
    highest = max((player["pir"] for player in eligible), default=None)
    if highest is None:
        return None
    return {"pir": highest, "players": [{key: player[key] for key in ("id", "name", "team")}
                                        for player in eligible if player["pir"] == highest]}


def _game_state(game, data):
    header = data.get("header") or {}
    pbp = data.get("pbp") or {}
    if header.get("Live") in (True, 1, "true"):
        return "live"
    ended = any(play.get("PLAYTYPE") == "EG" for key in _QUARTERS for play in (pbp.get(key) or []))
    if ended or game["state"] == "final":
        return "final"
    raise SourceError("The EuroLeague game state cannot be determined yet.")


def get_games(season="E2026", round=1):
    """Return a list of games for a season and round."""
    _validate(season, round, "round")
    return [game for game in _games(season) if game["round"] == round]


def get_boxscore(game_code, season="E2026"):
    """Return a game's details and player statistics as a dictionary."""
    _validate(season, game_code, "game_code")

    def load():
        game = next((g for g in _games(season) if g["game_code"] == game_code), None)
        if game is None:
            raise GameNotFound(f"No game with code {game_code} in season {season}.")
        if game["state"] == "scheduled":
            game["home_score"] = game["away_score"] = None
            return {"game": game, "players": [], "mvp": None}
        data = _request("bundle", {"gamecode": game_code, "seasoncode": season})
        if not isinstance(data, dict) or data.get("stale") or not (data.get("header") or data.get("box")):
            raise SourceError("The EuroLeague game data is not available yet or is invalid.")
        game["state"] = _game_state(game, data)
        header = data.get("header") or {}
        for key, source in (("home_score", "ScoreA"), ("away_score", "ScoreB")):
            score = _number(header.get(source))
            if score is not None:
                game[key] = score
        players = [_parse_player(player, _team_for(team, player, index, game))
                   for index, team in enumerate((data.get("box") or {}).get("Stats") or [])
                   for player in (team.get("PlayersStats") or []) if player.get("Player")]
        return {"game": game, "players": players, "mvp": _mvp(players)}

    def boxscore_ttl(result):
        state = result["game"]["state"]
        if state == "final":
            return FINAL_TTL
        if state == "scheduled":
            seconds = _seconds_until_start(result["game"]["date"])
            return min(TTL, max(0, seconds)) if seconds is not None else 0
        return TTL

    return _cached(("bundle", season, game_code), load, boxscore_ttl)


__all__ = ["get_games", "get_boxscore", "SourceError", "GameNotFound", "__version__"]
