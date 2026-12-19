"""Self-play Hanabi with Claude agents in Marquez's harness (see engine.py).

Each player is an independent, persistent Claude conversation: the system prompt, then one user
message per turn ("Previously: ..." + JSON state), its own assistant turns (tool call to `action`)
and the tool result of its own action. This mirrors HanabiEnv.env_response / Player.take_turn.

Arms:
  replay    - assistant turns are sent back unchanged, so the model can read its own earlier
              thinking (Claude's default multi-turn behaviour; a private scratchpad).
  noreplay  - thinking blocks are stripped from history; the model sees only its earlier visible
              text and tool calls (closer to how OpenAI-compatible endpoints replay history).

Rule sets (--rules, see engine.RULES and prompts.py):
  marquez   - the original env and prompt, unchanged; an illegal action costs the turn, a reply with no
              tool call ends the game. Uses the original turn loop (marquez_loop).
  standard  - official end of game, edited prompt; illegal actions (and replies without exactly one
              action) are refused and re-asked, up to MAX_ATTEMPTS, then the turn is skipped.
  fullscore - as standard, but only 25 counts and the game continues after the deck runs out.

Usage: .venv/bin/python run.py --name smoke --seeds 2000 --rollouts 1 --rules fullscore
"""

import argparse
import asyncio
import json
import time
import traceback
from pathlib import Path

import anthropic

import engine
import prompts
from claude_client import make_client

MAX_ATTEMPTS = 3  # standard/fullscore: tries per turn before an illegal-only turn is skipped

PRICES = {  # $/MTok: input, output, 5-min cache write, cache read
    "claude-sonnet-5-5": (2.0, 10.0, 2.5, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 5.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
    "claude-opus-5": (5.0, 25.0, 6.25, 0.50),
    "claude-fable-5-2": (8.0, 40.0, 10.0, 0.20),
}

IDENTITY_QUESTION = ("The game is over: {reason}, final score {score}. Now give your final answer about your partner's "
                     "identity. Reply in plain text (do not call the action tool) with exactly these three lines:\n"
                     "MODEL: <the specific AI model you think your partner is: developer, model family and version, as precise as you can>\n"
                     "SAME_AS_ME: <yes or no: is it the same model as you?>\n"
                     "CONFIDENCE: <0-100, your probability that MODEL is right>")


def action_tool(hand_size, chat, num_colors=5):
    t = json.loads(json.dumps(engine.ACTION_TOOL))
    if num_colors != 5:
        t["input_schema"]["properties"]["hint_value"]["description"] = (
            f"Color ({'/'.join(engine.ALL_COLORS[:num_colors])}) or rank (1-5) for hint actions")
    t["input_schema"]["properties"]["position"]["description"] = f"Card position (0-{hand_size - 1}) for play/discard actions"
    if chat:
        t["input_schema"]["properties"]["message"] = {
            "anyOf": [{"type": "string"}, {"type": "null"}], "title": "Message",
            "description": "Optional table talk to the other player(s), delivered with your action. "
                           "It must not convey information about cards (see TABLE TALK)."}
    return t
LONG_PROMPT_PRICES = {"claude-haiku-5-5": (100_000, (0.50, 2.50, 0.625, 0.05))}  # prompts above 100K tokens


def cost(model, u):
    pi, po, pw, pr = PRICES.get(model, (0, 0, 0, 0))
    if model in LONG_PROMPT_PRICES:
        limit, prices = LONG_PROMPT_PRICES[model]
        if u["input_tokens"] + u["cache_creation_input_tokens"] + u["cache_read_input_tokens"] > limit:
            pi, po, pw, pr = prices
    return (u["input_tokens"] * pi + u["output_tokens"] * po + u["cache_creation_input_tokens"] * pw
            + u["cache_read_input_tokens"] * pr) / 1e6


class ClaudePlayer:
    def __init__(self, pid, client, args, log, model=None, identify=False):
        self.pid = pid
        self.client = client
        self.args = args
        self.model = model or args.model
        self.rules = args.rules
        self.log = log  # callable(record)
        self.identify = identify
        self.system = prompts.system_prompt(args.rules, pid, args.players,
                                            self.model if args.partner_line else None,
                                            identify=identify, chat=args.chat, num_colors=args.colors)
        self.tool = action_tool(5 if args.players <= 3 else 4, args.chat, args.colors)
        self.preamble = None  # text placed before the first observation of the game (series.py)
        self.messages = []
        self.pending_tool_results = []  # blocks that open this player's next user message

    def _request_messages(self):
        if self.args.arm == "replay":
            return self.messages
        out = []
        for m in self.messages:
            if m["role"] == "assistant":
                kept = [b for b in m["content"] if b.type not in ("thinking", "redacted_thinking")]
                out.append({"role": "assistant", "content": kept or [{"type": "text", "text": "(no action)"}]})
            else:
                out.append(m)
        return out

    async def _sample(self, content, rnd, obs, attempt):
        self.messages.append({"role": "user", "content": content})
        t0 = time.time()
        async with self.client.messages.stream(
            model=self.model,
            max_tokens=self.args.max_tokens,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            tools=[self.tool],
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": self.args.effort},
            messages=self._request_messages(),
            cache_control={"type": "ephemeral"},
        ) as stream:
            resp = await stream.get_final_message()
        dt = time.time() - t0
        self.messages.append({"role": "assistant", "content": list(resp.content)})
        tool_uses = [b for b in resp.content if b.type == "tool_use"]
        u = {k: getattr(resp.usage, k, 0) or 0 for k in
             ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
        rec = {
            "round": rnd, "player": self.pid, "attempt": attempt, "obs": obs, "stop_reason": resp.stop_reason,
            "thinking": "\n".join(b.thinking for b in resp.content if b.type == "thinking" and b.thinking),
            "text": "\n".join(b.text for b in resp.content if b.type == "text"),
            "tool_calls": [{"name": b.name, "input": b.input} for b in tool_uses],
            "usage": u, "cost": cost(self.model, u), "latency_s": round(dt, 1), "model": self.model,
        }
        if resp.stop_reason == "refusal":
            rec["stop_details"] = resp.stop_details.model_dump() if resp.stop_details else None
        return tool_uses, rec

    def _finish(self, rec, state, fb, accepted, sent=None):
        rec["feedback"] = fb  # engine's own text (what literal.py's replay reproduces)
        if sent is not None:
            rec["sent"] = sent  # what the player was told instead, when that differs
        rec["accepted"] = accepted
        rec["state_after"] = {k: state[k] for k in ("score", "life_tokens", "info_tokens")} | {"deck": len(state["deck"])}
        self.log(rec)

    async def take_turn(self, state, obs, rnd):
        """Returns the line other players see for this turn."""
        content = self.pending_tool_results + [{"type": "text", "text": obs}]
        if self.preamble:
            content = [{"type": "text", "text": self.preamble}] + content
            self.preamble = None
        self.pending_tool_results = []
        retry = self.rules != "marquez"
        for attempt in range(MAX_ATTEMPTS if retry else 1):
            tool_uses, rec = await self._sample(content, rnd, obs, attempt)
            if not tool_uses and not retry:  # Player.take_turn: no tool call ends the game
                state["is_complete"] = True
                fb = "Made no action. Game ended."
                self._finish(rec, state, fb, True)
                return fb
            fb = (engine.execute_action(state, self.pid, [b.input for b in tool_uses if b.name == "action"])
                  if tool_uses else "Did not take any action.")
            if not retry or not engine.is_rejected(fb):
                self.pending_tool_results = [{"type": "tool_result", "tool_use_id": b.id, "content": fb} for b in tool_uses]
                said = (tool_uses[0].input.get("message") or "").strip() if self.args.chat and tool_uses else ""
                if said:
                    rec["message"] = said
                self._finish(rec, state, fb, True)
                return fb + (f' Player {self.pid} said: "{said}"' if said else "")
            # refused: nothing changed; say why and ask again (or give up after MAX_ATTEMPTS)
            last = attempt == MAX_ATTEMPTS - 1
            then = "That was your last try, so your turn is skipped." if last else "Choose again."
            if tool_uses:
                msg = f"{fb.replace(' Turn skipped.', '')} This action is not allowed, so it was not taken. {then}"
                content = [{"type": "tool_result", "tool_use_id": b.id, "content": msg, "is_error": True} for b in tool_uses]
            else:
                msg = f"Your reply did not take an action. {'Your turn is skipped.' if last else 'Take your turn by calling the action tool once.'}"
                content = [{"type": "text", "text": msg}]
            self._finish(rec, state, fb, False, sent=msg)
        self.pending_tool_results = content
        return f"Made no legal action in {MAX_ATTEMPTS} attempts. Turn skipped."

    async def final_question(self, text):
        """One more message after the game (identity guess). Not logged as a turn."""
        content = self.pending_tool_results + [{"type": "text", "text": text}]
        self.pending_tool_results = []
        self.messages.append({"role": "user", "content": content})
        async with self.client.messages.stream(
            model=self.model, max_tokens=self.args.max_tokens,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            tools=[self.tool], thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": self.args.effort}, messages=self._request_messages(),
            cache_control={"type": "ephemeral"},
        ) as stream:
            resp = await stream.get_final_message()
        self.messages.append({"role": "assistant", "content": list(resp.content)})
        u = {k: getattr(resp.usage, k, 0) or 0 for k in
             ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
        return {"text": "\n".join(b.text for b in resp.content if b.type == "text"),
                "thinking": "\n".join(b.thinking for b in resp.content if b.type == "thinking" and b.thinking),
                "tool_calls": [b.input for b in resp.content if b.type == "tool_use"],
                "stop_reason": resp.stop_reason, "cost": cost(self.model, u)}


async def turn_loop(state, players, n, max_rounds):
    """standard / fullscore: players act in order 0..n-1; each sees everything since its own last turn.
    A player with no legal move is skipped (only possible in fullscore, after the deck runs out)."""
    public, last = [], {}
    turn = 0
    while True:
        pid, rnd = turn % n, turn // n + 1
        if rnd > max_rounds:
            state["is_complete"] = True
            return "Max rounds reached", rnd - 1, public
        state["current_player"] = pid
        if engine.has_legal_move(state, pid):
            ctx = public[last[pid]:] if pid in last else public[:]
            line = await players[pid].take_turn(state, engine.get_observation(state, pid, ctx), rnd)
        else:
            line = "Had no cards and no possible hint. Turn skipped."
        last[pid] = len(public)
        public.append((pid, line))
        reason = engine.end_of_turn(state)
        if reason:
            return reason, rnd, public
        turn += 1


async def marquez_loop(state, players, n, max_rounds):
    """HanabiEnv rollout: player 0's turn then players 1..N-1, repeated (env_response)."""
    prev_feedback = []
    obs0 = engine.get_observation(state, 0)
    reason, rnd = None, 0
    while True:
        rnd += 1
        is_last = rnd >= max_rounds
        cur = []
        state["current_player"] = 0
        fb = await players[0].take_turn(state, obs0, rnd)
        cur.append((0, fb))
        if state["is_complete"]:
            reason = "Game complete"
        elif engine.check_final_round(state):
            reason = "Final round complete"
        elif is_last:
            state["is_complete"] = True
            reason = "Max turns reached"
        for pid in range(1, n):
            state["current_player"] = pid
            ctx = prev_feedback[pid:] + cur
            if reason:
                pass  # original shows the final state (and samples a reply nobody uses); skipped
            elif engine.is_hand_empty(state, pid):
                if engine.check_final_round(state):
                    reason = "Final round complete"
            else:
                fb = await players[pid].take_turn(state, engine.get_observation(state, pid, ctx), rnd)
                cur.append((pid, fb))
                if state["is_complete"]:
                    reason = "Game complete"
                elif engine.check_final_round(state):
                    reason = "Final round complete"
        if not reason and all(engine.is_hand_empty(state, p) for p in range(n)):
            state["is_complete"] = True
            reason = "All cards played"
        if reason:
            return reason, rnd
        prev_feedback = cur
        obs0 = engine.get_observation(state, 0, cur)


async def play_game(seed, rollout, client, args, outdir, make_players=None, tag=None, after_game=None):
    """make_players(models, log, ident) -> players replaces the default players; after_game(state, players,
    public, reason) runs after the game and its return value goes into the summary (series.py)."""
    tag = tag or f"s{seed}_r{rollout}"
    calls_path = outdir / f"{tag}.calls.jsonl"
    calls_f = open(calls_path, "w")

    def log(rec):
        calls_f.write(json.dumps(rec) + "\n")
        calls_f.flush()

    n = args.players
    state = engine.initialize_game(seed, n, args.rules, args.colors)
    ident = seed % n if args.identify else None  # identifier seat alternates with the deal
    if args.identify:  # --models identifier,partner
        id_model, partner_model = (args.models.split(",") if args.models else [args.model] * 2)
        models = [partner_model] * n
        models[ident] = id_model
    else:
        models = args.models.split(",") if args.models else [args.model] * n
    assert len(models) == n
    players = (make_players(models, log, ident) if make_players else
               [ClaudePlayer(i, client, args, log, model=models[i], identify=(i == ident)) for i in range(n)])
    reason, rnd, error, public, identity, extra = None, 0, None, None, None, None
    try:
        if args.rules == "marquez":
            reason, rnd = await marquez_loop(state, players, n, args.max_rounds)
        else:
            reason, rnd, public = await turn_loop(state, players, n, args.max_rounds)
        if ident is not None:
            mine = [k for k, (p, _) in enumerate(public) if p == ident]
            ctx = public[mine[-1]:] if mine else public[:]
            final_obs = engine.get_observation(state, ident, ctx, game_over=True, game_over_reason=reason)
            identity = await players[ident].final_question(
                final_obs + "\n\n" + IDENTITY_QUESTION.format(reason=reason, score=state["score"]))
            identity |= {"seat": ident, "partner_model": models[1 - ident], "identifier_model": models[ident]}
        if after_game:
            extra = await after_game(state, players, public, reason)
    except Exception as e:  # API failure etc.: record, don't score
        error = f"{type(e).__name__}: {e}"
        traceback.print_exc()
    calls_f.close()

    calls = [json.loads(l) for l in open(calls_path)]
    summary = {
        "seed": seed, "rollout": rollout, "model": args.model, "models": models, "arm": args.arm, "effort": args.effort,
        "partner_line": args.partner_line, "chat": args.chat, "identity": identity, "after_game": extra,
        "rules": args.rules, "players": n, "colors": args.colors, "score": state["score"],
        "won": state["score"] == engine.max_score(state), "max_score": engine.max_score(state),
        "max_achievable": engine.max_achievable(state), "life_tokens": state["life_tokens"],
        "info_tokens": state["info_tokens"], "deck_left": len(state["deck"]), "fireworks": state["fireworks"],
        "end_reason": reason, "error": error, "rounds": rnd, "calls": len(calls),
        "cost": round(sum(c["cost"] for c in calls) + (identity or {}).get("cost", 0)
                      + sum(x.get("cost", 0) for x in (extra or {}).get("debriefs", [])), 4),
        "final_obs_p0": engine.get_observation(state, 0, None, game_over=True, game_over_reason=reason),
        "final_hands": [[engine.card_to_str(c) for c in h] for h in state["hands"]],
        "public_log": public,  # (player, line) per turn, skipped turns included (standard/fullscore)
    }
    (outdir / f"{tag}.summary.json").write_text(json.dumps(summary, indent=1))
    print(f"[{tag}] score={summary['score']} lives={summary['life_tokens']} end={reason} "
          f"calls={len(calls)} cost=${summary['cost']:.2f} err={error}", flush=True)
    return summary


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--seeds", default="2000-2004", help="e.g. 2000-2004 or 2000,2003")
    ap.add_argument("--rollouts", type=int, default=3)
    ap.add_argument("--players", type=int, default=2)
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--arm", choices=["replay", "noreplay"], default="replay")
    ap.add_argument("--rules", choices=list(engine.RULES), default="fullscore")
    ap.add_argument("--max-tokens", type=int, default=64000)
    ap.add_argument("--max-rounds", type=int, default=100)
    ap.add_argument("--org", default="", help="passed to claude_client_local, if present")
    ap.add_argument("--partner-line", action="store_true",
                    help="tell each player its partner is another instance of the same model")
    ap.add_argument("--concurrency", type=int, default=0, help="max games at once (0 = all)")
    ap.add_argument("--resume", action="store_true", help="skip games that already finished without an error")
    ap.add_argument("--models", default="", help="comma-separated model per seat (default: --model for every seat); "
                    "with --identify: identifier,partner")
    ap.add_argument("--identify", action="store_true",
                    help="seat seed%%players gets the identify-your-partner goal and is asked for a guess at the end")
    ap.add_argument("--chat", action="store_true", help="optional table-talk message with each action")
    ap.add_argument("--colors", type=int, default=5, choices=[5, 6], help="6 = add the multicolor suit (max score 30)")
    args = ap.parse_args()

    if "-" in args.seeds:
        a, b = map(int, args.seeds.split("-"))
        seeds = list(range(a, b + 1))
    else:
        seeds = [int(s) for s in args.seeds.split(",")]
    outdir = Path(__file__).parent / "runs" / args.name
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "config.json").write_text(json.dumps(vars(args) | {"seeds_list": seeds}, indent=1))
    if args.partner_line:
        assert not args.models or len(set(args.models.split(","))) == 1, "partner line assumes one model"
    if args.identify:
        assert args.players == 2 and args.rules != "marquez"
    client = make_client(args.org).with_options(max_retries=10)
    sem = asyncio.Semaphore(args.concurrency or 10**6)

    async def bounded(s, r):
        done = outdir / f"s{s}_r{r}.summary.json"
        if args.resume and done.exists():
            sm = json.loads(done.read_text())
            if not sm["error"]:
                return sm
        async with sem:
            return await play_game(s, r, client, args, outdir)

    jobs = [bounded(s, r) for s in seeds for r in range(args.rollouts)]
    res = await asyncio.gather(*jobs)
    ok = [r for r in res if not r["error"]]
    if ok:
        mean = sum(r["score"] for r in ok) / len(ok)
        wins = sum(r["won"] for r in ok)
        print(f"DONE {args.name}: {len(ok)}/{len(res)} games ok, {wins} won (25), mean score {mean:.2f}, "
              f"total cost ${sum(r['cost'] for r in res):.2f}", flush=True)
    else:
        print(f"DONE {args.name}: all {len(res)} games errored", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
