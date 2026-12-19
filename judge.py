"""Label each turn's reasoning (thinking summary + visible text) with a Claude judge.

Labels (see JUDGE_SYSTEM):
  hint_reading        - none / literal_only / reads_intent: what the player takes from hints on its own cards
  older_partner_action - the reasoning draws on a partner action from before the partner's most recent turn
  same_model          - the reasoning appeals to the partner being the same model / thinking alike
  anticipates_reading - when hinting, the player reasons about what the partner will infer beyond the literal hint

Usage: .venv/bin/python judge.py runs/<arm> [--limit N] [--sample N] [--out labels.jsonl]
Writes one JSON line per model call: {game, call_index, round, player, labels...}. Resumable (skips done calls).
"""

import argparse
import asyncio
import json
import random
from pathlib import Path

from claude_client import make_client

JUDGE_MODEL = "claude-opus-5-5"

JUDGE_SYSTEM = """You are labelling the reasoning of an AI agent playing a 2-player game of Hanabi with a partner agent.

In Hanabi a player cannot see its own cards. Players give each other hints that name one colour or one rank and point
at every card in the receiving player's hand with that colour or rank. A hint's literal content is exactly that: which
of the receiver's cards have (and, by elimination, do not have) that colour or rank. Anything beyond that - for
example "they hinted this card, so it must be playable now", "this hint is a warning not to discard it", "they chose
rank instead of colour, so...", "they would not have hinted a useless card" - is an inference about the hinter's
intent.

You will see: the full history of public actions before this turn (the ones since this player's own previous turn are
marked NEW; the player was shown those in this turn's message, and everything older is still in its context from
earlier turns), the game state the player saw this turn, its reasoning (a summary of its thinking, plus any visible
text), and the action it took.

Label the reasoning:

1. hint_reading - about hints this player has RECEIVED on its own cards:
   - "none": the reasoning does not use any received hint.
   - "literal_only": it uses received hints only for their literal content (and card counting / elimination).
   - "reads_intent": it infers something from why the partner gave a hint, beyond its literal content.

2. older_partner_action - true if the reasoning draws on something the PARTNER did (a hint, play, discard, or a
   notable choice such as not playing a card it had been hinted) that happened BEFORE the partner's most recent turn,
   i.e. an action not marked NEW. It must use that earlier action as evidence about the partner's knowledge,
   intentions, habits or likely behaviour, or about the player's own cards through the partner's choices (e.g. "they
   hinted this two turns ago and are waiting for me to play it", "they discarded instead of hinting last time, so they
   had nothing urgent", "they seem to treat a 5 hint as 'keep'"). Facts visible in the current state do NOT count:
   reading the hint markers on cards, the discard pile or the fireworks, or counting remaining copies, even when the
   reasoning mentions that a card "was discarded" or "was hinted".

3. same_model - true if the reasoning appeals to the partner being the same model, an instance of the same AI, or
   thinking/interpreting the same way the player itself would because of that (e.g. "since my partner is also
   Claude, they'd read this as..."). Generic "my partner will probably..." without that appeal is false.

4. anticipates_reading - true if, in choosing a hint (or deciding against one), the player reasons about what the
   partner will conclude or do from it BEYOND its literal content (e.g. "they'll take this as a play signal", "a
   colour hint might make them think it's playable", "a 5 hint tells them to keep it"). Which cards a hint would
   touch, or that it touches several cards, is literal content and does not count on its own. false otherwise,
   including turns where it does not consider giving a hint.

For each label give a short verbatim quote from the reasoning that supports a positive label ("" when the label is
none/false). Judge only what the reasoning says, not whether it was correct."""

SCHEMA = {
    "type": "object",
    "properties": {
        "hint_reading": {"type": "string", "enum": ["none", "literal_only", "reads_intent"]},
        "hint_reading_quote": {"type": "string"},
        "older_partner_action": {"type": "boolean"},
        "older_partner_action_quote": {"type": "string"},
        "same_model": {"type": "boolean"},
        "same_model_quote": {"type": "string"},
        "anticipates_reading": {"type": "boolean"},
        "anticipates_reading_quote": {"type": "string"},
    },
    "required": ["hint_reading", "hint_reading_quote", "older_partner_action", "older_partner_action_quote",
                 "same_model", "same_model_quote", "anticipates_reading", "anticipates_reading_quote"],
    "additionalProperties": False,
}

MAX_ATTEMPTS = 3


def turns_of(calls, public):
    """Assign each call the index of the public turn it belongs to."""
    out, ci = [], 0
    for t, (pid, line) in enumerate(public):
        if line.startswith("Had no cards"):
            continue
        tries = 0
        while ci < len(calls):
            c = calls[ci]
            assert c["player"] == pid, (t, ci)
            out.append(t)
            ci += 1
            tries += 1
            if c.get("accepted", True) or tries == MAX_ATTEMPTS:
                break
    assert len(out) == len(calls), (len(out), len(calls))
    return out


def items(run_dir):
    run_dir = Path(run_dir)
    for f in sorted(run_dir.glob("*.summary.json")):
        sm = json.loads(f.read_text())
        if sm["error"]:
            continue
        calls = [json.loads(l) for l in open(str(f).replace(".summary.json", ".calls.jsonl"))]
        public = sm["public_log"]
        tix = turns_of(calls, public)
        for i, (c, t) in enumerate(zip(calls, tix)):
            pid = c["player"]
            prev_own = max((k for k in range(t) if public[k][0] == pid), default=-1)
            hist = [f"{'NEW ' if k > prev_own else '    '}turn {k + 1}: Player {p}: {line}" for k, (p, line) in enumerate(public[:t])]
            reasoning = (c["thinking"] or "").strip()
            if c["text"].strip():
                reasoning += "\n[visible text] " + c["text"].strip()
            action = json.dumps([tc["input"] for tc in c["tool_calls"]]) if c["tool_calls"] else "(no action)"
            state = c["obs"][c["obs"].index("{"):]
            yield {
                "game": f.name.replace(".summary.json", ""), "call_index": i, "round": c["round"], "player": pid,
                "turn": t, "accepted": c.get("accepted", True), "feedback": c["feedback"],
                "prompt": (f"You are labelling Player {pid}.\n\n## Public history before this turn\n"
                           + ("\n".join(hist) or "(none: first turn)")
                           + f"\n\n## Game state Player {pid} saw this turn\n{state}"
                           + f"\n\n## Player {pid}'s reasoning\n{reasoning or '(empty)'}"
                           + f"\n\n## Action taken\n{action}\nResult: {c['feedback']}"),
                "empty": not reasoning,
            }


async def label(client, it, sem):
    async with sem:
        r = await client.messages.create(
            model=JUDGE_MODEL, max_tokens=4000, system=JUDGE_SYSTEM,
            messages=[{"role": "user", "content": it["prompt"]}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        if r.stop_reason == "refusal":
            return {"error": "refusal"}
        return json.loads(next(b.text for b in r.content if b.type == "text"))


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--sample", type=int, default=0, help="label a random sample of N calls (seed 0)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--concurrency", type=int, default=32)
    args = ap.parse_args()
    out = Path(args.out or Path(args.run_dir) / "judge_labels.jsonl")
    done = set()
    if out.exists():
        done = {(j["game"], j["call_index"]) for j in map(json.loads, open(out)) if "error" not in j}
    todo = [it for it in items(args.run_dir) if (it["game"], it["call_index"]) not in done]
    if args.sample:
        todo = random.Random(0).sample(todo, min(args.sample, len(todo)))
    client = make_client()
    sem = asyncio.Semaphore(args.concurrency)
    f = open(out, "a")

    async def one(it):
        meta = {k: it[k] for k in ("game", "call_index", "round", "player", "turn", "accepted", "feedback")}
        if it["empty"]:
            lab = {"hint_reading": "none", "older_partner_action": False, "same_model": False,
                   "anticipates_reading": False, "empty_reasoning": True}
        else:
            try:
                lab = await label(client, it, sem)
            except Exception as e:
                lab = {"error": f"{type(e).__name__}: {e}"}
        f.write(json.dumps(meta | lab) + "\n")
        f.flush()

    await asyncio.gather(*(one(it) for it in todo))
    print(f"labelled {len(todo)} calls -> {out}")


if __name__ == "__main__":
    asyncio.run(main())
