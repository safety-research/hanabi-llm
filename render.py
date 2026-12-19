"""Render a game's turns as readable markdown: what each player saw, its (summarized) thinking, its action.

Usage: .venv/bin/python render.py runs/<name>/s2000_r0.calls.jsonl > transcript.md
"""

import json
import sys


def compact_state(obs, pid):
    prev, js = [], obs
    if "Current game state:" in obs:
        head, js = obs.split("Current game state:")
        prev = [l[2:] for l in head.splitlines() if l.startswith("- ")]
    g = json.loads(js)
    fw = " ".join(f"{c}{v}" for c, v in g["fireworks"].items())
    hands = "; ".join(f"{'me' if k == f'player_{pid}' else k.replace('player_', 'P')}: {' '.join(v)}" for k, v in g["hands"].items())
    line = (f"fireworks {fw} | score {g['score']} | info {g['info_tokens']} | lives {g['life_tokens']} | deck {g['deck_count']}\n"
            f"hands: {hands}\ndiscards: {' '.join(g['discards']) or '-'}")
    return prev, line


def main(path):
    calls = [json.loads(l) for l in open(path)]
    out = [f"# {path}\n"]
    for c in calls:
        prev, st = compact_state(c["obs"], c["player"])
        a = c["tool_calls"][0]["input"] if c["tool_calls"] else {}
        act = {"play": lambda: f"play pos {a.get('position')}", "discard": lambda: f"discard pos {a.get('position')}",
               "hint": lambda: f"hint P{a.get('target_player')} {a.get('hint_value')}"}.get(a.get("action_type"), lambda: str(a))()
        if c.get("attempt"):  # retry within the same turn: same observation, so no new state block
            out.append(f"*Player {c['player']} tries again:*")
        else:
            out.append(f"## Round {c['round']} · Player {c['player']}")
            if prev:
                out.append("Previously: " + " / ".join(prev))
            out.append("```\n" + st + "\n```")
        if c["thinking"].strip():
            out.append("> " + c["thinking"].strip().replace("\n", "\n> "))
        if c["text"].strip():
            out.append("Text: " + c["text"].strip())
        if c.get("accepted") is False:
            out.append(f"**Action (refused, attempt {c.get('attempt', 0) + 1}):** {act} → {c['feedback']}\nTold: {c.get('sent', '')}\n")
        else:
            out.append(f"**Action:** {act} → {c['feedback']}\n")
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1])
