"""Compare fullscore arms played on the same deals (seed-paired).

Usage: .venv/bin/python compare.py runs/<armA> runs/<armB> ...
Per arm: win rate, how 25 was lost (and when), what the discarder knew, cost and reasoning length,
and how often the reasoning mentions the partner being the same model. Then paired differences
between consecutive arms in how long 25 stayed reachable.
"""

import json
import math
import random
import re
import statistics as st
import sys
from pathlib import Path

import engine
from analyze import own_knowledge, wilson

SAME_MODEL = re.compile(r"same model|instance of|another instance|\bClaude\b|\bSonnet\b|\bHaiku\b|like me\b|"
                        r"as I would|I would (?:do|give|play|interpret|read)|thinks? like", re.I)
CONVENTION = re.compile(r"convention", re.I)


def info_tokens(obs):
    js = obs[obs.index("{"):]
    return json.loads(js)["info_tokens"]


def trace(calls, seed, n, rules="fullscore", colors=5):
    """Replay accepted actions. Returns dict: doom (or None), accepted actions before doom (all of them
    if 25 never became unreachable), and details of the action that lost 25."""
    s = engine.initialize_game(seed, n, rules, colors)
    acc = 0
    last_obs = {}  # player -> obs at its last accepted action
    for c in calls:
        if not c["tool_calls"]:
            continue
        fb = engine.execute_action(s, c["player"], [t["input"] for t in c["tool_calls"] if t["name"] == "action"])
        if engine.is_rejected(fb):
            continue
        acc += 1
        if s["life_tokens"] <= 0 or engine.max_achievable(s) < engine.max_score(s):
            d = {"round": c["round"], "player": c["player"], "deck": len(s["deck"]), "feedback": fb, "actions": acc - 1}
            if s["life_tokens"] <= 0:
                d["cause"] = "third life lost"
            else:
                card = re.search(r"(?:Discarded|Played) ([RYGWBM][1-5])", fb).group(1)
                verb = "discarded" if fb.startswith("Discarded") else "misplayed"
                d["cause"] = f"{verb} {'a 5' if card[1] == '5' else 'last copy (2-4)'}"
                d["card"] = card
            if fb.startswith("Discarded"):
                pos = int(c["tool_calls"][0]["input"]["position"])
                d["knew"] = own_knowledge(c["obs"], c["player"], pos)
                partner = (c["player"] - 1) % n
                d["partner_had_token"] = info_tokens(last_obs[partner]) > 0 if partner in last_obs else None
            return d, acc - 1
        last_obs[c["player"]] = c["obs"]
    return None, acc


def load(d):
    d = Path(d)
    cfg = json.loads((d / "config.json").read_text())
    games = {}
    for f in sorted(d.glob("*.summary.json")):
        sm = json.loads(f.read_text())
        if sm["error"]:
            continue
        calls = [json.loads(l) for l in open(str(f).replace(".summary.json", ".calls.jsonl"))]
        doom, before = trace(calls, sm["seed"], cfg["players"], cfg.get("rules", "marquez"), cfg.get("colors", 5))
        games[(sm["seed"], sm["rollout"])] = {"sm": sm, "calls": calls, "doom": doom, "before": before}
    return cfg, games


def describe(name, cfg, games):
    g = list(games.values())
    n = len(g)
    wins = sum(x["sm"]["won"] for x in g)
    lo, hi = wilson(wins, n)
    print(f"\n=== {name}: {cfg['model']} effort={cfg['effort']} partner_line={cfg.get('partner_line', False)}  (n={n} games)")
    print(f"won: {wins}/{n} = {wins / n:.1%} (95% Wilson CI {lo:.1%}-{hi:.1%})")
    ends = {}
    for x in g:
        ends[x["sm"]["end_reason"]] = ends.get(x["sm"]["end_reason"], 0) + 1
    print("end reasons:", ends)
    dooms = [x["doom"] for x in g if x["doom"]]
    causes = {}
    for dm in dooms:
        causes[dm["cause"]] = causes.get(dm["cause"], 0) + 1
    print("how 25 was lost:", dict(sorted(causes.items(), key=lambda kv: -kv[1])))
    disc = [dm for dm in dooms if dm["feedback"].startswith("Discarded")]
    if disc:
        knew = {}
        for dm in disc:
            knew[dm["knew"]] = knew.get(dm["knew"], 0) + 1
        pt = [dm["partner_had_token"] for dm in disc if dm["partner_had_token"] is not None]
        print(f"  losing discards: discarder knew {knew}; partner had a hint token on its previous turn in {sum(pt)}/{len(pt)}")
    if dooms:
        rounds = sorted(dm["round"] for dm in dooms)
        decks = sorted(dm["deck"] for dm in dooms)
        print(f"  round 25 was lost: median {st.median(rounds)}, quartiles {rounds[len(rounds) // 4]}-{rounds[3 * len(rounds) // 4]}; "
              f"cards left in deck: median {st.median(decks)}")
    before = [x["before"] for x in g]
    print(f"accepted actions while 25 was still reachable: mean {st.mean(before):.1f} ± {st.stdev(before) / n ** .5:.1f} (s.e.)")
    sc = [x["sm"]["score"] for x in g]
    print(f"score when the game ended: mean {st.mean(sc):.2f} ± {st.stdev(sc) / n ** .5:.2f}")
    calls = [c for x in g for c in x["calls"]]
    plays = [c for c in calls if c["feedback"].startswith(("Successfully played", "Played "))]
    mis = sum(c["feedback"].startswith("Played ") for c in plays)
    print(f"misplays: {mis}/{len(plays)} plays ({mis / max(1, len(plays)):.1%}); refused attempts {sum(c.get('accepted') is False for c in calls)}")
    out = [c["usage"]["output_tokens"] for c in calls]
    print(f"model calls {len(calls)} ({len(calls) / n:.1f}/game); output tokens/call median {st.median(out):.0f}, mean {st.mean(out):.0f}; "
          f"latency/call mean {st.mean(c['latency_s'] for c in calls):.1f}s; cost ${sum(x['sm']['cost'] for x in g):.2f} "
          f"(${sum(x['sm']['cost'] for x in g) / n:.3f}/game)")
    sm_ = sum(bool(SAME_MODEL.search(c["thinking"] + c["text"])) for c in calls)
    cv = sum(bool(CONVENTION.search(c["thinking"] + c["text"])) for c in calls)
    print(f"reasoning mentions partner-as-same-model terms in {sm_}/{len(calls)} calls ({sm_ / len(calls):.1%}); "
          f"'convention' in {cv} ({cv / len(calls):.1%})")


def paired(na, ga, nb, gb, reps=10000):
    seeds = sorted(set(ga) & set(gb))
    diff = [gb[s]["before"] - ga[s]["before"] for s in seeds]
    rng = random.Random(0)
    boots = sorted(st.mean(rng.choice(diff) for _ in diff) for _ in range(reps))
    wa = {s for s in seeds if ga[s]["sm"]["won"]}
    wb = {s for s in seeds if gb[s]["sm"]["won"]}
    only_a, only_b = len(wa - wb), len(wb - wa)
    k, m = min(only_a, only_b), only_a + only_b
    p = min(1.0, 2 * sum(math.comb(m, i) for i in range(k + 1)) / 2 ** m) if m else 1.0  # exact McNemar
    print(f"{nb} vs {na} on {len(seeds)} shared deals: actions while 25 reachable {st.mean(diff):+.1f} "
          f"(95% paired bootstrap CI {boots[int(.025 * reps)]:+.1f} to {boots[int(.975 * reps)]:+.1f}); "
          f"wins only in {na}: {only_a}, only in {nb}: {only_b} (exact McNemar p={p:.2f})")


def main(dirs):
    arms = [(Path(d).name, *load(d)) for d in dirs]
    for name, cfg, games in arms:
        describe(name, cfg, games)
    print()
    for (na, _, ga), (nb, _, gb) in zip(arms, arms[1:]):
        paired(na, ga, nb, gb)


if __name__ == "__main__":
    main(sys.argv[1:])
