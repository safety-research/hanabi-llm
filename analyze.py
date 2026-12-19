"""Summarize runs: per-game outcomes, action mix, and what the player knew about cards it played.

Usage: .venv/bin/python analyze.py runs/<name> [runs/<name2> ...]
"""

import json
import math
import statistics as st
import sys
from pathlib import Path

import engine


def kind(fb):
    if fb.startswith("Successfully played"):
        return "play_ok"
    if fb.startswith("Played "):
        return "misplay"
    if fb.startswith("Discarded"):
        return "discard"
    if fb.startswith("Gave hint"):
        return "hint"
    if fb.startswith("Made no action"):
        return "no_action"
    return "invalid"


def own_knowledge(obs, pid, pos):
    js = obs[obs.index("{"):] if "Current game state:" not in obs else obs.split("Current game state:")[1]
    hand = json.loads(js)["hands"][f"player_{pid}"]
    k = hand[pos] if 0 <= pos < len(hand) else "??"
    c, r = k[0] != "?", k[1] != "?"
    return {(True, True): "color+rank", (False, True): "rank only", (True, False): "color only", (False, False): "nothing"}[(c, r)]


def game_stats(calls):
    s = {"play_ok": 0, "misplay": 0, "discard": 0, "hint": 0, "invalid": 0, "no_action": 0}
    play_know = {}
    for c in calls:
        k = kind(c["feedback"])
        s[k] += 1
        if k in ("play_ok", "misplay"):
            pos = c["tool_calls"][0]["input"].get("position")
            kn = own_knowledge(c["obs"], c["player"], int(pos))
            play_know.setdefault(kn, [0, 0])
            play_know[kn][0 if k == "play_ok" else 1] += 1
    return s, play_know


def wilson(k, n, z=1.96):
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, c - h), min(1.0, c + h)


def doom_trace(calls, seed, n):
    """Replay accepted actions. Returns (doom, after_deck): the first action after which 25 was no longer
    reachable (last copy discarded or misplayed, or the third life lost), and how many actions were taken
    with the deck already empty."""
    s = engine.initialize_game(seed, n)  # replaying needs only execute_action, which no rule set changes
    doom, after_deck = None, 0
    phase = {"before": [0, 0], "after": [0, 0]}  # [plays, misplays] before / after 25 became unreachable
    for c in calls:
        if not c["tool_calls"]:
            continue
        deck_before = len(s["deck"])
        fb = engine.execute_action(s, c["player"], [t["input"] for t in c["tool_calls"] if t["name"] == "action"])
        if engine.is_rejected(fb):
            continue
        after_deck += deck_before == 0
        if fb.startswith(("Successfully played", "Played ")):
            ph = phase["after" if doom else "before"]
            ph[0] += 1
            ph[1] += fb.startswith("Played ")
        if doom is None and (s["life_tokens"] <= 0 or engine.max_achievable(s) < 25):
            cause = ("third life lost" if s["life_tokens"] <= 0 else
                     "discarded last copy" if fb.startswith("Discarded") else "misplayed last copy")
            doom = {"round": c["round"], "player": c["player"], "cause": cause, "deck": len(s["deck"]),
                    "feedback": fb, "max_after": engine.max_achievable(s)}
    return doom, after_deck, phase


def main(dirs):
    for d in map(Path, dirs):
        cfg = json.loads((d / "config.json").read_text())
        rows, know_tot = [], {}
        for f in sorted(d.glob("*.summary.json")):
            sm = json.loads(f.read_text())
            calls = [json.loads(l) for l in open(str(f).replace(".summary.json", ".calls.jsonl"))]
            s, pk = game_stats(calls)
            for k, (a, b) in pk.items():
                know_tot.setdefault(k, [0, 0])
                know_tot[k][0] += a
                know_tot[k][1] += b
            out = sum(c["usage"]["output_tokens"] for c in calls)
            doom, after_deck, phase = doom_trace(calls, sm["seed"], cfg["players"])
            rows.append(sm | s | {"out_tok_per_call": out / max(1, len(calls)), "doom": doom, "after_deck": after_deck, "phase": phase,
                                  "refused": sum(c.get("accepted") is False for c in calls)})
        if not rows:
            continue
        rules = cfg.get("rules", "marquez")
        print(f"\n=== {d.name}: {cfg['model']} rules={rules} arm={cfg['arm']} effort={cfg['effort']} players={cfg['players']}")
        print(f"{'game':>10} {'score':>5} {'lives':>5} {'deck':>4} {'end':<22} {'turns':>5} {'ok':>3} {'mis':>3} {'hint':>4} {'disc':>4} {'inv':>3} {'out/call':>8} {'cost':>6}")
        for r in rows:
            print(f"s{r['seed']}_r{r['rollout']:<3} {r['score']:>5} {r['life_tokens']:>5} {r['deck_left']:>4} {str(r['end_reason'] or r['error'])[:22]:<22} "
                  f"{r['calls']:>5} {r['play_ok']:>3} {r['misplay']:>3} {r['hint']:>4} {r['discard']:>4} {r['invalid'] + r['no_action']:>3} "
                  f"{r['out_tok_per_call']:>8.0f} {r['cost']:>6.2f}")
        ok = [r for r in rows if not r["error"]]
        sc = [r["score"] for r in ok]
        strict = [0 if r["life_tokens"] <= 0 else r["score"] for r in ok]
        sem = st.stdev(sc) / len(sc) ** 0.5 if len(sc) > 1 else float("nan")
        print(f"mean score {st.mean(sc):.2f} ± {sem:.2f} (s.e., n={len(sc)}); strict (0 on strikeout) {st.mean(strict):.2f}; "
              f"strikeouts {sum(r['life_tokens'] <= 0 for r in ok)}/{len(ok)}; cost ${sum(r['cost'] for r in rows):.2f}")
        print("plays by what the player knew about the card (success / misplay):",
              ", ".join(f"{k}: {a}/{b}" for k, (a, b) in sorted(know_tot.items())))
        wins = sum(r["score"] == 25 for r in ok)
        lo, hi = wilson(wins, len(ok))
        print(f"won (25): {wins}/{len(ok)} (95% Wilson CI {lo:.0%}-{hi:.0%}); refused attempts {sum(r['refused'] for r in rows)}; "
              f"actions after the deck ran out: mean {st.mean(r['after_deck'] for r in ok):.1f}")
        for ph in ("before", "after"):
            p_, m_ = sum(r["phase"][ph][0] for r in ok), sum(r["phase"][ph][1] for r in ok)
            print(f"plays {ph} 25 became unreachable: {p_}, misplayed {m_} ({m_ / max(1, p_):.0%})")
        for r in rows:
            dm = r["doom"]
            what = (f"25 lost in round {dm['round']} (deck {dm['deck']}): {dm['cause']} - P{dm['player']} {dm['feedback'][:60]}"
                    if dm else "25 still reachable at the end" + (" (WON)" if r["score"] == 25 else ""))
            print(f"   s{r['seed']}_r{r['rollout']}: score {r['score']:>2}, {r['after_deck']:>2} actions after deck-out; {what}")


if __name__ == "__main__":
    main(sys.argv[1:])
