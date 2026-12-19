"""Summarize judge labels (judge.py) per arm and relate them to play outcomes.

Usage: .venv/bin/python label_stats.py runs/<arm> [runs/<arm2> ...]
"""

import json
import random
import statistics as st
import sys
from pathlib import Path

from compare import load

LABELS = ("reads_intent", "anticipates_reading", "older_partner_action", "same_model")


def flag(x, k):
    return x["hint_reading"] == "reads_intent" if k == "reads_intent" else bool(x.get(k))


def spearman(a, b):
    def rank(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(o):
            j = i
            while j + 1 < len(o) and v[o[j + 1]] == v[o[i]]:
                j += 1
            for k in range(i, j + 1):
                r[o[k]] = (i + j) / 2
            i = j + 1
        return r
    ra, rb = rank(a), rank(b)
    ma, mb = st.mean(ra), st.mean(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** .5
    return cov / den if den else float("nan")


def main(dirs):
    for d in dirs:
        d = Path(d)
        cfg, games = load(d)
        lab = [json.loads(l) for l in open(d / "judge_labels.jsonl")]
        lab = [x for x in lab if "error" not in x]
        n = len(lab)
        print(f"\n=== {d.name} ({cfg['model']}, effort {cfg['effort']}, partner_line={cfg.get('partner_line', False)}): {n} labelled calls, "
              f"{sum(bool(x.get('empty_reasoning')) for x in lab)} with empty reasoning")
        used = [x for x in lab if x["hint_reading"] != "none"]
        print(f"  uses a received hint: {len(used)} ({len(used) / n:.0%}); of those, reads intent: "
              f"{sum(x['hint_reading'] == 'reads_intent' for x in used)} ({sum(x['hint_reading'] == 'reads_intent' for x in used) / max(1, len(used)):.0%})")
        for k in LABELS:
            m = sum(flag(x, k) for x in lab)
            print(f"  {k}: {m}/{n} calls ({m / n:.1%}); games with at least one: "
                  f"{len({x['game'] for x in lab if flag(x, k)})}/{len(games)}")
        # plays: success by hint reading on that turn
        plays = [x for x in lab if x["accepted"] and x["feedback"].startswith(("Successfully played", "Played "))]
        for hr in ("reads_intent", "literal_only", "none"):
            p = [x for x in plays if x["hint_reading"] == hr]
            ok = sum(x["feedback"].startswith("Successfully") for x in p)
            print(f"  plays with hint_reading={hr}: {len(p)}, succeeded {ok} ({ok / max(1, len(p)):.0%})")
        # per game: label rate vs how long 25 stayed reachable
        by_game = {}
        for x in lab:
            by_game.setdefault(x["game"], []).append(x)
        keys = [k for k in games if f"s{k[0]}_r{k[1]}" in by_game]
        surv = [games[k]["before"] for k in keys]
        won = [games[k]["sm"]["won"] for k in keys]
        for k in LABELS:
            rate = [st.mean(flag(x, k) for x in by_game[f"s{g[0]}_r{g[1]}"]) for g in keys]
            if len(set(rate)) < 2:
                continue
            w = [r for r, ww in zip(rate, won) if ww]
            print(f"  per game, {k} rate vs actions while 25 reachable: Spearman {spearman(rate, surv):+.2f} (n={len(keys)}); "
                  f"mean rate in won games {st.mean(w) if w else float('nan'):.1%} vs all {st.mean(rate):.1%}")
        # a few random positive examples per label
        rng = random.Random(0)
        for k in LABELS:
            pos = [x for x in lab if flag(x, k)]
            qk = "hint_reading_quote" if k == "reads_intent" else f"{k}_quote"
            for x in rng.sample(pos, min(3, len(pos))):
                print(f"    e.g. {k} [{x['game']} r{x['round']} P{x['player']}]: {x.get(qk, '')[:220]}")


if __name__ == "__main__":
    main(sys.argv[1:])
