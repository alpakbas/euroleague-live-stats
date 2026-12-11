import email.message
import threading
import unittest
from unittest.mock import patch
import euroleague_live_stats as c


def fixture(played=False, date="2020-01-01T00:00:00Z"):
    return {"data": [{"gameCode": 8, "round": 1, "utcDate": date, "played": played,
        "local": {"club": {"name": "Besiktas"}, "score": 94},
        "road": {"club": {"name": "Valencia"}, "score": 96}}]}


def bundle(live, points=26):
    return {"header": {"Live": live, "ScoreA": 94, "ScoreB": 96},
        "box": {"Stats": [{"PlayersStats": [{"Player": "TJ Shorts", "Points": points, "Valuation": 20}]}]}}


class ClientTests(unittest.TestCase):
    def setUp(self):
        c._cache.clear()
        c._key_locks.clear()
        c._blocked_until = 0

    def test_scheduled_expires_at_start_and_does_not_request_bundle(self):
        clock = [100.0]
        future = "2999-01-01T00:00:00Z"
        with patch.object(c.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(c, "_seconds_until_start", side_effect=lambda _: max(0, 105 - clock[0])), \
             patch.object(c, "_request", return_value=fixture(date=future)) as req:
            result = c.get_boxscore(8)
            self.assertEqual(result["game"]["state"], "scheduled")
            self.assertIsNone(result["game"]["home_score"])
            self.assertIsNone(result["game"]["away_score"])
            self.assertEqual(result["players"], [])
            self.assertIsNone(result["mvp"])
            self.assertEqual(c._cache[("bundle", "E2026", 8)][0], 105)
            clock[0] = 105
            c.get_boxscore(8)
            self.assertEqual(req.call_count, 2)

    def test_live_to_final_and_six_hour_expiry(self):
        clock = [100.0]
        final = bundle(False)
        final["pbp"] = {"ForthQuarter": [{"PLAYTYPE": "EG"}]}
        def request(path, params):
            if path == "games": return fixture()
            return bundle(True) if clock[0] < 130 else final
        with patch.object(c.time, "monotonic", side_effect=lambda: clock[0]), patch.object(c, "_request", side_effect=request) as req:
            live = c.get_boxscore(8)
            self.assertEqual(live["game"]["state"], "live")
            self.assertEqual(live["players"][0]["points"], 26)
            clock[0] = 129
            self.assertEqual(c.get_boxscore(8)["game"]["state"], "live")
            self.assertEqual(req.call_count, 2)
            clock[0] = 130
            self.assertEqual(c.get_boxscore(8)["game"]["state"], "final")
            self.assertEqual(c._cache[("bundle", "E2026", 8)][0], 130 + 21600)
            calls = req.call_count
            clock[0] = 130 + 21599
            self.assertEqual(c.get_boxscore(8)["game"]["state"], "final")
            self.assertEqual(req.call_count, calls)
            clock[0] = 130 + 21600
            c.get_boxscore(8)
            self.assertGreater(req.call_count, calls)

    def test_final_even_with_empty_players(self):
        final = {"header": {"Live": False, "ScoreA": 94, "ScoreB": 96}, "box": {"Stats": []}}
        with patch.object(c, "_request", side_effect=[fixture(played=True), final]):
            result = c.get_boxscore(8)
            self.assertEqual(result["game"]["state"], "final")
            self.assertEqual(result["players"], [])
            self.assertIsNone(result["mvp"])

    def test_player_statistics_and_mvp(self):
        fournier = {"Player": "FOURNIER, EVAN", "Player_ID": "P1", "Dorsal": 94,
                    "IsStarter": True, "Minutes": "24:00", "Valuation": 28,
                    "FieldGoalsMade2": 4, "FieldGoalsAttempted2": 8,
                    "FieldGoalsMade3": 2, "FieldGoalsAttempted3": 5,
                    "FreeThrowsMade": 4, "FreeThrowsAttempted": 5,
                    "OffensiveRebounds": 1, "DefensiveRebounds": 4, "Steals": 2,
                    "Turnovers": 0, "BlocksFavour": 0, "BlocksAgainst": 0,
                    "FoulsCommited": 1, "FoulsReceived": 3, "Plusminus": 30}
        other = {"Player": "OTHER", "Player_ID": "P2", "Dorsal": "00", "IsStarter": "false",
                 "Minutes": "10:00", "Valuation": 0, "Plusminus": -7, "Steals": 0}
        dnp = {"Player": "DNP", "Minutes": "DNP", "Valuation": 99, "Steals": 3}
        data = {"header": {"Live": False}, "box": {"Stats": [
            {"PlayersStats": [fournier, dnp]}, {"PlayersStats": [other]}]}}
        with patch.object(c, "_request", side_effect=[fixture(played=True), data]) as req:
            result = c.get_boxscore(8)
        first, absent, second = result["players"]
        self.assertEqual((first["jersey_number"], first["is_starter"], first["did_play"]), ("94", True, True))
        self.assertEqual([first[k] for k in ("two_points_made", "two_points_attempted", "three_points_made",
            "three_points_attempted", "free_throws_made", "free_throws_attempted", "offensive_rebounds",
            "defensive_rebounds", "steals", "personal_fouls", "fouls_drawn", "plus_minus")],
            [4, 8, 2, 5, 4, 5, 1, 4, 2, 1, 3, 30])
        self.assertEqual((second["jersey_number"], second["is_starter"], second["steals"], second["plus_minus"]), ("00", False, 0, -7))
        self.assertFalse(absent["did_play"])
        for key in ("two_points_made", "two_points_attempted", "three_points_made", "three_points_attempted",
                    "free_throws_made", "free_throws_attempted", "offensive_rebounds", "defensive_rebounds",
                    "steals", "turnovers", "blocks", "blocks_against", "personal_fouls", "fouls_drawn", "plus_minus"):
            self.assertIsNone(absent[key])
        self.assertEqual(result["mvp"], {"pir": 28, "players": [{"id": "P1", "name": "FOURNIER, EVAN", "team": first["team"]}]})
        self.assertEqual(req.call_count, 2)

    def test_mvp_ties_negative_and_missing(self):
        for pir in (0, -3):
            with self.subTest(pir=pir):
                c._cache.clear()
                data = {"header": {"Live": True}, "box": {"Stats": [
                    {"PlayersStats": [{"Player": "A", "Player_ID": "1", "Minutes": "01:00", "Valuation": pir},
                                      {"Player": "Missing", "Minutes": "01:00"}]},
                    {"PlayersStats": [{"Player": "B", "Player_ID": "2", "Minutes": "02:00", "Valuation": pir}]}]}}
                with patch.object(c, "_request", side_effect=[fixture(), data]):
                    result = c.get_boxscore(8)
                self.assertEqual(result["mvp"]["pir"], pir)
                self.assertEqual([p["name"] for p in result["mvp"]["players"]], ["A", "B"])
                self.assertNotEqual(result["mvp"]["players"][0]["team"], result["mvp"]["players"][1]["team"])
        c._cache.clear()
        data["box"]["Stats"] = [{"PlayersStats": [{"Player": "DNP", "Minutes": "DNP", "Valuation": 50},
                                                       {"Player": "Missing", "Minutes": "01:00"}]}]
        with patch.object(c, "_request", side_effect=[fixture(), data]):
            self.assertIsNone(c.get_boxscore(8)["mvp"])

    def test_live_mvp_refreshes_with_boxscore(self):
        clock = [100.0]
        def request(path, params):
            if path == "games":
                return fixture()
            data = bundle(True)
            data["box"]["Stats"][0]["PlayersStats"][0]["Valuation"] = 20 if clock[0] < 130 else 28
            return data
        with patch.object(c.time, "monotonic", side_effect=lambda: clock[0]), patch.object(c, "_request", side_effect=request):
            self.assertEqual(c.get_boxscore(8)["mvp"]["pir"], 20)
            clock[0] = 130
            self.assertEqual(c.get_boxscore(8)["mvp"]["pir"], 28)

    def test_unknown_state_and_connection_error(self):
        with patch.object(c, "_request", side_effect=[fixture(), {"header": {"Live": False}, "box": {"Stats": []}}]):
            with self.assertRaises(c.SourceError): c.get_boxscore(8)
        c._cache.clear()
        with patch.object(c, "urlopen", side_effect=c.URLError("offline")):
            with self.assertRaises(c.SourceError): c.get_games()


class FixTests(unittest.TestCase):
    def setUp(self):
        c._cache.clear()
        c._key_locks.clear()
        c._blocked_until = 0

    def http_error(self, code, retry_after=None):
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return c.HTTPError(c.BASE, code, "error", headers, None)

    def test_client_error_does_not_block_other_requests(self):
        with patch.object(c, "urlopen", side_effect=self.http_error(404)):
            with self.assertRaises(c.SourceError):
                c._request("bundle", {})
        self.assertEqual(c._blocked_until, 0)
        with patch.object(c, "_request", return_value=fixture()):
            self.assertEqual(len(c.get_games()), 1)

    def test_rate_limit_blocks_and_retry_after_is_capped(self):
        with patch.object(c.time, "monotonic", return_value=1000.0), patch.object(c.time, "sleep"):
            with patch.object(c, "urlopen", side_effect=self.http_error(429, "86400")):
                with self.assertRaises(c.SourceError):
                    c._request("games", {})
            self.assertEqual(c._blocked_until, 1000.0 + c.MAX_RETRY_AFTER)
            with patch.object(c, "urlopen") as opened:
                with self.assertRaises(c.SourceError):
                    c._request("games", {})
                opened.assert_not_called()

    def test_server_error_blocks_with_default_delay(self):
        with patch.object(c.time, "monotonic", return_value=1000.0), patch.object(c.time, "sleep"):
            with patch.object(c, "urlopen", side_effect=self.http_error(503)):
                with self.assertRaises(c.SourceError):
                    c._request("games", {})
            self.assertEqual(c._blocked_until, 1030.0)

    def test_date_without_time_zone_is_utc(self):
        game = c._game({"gameCode": 1, "round": 1, "utcDate": "2999-01-01T18:00:00", "played": False})
        self.assertEqual(game["state"], "scheduled")
        self.assertGreater(c._seconds_until_start("2999-01-01T18:00:00"), 0)
        past = c._game({"gameCode": 1, "round": 1, "utcDate": "2000-01-01T18:00:00", "played": False})
        self.assertEqual(past["state"], "pending")
        self.assertIsNone(c._seconds_until_start("not a date"))

    def test_unknown_game_raises_game_not_found(self):
        with patch.object(c, "_request", return_value={"data": []}):
            with self.assertRaises(c.GameNotFound) as caught:
                c.get_boxscore(999)
        self.assertIsInstance(caught.exception, ValueError)
        self.assertIn("999", str(caught.exception))

    def test_game_code_is_required(self):
        with self.assertRaises(TypeError):
            c.get_boxscore()

    def test_version(self):
        self.assertEqual(c.__version__, "0.2.0")


class DesignTests(unittest.TestCase):
    def setUp(self):
        c._cache.clear()
        c._key_locks.clear()
        c._blocked_until = 0

    def games(self):
        return {"data": [{"gameCode": 8, "round": 1, "utcDate": "2020-01-01T00:00:00Z", "played": True,
            "local": {"club": {"code": "IST", "tvCode": "BJK", "name": "Besiktas"}, "score": 94},
            "road": {"club": {"code": "PAM", "tvCode": "VBC", "name": "Valencia"}, "score": 96}}]}

    def test_players_matched_to_team_by_code_not_order(self):
        data = {"header": {"Live": False}, "box": {"Stats": [
            {"Team": "Valencia", "PlayersStats": [{"Player": "AWAY ONE", "Valuation": 5}]},
            {"Team": "Besiktas", "PlayersStats": [{"Player": "HOME ONE", "Valuation": 7},
                                                  {"Player": "PLAYER CODE", "Team": "vbc", "Valuation": 1}]}]}}
        with patch.object(c, "_request", side_effect=[self.games(), data]):
            players = {p["name"]: p["team"]["name"] for p in c.get_boxscore(8)["players"]}
        self.assertEqual(players, {"AWAY ONE": "Valencia", "HOME ONE": "Besiktas", "PLAYER CODE": "Valencia"})

    def test_team_falls_back_to_order_without_labels(self):
        data = {"header": {"Live": False}, "box": {"Stats": [
            {"PlayersStats": [{"Player": "FIRST"}]}, {"Team": "Unknown", "PlayersStats": [{"Player": "SECOND"}]}]}}
        with patch.object(c, "_request", side_effect=[self.games(), data]):
            players = {p["name"]: p["team"]["name"] for p in c.get_boxscore(8)["players"]}
        self.assertEqual(players, {"FIRST": "Besiktas", "SECOND": "Valencia"})

    def test_cache_hit_not_blocked_by_slow_request(self):
        with patch.object(c, "_request", return_value=self.games()):
            c.get_games()
        started, release = threading.Event(), threading.Event()
        def slow():
            started.set()
            release.wait(5)
            return 1
        worker = threading.Thread(target=c._cached, args=(("slow",), slow))
        worker.start()
        self.assertTrue(started.wait(5))
        t0 = c.time.monotonic()
        with patch.object(c, "_request", side_effect=AssertionError("should use cache")):
            self.assertEqual(len(c.get_games()), 1)
        self.assertLess(c.time.monotonic() - t0, 1)
        release.set()
        worker.join(5)

    def test_simultaneous_calls_share_one_load(self):
        calls, gate = [], threading.Event()
        def load():
            calls.append(1)
            gate.wait(5)
            return "value"
        results = []
        threads = [threading.Thread(target=lambda: results.append(c._cached(("k",), load))) for _ in range(5)]
        for thread in threads:
            thread.start()
        c.time.sleep(0.2)
        gate.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual((len(calls), results), (1, ["value"] * 5))

    def test_expired_entries_are_evicted(self):
        clock = [0.0]
        with patch.object(c.time, "monotonic", side_effect=lambda: clock[0]):
            c._cached(("a",), lambda: 1, lambda _: 10)
            clock[0] = 20
            c._cached(("b",), lambda: 2, lambda _: 10)
        self.assertEqual(set(c._cache), {("b",)})
        self.assertNotIn(("a",), c._key_locks)

    def test_retry_after_parsing(self):
        self.assertEqual(c._retry_delay(None), 30)
        self.assertEqual(c._retry_delay("12"), 12)
        self.assertEqual(c._retry_delay("-5"), 0)
        self.assertEqual(c._retry_delay("garbage"), 30)
        self.assertEqual(c._retry_delay("Wed, 21 Oct 2015 07:28:00 GMT"), 0)
        self.assertEqual(c._retry_delay("99999"), c.MAX_RETRY_AFTER)
