# hanabi-llm

Claude models playing the cooperative card game [Hanabi](https://en.wikipedia.org/wiki/Hanabi_(card_game)) with each other: the harness, every game transcript, and the analysis scripts behind a LessWrong post on how well they coordinate.

The harness started as a port of [Marquez's Hanabi environment](https://nphard.io/2026/02/23/hanabi.html) ([source](https://github.com/PrimeIntellect-ai/prime-environments/tree/main/environments/hanabi), Apache-2.0); the port reproduces the original exactly on 800 random games. Most experiments use a variant in which only a perfect score counts, running out of the deck doesn't end the game, and the game ends as soon as a perfect score becomes impossible.

## Results

Two-player, five-color self-play unless stated. "Same model" means each player was told its partner is another instance of the same model. Intervals are 95% Wilson intervals.

| Run (`transcripts/…`) | Model | Effort | Setting | Won |
|---|---|---|---|---|
| `fs100_h55_xhigh_partner` | Haiku 5.5 | xhigh | same model | 1/100 (0.2–5%) |
| `fs100_s55_high` | Sonnet 5.5 | high | | 1/100 (0.2–5%) |
| `fs100_s55_xhigh` | Sonnet 5.5 | xhigh | | 13/100 (8–21%) |
| `fs100_s55_xhigh_partner` | Sonnet 5.5 | xhigh | same model | 16/100 (10–24%) |
| `fs50_o5_xhigh_partner` | Opus 5 | xhigh | same model | 21/50 (29–56%) |
| `fs100_o55_xhigh_partner` | Opus 5.5 | xhigh | same model | 46/100 (37–56%) |
| `fs100_o55_chat_xhigh_partner` | Opus 5.5 | xhigh | same model, table talk allowed | 42/100 (33–52%) |
| `fs100_o55_4p_xhigh_partner` | Opus 5.5 | xhigh | same model, 4 players | 76/100 (67–83%) |
| `c6_100_o55_xhigh_partner` | Opus 5.5 | xhigh | same model, 6 colors (perfect = 30) | 26/100 (18–35%) |
| `c6_50_o55_4p_xhigh_partner` | Opus 5.5 | xhigh | same model, 6 colors, 4 players | 25/50 (37–63%) |
| `ser30_o55_xhigh` | Opus 5.5 | xhigh | same model, 30 pairs × 10-game series with private notes | 130/300 (38–49%) |
| `id30_o55_vs_o55` | Opus 5.5 + Opus 5.5 | xhigh | Opus 5.5 asked to identify its partner | 11/30 |
| `id30_o55_vs_f52` | Opus 5.5 + Fable 5.2 | xhigh | Opus 5.5 asked to identify its partner | 9/30 |
| `id30_o55_vs_s55` | Opus 5.5 + Sonnet 5.5 | xhigh | Opus 5.5 asked to identify its partner | 9/30 |

Also included: `s55_replay` and `s55_noreplay` (Sonnet 5.5 under Marquez's original rules and prompt, scored on points, with and without its own earlier reasoning replayed to it; 15 games each) and `fs_replay` (the first 15-game run of the variant, played before games ended early once a perfect score was impossible).

`examples/` has a few games rendered as readable markdown, one pair's notes across a 10-game series, and every final answer from the identification runs.

## Running

```bash
pip install -r requirements.txt     # Python 3.11+
export ANTHROPIC_API_KEY=...        # or `ant auth login`; any credential the Anthropic SDK picks up
python run.py --name my_run --seeds 2000-2009 --rollouts 1 --model claude-opus-5-5 --effort xhigh --partner-line
```

The runs above used these options (all with `--rules fullscore --arm replay --rollouts 1`, the defaults apart from `--rollouts`):

| Setting | Options |
|---|---|
| Two-player baseline | `--seeds 2000-2099 --model <model> --effort <effort>` |
| Told the partner is the same model | add `--partner-line` |
| Table talk | add `--chat` |
| Four players | add `--players 4` |
| Six colors | add `--colors 6` |
| Partner identification | `--seeds 2000-2029 --identify --models claude-opus-5-5,<partner model>` |
| 10-game series | `python series.py --name ser30 --pairs 30 --games 10 --model claude-opus-5-5 --effort xhigh` |
| Marquez's original rules | `--rules marquez --seeds 2000-2004 --rollouts 3 --arm replay` (or `noreplay`) |

Games with the same seed and the same number of players and colors get the same deal, so runs are paired by deal. `--resume` skips finished games, and `--concurrency` caps how many games run at once.

## Transcripts

Each `transcripts/<run>.tar.gz` unpacks to `<run>/`. Untar them into `runs/` to use the analysis scripts.

- `config.json`: the run's options.
- `s<seed>_r<rollout>.calls.jsonl`: one line per model call, in order. Fields include the observation the player was sent (`obs`), the API's summary of its thinking (`thinking`), any visible text, the tool call, the game's response (`feedback`), whether the action was accepted (illegal actions are refused and re-asked), the table-talk `message` if any, token usage and latency.
- `s<seed>_r<rollout>.summary.json`: the outcome, the public action log and the final state. Identification runs add the identifier's final answer (`identity`).
- `judge_labels.jsonl` (in some runs): reasoning labels from `judge.py`. In `fs100_o55_xhigh_partner` they cover only the first 50 games.
- Series runs have one directory per pair, with `series.json` (deals, results, and each player's notes after every game) and one transcript per game.

## Code

- `engine.py`: the game (ported from Marquez's environment) and the rule sets: `marquez` (original), `standard` (official end of game, illegal actions refused and re-asked) and `fullscore` (the variant).
- `prompts.py`: the system prompts. `marquez_prompt.py` is the original prompt, verbatim.
- `run.py`: plays games. Each player is a separate, persistent conversation with the Claude API, and its own earlier reasoning is sent back to it.
- `series.py`: repeated games between the same pair.
- `compare.py`: win rates, where and how a perfect score was lost, and paired comparisons between runs.
- `judge.py` and `label_stats.py`: label each turn's reasoning with a Claude judge and summarize the labels.
- `idstats.py`: tabulates identification answers.
- `analyze.py`, `literal.py`, `misplays.py`: per-game tables, plays scored against the information hints literally gave, and misplay anatomy.
- `render.py`: renders a game as markdown.

## License

Apache License 2.0 (see `LICENSE` and `NOTICE`). The game logic and original prompt are derived from [PrimeIntellect-ai/prime-environments](https://github.com/PrimeIntellect-ai/prime-environments/tree/main/environments/hanabi).
