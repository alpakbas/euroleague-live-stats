"""EuroLeague Media Game Center client."""
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = "https://mediagamecenter.euroleague.net/api/"
TTL = 30
INTERVAL = 0.25
MAX_RETRY_AFTER = 300
_lock = threading.RLock()
_cache = {}
_next_request = 0.0
_blocked_until = 0.0


class SourceError(ConnectionError):
    """The EuroLeague data source is unavailable or returned invalid data."""


def _request(path, params):
    global _next_request, _blocked_until
    with _lock:
        now = time.monotonic()
        if now < _blocked_until:
            raise SourceError(f"EuroLeague kaynağı geçici olarak kullanılamıyor; {int(_blocked_until - now) + 1} saniye sonra tekrar deneyin.")
        time.sleep(max(0, _next_request - now))
        _next_request = time.monotonic() + INTERVAL
        request = Request(BASE + path + "?" + urlencode(params), headers={"Accept": "application/json"})
        try:
            with urlopen(request, timeout=7) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code != 429 and exc.code < 500:
                # Client errors (e.g. 404 for an unknown game) concern only this request.
                raise SourceError(f"EuroLeague kaynağı HTTP {exc.code} döndürdü.") from exc
            retry = (exc.headers.get("Retry-After") if exc.headers else None) or "30"
            try:
                delay = max(0, int(retry))
            except ValueError:
                try:
                    delay = max(0, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds())
                except (ValueError, TypeError, OverflowError):
                    delay = 30
            delay = min(delay, MAX_RETRY_AFTER)
            _blocked_until = time.monotonic() + delay
            raise SourceError(f"EuroLeague kaynağı HTTP {exc.code} döndürdü; {delay:.0f} saniye sonra tekrar deneyin.") from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise SourceError("EuroLeague kaynağına ulaşılamadı veya geçersiz veri döndü.") from exc


def _cached(key, loader, ttl_for_value=None):
    # Lock also coalesces simultaneous calls, and prevents duplicate source requests.
    with _lock:
        entry = _cache.get(key)
        if entry and entry[0] > time.monotonic():
            return deepcopy(entry[1])
        value = loader()
        _cache[key] = (time.monotonic() + (ttl_for_value(value) if ttl_for_value else TTL), value)
        return deepcopy(value)


def _number(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
        if not __import__("math").isfinite(number):
            return None
        return int(number) if number.is_integer() else number
    except (ValueError, TypeError, OverflowError):
        return None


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
            "home_score": _number((raw.get("local") or {}).get("score")), "away_score": _number((raw.get("road") or {}).get("score"))}


def _games(season):
    def load():
        data = _request("games", {"seasonCode": season})
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise SourceError("EuroLeague fikstür verisi geçersiz.")
        return [game for raw in data["data"] if (game := _game(raw))["game_code"] is not None]
    def games_ttl(games):
        starts = [_seconds_until_start(g["date"]) for g in games if g["state"] == "scheduled"]
        return min([TTL] + [max(0, seconds) for seconds in starts if seconds is not None])
    return _cached(("games", season), load, games_ttl)


def _validate(season, number, name):
    if not isinstance(season, str) or not re.fullmatch(r"E20\d{2}", season):
        raise ValueError("season E2026 biçiminde olmalıdır.")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ValueError(f"{name} pozitif bir tam sayı olmalıdır.")


def get_games(season="E2026", round=1):
    """Return a list of games for a season and round."""
    _validate(season, round, "round")
    return [game for game in _games(season) if game["round"] == round]


def get_boxscore(game_code=8, season="E2026"):
    """Return a game's details and player statistics as a dictionary."""
    _validate(season, game_code, "game_code")
    def load():
        game = next((g for g in _games(season) if g["game_code"] == game_code), None)
        if game is None:
            raise ValueError(f"{season} sezonunda {game_code} kodlu maç bulunamadı.")
        if game["state"] == "scheduled":
            game["home_score"] = game["away_score"] = None
            return {"game": game, "players": [], "mvp": None}
        data = _request("bundle", {"gamecode": game_code, "seasoncode": season})
        if not isinstance(data, dict) or data.get("stale") or not (data.get("header") or data.get("box")):
            raise SourceError("EuroLeague maç verisi henüz mevcut değil veya geçersiz.")
        header = data.get("header") or {}
        pbp = data.get("pbp") or {}
        ended = any(p.get("PLAYTYPE") == "EG" for key in ("FirstQuarter", "SecondQuarter", "ThirdQuarter", "ForthQuarter", "ExtraTime") for p in (pbp.get(key) or []))
        if header.get("Live") in (True, 1, "true"):
            game["state"] = "live"
        elif ended or game["state"] == "final":
            game["state"] = "final"
        else:
            raise SourceError("EuroLeague maç durumu henüz belirlenemiyor.")
        for key, source in (("home_score", "ScoreA"), ("away_score", "ScoreB")):
            score = _number(header.get(source))
            if score is not None:
                game[key] = score
        players = []
        for index, team in enumerate((data.get("box") or {}).get("Stats") or []):
            for player in team.get("PlayersStats") or []:
                if not player.get("Player"):
                    continue
                def pick(*keys):
                    return next((player[k] for k in keys if player.get(k) is not None and str(player[k]).strip()), None)
                minutes = player.get("Minutes")
                did_play = not (isinstance(minutes, str) and minutes.strip().upper() == "DNP")
                jersey = player.get("Dorsal")
                starter = player.get("IsStarter")
                stats = {"two_points_made": "FieldGoalsMade2", "two_points_attempted": "FieldGoalsAttempted2",
                         "three_points_made": "FieldGoalsMade3", "three_points_attempted": "FieldGoalsAttempted3",
                         "free_throws_made": "FreeThrowsMade", "free_throws_attempted": "FreeThrowsAttempted",
                         "offensive_rebounds": "OffensiveRebounds", "defensive_rebounds": "DefensiveRebounds",
                         "steals": "Steals", "turnovers": "Turnovers", "blocks": "BlocksFavour",
                         "blocks_against": "BlocksAgainst", "personal_fouls": "FoulsCommited",
                         "fouls_drawn": "FoulsReceived", "plus_minus": "Plusminus"}
                players.append({"id": player.get("Player_ID"), "name": player["Player"], "team": game["home"] if index == 0 else game["away"],
                    "jersey_number": str(jersey) if jersey is not None else None,
                    "is_starter": str(starter).strip().lower() in ("true", "1"), "did_play": did_play,
                    "minutes": minutes if did_play else None,
                    "points": _number(pick("Points", "PTS")), "rebounds": _number(pick("TotalRebounds", "TotalRebound", "Rebounds", "REB")),
                    "assists": _number(pick("Assistances", "Assists", "AST")), "pir": _number(pick("Valuation", "PIR")),
                    **{key: _number(player.get(source)) if did_play else None for key, source in stats.items()}})
        eligible = [player for player in players if player["did_play"] and player["pir"] is not None]
        highest = max((player["pir"] for player in eligible), default=None)
        mvp = None if highest is None else {"pir": highest, "players": [
            {key: player[key] for key in ("id", "name", "team")} for player in eligible if player["pir"] == highest]}
        return {"game": game, "players": players, "mvp": mvp}
    def boxscore_ttl(result):
        state = result["game"]["state"]
        if state == "final":
            return 6 * 60 * 60
        if state == "scheduled":
            seconds = _seconds_until_start(result["game"]["date"])
            return min(TTL, max(0, seconds)) if seconds is not None else 0
        return TTL
    return _cached(("bundle", season, game_code), load, boxscore_ttl)


__all__ = ["get_games", "get_boxscore", "SourceError"]
