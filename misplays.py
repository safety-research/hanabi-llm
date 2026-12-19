"""For each misplay: the hint(s) that touched the card, the hinter's reasoning when giving it, and the player's reasoning."""
import json, random, sys
from pathlib import Path
import engine

def run(d, k, seed0=0):
    out = []
    cfg = json.loads((Path(d) / "config.json").read_text())
    for f in sorted(Path(d).glob("*.calls.jsonl")):
        seed = int(f.name.split("_")[0][1:]); n = cfg["players"]
        st = engine.initialize_game(seed, n); hs = len(st["hands"][0])
        touched = [[[] for _ in range(hs)] for _ in range(n)]
        calls = [json.loads(l) for l in open(f)]
        for idx, c in enumerate(calls):
            pid = c["player"]; args = [t["input"] for t in c["tool_calls"] if t["name"] == "action"]
            a = args[0] if len(args) == 1 else {}
            pos = a.get("position")
            before = None
            if a.get("action_type") == "play" and pos is not None and 0 <= int(pos) < hs:
                before = touched[pid][int(pos)]
            fb = engine.execute_action(st, pid, args)
            if fb.startswith("Played "):
                out.append({"game": f.name.split(".")[0], "round": c["round"], "player": pid, "result": fb,
                            "hints_on_card": [(calls[i]["round"], calls[i]["player"], calls[i]["feedback"], (calls[i]["thinking"] or calls[i]["text"])[-500:]) for i in before],
                            "player_reasoning": (c["thinking"] or c["text"])[-600:]})
            ok = not fb.startswith(("Tried", "Attempted", "Invalid", "Submitted", "Did not"))
            if ok and a.get("action_type") == "hint":
                tp, hv = int(a["target_player"]), str(a["hint_value"])
                for s in range(hs):
                    card = st["hands"][tp][s]
                    if card is not None and ((hv in engine.COLORS and card[0] == engine.COLORS.index(hv)) or (hv.isdigit() and card[1] == int(hv) - 1)):
                        touched[tp][s] = touched[tp][s] + [idx]
            elif ok and a.get("action_type") in ("play", "discard") and not fb.endswith("Game Over"):
                p = int(pos); touched[pid] = touched[pid][:p] + touched[pid][p + 1:] + [[]]
    random.Random(seed0).shuffle(out)
    if k < 0:
        return out
    print(f"{len(out)} misplays in {d}; showing {k} random")
    nohint = sum(not m["hints_on_card"] for m in out); print(f"misplays of never-hinted cards: {nohint}")
    for m in out[:k]:
        print(json.dumps(m, indent=1)[:2500]); print()
if __name__ == "__main__":
    run(sys.argv[1], int(sys.argv[2]))
