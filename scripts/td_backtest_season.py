#!/usr/bin/env python3
"""Jokic triple-double chance: does updating with this season's games help?
(Nov 29, 2026; nproj/model/predict.td_estimate.)

For every Jokic game from 2024-25 on (regular season and playoffs, box
scores in history/), each version only sees the games before it:
  half80          halfway between his last-80-game TD rate and 50% (the old number)
  rate80          his last-80-game rate
  season k=K      half80 updated with this season's games, half80 counting as K games
Scores: Brier (a coin flip scores 0.2500; lower is better), by season and all.

Result (174 games, Oct 2024 - Nov 28, 2026):
  coin 0.2500 | half80 0.2502 | season k=80 0.2501 | k=40 0.2502 | k=20 0.2506
  | k=10 0.2514 | rate80 0.2559
  2026-27 so far (17 games, 4 TDs): half80 0.2389 | k=20 0.2204 | k=10 0.2151
Nothing beats a coin flip on a given night; k=20 ties overall and follows a
season like this one, so the site uses it (TD_SEASON_WEIGHT).

Run: python scripts/td_backtest_season.py [history_dir]
"""
import sys
from pathlib import Path

import pandas as pd

JOKIC = "3112335"


def main(hist="history"):
    files = sorted(Path(hist).glob("*/box.csv.gz"))
    b = pd.concat([pd.read_csv(f, dtype={"player_id": str}) for f in files])
    j = b[(b.player_id == JOKIC) & (b.minutes.fillna(0) > 0)].sort_values("date").reset_index(drop=True)
    j["td"] = ((j.points >= 10) & (j.rebounds >= 10) & (j.assists >= 10)).astype(int)
    first = j.index[j.season >= 2025].min()
    rows = []
    for i in range(first, len(j)):
        past, s = j.iloc[:i], j.season[i]
        cur = past[past.season == s]
        r80 = past.td.values[-80:].mean()
        half = (r80 + 0.5) / 2
        out = {"season": s, "y": j.td[i], "coin": 0.5, "rate80": r80, "half80": half}
        for k in (10, 20, 40, 80):
            out[f"season k={k}"] = (cur.td.sum() + k * half) / (len(cur) + k)
        rows.append(out)
    df = pd.DataFrame(rows)
    cols = [c for c in df.columns if c not in ("season", "y")]
    brier = {c: ((df[c] - df.y) ** 2) for c in cols}
    table = pd.DataFrame({c: v.groupby(df.season).mean() for c, v in brier.items()}).T
    table["all"] = pd.Series({c: v.mean() for c, v in brier.items()})
    print(f"{len(df)} games; actual TD rate by season:", df.groupby("season").y.mean().round(3).to_dict())
    print(table.round(4).sort_values("all").to_string())


if __name__ == "__main__":
    main(*sys.argv[1:])
