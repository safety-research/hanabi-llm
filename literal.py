"""Replay logged games and score each play against what the hints *literally* allowed.

For every play we compute the acting player's literal knowledge of that card:
  - positive and negative information from every hint the card received (tracked through hand shifts),
  - minus card identities whose every copy is visible to the player (other hands, discards, fireworks).
"Literal success probability" = share of the remaining copies of still-possible identities that are
playable (ignores correlations between the player's own unknown cards, like the Convention Gap paper's
first-order version). A play is "literally certain" when that probability is 1.

Also checks that re-executing the logged actions reproduces the logged feedback.

Usage: .venv/bin/python literal.py runs/<name> [...]
"""

import json
import statistics as st
import sys
from pathlib import Path

import engine

COPIES = {r: n for r, n in zip(range(5), (3, 2, 2, 2, 1))}
ALL_IDS = {(c, r) for c in range(5) for r in range(5)}


def visible_remaining(state, pid):
    """Copies of each identity not visible to pid (could be in pid's hand or the deck)."""
    rem = {(c, r): COPIES[r] for c, r in ALL_IDS}
    for card in state["discard_pile"]:
        rem[card] -= 1
    for ci, col in enumerate(engine.COLORS):
        for r in range(state["fireworks"][col]):
            rem[(ci, r)] -= 1
    for p, hand in enumerate(state["hands"]):
        if p != pid:
            for card in hand:
                if card is not None:
                    rem[card] -= 1
    return rem


def playable(state, ident):
    c, r = ident
    return state["fireworks"][engine.COLORS[c]] == r  # rank index r is playable when level == r


def analyze_game(calls, seed, n):
    state = engine.initialize_game(seed, n)
    hs = len(state["hands"][0])
    know = [[set(ALL_IDS) for _ in range(hs)] for _ in range(n)]
    plays, mismatches = [], 0
    for c in calls:
        pid = c["player"]
        args = [tc["input"] for tc in c["tool_calls"] if tc["name"] == "action"]
        if not c["tool_calls"]:
            continue
        a = args[0] if len(args) == 1 else None
        rec = None
        if a and a.get("action_type") == "play" and a.get("position") is not None:
            pos = int(a["position"])
            if 0 <= pos < hs and state["hands"][pid][pos] is not None:
                rem = visible_remaining(state, pid)
                poss = {i: rem[i] for i in know[pid][pos] if rem[i] > 0}
                tot = sum(poss.values())
                p_lit = sum(v for i, v in poss.items() if playable(state, i)) / tot if tot else 0.0
                rec = {"p_literal": p_lit, "certain": p_lit == 1.0}
                card = state["hands"][pid][pos]
                rec["success"] = playable(state, card)
                kc = state["colors_revealed"][pid][pos] is not None
                kr = state["ranks_revealed"][pid][pos] is not None
                rec["positive"] = {(1, 1): "color+rank", (0, 1): "rank only", (1, 0): "color only", (0, 0): "nothing"}[(kc, kr)]
        fb = engine.execute_action(state, pid, args)
        if fb != c["feedback"]:
            mismatches += 1
        if rec:
            plays.append(rec)
        # update knowledge only for actions that changed the state
        if a and not fb.startswith(("Tried", "Attempted", "Invalid", "Submitted", "Did not")) and len(args) == 1:
            t = a.get("action_type")
            if t == "hint":
                tp, hv = int(a["target_player"]), str(a["hint_value"])
                for slot in range(hs):
                    card = state["hands"][tp][slot]
                    if card is None:
                        continue
                    if hv in engine.COLORS:
                        ci = engine.COLORS.index(hv)
                        know[tp][slot] = {i for i in know[tp][slot] if (i[0] == ci) == (card[0] == ci)}
                    else:
                        ri = int(hv) - 1
                        know[tp][slot] = {i for i in know[tp][slot] if (i[1] == ri) == (card[1] == ri)}
            elif t in ("play", "discard") and not (fb.endswith("Game Over")):
                pos = int(a["position"])
                know[pid] = know[pid][:pos] + know[pid][pos + 1:] + [set(ALL_IDS)]
    return plays, mismatches


def main(dirs):
    for d in map(Path, dirs):
        cfg = json.loads((d / "config.json").read_text())
        allp, mism = [], 0
        for f in sorted(d.glob("*.calls.jsonl")):
            seed = int(f.name.split("_")[0][1:])
            calls = [json.loads(l) for l in open(f)]
            p, m = analyze_game(calls, seed, cfg["players"])
            allp += p
            mism += m
        cert = [p for p in allp if p["certain"]]
        unc = [p for p in allp if not p["certain"]]
        print(f"\n=== {d.name}: {len(allp)} plays; replay feedback mismatches: {mism}")
        print(f"literally certain plays: {len(cert)}/{len(allp)} = {len(cert) / len(allp):.0%}; "
              f"their failures: {sum(not p['success'] for p in cert)}")
        if unc:
            succ = sum(p["success"] for p in unc) / len(unc)
            plit = st.mean(p["p_literal"] for p in unc)
            print(f"uncertain plays: {len(unc)}; actual success {succ:.0%} vs mean literal success probability {plit:.0%} "
                  f"(gap {100 * (succ - plit):+.0f} pp)")
            for lo, hi in ((0, .34), (.34, .67), (.67, 1.0)):
                b = [p for p in unc if lo <= p["p_literal"] < hi]
                if b:
                    print(f"   literal p in [{lo:.2f},{hi:.2f}): n={len(b)}, actual success {sum(p['success'] for p in b) / len(b):.0%}")


if __name__ == "__main__":
    main(sys.argv[1:])
