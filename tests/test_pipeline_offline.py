"""Offline end-to-end test: fake ESPN responses (same JSON shape as the real
feeds, checked 2026-09-22) run through ingest -> model -> export.
Run: python -m pytest tests/  (or python tests/test_pipeline_offline.py)"""
import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["NPROJ_ESPN_PROPS"] = "0"     # never call ESPN's real props feed from tests
sys.path.insert(0, str(ROOT))
import os  # noqa: E402
# these tests cover the plumbing with fake ESPN data: keep the recent-average
# projections and don't touch history/ (tests/test_model_live.py covers the model)
os.environ.setdefault("NPROJ_MODEL", "baseline")
os.environ.setdefault("NPROJ_BOX_STORE", "0")

NAMES = ["minutes", "fieldGoalsMade-fieldGoalsAttempted", "fieldGoalPct",
         "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "threePointPct",
         "freeThrowsMade-freeThrowsAttempted", "freeThrowPct", "totalRebounds", "assists",
         "blocks", "steals", "fouls", "turnovers", "points"]
TEAMS = {"7": "DEN", "25": "OKC", "20": "PHI", "29": "MEM"}


def fake_gamelog(pid, season):
    rnd = random.Random(f"{pid}-{season}")
    base_min = 34 if pid in ("3112335", "p25_0", "p20_0") else rnd.choice([12, 26, 31])
    events, reg = {}, []
    for i in range(30):
        eid = f"{season}{pid}{i}"
        month = 11 + i // 10  # Nov..Jan of the season's first year
        yr = season - 1 if month <= 12 else season
        mo = month if month <= 12 else month - 12
        events[eid] = {"id": eid, "atVs": "@" if i % 2 else "vs",
                       "gameDate": f"{yr}-{mo:02d}-{(i % 10) * 2 + 2:02d}T01:00:00.000+00:00",
                       "opponent": {"id": "9", "abbreviation": "GS"},
                       "team": {"id": "7", "abbreviation": "DEN"}}
        pts, reb, ast = rnd.randint(8, 35), rnd.randint(2, 16), rnd.randint(1, 13)
        reg.append({"eventId": eid, "stats": [str(base_min), "9-17", "50", "2-5", "40", "3-4", "75",
                                             str(reb), str(ast), "1", "1", "2", "3", str(pts)]})
    # All-Star game filed under the regular season (must be dropped)
    events["as1"] = {"id": "as1", "atVs": "@", "gameDate": f"{season}-02-15T22:00:00.000+00:00",
                     "eventNote": "NBA All-Star - Round Robin",
                     "opponent": {"id": "132374", "abbreviation": "STARS"},
                     "team": {"id": "111386", "abbreviation": "WORLD"}}
    reg.append({"eventId": "as1", "stats": ["5", "0-1", "0", "0-0", "0", "0-0", "0", "2", "0", "0",
                                            "0", "0", "0", "0"]})
    events["pre1"] = {"id": "pre1", "atVs": "vs", "gameDate": f"{season - 1}-10-05T01:00:00.000+00:00",
                      "opponent": {"id": "16", "abbreviation": "MIN"}, "team": {"id": "7", "abbreviation": "DEN"}}
    return {"names": NAMES, "events": events, "seasonTypes": [
        {"displayName": f"{season - 1}-{str(season)[-2:]} Regular Season",
         "categories": [{"type": "event", "events": reg}, {"type": "total"}]},
        {"displayName": f"{season - 1}-{str(season)[-2:]} Preseason",
         "categories": [{"type": "event", "events": [{"eventId": "pre1", "stats": ["20"] * 14}]}]},
    ]}


def fake_get(path, params=None, retries=3):
    if path.endswith("/scoreboard") and (params or {}).get("dates") not in (None, "20260310"):
        # any other date: the same two matchups a day later, with their own game ids
        # (like the real schedule), so the early look has a separate slate
        d = (params or {})["dates"]
        nxt = f"{d[:4]}-{d[4:6]}-{int(d[6:]) + 1:02d}"
        ev = fake_get(path, {"dates": "20260310"})["events"]
        return {"events": [dict(e, id=f"{e['id']}-{d}", date=e["date"].replace("2026-03-11", nxt).replace(
            "2026-03-10", f"{d[:4]}-{d[4:6]}-{d[6:]}")) for e in ev]}
    if path.endswith("/scoreboard"):
        return {"events": [
            {"id": "g1", "date": "2026-03-11T02:00Z", "season": {"type": 2},
             "status": {"type": {"description": "Scheduled"}},
             "competitions": [{"competitors": [
                 {"homeAway": "home", "team": {"id": "7", "abbreviation": "DEN"}},
                 {"homeAway": "away", "team": {"id": "25", "abbreviation": "OKC"}}]}]},
            {"id": "g2", "date": "2026-03-10T23:00Z", "season": {"type": 2},
             "status": {"type": {"description": "Scheduled"}},
             "competitions": [{"competitors": [
                 {"homeAway": "home", "team": {"id": "20", "abbreviation": "PHI"}},
                 {"homeAway": "away", "team": {"id": "29", "abbreviation": "MEM"}}]}]},
            {"id": "pre", "date": "2026-03-10T23:00Z", "season": {"type": 1}, "competitions": []},
        ]}
    if "/roster" in path:
        tid = path.split("/teams/")[1].split("/")[0]
        ath = [{"id": "3112335", "displayName": "Nikola Jokic", "position": {"abbreviation": "C"},
                "injuries": [], "status": {"type": "active"}}] if tid == "7" else []
        ath += [{"id": f"p{tid}_{i}", "displayName": f"Player {tid}-{i}", "position": {"abbreviation": "G"},
                 "injuries": [{"status": "Out"}] if i == 2 else [], "status": {"type": "active"}}
                for i in range(4)]
        return {"team": {"abbreviation": TEAMS[tid]}, "athletes": ath}
    if "/gamelog" in path:
        pid = path.split("/athletes/")[1].split("/")[0]
        return fake_gamelog(pid, int(params["season"]))
    raise AssertionError(path)


def test_daily_offline():
    tmp = Path(tempfile.mkdtemp())
    site = tmp / "site"
    shutil.copytree(ROOT / "tests" / "fixtures" / "site_data", site)
    (site / "early_lines.json").unlink(missing_ok=True)
    import os
    os.environ["NPROJ_DB"] = str(tmp / "t.db")
    os.environ["NPROJ_DATA_DIR"] = str(tmp)
    os.environ["NPROJ_SITE_DATA"] = str(site)
    import importlib
    from nproj import config
    importlib.reload(config)
    from nproj import cli, pipeline
    from nproj.ingest import espn
    espn._get = fake_get
    pipeline.REQUEST_PAUSE = 0

    # All-Star and preseason filtered; ET dating; abbreviation fix
    rows = espn.fetch_player_game_log("3112335", 2026)
    assert len(rows) == 30 and all(r["team"] == "DEN" for r in rows)
    assert all(r["opp"].endswith("GSW") for r in rows)
    sched = espn.fetch_schedule("2026-03-10")
    assert [g["game_id"] for g in sched] == ["g1", "g2"]
    assert sched[0]["date"] == "2026-03-10" and sched[0]["time_et"] == "7:00 PM"  # 10 PM EDT, shown in Arizona time

    cli.main(["daily", "--date", "2026-03-10"])

    today = json.loads((site / "today.json").read_text())
    names = [p["player"] for p in today["players"]]
    assert today["date"] == "2026-03-10"
    assert "Nikola Jokic" in names
    assert not any(n.endswith("-2") for n in names), "players listed as out must be excluded"
    for p in today["players"]:
        assert set(p["stats"]) == {"points", "rebounds", "assists", "pra"}
        assert all(s["line"] is None for s in p["stats"].values())
    jok = next(p for p in today["players"] if p["player"] == "Nikola Jokic")
    assert jok["home"] is True and jok["opp"] == "OKC"
    # early look: the next game day after the board date, model/baseline only, no lines
    early = json.loads((site / "tomorrow.json").read_text())
    assert early["early_look"] is True and early["date"] > "2026-03-10", early.get("date")
    assert early["players"] and all(v["line"] is None for p in early["players"] for v in p["stats"].values())
    # last 5 games under each name: at most 5, oldest first, all before tonight
    for p in today["players"]:
        l5 = p["last5"]
        assert 0 < len(l5) <= 5 and [g["date"] for g in l5] == sorted(g["date"] for g in l5)
        assert all(g["date"] < "2026-03-10" and g["pra"] == g["pts"] + g["reb"] + g["ast"] for g in l5)
        # last 10 for the hit rate: oldest first, ending with the same games as the L5
        assert len(l5) <= len(p["l10"]) <= 10
        assert [[g["pts"], g["reb"], g["ast"]] for g in l5] == p["l10"][-len(l5):]

    jk = json.loads((site / "jokic.json").read_text())
    assert jk["tonight"]["opp"] == "vs OKC"
    assert len(jk["recent_games"]) == 10
    assert jk["recent_games"][0]["date"] < "2026-03-10"
    assert 0 <= jk["tonight"]["td_projection"]["model_prob"] <= 1
    print("OK:", len(names), "players on board;", jk["season_summary"])


if __name__ == "__main__":
    test_daily_offline()


# ---------------------------------------------------------------- odds ----
class FakeResp:
    def __init__(self, body, remaining):
        self._body, self.status_code = body, 200
        self.headers = {"x-requests-remaining": str(remaining), "x-requests-used": "100"}
        self.text = ""

    def json(self):
        return self._body


def fake_odds_api(start_remaining=440):
    state = {"remaining": start_remaining, "calls": []}

    def get(url, params=None, timeout=None):
        state["calls"].append((url, dict(params or {})))
        if url.endswith("/sports"):
            return FakeResp([], state["remaining"])
        if url.endswith("/events"):
            return FakeResp([
                {"id": "e1", "home_team": "Denver Nuggets", "away_team": "Oklahoma City Thunder",
                 "commence_time": "2026-03-11T02:00:00Z"},
                {"id": "e2", "home_team": "Philadelphia 76ers", "away_team": "Memphis Grizzlies",
                 "commence_time": "2026-03-10T23:00:00Z"},
                {"id": "other-day", "home_team": "Utah Jazz", "away_team": "LA Clippers",
                 "commence_time": "2026-03-12T02:00:00Z"},
            ], state["remaining"])
        markets = params["markets"].split(",")
        state["remaining"] -= len(markets)
        eid = url.split("/events/")[1].split("/")[0]
        who = "Nikola Jokić" if eid == "e1" else "Player 20-0"
        mk = []
        for m in markets:
            if m == "player_triple_double":
                mk.append({"key": m, "outcomes": [{"name": "Yes", "description": who, "price": 120}]})
            else:
                base = {"player_points_rebounds_assists": 49.5, "player_points": 26.5}.get(m, 9.5)
                mk.append({"key": m, "outcomes": [
                    {"name": "Over", "description": who, "price": -115, "point": base},
                    {"name": "Under", "description": who, "price": -105, "point": base}]})
        # DraftKings listed first but FanDuel preferred: parser must pick FanDuel
        dk = {"key": "draftkings", "title": "DraftKings",
              "markets": [{"key": markets[0], "outcomes": [
                  {"name": "Over", "description": who, "price": -110, "point": 99.5}]}]}
        return FakeResp({"bookmakers": [dk, {"key": "fanduel", "title": "FanDuel", "markets": mk}]},
                        state["remaining"])
    return get, state


def test_odds_rationing_and_board():
    from datetime import date
    from nproj import config
    from nproj.ingest import odds

    # allowance math: (440 - 60) * 0.5 / 22 days = 8
    assert odds.days_until_reset(date(2026, 3, 10)) == 22
    assert odds.daily_allowance(440, date(2026, 3, 10)) == int(0.5 * 380 / 22)
    assert odds.plan(2, 9, ["a", "b", "c", "d"]) == (["a", "b", "c", "d"], 2)
    assert odds.plan(8, 9, ["a", "b"]) == (["a"], 8)
    assert odds.plan(12, 9, ["a", "b"]) == (["a"], 9)       # partial: first 9 games only
    assert odds.plan(5, 0, ["a"]) == (["a"], 0)
    # morning plan: PRA everywhere, fresh ladders for the top games, then points top games first
    evs = [{"event_id": f"e{i}"} for i in range(8)]
    mk = ["player_points_rebounds_assists", "player_points", "player_rebounds", "player_assists"]
    per, lad, res = odds.plan_morning(evs, 16, markets=mk)
    assert res == odds.early_reserve(16) and all(per[f"e{i}"][0] == mk[0] for i in range(8))
    assert lad == ["e0", "e1", "e2", "e3"][:(16 - res - 8) // 2]
    assert sum(len(v) for v in per.values()) + 2 * len(lad) + res == 16
    per, lad, res = odds.plan_morning(evs[:4], 27, markets=mk)          # small slate: points everywhere
    assert res == odds.early_reserve(27) and lad == ["e0", "e1", "e2", "e3"] and all("player_points" in per[f"e{i}"] for i in range(4))
    per, lad, _ = odds.plan_morning(evs[:4], 27, markets=mk, ladders_on=False)
    assert lad == [] and all(len(per[f"e{i}"]) == 4 for i in range(4))   # no model: main lines instead
    # a free source's main lines cost nothing: credits go to the other stats/ladders
    per, lad, res = odds.plan_morning(evs[:2], 16, covered={"e0": {"pra", "points"}, "e1": {"pra"}}, markets=mk)
    assert mk[0] not in per["e0"] and mk[0] not in per["e1"] and "player_points" in per["e1"]
    assert odds.norm_name("Jaren Jackson Jr.") == "jaren jackson"
    assert odds.norm_name("Nikola Jokić") == "nikola jokic"

    tmp = Path(tempfile.mkdtemp())
    site = tmp / "site"
    shutil.copytree(ROOT / "tests" / "fixtures" / "site_data", site)
    (site / "early_lines.json").unlink(missing_ok=True)
    import os
    import importlib
    os.environ.update(NPROJ_DB=str(tmp / "t.db"), NPROJ_DATA_DIR=str(tmp), NPROJ_SITE_DATA=str(site),
                      NPROJ_ODDS_MODE="props", ODDS_API_KEY="test", NPROJ_ESPN_PROPS="0", NPROJ_ODDS_SHARE="0.5")
    importlib.reload(config)
    from nproj import cli, pipeline
    from nproj.ingest import espn
    espn._get = fake_get
    pipeline.REQUEST_PAUSE = 0
    get, state = fake_odds_api(440)
    odds.requests.get = get

    cli.main(["daily", "--date", "2026-03-10"])

    ln = json.loads((site / "lines.json").read_text())
    allowance = odds.daily_allowance(440, date(2026, 3, 10))
    main = allowance - odds.early_reserve(allowance)               # reserve kept for the early look
    assert ln["early_reserve"] == odds.early_reserve(allowance)
    # no model in this test, so no ladders: main lines level by level (PRA, points, ...) for 2 games
    assert ln["games_on_slate"] == 2 and ln["markets"] == config.ODDS_MARKETS[:min(4, main // 2)], ln["markets"]
    assert ln["credits_spent"] <= main
    assert ln["lines"]["nikola jokic"]["pra"]["book"] == "FanDuel"
    assert ln["lines"]["nikola jokic"]["pra"]["line"] == 49.5

    today = json.loads((site / "today.json").read_text())
    jok = next(p for p in today["players"] if p["player"] == "Nikola Jokic")
    assert jok["stats"]["pra"]["line"] == 49.5
    assert jok["stats"]["points"]["line"] == 26.5 and jok["stats"]["points"]["over"] == -115
    assert len(today["players"]) <= 60
    lined = {p["player"] for p in today["players"]
             if any(v.get("line") is not None for v in p["stats"].values())}
    assert lined == {"Nikola Jokic", "Player 20-0"}, lined

    jk = json.loads((site / "jokic.json").read_text())
    if config.ODDS_JOKIC_TD and len(ln["markets"]) * 2 + 1 <= main:
        m = jk["tonight"]["market"]
        assert (m["side"], m["odds"], m["book"]) == ("yes", 120, "FanDuel") and m["at"] and m["others"] == []

    # Afternoon run: odds off, lines must survive without any paid call
    os.environ["NPROJ_ODDS_MODE"] = "off"
    importlib.reload(config)
    n_paid = sum(1 for u, _ in state["calls"] if "/odds" in u)
    cli.main(["daily", "--date", "2026-03-10"])
    assert sum(1 for u, _ in state["calls"] if "/odds" in u) == n_paid
    today2 = json.loads((site / "today.json").read_text())
    jok2 = next(p for p in today2["players"] if p["player"] == "Nikola Jokic")
    assert jok2["stats"]["pra"]["line"] == 49.5
    print("OK odds:", {k: ln[k] for k in ("markets", "credits_spent", "credits_remaining")})



# -------------------------------------------------------------- parlay ----
def fake_odds_full(start_remaining):
    """Odds API fake with lines for every rostered player, alt ladders and spreads."""
    state = {"remaining": start_remaining, "calls": []}
    rosters = {"e1": ["Nikola Jokic"] + [f"Player {t}-{i}" for t in ("7", "25") for i in range(4)],
               "e2": [f"Player {t}-{i}" for t in ("20", "29") for i in range(4)]}
    main = {"player_points": 16.5, "player_rebounds": 5.5, "player_assists": 4.5,
            "player_points_rebounds_assists": 27.5}
    alt = {"player_points_alternate": [(10.5, -500), (12.5, -300), (14.5, -220)],
           "player_rebounds_alternate": [(3.5, -400), (4.5, -250)],
           "player_assists_alternate": [(2.5, -400), (3.5, -250)],
           "player_points_rebounds_assists_alternate": [(20.5, -350), (23.5, -240)]}

    def get(url, params=None, timeout=None):
        state["calls"].append((url, dict(params or {})))
        if url.endswith("/sports"):
            return FakeResp([], state["remaining"])
        if url.endswith("/events"):
            return FakeResp([
                {"id": "e1", "home_team": "Denver Nuggets", "away_team": "Oklahoma City Thunder",
                 "commence_time": "2026-03-11T02:00:00Z"},
                {"id": "e2", "home_team": "Philadelphia 76ers", "away_team": "Memphis Grizzlies",
                 "commence_time": "2026-03-10T23:00:00Z"}], state["remaining"])
        if url.endswith("/basketball_nba/odds"):   # bulk spreads
            state["remaining"] -= 1
            return FakeResp([
                {"commence_time": "2026-03-11T02:00:00Z", "bookmakers": [{"key": "fanduel", "markets": [
                    {"key": "spreads", "outcomes": [{"name": "Denver Nuggets", "point": -3.5},
                                                    {"name": "Oklahoma City Thunder", "point": 3.5}]}]}]},
                {"commence_time": "2026-03-10T23:00:00Z", "bookmakers": [{"key": "fanduel", "markets": [
                    {"key": "spreads", "outcomes": [{"name": "Philadelphia 76ers", "point": -9.5},
                                                    {"name": "Memphis Grizzlies", "point": 9.5}]}]}]},
            ], state["remaining"])
        markets = params["markets"].split(",")
        state["remaining"] -= len(markets)
        eid = url.split("/events/")[1].split("/")[0]
        mk = []
        for m in markets:
            outs = []
            for who in rosters[eid]:
                if m in main:
                    outs += [{"name": "Over", "description": who, "price": -115, "point": main[m]},
                             {"name": "Under", "description": who, "price": -105, "point": main[m]}]
                elif m in alt:
                    outs += [{"name": "Over", "description": who, "price": pr, "point": pt}
                             for pt, pr in alt[m]]
            mk.append({"key": m, "outcomes": outs})
        return FakeResp({"bookmakers": [{"key": "fanduel", "title": "FanDuel", "markets": mk}]},
                        state["remaining"])
    return get, state


def _fresh_env(odds_mode, remaining):
    import os
    import importlib
    tmp = Path(tempfile.mkdtemp())
    site = tmp / "site"
    shutil.copytree(ROOT / "tests" / "fixtures" / "site_data", site)
    # start clean: the live site may hold real early-look prices (bought for a real date)
    (site / "early_lines.json").unlink(missing_ok=True)
    os.environ.update(NPROJ_DB=str(tmp / "t.db"), NPROJ_DATA_DIR=str(tmp), NPROJ_SITE_DATA=str(site),
                      NPROJ_ODDS_MODE=odds_mode, ODDS_API_KEY="test", NPROJ_ESPN_PROPS="0", NPROJ_ODDS_SHARE="0.5")
    from nproj import config
    importlib.reload(config)
    from nproj import pipeline
    from nproj.ingest import espn, odds
    espn._get = fake_get
    pipeline.REQUEST_PAUSE = 0
    get, state = fake_odds_full(remaining)
    odds.requests.get = get
    return site, state


def test_results_pure():
    from nproj import results as R
    from nproj import util
    from datetime import datetime, timezone
    assert R.call_for(28.0, 25.5) == "over" and R.call_for(24.0, 25.5) is None
    assert R.call_for(22.0, 25.5) == "under" and R.call_for(10, None) is None
    assert R.grade_call("over", 25.5, 26) == "win" and R.grade_call("under", 25.5, 26) == "loss"
    # 8 PM Arizona on game night (03:00 UTC next day) is NOT final; 8 AM next morning is
    assert not util.day_is_final("2026-03-10", datetime(2026, 3, 11, 3, 0, tzinfo=timezone.utc))
    assert util.day_is_final("2026-03-10", datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc))
    snap = R.snapshot_from_board({"date": "2026-03-10", "players": [
        {"player_id": "1", "player": "A", "team": "DEN", "stats": {
            "points": {"proj": 20, "line": 18.5}, "rebounds": {"proj": 5, "line": 5.5},
            "assists": {"proj": 5, "line": None}, "pra": {"line": 29.5}}}]})
    assert snap["players"][0]["stats"]["pra"] == {"proj": 30, "line": 29.5}


def test_parlay_pure():
    from nproj.model import parlay as P
    assert P.combined_odds([-110, -110]) == 264
    assert P.combined_odds([-250, -250, -250]) == 174
    assert P.blowout_risk(None) == "unknown" and P.blowout_risk(-13.5) == "high"
    assert P.blowout_risk(4) == "low" and P.blowout_risk(-8) == "medium"
    base = {"game_id": "g", "line_type": "main", "stat": "pra"}
    opts = [dict(base, player_id=f"p{i}", game_id=f"g{i}", prob=0.9 - i * 0.01, odds=-250, book_line=34.5)
            for i in range(6)]
    legs, price = P.select_legs(opts)
    assert len(legs) == 3 and 100 <= price <= 300, (len(legs), price)
    legs, price = P.select_legs([dict(base, player_id="a", game_id="g1", prob=0.8, odds=-120, book_line=34.5),
                                 dict(base, player_id="a", game_id="g1", prob=0.7, odds=-120, book_line=34.5)])
    assert legs == [] and price is None        # one player can't carry a parlay
    same_game = [dict(base, player_id=f"p{i}", game_id="g1", prob=0.9, odds=-200, book_line=34.5) for i in range(4)]
    legs, _ = P.select_legs(same_game)
    assert len(legs) <= 1                       # one leg per game
    # backup picker: PRA legs only (since Nov 2)
    mixed = [dict(base, player_id=f"q{i}", game_id=f"h{i}", prob=0.95 - i * 0.01, odds=-250,
                  stat=("points", "assists", "rebounds", "pra", "pra", "pra", "pra")[i])
             for i in range(7)]
    legs, _ = P.select_legs([dict(o, book_line=34.5) for o in mixed])
    assert [l["stat"] for l in legs] == ["pra"] * 3, legs
    assert P.select_legs([dict(o, book_line=24.5) for o in mixed]) == ([], None)   # stars only


def test_parlay_daily_and_settle():
    from datetime import date
    from nproj.model import parlay as _P
    from nproj.model import early_parlay as _EP
    _P.MAX_PER_GAME = 2     # the mock slate has only 2 games; the real rule is one leg per game
    floor, _EP.MIN_BOOK_LINE = _EP.MIN_BOOK_LINE, 0     # mock PRA lines are small (no stars)
    try:
        _parlay_daily_and_settle(date)
    finally:
        _P.MAX_PER_GAME = 1
        _EP.MIN_BOOK_LINE = floor


def _parlay_daily_and_settle(date):
    site, state = _fresh_env("props", 700)      # allowance (700-60)*.5/22 = 14
    from nproj import cli
    from nproj.ingest import odds
    cli.main(["daily", "--date", "2026-03-10"])

    ln = json.loads((site / "lines.json").read_text())
    allowance = odds.daily_allowance(700, date(2026, 3, 10))
    assert ln["credits_spent"] + ln.get("extras_spent", 0) <= allowance, ln
    assert ln["spreads"]["DEN"] == -3.5 and ln["spreads"]["PHI"] == -9.5

    pj = json.loads((site / "parlay.json").read_text())
    assert pj["history"] == [], "mock history must be dropped on the first real day"
    t = pj["today"]
    assert t and t["status"] == "pending" and len(t["legs"]) == 3, pj
    assert 100 <= t["combined_odds"] <= 300
    assert all(l["stat"] == "pra" for l in t["legs"]), "PRA legs only since Nov 2"
    assert all(l["side"] == "over" for l in t["legs"]), "parlay is overs only"
    assert len({l["player_id"] for l in t["legs"]}) == len(t["legs"])
    risk = {l["team"]: l["blowout_risk"] for l in t["legs"]}
    assert all(risk.get(tm, "medium") == "medium" for tm in ("PHI", "MEM"))
    # a high-blowout-risk game is excluded from candidates entirely
    from nproj import db
    from nproj.model import parlay as P
    with db.session() as con:
        blow = dict(ln, spreads={"PHI": -13.5, "MEM": 13.5, "DEN": -3.5, "OKC": 3.5})
        assert all(c["team"] not in ("PHI", "MEM") for c in P.candidates(con, "2026-03-10", blow))
    assert all(l["reasoning"] and 0 < l["prob"] < 1 for l in t["legs"])
    if ln.get("alts"):
        assert any(l["line_type"] == "alt" for l in t["legs"])
    n_paid = sum(1 for u, _ in state["calls"] if u.endswith("/odds"))

    # a late duplicate morning run (props mode again) must not buy today's lines twice
    import os as _os
    paid_before = sum(1 for u, _ in state["calls"] if u.endswith("/odds"))
    cp_before = json.loads((site / "checkpoint.json").read_text())["taken_at"]
    for event in (None, "workflow_dispatch"):              # scheduled late, then a manual odds run
        saved_event = _os.environ.pop("GITHUB_EVENT_NAME", None)
        if event:
            _os.environ["GITHUB_EVENT_NAME"] = event
        try:
            cli.main(["daily", "--date", "2026-03-10"])
        finally:
            _os.environ.pop("GITHUB_EVENT_NAME", None)
            if saved_event is not None:
                _os.environ["GITHUB_EVENT_NAME"] = saved_event
        assert sum(1 for u, _ in state["calls"] if u.endswith("/odds")) == paid_before, ("bought twice", event)
    # and the morning checkpoint (the board Robin bet against) wasn't retaken
    assert json.loads((site / "checkpoint.json").read_text())["taken_at"] == cp_before

    # afternoon: nothing bought, parlay still there
    import os, importlib
    os.environ["NPROJ_ODDS_MODE"] = "off"
    from nproj import config
    importlib.reload(config)
    cli.main(["daily", "--date", "2026-03-10"])
    assert sum(1 for u, _ in state["calls"] if u.endswith("/odds")) == n_paid
    after = json.loads((site / "parlay.json").read_text())["today"]
    # locked: the afternoon run never swaps legs you may already have bet
    strip = lambda legs: [{k: v for k, v in l.items() if k != "check"} for l in legs]  # noqa: E731
    assert strip(after["legs"]) == strip(t["legs"]) and after["combined_odds"] == t["combined_odds"]
    # the morning run took the injury-check checkpoint; the afternoon run compared to it
    cp = json.loads((site / "checkpoint.json").read_text())
    assert cp["date"] == "2026-03-10" and cp["label"] == "this morning's board"
    assert "injury_check" in json.loads((site / "today.json").read_text())

    # settle: give every leg player a real game on 2026-03-10, then run the next day
    from nproj.ingest import espn
    orig = espn.fetch_player_game_log

    def with_game(pid, season):
        rows = orig(pid, season)
        if season == 2026:
            rows.append({"game_id": f"x{pid}", "player_id": pid, "date": "2026-03-10", "team": "DEN",
                         "opp": "vs OKC", "minutes": 34.0, "points": 40, "rebounds": 12,
                         "assists": 11, "threes": 2, "playoff": False})
        return rows
    espn.fetch_player_game_log = with_game
    # an early-look parlay for 2026-03-10 (made the day before) gets graded too:
    # Jokic 35+ PRA hits (40+12+11), 70+ PRA misses
    from nproj.model import parlay as Pm
    Pm.save_early("2026-03-10", {"date": "2026-03-10", "status": "pending", "combined_prob": 0.6,
                                 "fair_odds": -150, "legs": [
        {"player": "Nikola Jokic", "player_id": "3112335", "stat": "pra", "milestone": 35, "prob": 0.8,
         "side": "over", "line": 34.5},
        {"player": "Nikola Jokic", "player_id": "3112335", "stat": "pra", "milestone": 70, "prob": 0.8,
         "side": "over", "line": 69.5}]})
    cli.main(["daily", "--date", "2026-03-11"])
    espn.fetch_player_game_log = orig
    pj = json.loads((site / "parlay.json").read_text())
    h = pj["history"][-1]
    assert h["date"] == "2026-03-10" and h["result"] in ("win", "loss")
    eh = pj["early_history"][-1]
    assert eh["date"] == "2026-03-10" and eh["result"] == "loss", eh
    assert [l["hit"] for l in eh["legs"]] == [True, False] and "2026-03-10" not in pj.get("early", {})
    for leg in h["legs"]:
        assert leg["actual"] is not None
        assert leg["hit"] == (leg["actual"] > leg["line"] if leg["side"] == "over"
                              else leg["actual"] < leg["line"])
    # results: last night's board graded against the same box scores
    res = json.loads((site / "results.json").read_text())
    night = res["nights"][-1]
    assert night["date"] == "2026-03-10" and night["players_graded"] >= 1
    assert all(night["mae"][k] is not None for k in ("points", "rebounds", "assists", "pra"))
    for c in res["calls"]:
        assert c["result"] == ("win" if (c["actual"] > c["line"]) == (c["side"] == "over") else "loss")
    assert res["summary"]["nights"] == 1
    assert res["pending"] is None or res["pending"]["date"] == "2026-03-11"
    print("OK results:", night["calls"], night["mae"])
    print("OK parlay:", t["combined_odds"], [(l["player"], l["stat"], l["side"], l["line"], l["line_type"],
                                              l["odds"], l["prob"]) for l in t["legs"]], "->", h["result"])


def test_early_alts():
    """Early-look alt lines: bought once per game day, only within 2 days, games
    with the top players first, inside the budget, charged to today's budget."""
    site, _ = _fresh_env("props", 700)
    from nproj.ingest import odds
    evs = [{"event_id": f"e{i}", "home": h, "away": a, "commence_time": "2026-10-21T00:00:00Z"}
           for i, (h, a) in enumerate([("BOS", "DET"), ("NYK", "PHI"), ("SAS", "OKC"), ("LAL", "GSW")])]
    calls = []

    def fake_alts(eid, stats):
        calls.append(eid)
        odds.Quota.remaining -= len(stats)
        return {f"star {eid}": {"pra": [{"line": 29.5, "over": -250, "book": "FanDuel"}]}}
    orig = (odds.fetch_events, odds.fetch_alt_props, odds.check_quota, odds.Quota.remaining)
    odds.fetch_events = lambda d: [dict(e) for e in evs]
    odds.fetch_alt_props = fake_alts
    odds.check_quota = lambda: (odds.Quota.remaining, 100)
    odds.Quota.remaining = 400
    try:
        _early_alts_checks(site, odds, calls)
    finally:
        odds.fetch_events, odds.fetch_alt_props, odds.check_quota, odds.Quota.remaining = orig


def _early_alts_checks(site, odds, calls):

    log = odds.refresh_early_alts("2026-10-16", "2026-10-20", ["OKC", "NYK"])
    assert "days out" in log["skipped"] and not calls, log
    # a manual odds run (force) buys now even 4 days out; then reset for the scheduled path
    log = odds.refresh_early_alts("2026-10-16", "2026-10-20", ["OKC", "NYK"], force=True)
    assert calls == ["e2", "e1", "e0", "e3"], (calls, log)
    (site / "early_lines.json").unlink()
    calls.clear()
    log = odds.refresh_early_alts("2026-10-18", "2026-10-20", ["OKC", "NYK"])
    assert calls == ["e2", "e1", "e0", "e3"] and log["credits"] == 8, (calls, log)   # within the 10 cap
    saved = odds.load_early_lines("2026-10-20")
    assert saved["games"][0] == "OKC @ SAS" and "star e2" in saved["alts"]
    assert "already bought" in odds.refresh_early_alts("2026-10-18", "2026-10-20")["skipped"]

    # on a game day, only today's leftover credits are used, and they're charged to today
    (site / "early_lines.json").unlink()
    odds.save_lines({"date": "2026-10-19", "allowance": 12, "credits_spent": 9, "extras_spent": 0})
    calls.clear()
    log = odds.refresh_early_alts("2026-10-19", "2026-10-20", ["OKC"])
    assert calls == ["e2"] and log["credits"] == 2, log                          # 3 left -> one game
    assert odds.load_lines("2026-10-19")["extras_spent"] == 2

    # a manual run tops up a starved morning from a fresh allowance (capped at 10)
    (site / "early_lines.json").unlink()
    odds.save_lines({"date": "2026-10-19", "allowance": 12, "credits_spent": 11, "extras_spent": 1})
    calls.clear()
    log = odds.refresh_early_alts("2026-10-19", "2026-10-20", ["OKC"], force=True)
    assert len(calls) == 4 and log["credits"] == 8, log
    assert odds.load_lines("2026-10-19")["extras_spent"] == 9

    # manual top-up for TODAY: all-stat ladders for games not started, top teams first, within budget
    from datetime import datetime, timezone
    odds.save_lines({"date": "2026-10-20", "allowance": 12, "credits_spent": 12, "extras_spent": 0,
                     "lines": {"x": {}}, "alts": {"old player": {"points": [{"line": 9.5, "over": -300}]}}})
    evs_today = [dict(e, commence_time=t) for e, t in zip(
        [{"event_id": "a", "home": "BOS", "away": "DET"}, {"event_id": "b", "home": "NYK", "away": "PHI"},
         {"event_id": "c", "home": "SAS", "away": "OKC"}],
        ["2026-10-20T19:00:00Z", "2026-10-20T23:00:00Z", "2026-10-21T01:30:00Z"])]
    odds.fetch_events = lambda d: [dict(e) for e in evs_today]
    calls.clear()
    log = odds.refresh_today_alts("2026-10-20", 9, ["NYK"], datetime(2026, 10, 20, 21, 0, tzinfo=timezone.utc))
    assert calls == ["b", "c"] and log["spent"] == 8, log          # BOS-DET already started
    saved = odds.load_lines("2026-10-20")
    assert "star b" in saved["alts"] and "old player" in saved["alts"] and saved["extras_spent"] == 8
    print("OK early alts:", log)


def test_propline():
    """Free main lines (PropLine, Odds API format): parsed, alternate rows
    ignored, and only stats with both sides count as covered."""
    from nproj.ingest import odds
    events = [{"event_id": "oa1", "home": "DEN", "away": "OKC", "commence_time": "2026-10-22T01:00:00Z"},
              {"event_id": "oa2", "home": "LAL", "away": "GSW", "commence_time": "2026-10-22T02:00:00Z"}]

    def fake(path, **params):
        if path.endswith("/events"):
            return [{"id": "pl1", "home_team": "Denver Nuggets", "away_team": "Oklahoma City Thunder"}]
        return {"bookmakers": [{"key": "fanduel", "title": "FanDuel", "markets": [
            {"key": "player_points", "outcomes": [
                {"name": "Over", "description": "Nikola Jokic", "point": 27.5, "price": -115},
                {"name": "Under", "description": "Nikola Jokic", "point": 27.5, "price": -105},
                {"name": "Over", "description": "Nikola Jokic", "point": 34.5, "price": 240, "line_type": "alternate"}]},
            {"key": "player_rebounds", "outcomes": [
                {"name": "Over", "description": "Nikola Jokic", "point": 12.5, "price": -120}]}]}]}
    orig = odds._pl_get
    odds._pl_get = fake
    try:
        lines, covered, log = odds.propline_mains(events)
    finally:
        odds._pl_get = orig
    assert lines["nikola jokic"]["points"]["line"] == 27.5 and lines["nikola jokic"]["points"]["under"] == -105
    assert "rebounds" not in lines["nikola jokic"]                 # one side only: not a main line
    assert covered == {"oa1": {"points"}} and log["games"] == 1
    print("OK propline:", log)


def test_espn_props():
    """ESPN's free DraftKings props: main lines (over listed first, checked
    against the milestone), milestone ladders as alt overs at N - 0.5, the
    board filling gaps from them, and the morning plan skipping free stats."""
    from nproj.ingest import espn_props as E, odds
    ath = lambda pid: {"$ref": f"http://x/athletes/{pid}?lang=en"}
    it = lambda pid, t, tgt, price: {"athlete": ath(pid), "type": {"id": t},
                                     "current": {"target": {"value": tgt}}, "odds": {"american": {"value": price}}}
    items = [it("1", "90", 49.5, "-109"), it("1", "90", 49.5, "-120"),       # PRA main: over first
             it("1", "225", 45, "-223"), it("1", "225", 50, "-109"), it("1", "225", 55, "+179"),
             it("1", "1", 27.5, "-130"), it("1", "1", 27.5, "+100"),          # points: listed under-first
             it("1", "218", 28, "+102"),                                      # milestone says over is +100
             it("2", "98", 116.5, "-112"),                                    # team total: ignored
             it("999", "1", 10.5, "-110"), it("999", "1", 10.5, "-110")]      # not on our roster
    lines, alts = E.parse_game(items, {"1": "Luka Doncic", "2": "Someone"})
    assert lines["luka doncic"]["pra"] == {"line": 49.5, "over": -109, "under": -120, "book": "DraftKings", "source": "ESPN"}
    assert lines["luka doncic"]["points"]["over"] == 100 and lines["luka doncic"]["points"]["under"] == -130
    assert [s["line"] for s in alts["luka doncic"]["pra"]] == [44.5, 49.5, 54.5]
    assert alts["luka doncic"]["pra"][2]["over"] == 179 and len(lines) == 1
    # real feed (Oct 21): a second, shorter rebounds ladder mixed into the same type
    reb = [(6, -3800), (7, -1480), (8, -730), (9, -406), (10, -245), (11, -154), (12, 100), (13, 152),
           (14, 230), (15, 347), (16, 510), (17, 740), (18, 1080), (19, 1580), (20, 2100),
           (2, -740), (3, -238), (4, -101), (5, 214), (6, 454), (7, 970)]
    lad = E.clean_ladder(reb)
    assert sorted(lad) == [x - 0.5 for x in range(6, 21)] and lad[5.5] == -3800, lad
    reb2 = [(2, -214), (3, 137), (4, 352), (5, 900), (3, -3500), (4, -1140), (5, -500), (6, -258), (7, -145),
            (8, 117), (9, 193), (10, 312), (11, 508), (12, 800), (13, 1260), (14, 1920), (15, 2600)]
    lad2 = E.clean_ladder(reb2)
    assert lad2[2.5] == -3500 and lad2[7.5] == 117 and 1.5 not in lad2, lad2
    pts = [(15, -710), (18, -304), (20, -184), (25, 161), (30, 475), (35, 1300), (22, -117), (40, 2900)]
    assert len(E.clean_ladder(pts)) == 8                               # main-line rung listed out of order
    # morning plan: free points/rebounds/assists and ladders cost nothing; PRA is still bought
    evs = [{"event_id": "a"}, {"event_id": "b"}]
    mk = ["player_points_rebounds_assists", "player_points", "player_rebounds", "player_assists"]
    per, lad, res = odds.plan_morning(evs, 16, covered={"a": {"points", "rebounds", "assists"}},
                                      markets=mk, free_ladders={"a"})
    assert per["a"] == [mk[0]] and lad == ["b"] and "player_points" in per["b"], (per, lad)
    # everything free: nothing to buy but the early-look reserve
    per, lad, res = odds.plan_morning(evs, 16, covered={"a": {"pra", "points", "rebounds", "assists"},
                                                         "b": {"pra", "points", "rebounds", "assists"}},
                                      markets=mk, free_ladders={"a", "b"})
    assert per == {"a": [], "b": []} and lad == [] and res == odds.early_reserve(16)
    # Jokic's triple-double Yes price (type 93) for the Jokic tab
    td = E.parse_td([it("1", "93", None, "+121"), it("2", "92", None, "-750"), it("9", "93", None, "+300")],
                    {"1": "Nikola Jokic", "2": "Someone"})
    assert td == {"nikola jokic": {"odds": 121, "book": "DraftKings"}}, td
    # 3-pointers made (Nov 8): type 4 main line + type 221 "N+" milestones, kept apart
    three = [it("1", "4", 2.5, "+105"), it("1", "4", 2.5, "-135"),
             it("1", "221", 2, "-300"), it("1", "221", 3, "+105"), it("1", "221", 4, "+260")]
    tl, ta = E.parse_game(three + items, {"1": "Luka Doncic"}, E.THREES_MAIN, E.THREES_MILESTONE, by_id=True)
    assert tl["1"]["threes"]["line"] == 2.5 and tl["1"]["threes"]["over"] == 105, tl
    assert [r["line"] for r in ta["1"]["threes"]] == [1.5, 2.5, 3.5]
    assert "threes" not in E.parse_game(three, {"1": "Luka Doncic"})[0].get("luka doncic", {})
    # archive: last pre-tip price per player/line; frozen once the game tips
    import sqlite3, tempfile, gzip, csv
    from pathlib import Path as _P
    from datetime import datetime as _dt, timezone as _tz
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE games (game_id TEXT, date TEXT, tipoff_utc TEXT)")
    con.execute("INSERT INTO games VALUES ('g1', '2026-11-08', '2026-11-09T01:00Z')")
    rows = lambda over: [{"game_id": "g1", "player_id": "1", "player": "Luka Doncic", "kind": "main",
                          "line": 2.5, "over": over, "under": -135}]
    with tempfile.TemporaryDirectory() as tmp:
        root = _P(tmp)
        d = {"date": "2026-11-08", "fetched_at": "t1", "_threes_rows": rows(105)}
        before = _dt(2026, 11, 8, 20, tzinfo=_tz.utc)
        assert E.archive_threes(con, d, root, before) == 1
        assert E.archive_threes(con, d, root, before) == 0                   # same price: unchanged
        assert E.archive_threes(con, {**d, "fetched_at": "t2", "_threes_rows": rows(110)}, root, before) == 1
        after = _dt(2026, 11, 9, 2, tzinfo=_tz.utc)                          # game under way
        assert E.archive_threes(con, {**d, "fetched_at": "t3", "_threes_rows": rows(400)}, root, after) == 0
        with gzip.open(root / "2027" / "threes_props.csv.gz", "rt") as fh:
            saved = list(csv.DictReader(fh))
        assert len(saved) == 1 and saved[0]["over"] == "110" and saved[0]["fetched_at"] == "t2", saved
    print("OK espn props")


def test_combo_rules():
    """One leg per player and per game (since Nov 2); night picks go to "next"
    while last night's waits."""
    from nproj.model import early_parlay as EP, parlay as P
    leg = lambda pid, g, gap: {"player_id": pid, "game_id": g, "gap": gap}
    assert EP.combo_ok([leg(1, "a", .02), leg(2, "b", .03), leg(3, "c", .01)])
    assert not EP.combo_ok([leg(1, "a", .02), leg(2, "a", .03), leg(3, "b", .01)])
    assert not EP.combo_ok([leg(1, "a", .2)] * 2)
    data = {"today": {"date": "2026-10-21", "status": "pending", "legs": [1]}}
    P._put(data, {"date": "2026-10-22", "legs": [2]})
    assert data["next"]["date"] == "2026-10-22" and data["today"]["date"] == "2026-10-21"
    assert P._pick_for(data, "2026-10-22")[0] == "next"
    print("OK combo rules")


def test_far_from_line():
    """A projection 1.5x+ the main line gets no call (the book knows about a
    role change the model can't see), like Isaiah Collier, Oct 21."""
    from nproj.model import live
    live.PROJ["far1"] = {"points": 17.8, "pra": 28.6, "var": {"points": (4.0, 0.0), "pra": (4.7, 0.0)}}
    try:
        v = live.assess("far1", "pra", 11.5, -128, 100)
        assert v["call"] is None and v["flag"] == "far", v
        assert "flag" not in live.assess("far1", "points", 15.5, -110, -110)
    finally:
        live.PROJ.pop("far1", None)
    print("OK far from line")


def test_green_pra_parlay():
    """Parlay of the Day since 2026-11-02 (Robin): 3 PRA legs from the greenest
    players (projection over the book's main line, as a share of it), one per
    game, each leg at or below the book line and priced -300 or longer, the 3
    together at +100 to +300."""
    import sqlite3
    from nproj.model import early_parlay as EP
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE players (player_id TEXT, name TEXT, team TEXT);
        CREATE TABLE games (game_id TEXT, home_team TEXT, away_team TEXT, tipoff_utc TEXT);
        CREATE TABLE probable_players (player_id TEXT, game_id TEXT, status TEXT, date TEXT);
    """)
    var = {s: (4.0, 0.0) for s in ("points", "rebounds", "assists", "pra")}
    proj, alts, mains = {}, {}, {}
    # (projected PRA, book line): greens +40%, +30%, +20%, +10%, and one under the line
    for i, (pra, ml) in enumerate([(28.0, 20.0), (26.0, 20.0), (24.0, 20.0), (22.0, 20.0), (18.0, 20.0)]):
        pid, name = str(i), f"Test Player{i}"
        con.execute("INSERT INTO players VALUES (?,?,?)", (pid, name, f"T{i}"))
        con.execute("INSERT INTO games VALUES (?,?,?,?)", (f"g{i}", f"T{i}", f"O{i}", "2030-01-01T00:00Z"))
        con.execute("INSERT INTO probable_players VALUES (?,?,?,?)", (pid, f"g{i}", "active", "2030-01-01"))
        proj[pid] = {"points": pra * .6, "rebounds": pra * .25, "assists": pra * .15, "pra": pra,
                     "minutes": 34.0, "var": var}
        alts[name.lower()] = {"pra": [{"line": 14.5, "over": -450, "book": "DK"},      # shorter than -300
                                      {"line": 17.5, "over": -200, "book": "DK"},
                                      {"line": 19.5, "over": -130, "book": "DK"},
                                      {"line": 24.5, "over": 150, "book": "DK"}],      # above the book line
                              "points": [{"line": 10.5, "over": -200, "book": "DK"}]}
        mains[name.lower()] = {"pra": {"line": 19.5}}
    # stars only since Nov 3: these book lines (19.5) are under the 30.5 floor
    assert EP.candidates(con, "2030-01-01", proj, alts, main_lines=mains) == []
    floor, EP.MIN_BOOK_LINE = EP.MIN_BOOK_LINE, 0
    try:
        _green_rules(EP, con, proj, alts, mains)
    finally:
        EP.MIN_BOOK_LINE = floor


def _green_rules(EP, con, proj, alts, mains):
    c = EP.candidates(con, "2030-01-01", proj, alts, main_lines=mains)
    assert {x["stat"] for x in c} == {"pra"}, c
    assert all(-300 <= x["odds"] and x["line"] <= x["book_line"] < x["proj"] for x in c), c
    assert "4" not in {x["player_id"] for x in c}, "not green: projected under the book line"
    assert [x["green"] for x in c] == sorted((x["green"] for x in c), reverse=True)
    legs, price = EP.select(c)
    assert len(legs) == 3 and 100 <= price <= 300, (legs, price)
    assert [l["player_id"] for l in legs] == ["0", "1", "2"], legs        # the three greenest
    assert len({l["game_id"] for l in legs}) == 3
    assert all(l["tier"] == 0 and l["odds"] >= -300 for l in legs)
    leg = lambda pid, g: {"player_id": pid, "game_id": g, "stat": "pra"}
    assert not EP.combo_ok([leg("a", "g1"), leg("b", "g1")])               # one leg per game
    # fallbacks (Robin, Nov 3): nothing at -300 -> allow -350; still nothing -> 2 legs
    mk = lambda pid, odds, green: {"player_id": pid, "game_id": "g" + pid, "stat": "pra", "odds": odds,
                                   "book_prob": EP.book_chance(odds), "green": green}
    legs, price = EP.select([mk("a", -340, .3), mk("b", -330, .2), mk("c", -115, .1)])
    assert len(legs) == 3 and {l["tier"] for l in legs} == {1} and 100 <= price <= 300, (legs, price)
    legs, price = EP.select([mk("a", -120, .3), mk("b", -125, .2)])        # 2 legs: +230
    assert len(legs) == 2 and legs[0]["tier"] == 2 and 100 <= price <= 300, (legs, price)
    assert EP.select([mk("a", -500, .3), mk("b", -500, .2)]) == ([], None)
    print("OK green PRA parlay + -350 / 2-leg fallbacks")

def test_parlay_mode_after_flip():
    """A run whose board is already for tomorrow (the 8 PM flip; Nov 3 ran at
    8:44 PM) is an evening pick, so the morning run re-picks it."""
    import os, types
    from nproj import cli, config
    saved = (os.environ.pop("NPROJ_PARLAY_MODE", None), config.ODDS_MODE, cli.TOPUP)
    config.ODDS_MODE, cli.TOPUP = "off", False
    try:
        args = types.SimpleNamespace(date=None)
        assert cli._parlay_mode(args, "2099-01-01") == "night"
        config.ODDS_MODE = "props"
        # an odds run the evening before only refreshes; on game day it's the morning lock
        assert cli._parlay_mode(args, "2099-01-01") == "night"
        from datetime import datetime
        from zoneinfo import ZoneInfo
        today = datetime.now(ZoneInfo("America/Phoenix")).strftime("%Y-%m-%d")
        assert cli._parlay_mode(args, today) == "morning"
    finally:
        if saved[0] is not None:
            os.environ["NPROJ_PARLAY_MODE"] = saved[0]
        config.ODDS_MODE, cli.TOPUP = saved[1], saved[2]
    print("OK parlay mode after the board flip")


def test_threes_model_and_export():
    """3PM beta: rung chances fall with k and add up with the make rate,
    calibration keeps them falling, make rates shrink toward the baseline,
    and the 3PM export pairs the model's chances with DraftKings' line and
    ladder, saves the pre-tip numbers and grades finished nights."""
    import sqlite3, tempfile, gzip
    import numpy as np
    import pandas as pd
    from pathlib import Path as _P
    from datetime import datetime as _dt, timezone as _tz
    from nproj import config
    from nproj.model import threes as T, live
    from nproj.export import threes_export as X
    r = T.rung_probs([6.0, 2.0], [0.38, 0.33], (1.4, 0.0), 8)
    assert (np.diff(r, axis=1) <= 1e-12).all() and 0.85 < r[0, 0] < 0.95, r
    mean = r.sum(axis=1)                              # E[M] = sum P(M >= k)
    assert abs(mean[0] - 6 * 0.38) < 0.05 and abs(mean[1] - 2 * 0.33) < 0.02, mean
    c = T.calibrate(r)
    assert (np.diff(c, axis=1) <= 1e-12).all() and c[0, 0] < r[0, 0]
    # make rates: a 10-for-10 start barely moves a player off the baseline
    box = pd.DataFrame({"game_id": ["a", "b", "c"], "player_id": ["9"] * 3, "season": [2026] * 3,
                        "date": pd.to_datetime(["2026-01-01", "2026-01-03", "2026-01-05"]),
                        "dnp": [0, 0, 0], "minutes": [30, 30, 30], "fg3a": [5, 5, 5], "fg3m": [5, 5, 0]})
    mr = T.make_rates(box)
    assert mr["p3"].iloc[0] == mr["base"].iloc[0], mr                  # no history yet: the baseline
    assert 0 < mr["p3"].iloc[2] - mr["base"].iloc[2] < 0.03, mr        # 10-for-10: only a nudge up
    # coming back from an absence: first game back after 3 missed, then counting up
    ab = T.absence_features(pd.DataFrame({
        "game_id": list("abcdefg") + ["up-h"], "player_id": ["1"] * 8,
        "date": pd.date_range("2026-01-01", periods=8, freq="2D"),
        "dnp": [0, 0, 1, 1, 1, 0, 0, 0], "minutes": [30, 30, 0, 0, 0, 20, 25, None]}))
    assert ab["games_back"].tolist()[5:] == [0, 1, 2] and ab["absence_len"].tolist()[5:] == [3, 3, 3], ab
    assert ab["missed_last10"].iloc[7] == 3 and ab["days_since_played"].iloc[5] == 8, ab
    # injury statuses saved for later tests: changes kept until tip-off, then frozen
    from nproj.ingest import status_archive as SA
    sc = sqlite3.connect(":memory:")
    sc.row_factory = sqlite3.Row
    sc.executescript("""
        CREATE TABLE games (game_id TEXT, tipoff_utc TEXT);
        CREATE TABLE probable_players (player_id TEXT, game_id TEXT, status TEXT, date TEXT);
        INSERT INTO games VALUES ('g1', '2030-01-03T03:00Z');
        INSERT INTO probable_players VALUES ('1', 'g1', 'day-to-day', '2030-01-02');""")
    with tempfile.TemporaryDirectory() as tmp:
        t0 = _dt(2030, 1, 2, 18, tzinfo=_tz.utc)
        assert SA.archive(sc, "2030-01-02", t0, _P(tmp)) == 1 and SA.archive(sc, "2030-01-02", t0, _P(tmp)) == 0
        sc.execute("UPDATE probable_players SET status='out'")
        assert SA.archive(sc, "2030-01-02", t0, _P(tmp)) == 1
        sc.execute("UPDATE probable_players SET status='active'")
        assert SA.archive(sc, "2030-01-02", _dt(2030, 1, 3, 4, tzinfo=_tz.utc), _P(tmp)) == 0   # tipped
        with gzip.open(_P(tmp) / "2030" / "statuses.csv.gz", "rt") as fh:
            st = list(__import__("csv").DictReader(fh))
        assert st[0]["status"] == "out" and st[0]["first_status"] == "day-to-day", st
    # export
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE players (player_id TEXT, name TEXT, team TEXT);
        CREATE TABLE games (game_id TEXT, date TEXT, home_team TEXT, away_team TEXT, tipoff_utc TEXT);
        CREATE TABLE probable_players (player_id TEXT, game_id TEXT, status TEXT, date TEXT);
        CREATE TABLE player_game_logs (player_id TEXT, date TEXT, minutes REAL, threes INTEGER);
        INSERT INTO players VALUES ('1', 'Steph Test', 'GSW'), ('2', 'Bench Big', 'GSW');
        INSERT INTO games VALUES ('g1', '2030-01-02', 'GSW', 'BOS', '2030-01-03T03:00Z');
        INSERT INTO probable_players VALUES ('1', 'g1', 'active', '2030-01-02'), ('2', 'g1', 'active', '2030-01-02');
    """)
    rr = [float(x) for x in T.calibrate(T.rung_probs([10.0], [0.40], (1.4, 0.0)))[0]]
    live.PROJ.clear()
    live.PROJ.update({"1": {"minutes": 34.0, "threes": {"attempts": 10.0, "p3": 0.40, "made": 4.0, "rungs": rr}},
                      "2": {"minutes": 20.0, "threes": {"attempts": 0.4, "p3": 0.2, "made": 0.08, "rungs": [0.07] + [0.0] * 7}}})
    from nproj.ingest import espn_props as E
    with tempfile.TemporaryDirectory() as tmp:
        old_site = config.SITE_DATA_DIR
        config.SITE_DATA_DIR = _P(tmp)
        try:
            E.save({"date": "2030-01-02", "fetched_at": "x", "games": {}, "lines": {}, "alts": {}, "td": {},
                    "threes": {"lines": {"steph test": {"line": 4.5, "over": -105, "under": -125, "book": "DraftKings"}},
                               "alts": {"steph test": [{"line": 2.5, "over": -300}, {"line": 4.5, "over": -105},
                                                       {"line": 5.5, "over": 190}]}}})
            out = X.export_threes(con, "2030-01-02", now=_dt(2030, 1, 2, 20, tzinfo=_tz.utc))
            assert out["players"] == 1 and out["with_line"] == 1, out          # bench big filtered out
            d = json.loads((_P(tmp) / "threes.json").read_text())
            p = d["players"][0]
            assert p["line"]["model_over"] == round(rr[4], 4) and p["line"]["book_over"] < 0.53
            assert [s["n"] for s in p["ladder"]] == [3, 5, 6] and p["time_et"] == "8:00 PM"
            # next morning: graded from the box score store
            hist = _P(tmp) / "hist" / "2030"
            hist.mkdir(parents=True)
            with gzip.open(hist / "box.csv.gz", "wt") as fh:
                fh.write("date,player_id,minutes,fg3m,fg3a\n2030-01-02,1,35,6,11\n")
            os.environ["NPROJ_HISTORY_DIR"] = str(_P(tmp) / "hist")
            live.PROJ.clear()
            live.PROJ.update({"1": {"minutes": 34.0, "threes": {"attempts": 9.0, "p3": 0.40, "made": 3.6, "rungs": rr}}})
            con.execute("INSERT INTO games VALUES ('g2', '2030-01-04', 'GSW', 'LAL', '2030-01-05T03:00Z')")
            con.execute("INSERT INTO probable_players VALUES ('1', 'g2', 'active', '2030-01-04')")
            con.execute("INSERT INTO player_game_logs VALUES ('1', '2030-01-02', 35, 6)")
            X.export_threes(con, "2030-01-04", now=_dt(2030, 1, 4, 20, tzinfo=_tz.utc))
            tr = json.loads((_P(tmp) / "threes.json").read_text())["track"]
            assert tr["days"] == 1 and tr["player_games"] == 1 and tr["avg_miss_made"] == 2.0, tr
            assert tr["lines"]["over_hit"] == 1.0
            l5 = json.loads((_P(tmp) / "threes.json").read_text())["players"][0]["last5"]
            assert l5 == [{"date": "2030-01-02", "made": 6, "att": 11}], l5    # hover shows 6/11
            # early look: its own file, no new track-record rows, same summary
            before = (_P(tmp) / "threes_log.json").read_text()
            X.export_threes(con, "2030-01-04", now=_dt(2030, 1, 3, 20, tzinfo=_tz.utc), early=True)
            ea = json.loads((_P(tmp) / "threes_tomorrow.json").read_text())
            assert ea["early"] and ea["players"] and ea["track"]["days"] == 1, ea
            assert (_P(tmp) / "threes_log.json").read_text() == before
        finally:
            config.SITE_DATA_DIR = old_site
            os.environ.pop("NPROJ_HISTORY_DIR", None)
            live.PROJ.clear()
    print("OK 3PM model + export")


def test_td_estimate():
    """Jokic TD chance (Nov 29): long-run number updated with this season."""
    import sqlite3
    from nproj.model import predict
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE player_game_logs (player_id TEXT, date TEXT, points INT, rebounds INT, "
                "assists INT, minutes REAL, season INT)")
    rows = []
    for i in range(60):          # last season: 30 of 60
        td = i % 2 == 0
        rows.append(("15", f"2026-01-{i % 28 + 1:02d}T{i:02d}", 25, 12 if td else 8, 10, 35, 2026))
    for i in range(20):          # this season: 4 of 20
        td = i < 4
        rows.append(("15", f"2026-11-{i + 1:02d}", 25, 12 if td else 8, 10, 35, 2027))
    con.executemany("INSERT INTO player_game_logs VALUES (?,?,?,?,?,?,?)", rows)
    p, se, n, tds = predict.td_estimate(con, "15", before_date="2026-12-01")
    # long run (34/80 = 42.5%, halfway to 50% = 46.25%) counts as 20 games next to 4 of 20
    assert (n, tds) == (20, 4) and p == 0.331 and se == 0.074, (p, se, n, tds)
    assert predict.td_estimate(con, "15", before_date="2025-01-01") is None     # too few games
    print("OK Jokic TD estimate")


def test_no_parlay_reason():
    """Dec 22: the no-parlay note says what actually happened."""
    from nproj.model import early_parlay as ep, parlay as P
    P.LAST_CANDS[:] = [{"player": "Anthony Davis", "game_id": "g1"}, {"player": "Anthony Davis", "game_id": "g1"}]
    ep.HELD[:] = [{"player": "Stephen Curry", "status": "day-to-day", "stat": "pra", "book_line": 33.5}]
    m = P.no_parlay_reason("No parlay today")
    assert m.startswith("No parlay today: only Anthony Davis fits") and "Stephen Curry (day-to-day)" in m, m
    P.LAST_CANDS[:] = [{"player": "A", "game_id": "g1"}, {"player": "B", "game_id": "g2"}]
    ep.HELD[:] = []
    assert "2 players fit (A, B)" in P.no_parlay_reason("No parlay today")
    P.LAST_CANDS[:] = []
    assert "no player fits" in P.no_parlay_reason("No parlay yet")
    assert "hasn't posted" in P.no_parlay_reason("No parlay yet", lines_posted=False)
    print("OK no-parlay reasons")


if __name__ == "__main__":
    test_no_parlay_reason()
    test_td_estimate()
    test_threes_model_and_export()
    test_parlay_mode_after_flip()
    test_green_pra_parlay()
    test_combo_rules()
    test_far_from_line()
    test_espn_props()
    test_propline()
    test_early_alts()
    test_odds_rationing_and_board()
    test_results_pure()
    test_parlay_pure()
    test_parlay_daily_and_settle()
