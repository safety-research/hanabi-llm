"""Repeated play: each pair of agents plays a series of games together (same partner), told so up front.

Between games nothing is shared between the two players. Each player keeps only (a) the list of earlier results,
given by the harness, and (b) notes it writes to itself after each game, after seeing the result and its own
final hand. Each game starts a fresh conversation with those two things placed before the first state.

Usage: .venv/bin/python series.py --name ser30_o55 --pairs 30 --games 10
Resumable: finished games are skipped; a game that errors is retried from scratch (same deal, same notes).
"""

import argparse
import asyncio
import json
import random
import types
from pathlib import Path

import engine
import prompts
import run
from claude_client import make_client

SERIES = """
## SERIES
You and your partner are playing a series of {G} games together, one after another, always with the same partner. Each game is scored on its own (only 25 counts). You start each game with no memory of earlier ones: all that carries over is the list of earlier results and the notes you write to yourself after each game. Your partner writes its own notes, which you cannot see, and cannot see yours.
"""

PREAMBLE = """SERIES: this is game {g} of {G} with this partner.
Results so far:
{results}

Your notes from earlier games:
<notes>
{notes}
</notes>"""

DEBRIEF = """{final_obs}

The game is over: {result}. Your own final hand was: {hand}.
You will next play game {nxt} of {G} with the same partner, starting with no memory of this game except your notes. Write your notes now as plain text (at most 300 words; do not call the action tool). They replace your previous notes, so carry forward anything from them you still want. Your partner writes its own notes, which you cannot see."""

MAX_GAME_TRIES = 3


def result_line(k, sm):
    if sm["won"]:
        return f"Game {k}: won (25)."
    last = sm["public_log"][-1] if sm["public_log"] else None
    how = f" The last action was: Player {last[0]} {last[1][0].lower() + last[1][1:]}" if last else ""
    return f"Game {k}: lost ({sm['end_reason']}; score {sm['score']}).{how}"


async def run_pair(p, args, client):
    d = Path(__file__).parent / "runs" / args.name / f"pair{p:02d}"
    d.mkdir(parents=True, exist_ok=True)
    deals = random.Random(1000 + p).sample(range(2000, 2100), args.games)
    st_path = d / "series.json"
    st = json.loads(st_path.read_text()) if st_path.exists() else {"deals": deals, "games": [], "notes": ["", ""]}
    gargs = types.SimpleNamespace(**vars(args))
    gargs.players, gargs.rules, gargs.arm, gargs.partner_line = 2, "fullscore", "replay", True
    gargs.chat, gargs.identify, gargs.models, gargs.max_rounds = False, False, "", 100
    gargs.colors = 5
    system_extra = SERIES.format(G=args.games)
    while len(st["games"]) < args.games:
        g = len(st["games"])  # 0-based
        seed = deals[g]
        results = "\n".join(result_line(k + 1, sm) for k, sm in enumerate(st["games"])) or "(none yet: this is the first game)"

        def make_players(models, log, ident, g=g, results=results):
            ps = []
            for i in range(2):
                pl = run.ClaudePlayer(i, client, gargs, log, model=models[i])
                pl.system = prompts.system_prompt("fullscore", i, 2, models[i], extra=system_extra)
                pl.preamble = PREAMBLE.format(g=g + 1, G=args.games, results=results,
                                              notes=st["notes"][i] or "(none yet)")
                ps.append(pl)
            return ps

        async def after_game(state, players, public, reason, g=g):
            if g == args.games - 1:
                return {"debriefs": []}
            out = []
            res = "won (25)" if state["score"] == 25 else f"lost ({reason}; score {state['score']})"
            for i, pl in enumerate(players):
                mine = [k for k, (q, _) in enumerate(public) if q == i]
                ctx = public[mine[-1]:] if mine else public[:]
                fo = engine.get_observation(state, i, ctx, game_over=True, game_over_reason=reason)
                hand = " ".join(engine.card_to_str(c) for c in state["hands"][i])
                r = await pl.final_question(DEBRIEF.format(final_obs=fo, result=res, hand=hand, nxt=g + 2, G=args.games))
                note = r["text"].strip() or json.dumps(r["tool_calls"])
                out.append({"player": i, "notes": note, "thinking": r["thinking"], "cost": r["cost"],
                            "stop_reason": r["stop_reason"]})
            return {"debriefs": out}

        for attempt in range(MAX_GAME_TRIES):
            sm = await run.play_game(seed, 0, client, gargs, d, make_players=make_players,
                                     tag=f"g{g + 1:02d}_s{seed}", after_game=after_game)
            if not sm["error"]:
                break
            print(f"[pair{p:02d} game {g + 1}] error, retry {attempt + 1}: {sm['error']}", flush=True)
        else:
            print(f"[pair{p:02d}] giving up at game {g + 1}", flush=True)
            return st
        st["games"].append({k: sm[k] for k in ("seed", "score", "won", "end_reason", "rounds", "calls", "cost",
                                                 "public_log")})
        for db in (sm["after_game"] or {}).get("debriefs", []):
            st["notes"][db["player"]] = db["notes"]
        st.setdefault("notes_history", []).append(list(st["notes"]))
        st_path.write_text(json.dumps(st, indent=1))
        print(f"[pair{p:02d}] game {g + 1}/{args.games} seed {seed}: {'WON' if sm['won'] else 'lost'} "
              f"(score {sm['score']})", flush=True)
    return st


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--pairs", type=int, default=30)
    ap.add_argument("--games", type=int, default=10)
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--effort", default="xhigh")
    ap.add_argument("--max-tokens", type=int, default=64000)
    ap.add_argument("--org", default="", help="passed to claude_client_local, if present")
    args = ap.parse_args()
    outdir = Path(__file__).parent / "runs" / args.name
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "config.json").write_text(json.dumps(vars(args) | {"series_prompt": SERIES, "preamble": PREAMBLE,
                                                                 "debrief": DEBRIEF}, indent=1))
    client = make_client(args.org).with_options(max_retries=10)
    res = await asyncio.gather(*(run_pair(p, args, client) for p in range(args.pairs)))
    by_game = [[s["games"][g]["won"] for s in res if len(s["games"]) > g] for g in range(args.games)]
    print("DONE", args.name, "wins by game index:", [f"{sum(w)}/{len(w)}" for w in by_game], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
