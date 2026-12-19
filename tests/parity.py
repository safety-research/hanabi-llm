"""Parity test: replays random actions through the original environment and engine.py and compares every observation
and feedback string.

Usage: python tests/parity.py <dir containing the original `hanabi` package> <this repo>
(the original needs `verifiers`; it is the `hanabi` package from PrimeIntellect-ai/prime-environments or the
Prime Intellect environments hub.)
"""
import sys, random, copy, json
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
from hanabi.hanabi import HanabiEnv
import engine
mism = 0; games = 0; actions = 0
for n in (2, 3, 4, 5):
    env = HanabiEnv(num_train_examples=2, num_eval_examples=2, num_players=n)
    for seed in range(200):
        so = env._initialize_game(seed); so["is_complete"] = False
        se = engine.initialize_game(seed, n)
        rng = random.Random(seed * 7 + n)
        fb = []
        for step in range(150):
            pid = step % n
            for p in range(n):
                if env.get_observation(so, p, fb) != engine.get_observation(se, p, fb):
                    mism += 1; print("OBS MISMATCH", n, seed, step, p); break
            kind = rng.choice(["play", "discard", "hint", "hint"])
            a = dict(action_type=kind, position=rng.randint(-1, 5), target_player=rng.randint(-1, n), hint_value=rng.choice(list("RYGWB12345") + ["Red", "7"]))
            o = env.action(game_state=so, player_id=pid, **a)
            e = engine.action(se, pid, **a)
            actions += 1
            if o != e: mism += 1; print("FB MISMATCH", n, seed, step, a, o, e)
            from hanabi.utils import check_final_round as cfo
            if cfo(so) != engine.check_final_round(se): mism += 1; print("FINAL MISMATCH")
            fb = [(pid, o)]
            if so.get("is_complete") or se["is_complete"]:
                if bool(so.get("is_complete")) != se["is_complete"]: mism += 1; print("END MISMATCH")
                break
        keys = ["deck", "hands", "fireworks", "info_tokens", "life_tokens", "discard_pile", "colors_revealed", "ranks_revealed", "score", "final_round_turns"]
        if any(so[k] != se[k] for k in keys): mism += 1; print("STATE MISMATCH", n, seed)
        games += 1
print(f"games={games} actions={actions} mismatches={mism}")
