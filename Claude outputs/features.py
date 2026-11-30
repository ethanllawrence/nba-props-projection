"""Feature building for the PRA model, from one box-score table.

The same code builds features for training/backtesting (history/<season>/
box.csv.gz) and for tonight's slate, so the live model sees exactly what it
was tested on. Every feature for a game uses only games played BEFORE that
game's date (pandas merge_asof with allow_exact_matches=False).

Feature groups (see FEATURES at the bottom):
  player form     exponentially weighted averages over his recent games of
                  minutes, points, rebounds, assists, and the shot/usage
                  numbers behind them (FGA, 3PA, FTA, offensive/defensive
                  boards), per game and per minute, short and long memory
  role            how often he's started lately, games played this season
  schedule        days of rest, back-to-back, home/away
  game context    the betting spread and total for this game, and the
                  team's implied points (total and spread combined), which
                  covers pace, scoring environment and blowout risk
  opponent        what this opponent has been allowing per game in points,
                  rebounds, assists and shot attempts
  teammates out   minutes and shots normally taken by teammates who are
                  sitting tonight (injury/rest), which is where usage bumps
                  come from
"""
from pathlib import Path

import numpy as np
import pandas as pd

STATS = ["points", "rebounds", "assists"]
SHOT = ["fga", "fg3a", "fta", "oreb", "dreb", "tov"]
HL_SHORT, HL_LONG = 3, 12          # halflives in games for the recent-form averages


# ------------------------------------------------------------------ load ----
def load_history(root="history", seasons=None):
    root = Path(root)
    seasons = seasons or sorted(int(p.name) for p in root.iterdir()
                                if p.name.isdigit() and (p / "box.csv.gz").exists())
    box, games, props = [], [], []
    for s in seasons:
        box.append(pd.read_csv(root / str(s) / "box.csv.gz", dtype={"game_id": str, "player_id": str}))
        games.append(pd.read_csv(root / str(s) / "games.csv.gz", dtype={"game_id": str}))
        p = root / str(s) / "props.csv.gz"
        if p.exists():
            props.append(pd.read_csv(p, dtype={"game_id": str, "player_id": str}))
    box = pd.concat(box, ignore_index=True)
    games = pd.concat(games, ignore_index=True)
    props = pd.concat(props, ignore_index=True) if props else pd.DataFrame()
    for df in (box, games, props):
        if len(df):
            df["date"] = pd.to_datetime(df["date"])
    return box, games, props


# ------------------------------------------------------------ player form ----
# Teammates out (Nov 29, 2026). "box": players with a DNP row in that game's
# box score, which is what the model was first trained on. Box scores almost
# never list injured players (80-93% of DNP rows are coach's decisions), while
# tonight's rows count everyone on the injury report, including players out
# for months with their old minutes: tonight's teammates-out minutes averaged
# 56 against 22 in training, and the model projected too many 3PA (+9%) and
# PRA (+0.8 to +1.8). "recent": the same rule for both, built from who
# actually played: a teammate is out when he played for this team in the
# last OUT_WINDOW days (and not for another team since) and isn't playing
# tonight, and a coach's-decision DNP doesn't count (tonight can't know those).
OUT_MODE = "recent"
OUT_WINDOW = 21
OUT_COLS = {"out_minutes": "minutes_ewm_l", "out_fga": "fga_ewm_l", "out_points": "points_ewm_l",
            "out_assists": "assists_ewm_l", "out_rebounds": "rebounds_ewm_l"}


def _teammates_out(df, form):
    """-> DataFrame (game_id, team, out_*) under OUT_MODE "recent"."""
    rows = df[["game_id", "date", "team", "player_id", "played"]]
    # a coach's-decision DNP isn't "out": tonight's rows can't know about those
    # (they aren't on the injury report), so the box-score rows don't count them either
    reason = df["dnp_reason"] if "dnp_reason" in df else pd.Series("", index=df.index)
    benched = (df["played"] == 0) & reason.fillna("").str.contains("COACH", case=False)
    here_rows = rows[(rows["played"] == 1) | benched]
    here_by = here_rows.groupby(["game_id", "team"])["player_id"].apply(set).to_dict()
    playing = rows[rows["played"] == 1].groupby(["game_id", "team"])["player_id"].apply(set).to_dict()
    tgames = rows.drop_duplicates(["game_id", "team"])[["game_id", "team", "date"]].sort_values("date")
    window = pd.Timedelta(days=OUT_WINDOW)
    recent, where = {}, {}          # team -> {player: last date played for it}; player -> team
    pairs = []
    for d, grp in tgames.groupby("date", sort=True):
        for g in grp.itertuples(index=False):
            here = here_by.get((g.game_id, g.team), set())
            for p, last in recent.get(g.team, {}).items():
                if d - last <= window and p not in here:
                    pairs.append((g.game_id, g.team, p, d))
        for g in grp.itertuples(index=False):          # then record tonight's players
            for p in playing.get((g.game_id, g.team), set()):
                old = where.get(p)
                if old is not None and old != g.team:
                    recent.get(old, {}).pop(p, None)
                where[p] = g.team
                recent.setdefault(g.team, {})[p] = d
    if not pairs:
        return pd.DataFrame(columns=["game_id", "team"] + list(OUT_COLS))
    out = pd.DataFrame(pairs, columns=["game_id", "team", "player_id", "date"])
    out = out.join(_asof(out, form, "player_id", list(OUT_COLS.values())))
    agg = out.groupby(["game_id", "team"])[list(OUT_COLS.values())].sum(min_count=1).fillna(0)
    return agg.rename(columns={v: k for k, v in OUT_COLS.items()}).reset_index()


def _player_form(played):
    """Rolling form per player, INCLUDING each row's game. Joined later with
    strict 'before this date' matching, so a game never sees itself."""
    p = played.sort_values(["player_id", "date"]).copy()
    g = p.groupby("player_id", sort=False)
    out = p[["player_id", "date", "season"]].copy()
    cols = ["minutes"] + STATS + SHOT
    for hl, tag in ((HL_SHORT, "s"), (HL_LONG, "l")):
        for c in cols:
            out[f"{c}_ewm_{tag}"] = g[c].transform(lambda x, hl=hl: x.ewm(halflife=hl).mean())
    for c in STATS + ["fga", "fta", "fg3a", "oreb", "dreb"]:
        out[f"{c}_pm_l"] = out[f"{c}_ewm_l"] / out["minutes_ewm_l"].clip(lower=1)
        out[f"{c}_pm_s"] = out[f"{c}_ewm_s"] / out["minutes_ewm_s"].clip(lower=1)
    out["pra_ewm_s"] = out[[f"{c}_ewm_s" for c in STATS]].sum(axis=1)
    out["pra_ewm_l"] = out[[f"{c}_ewm_l" for c in STATS]].sum(axis=1)
    out["starter_rate"] = g["starter"].transform(lambda x: x.ewm(halflife=5).mean())
    out["starter_last"] = p["starter"].values
    out["minutes_last"] = p["minutes"].values
    out["minutes_sd"] = g["minutes"].transform(lambda x: x.rolling(10, min_periods=3).std())
    out["games_played"] = g.cumcount() + 1
    out["games_played_season"] = p.groupby(["player_id", "season"]).cumcount().values + 1
    # the site's current method, kept as the baseline to beat: weighted
    # average of the last 20 games, weight 0.9^k
    for c in STATS:
        out[f"{c}_baseline"] = g[c].transform(_decay_avg)
    return out


def _decay_avg(x, n=20, r=0.9):
    v = x.to_numpy(dtype=float)
    w = r ** np.arange(n)
    res = np.full(len(v), np.nan)
    for i in range(len(v)):
        seg = v[max(0, i - n + 1): i + 1][::-1]
        ww = w[: len(seg)]
        res[i] = (seg * ww).sum() / ww.sum()
    return pd.Series(res, index=x.index)


def _asof(left, right, by, cols):
    """For each left row, the latest right row for the same key strictly
    before left.date."""
    l = left.reset_index().sort_values("date")
    r = right.sort_values("date")[[by, "date"] + cols]
    m = pd.merge_asof(l, r, on="date", by=by, allow_exact_matches=False, direction="backward")
    return m.set_index("index").sort_index()[cols]


# ---------------------------------------------------------- team context ----
def _team_games(games):
    """One row per team per game with schedule and betting context."""
    games = games.copy()
    for c in ("total", "spread_home"):     # missing lines arrive as None
        games[c] = pd.to_numeric(games[c], errors="coerce")
    bad = ~games["total"].between(180, 280) | (games["spread_home"].abs() > 25)
    games.loc[bad, ["total", "spread_home"]] = np.nan   # a few feeds carry half-game or junk lines
    home = games.assign(team=games.home, opp=games.away, home_flag=1,
                        spread_team=games.spread_home)
    away = games.assign(team=games.away, opp=games.home, home_flag=0,
                        spread_team=-games.spread_home)
    tg = pd.concat([home, away], ignore_index=True)[
        ["game_id", "date", "season", "team", "opp", "home_flag", "spread_team", "total"]]
    tg = tg.sort_values(["team", "date"])
    tg = _fill_missing_lines(tg)
    tg["rest_days"] = tg.groupby("team")["date"].diff().dt.days.clip(upper=7)
    tg["b2b"] = (tg["rest_days"] == 1).astype(int)
    tg["implied_team_pts"] = (tg["total"] - tg["spread_team"]) / 2
    tg["abs_spread"] = tg["spread_team"].abs()
    return tg


HOME_EDGE = 1.5       # points of spread a home court is typically worth


def _fill_missing_lines(tg):
    """Estimate the spread and total when a game has none (ESPN drops the
    line for finished games, and a slate can be built before lines post).
    The model learned that 'no line' meant an odd game and shrank every
    projection, so a missing line is replaced by what the two teams' recent
    lines imply: each team's average spread (rating relative to the league)
    and average implied points, from games before this one only."""
    tg = tg.copy()
    g = tg.groupby("team", sort=False)
    implied = (tg["total"] - tg["spread_team"]) / 2
    tg["_imp_prev"] = implied.groupby(tg["team"]).transform(
        lambda x: x.shift().ewm(halflife=10, ignore_na=True).mean())
    tg["_sp_prev"] = g["spread_team"].transform(
        lambda x: x.shift().ewm(halflife=10, ignore_na=True).mean())
    opp = tg[["game_id", "team", "_imp_prev", "_sp_prev"]].rename(
        columns={"team": "opp", "_imp_prev": "_imp_opp", "_sp_prev": "_sp_opp"})
    tg = tg.merge(opp, on=["game_id", "opp"], how="left")
    miss = tg["total"].isna() | tg["spread_team"].isna()
    league_total = tg["total"].median() if tg["total"].notna().any() else 228.0
    est_total = (tg["_imp_prev"] + tg["_imp_opp"]).fillna(league_total)
    est_spread = (tg["_sp_prev"] - tg["_sp_opp"]).fillna(0.0)
    est_spread = est_spread + np.where(tg["home_flag"] == 1, -HOME_EDGE, HOME_EDGE)
    tg.loc[miss, "total"] = est_total[miss].round(1)
    tg.loc[miss, "spread_team"] = est_spread[miss].clip(-20, 20).round(1)
    return tg.drop(columns=["_imp_prev", "_sp_prev", "_imp_opp", "_sp_opp"]).sort_values(["team", "date"])


def _opp_allowed(played, games):
    """What each team has allowed per game, as a rolling average (including
    that game; joined strictly-before like everything else)."""
    agg = played.groupby(["game_id", "opp"], as_index=False)[STATS + ["fga", "fta", "fg3a", "oreb"]].sum()
    agg = agg.merge(games[["game_id", "date"]], on="game_id").rename(columns={"opp": "team"})
    agg = agg.sort_values(["team", "date"])
    g = agg.groupby("team")
    out = agg[["team", "date"]].copy()
    for c in STATS + ["fga", "fta", "fg3a", "oreb"]:
        out[f"opp_allowed_{c}"] = g[c].transform(lambda x: x.ewm(halflife=10).mean())
    return out


# ----------------------------------------------------------------- build ----
def build(box, games, upcoming=None):
    """-> DataFrame, one row per player-game in `box` (played or not), with
    pre-game features and the actual outcome columns.

    upcoming: optional rows for games not played yet (same columns as box,
    stats empty, `played` preset to 1 unless the player is ruled out). They
    get features from `box` only and are returned at the end of the frame;
    their games (with spread/total) must be included in `games`."""
    box = box.copy()
    box["played"] = ((box["dnp"] == 0) & (box["minutes"].fillna(0) > 0)).astype(int)
    played = box[box["played"] == 1].copy()
    for c in STATS + SHOT:
        played[c] = played[c].fillna(0)

    form = _player_form(played)
    fcols = [c for c in form.columns if c not in ("player_id", "date", "season")]
    if upcoming is not None and len(upcoming):
        box = pd.concat([box, upcoming], ignore_index=True)
    df = box.join(_asof(box, form, "player_id", fcols))

    tg = _team_games(games)
    df = df.merge(tg.drop(columns=["season", "date"]).rename(columns={"opp": "opp_tg"}),
                  on=["game_id", "team"], how="left")

    allowed = _opp_allowed(played, games)
    acols = [c for c in allowed.columns if c.startswith("opp_allowed_")]
    tmp = df[["opp", "date"]].rename(columns={"opp": "team"})
    df = df.join(_asof(tmp, allowed, "team", acols))

    # teammates sitting tonight: their usual minutes / shots / points
    if OUT_MODE == "recent":
        miss = _teammates_out(df, form)
    else:
        out_rows = df[df["played"] == 0]
        miss = out_rows.groupby(["game_id", "team"]).agg(
            out_minutes=("minutes_ewm_l", lambda x: x.fillna(0).sum()),
            out_fga=("fga_ewm_l", lambda x: x.fillna(0).sum()),
            out_points=("points_ewm_l", lambda x: x.fillna(0).sum()),
            out_assists=("assists_ewm_l", lambda x: x.fillna(0).sum()),
            out_rebounds=("rebounds_ewm_l", lambda x: x.fillna(0).sum()),
        ).reset_index()
    df = df.merge(miss, on=["game_id", "team"], how="left")
    for c in ("out_minutes", "out_fga", "out_points", "out_assists", "out_rebounds"):
        df[c] = df[c].fillna(0)
    df["month"] = df["date"].dt.month
    df["pra"] = df[STATS].sum(axis=1, min_count=3)
    return df


FEATURES = (
    [f"{c}_ewm_{t}" for c in ["minutes"] + STATS + SHOT for t in ("s", "l")]
    + [f"{c}_pm_{t}" for c in STATS + ["fga", "fta", "fg3a", "oreb", "dreb"] for t in ("s", "l")]
    + ["pra_ewm_s", "pra_ewm_l", "starter_rate", "starter_last", "minutes_last", "minutes_sd",
       "games_played", "games_played_season",
       "home_flag", "rest_days", "b2b", "spread_team", "abs_spread", "total", "implied_team_pts",
       "opp_allowed_points", "opp_allowed_rebounds", "opp_allowed_assists", "opp_allowed_fga",
       "opp_allowed_fta", "opp_allowed_fg3a", "opp_allowed_oreb",
       "out_minutes", "out_fga", "out_points", "out_assists", "out_rebounds", "month"]
)
