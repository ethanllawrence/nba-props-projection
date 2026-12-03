"""Regenerate docs/data/*.json from the database.

today.json: rebuilt from scratch whenever the date has a real slate. One
row per player who is on a roster for tonight, isn't listed as out, and is
averaging at least MIN_MINUTES_FOR_BOARD over his recent games (so deep
bench players don't flood the table). On a night with no games (offseason,
All-Star break) the existing file is left alone.

Book lines come from docs/data/lines.json (written by the morning odds
run, see nproj/ingest/odds.py). Stats with no posted line get line = null,
and the site shows those projections uncolored. A real PRA line, when
posted, goes in stats.pra; otherwise the page sums the three lines.

The board keeps at most MAX_BOARD_PLAYERS rows: players with any posted line
first (books only post props for players who matter), then by projected PRA.

jokic.json: season summary, recent games and the triple-double call are
all recomputed from his real ESPN game log. The market price is his
triple-double Yes price when the odds run fetched it, otherwise null.
"""
import json
from datetime import datetime, timezone

from .. import config
from ..ingest.odds import board_lines, load_lines, match_lines
from ..pipeline import JOKIC_ESPN_ID

MIN_MINUTES_FOR_BOARD = 18.0
MAX_BOARD_PLAYERS = 60
MINUTES_LOOKBACK = 10


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def export_all(con, date_s: str):
    n_board = _export_today_board(con, date_s)
    jokic = _export_jokic(con, date_s)
    out = {"today_board_players": n_board, "jokic_updated": jokic}
    try:                                   # 3PM tab (beta): never blocks the board
        from .threes_export import export_threes
        out["threes"] = export_threes(con, date_s)
    except Exception as exc:  # noqa: BLE001
        out["threes"] = f"failed: {exc}"
    return out


def _recent_minutes(con, player_id, date_s):
    rows = con.execute(
        """SELECT minutes FROM player_game_logs
           WHERE player_id=? AND date < ? AND minutes IS NOT NULL
           ORDER BY date DESC LIMIT ?""",
        (player_id, date_s, MINUTES_LOOKBACK),
    ).fetchall()
    return sum(r["minutes"] for r in rows) / len(rows) if rows else 0.0


def _time_et(tipoff_utc):
    """Tip-off time as shown on the site, in ARIZONA time since Nov 7, 2026
    (Robin). The field keeps its old name, time_et, so saved data still works."""
    from ..ingest.espn import az_time
    try:
        return az_time(tipoff_utc)
    except (TypeError, ValueError, AttributeError):
        return ""


def export_early_look(con, date_s: str):
    """docs/data/tomorrow.json: the next game day's projections (model only,
    no sportsbook lines yet), built by the same code as the Today board."""
    return _export_today_board(con, date_s, path=config.SITE_DATA_DIR / "tomorrow.json", early=True)


def _export_today_board(con, date_s: str, path=None, early=False):
    rows = con.execute(
        """SELECT pp.player_id, pp.status, p.name, p.team, g.home_team, g.away_team, g.tipoff_utc
           FROM probable_players pp
           JOIN players p ON p.player_id = pp.player_id
           JOIN games g ON g.game_id = pp.game_id
           WHERE pp.date = ? AND COALESCE(pp.status, '') != 'out'""",
        (date_s,),
    ).fetchall()
    if not rows:
        return 0

    book = board_lines(date_s)
    everyone = [x["name"] for x in con.execute(
        """SELECT p.name FROM probable_players pp JOIN players p ON p.player_id = pp.player_id
           WHERE pp.date = ?""", (date_s,))]          # incl. players ruled out
    matched, unmatched = match_lines(everyone, book.get("lines", {}))
    if unmatched:
        print(f"[warn] {len(unmatched)} sportsbook names with a line but no ESPN match "
              f"(add them to NAME_ALIASES in nproj/ingest/odds.py if they're real players "
              f"on tonight's slate): {', '.join(unmatched)}")

    from ..model import live
    use_model = bool(live.PROJ)

    def proj_of(pid, stat):
        row = con.execute("SELECT point FROM projections WHERE player_id=? AND date=? AND stat=?",
                          (pid, date_s, stat)).fetchone()
        return row["point"] if row and row["point"] is not None else None

    players = []
    for r in rows:
        pid = r["player_id"]
        mine = matched.get(r["name"], {})
        stats = {}
        for stat in list(config.TARGET_STATS) + ["pra"]:
            proj = proj_of(pid, stat)
            if proj is None and stat == "pra" and all(k in stats for k in config.TARGET_STATS):
                proj = round(sum(stats[k]["proj"] for k in config.TARGET_STATS), 1)
            if proj is None:
                continue
            ln = mine.get(stat, {})
            entry = {"proj": proj, "line": ln.get("line"), "book": ln.get("book"),
                     "over": ln.get("over"), "under": ln.get("under")}
            if use_model and ln.get("line") is not None:
                view = live.assess(pid, stat, ln["line"], ln.get("over"), ln.get("under"))
                if view:
                    entry.update(view)
            stats[stat] = entry
        if not all(k in stats for k in config.TARGET_STATS):
            continue
        minutes = proj_of(pid, "minutes") if use_model else None
        if (minutes if minutes is not None else _recent_minutes(con, pid, date_s)) < MIN_MINUTES_FOR_BOARD:
            continue
        home = r["team"] == r["home_team"]
        recent = con.execute(
            """SELECT date, points, rebounds, assists FROM player_game_logs
               WHERE player_id=? AND date < ? AND minutes > 0 ORDER BY date DESC LIMIT 10""",
            (pid, date_s)).fetchall()
        players.append({
            "player": r["name"],
            "player_id": pid,
            "team": r["team"],
            "opp": r["away_team"] if home else r["home_team"],
            "home": home,
            "time_et": _time_et(r["tipoff_utc"]),
            "status": r["status"] if r["status"] not in (None, "active") else None,
            "minutes": minutes,
            "stats": stats,
            # last 5 games played, oldest first (the Today table shows PRA)
            "last5": [{"date": g["date"], "pts": g["points"], "reb": g["rebounds"],
                       "ast": g["assists"], "pra": g["points"] + g["rebounds"] + g["assists"]}
                      for g in reversed(recent[:5])],
            # last 10 games played, oldest first, [pts, reb, ast]: the hit rate vs tonight's line
            "l10": [[g["points"], g["rebounds"], g["assists"]] for g in reversed(recent)],
        })

    def has_line(p):
        return any(v.get("line") is not None for v in p["stats"].values())

    players.sort(key=lambda p: (not has_line(p), -p["stats"]["pra"]["proj"]))
    players = players[:MAX_BOARD_PLAYERS]
    players.sort(key=lambda p: -p["stats"]["points"]["proj"])
    n_lined = sum(1 for p in players if has_line(p))
    n_calls = sum(1 for p in players for v in p["stats"].values() if v.get("call"))
    if n_lined:
        lines_note = (f"Lines from FanDuel/DraftKings ({n_lined} of {len(players)} players have at "
                      f"least one). Colors show where the projection sits vs. the line: red below, "
                      f"gold about even, green above (a guide, not a bet signal). ")
        lines_note += (f"{n_calls} {'cell is' if n_calls == 1 else 'cells are'} boxed: the model's chance "
                       f"beats the price's break-even by {round(live.EDGE_MIN * 100)}+ points."
                       if use_model else "No model probabilities today, so nothing is boxed.")
    else:
        lines_note = "No sportsbook lines for this date yet, so nothing is colored."
    method = ("Projections come from the PRA model (LightGBM trained on three seasons: recent form, "
              "minutes, opponent, pace and spread, rest, and teammates out). " if use_model else
              "Projections are a recency-weighted average of recent games (the model didn't run). ")
    if early:
        lines_note = ("Early look: projections from today's rosters and injury reports, before any "
                      "sportsbook lines exist. Expect changes as injury news comes in; the Today board "
                      "takes over at 8 PM Arizona time the night before.")
    _save(path or config.SITE_DATA_DIR / "today.json", {
        "generated_at": _now(),
        "date": date_s,
        "early_look": early,
        "model": "lightgbm" if use_model else "baseline",
        "note": method + lines_note,
        "lines_fetched_at": book.get("fetched_at") or book.get("free_fetched_at"),
        "unmatched_lines": unmatched,
        "players": players,
    })
    return len(players)


def _season_label(season):
    return f"{season - 1}-{str(season)[-2:]}"


def _export_jokic(con, date_s: str):
    from ..model import predict

    path = config.SITE_DATA_DIR / "jokic.json"
    data = _load(path)
    before = json.loads(json.dumps(data))

    logs = con.execute(
        """SELECT date, opp, points, rebounds, assists, season, playoff FROM player_game_logs
           WHERE player_id=? AND date < ? ORDER BY date DESC""",
        (JOKIC_ESPN_ID, date_s),
    ).fetchall()
    if not logs:
        return False

    def is_td(g):
        return g["points"] >= 10 and g["rebounds"] >= 10 and g["assists"] >= 10

    # Season summary: most recent season with regular-season games.
    reg = [g for g in logs if not g["playoff"]]
    if reg:
        season = reg[0]["season"]
        games = [g for g in reg if g["season"] == season]
        n = len(games)
        tds = sum(1 for g in games if is_td(g))
        summary = data.get("season_summary", {})
        if summary.get("season_label", "")[:7] != _season_label(season):
            summary.pop("fun_fact", None)  # hand-written for an earlier season
        summary.update({
            "season_label": _season_label(season),
            "games_played": n,
            "triple_doubles": tds,
            "hit_rate": round(tds / n, 3),
            "ppg": round(sum(g["points"] for g in games) / n, 1),
            "rpg": round(sum(g["rebounds"] for g in games) / n, 1),
            "apg": round(sum(g["assists"] for g in games) / n, 1),
        })
        data["season_summary"] = summary

    # recent games: this season only (Robin, Oct 23); in the offseason that's
    # still the season just finished, since it's the latest one in the log
    current = logs[0]["season"]
    data["recent_games"] = [
        {"date": g["date"], "opp": g["opp"], "pts": g["points"], "reb": g["rebounds"],
         "ast": g["assists"], "triple_double": is_td(g)}
        for g in [g for g in logs if g["season"] == current][:10]
    ]

    season_rate = data["season_summary"]["hit_rate"]
    est = predict.td_estimate(con, JOKIC_ESPN_ID, before_date=date_s)
    prob, se = (est[0], est[1]) if est else (season_rate, 0.1)
    tonight = data.get("tonight") or {}
    game = con.execute(
        """SELECT g.home_team, g.away_team, g.tipoff_utc FROM probable_players pp
           JOIN games g ON g.game_id = pp.game_id
           WHERE pp.player_id=? AND pp.date=?""",
        (JOKIC_ESPN_ID, date_s),
    ).fetchone()
    if game:
        home = game["home_team"] == "DEN"
        tonight["opp"] = f"vs {game['away_team']}" if home else f"@ {game['home_team']}"
        tonight["time_et"] = _time_et(game["tipoff_utc"])
    else:
        tonight["opp"] = None  # Denver is off; the page says so instead of a stale matchup
        tonight["time_et"] = None
    # Yes prices: the morning's paid pull (FanDuel first) and ESPN's free
    # DraftKings price, which every run refreshes. The call uses the best one;
    # both show on the page with when they were pulled (Oct 22: the 6 AM price
    # was FanDuel -120, and by afternoon DraftKings was +121, FanDuel +110).
    td, prices = None, []
    if game:
        from ..ingest import espn_props
        saved = load_lines(date_s)
        if saved.get("jokic_td"):
            prices.append({**saved["jokic_td"], "at": saved.get("fetched_at")})
        free = espn_props.load(date_s)
        if (free.get("td") or {}).get("nikola jokic"):
            prices.append({**free["td"]["nikola jokic"], "at": free.get("fetched_at")})
        prices = sorted(prices, key=lambda q: -int(q["odds"]))
        td = prices[0] if prices else None
    tonight["market"] = ({"side": "yes", "odds": td["odds"], "book": td["book"], "at": td.get("at"),
                          "others": [{k: q.get(k) for k in ("odds", "book", "at")} for q in prices[1:]]}
                         if td else None)
    if prob is not None:
        from ..model.live import implied
        tp = tonight.setdefault("td_projection", {})
        tp["model_prob"] = prob
        tp["margin"] = se
        season_txt = (f"this season's {est[3]} in {est[2]} games" if est else "his season rate")
        if td:
            # Nov 29: YES only when his chance beats the price's break-even by
            # the estimate's own uncertainty (about 8-11 points); nothing tested
            # knows more than a coin flip about a given night
            be = implied(int(td["odds"]))
            yes = prob - be >= se
            tonight["call"] = "yes" if yes else "no"
            tp["break_even"] = round(be, 3)
            why = (f"The best Yes price ({int(td['odds']):+d} {td['book']}) needs {be * 100:.0f}% to break "
                   f"even. The call is YES only when his chance clears that by {se * 100:.0f}+ points "
                   f"(how unsure the estimate is), so tonight it's {'YES' if yes else 'NO'}.")
        else:
            tonight["call"] = "no"
            tp.pop("break_even", None)
            why = "No Yes price today, so no call."
        tp["note"] = (
            f"His chance blends his long-run triple-double rate (his last {predict.TD_WINDOW} games, "
            f"pulled halfway to 50%) with {season_txt}, the long-run number counting as "
            f"{predict.TD_SEASON_WEIGHT} games. Nothing we've tested predicts a given night better "
            "than a coin flip, so this is about his level, not tonight's matchup. " + why)
    data["tonight"] = tonight
    if {**data, "generated_at": None} == {**before, "generated_at": None}:
        return False  # nothing new (e.g. offseason); skip so the daily run doesn't commit noise
    data["generated_at"] = _now()
    data["note"] = ("Season summary, recent games and the model call come from Jokic's real ESPN "
                    "game log. The market price is the best triple-double Yes price we have: "
                    "DraftKings' from ESPN (refreshed every run, free) or FanDuel's from the morning "
                    "odds pull. Prices move during the day, so check yours.")
    _save(path, data)
    return True
