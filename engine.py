"""Hanabi game logic ported from Arturo Marquez's Prime Intellect env (nph4rd/hanabi v0.2.0).

The original lives in vendor/nph4rd_hanabi_v0.2.0/ and depends on the `verifiers` RL framework,
which also drives player 0's model calls. This file keeps the game rules, the observation format and
the turn order identical and drops only the framework plumbing, so any model client can drive it.
Function bodies are copied from the original with `State` replaced by a plain dict; deviations are
marked "PORT:".
"""

import json
import random

from marquez_prompt import SYSTEM_PROMPT  # noqa: F401  (verbatim copy of vendor/.../prompt.py)

# Rule sets (state["rules"]); everything not listed here is identical across them.
#   marquez   - the original env, unchanged (parity-tested). When the deck runs out the drawer gets no
#               further turn; any illegal action costs the turn (handled by the driver).
#   standard  - official end of game: after the last card is drawn every player, the drawer included,
#               gets one more turn. Illegal actions are refused and re-asked (driver).
#   fullscore - the deck running out does not end the game: play continues with shrinking hands until
#               25, the third lost life, or every hand is empty. A player with no legal move is skipped.
RULES = ("marquez", "standard", "fullscore")
# Feedback prefixes of actions the engine refused (state unchanged).
REJECTED_PREFIXES = ("Tried", "Attempted", "Invalid", "Submitted", "Did not")

COLORS = ("R", "Y", "G", "W", "B")
ALL_COLORS = COLORS + ("M",)  # M = multicolor, the official sixth suit (an ordinary sixth color), --colors 6


def colors(state):
    return ALL_COLORS[:state.get("num_colors", 5)]


def max_score(state):
    return 5 * state.get("num_colors", 5)
RANKS = (1, 2, 3, 4, 5)
CARD_DISTRIBUTION = (1, 1, 1, 2, 2, 3, 3, 4, 4, 5)
MAX_INFO = 8
MAX_LIFE = 3

# Tool schema copied from what verifiers 0.1.14 derives from HanabiEnv.action (env.tool_defs).
ACTION_TOOL = {
    "name": "action",
    "description": "Take an action in the Hanabi game.",
    "input_schema": {
        "properties": {
            "action_type": {"description": 'The type of action - "play", "discard", or "hint"',
                            "enum": ["play", "discard", "hint"], "title": "Action Type", "type": "string"},
            "position": {"anyOf": [{"type": "integer"}, {"type": "null"}],
                         "description": "Card position (0-4) for play/discard actions", "title": "Position"},
            "target_player": {"anyOf": [{"type": "integer"}, {"type": "null"}],
                              "description": "Target player ID for hint actions", "title": "Target Player"},
            "hint_value": {"anyOf": [{"type": "string"}, {"type": "null"}],
                           "description": "Color (R/Y/G/W/B) or rank (1-5) for hint actions", "title": "Hint Value"},
        },
        "required": ["action_type", "position", "target_player", "hint_value"],
        "title": "action_args",
        "type": "object",
        "additionalProperties": False,
    },
}


def card_to_str(card):
    if card is None:
        return "--"
    c, r = card
    return f"{ALL_COLORS[c]}{RANKS[r]}"


def initialize_game(seed: int, num_players: int, rules: str = "marquez", num_colors: int = 5) -> dict:
    assert rules in RULES, rules
    assert num_colors == 5 or rules == "fullscore", "six colors only under fullscore"
    random.seed(seed)
    deck = [(c, n - 1) for c in range(num_colors) for n in CARD_DISTRIBUTION]
    random.shuffle(deck)
    hand_size = 5 if num_players <= 3 else 4
    hands = [[deck.pop() for _ in range(hand_size)] for _ in range(num_players)]
    return {
        "deck": deck,
        "hands": hands,
        "fireworks": {c: 0 for c in ALL_COLORS[:num_colors]},
        "info_tokens": MAX_INFO,
        "life_tokens": MAX_LIFE,
        "discard_pile": [],
        "colors_revealed": [[None] * hand_size for _ in range(num_players)],
        "ranks_revealed": [[None] * hand_size for _ in range(num_players)],
        "current_player": 0,
        "score": 0,
        "final_round_turns": None,
        "is_complete": False,
        "rules": rules,
        "num_colors": num_colors,
    }


def get_observation(state, player_id, feedback=None, game_over=False, game_over_reason=None) -> str:
    hand = state["hands"][player_id]
    hand_hints = []
    for i in range(len(hand)):
        if hand[i] is None and state.get("rules", "marquez") != "marquez":
            hand_hints.append("--")  # PORT: the original shows an empty own slot as "??"
            continue
        ch = state["colors_revealed"][player_id][i]
        rh = state["ranks_revealed"][player_id][i]
        hand_hints.append(f"{ch if ch else '?'}{str(rh) if rh else '?'}")
    hands = {f"player_{player_id}": hand_hints}
    for p in range(len(state["hands"])):
        if p != player_id:
            hands[f"player_{p}"] = [card_to_str(c) for c in state["hands"][p]]
    gs = {
        "info_tokens": state["info_tokens"],
        "life_tokens": state["life_tokens"],
        "deck_count": len(state["deck"]),
        "fireworks": state["fireworks"],
        "score": state["score"],
        "discards": [card_to_str(c) for c in state["discard_pile"]],
        "hands": hands,
    }
    if game_over:
        gs["game_over"] = True
        if game_over_reason:
            gs["game_over_reason"] = game_over_reason
    parts = []
    if feedback:
        parts.append("Previously:")
        for pid, msg in feedback:
            msg_lower = msg[0].lower() + msg[1:] if msg else msg
            parts.append(f"- Player {pid} {msg_lower}")
        parts.append("")
        parts.append("Current game state:")
    parts.append(json.dumps(gs, indent=2))
    return "\n".join(parts)


def check_deck_exhausted(state, num_players):
    if state.get("rules", "marquez") != "marquez":  # PORT: other rule sets count turns in end_of_turn
        return
    if state.get("final_round_turns") is None and len(state["deck"]) == 0:
        state["final_round_turns"] = num_players


def is_hand_empty(state, player_id):
    return all(c is None for c in state["hands"][player_id])


def check_final_round(state) -> bool:
    if state.get("final_round_turns") is not None:
        state["final_round_turns"] -= 1
        if state["final_round_turns"] <= 0:
            state["is_complete"] = True
            return True
    return False


def _shift_and_draw(state, pid, position):
    hand = state["hands"][pid]
    n = len(hand)
    for i in range(position, n - 1):
        hand[i] = hand[i + 1]
        state["colors_revealed"][pid][i] = state["colors_revealed"][pid][i + 1]
        state["ranks_revealed"][pid][i] = state["ranks_revealed"][pid][i + 1]
    if state["deck"]:
        hand[n - 1] = state["deck"].pop()
        check_deck_exhausted(state, len(state["hands"]))
    else:
        hand[n - 1] = None
    state["colors_revealed"][pid][n - 1] = None
    state["ranks_revealed"][pid][n - 1] = None


def play_card(state, pid, position) -> str:
    hand = state["hands"][pid]
    if position < 0 or position >= len(hand):
        return f"Tried to play invalid position {position}. Must be 0-{len(hand) - 1}."
    card = hand[position]
    if card is None:
        return f"Tried to play position {position} which has no card."
    c, r = card
    color, rank = ALL_COLORS[c], r + 1
    level = state["fireworks"][color]
    if level + 1 == rank:
        state["fireworks"][color] = rank
        state["score"] += 1
        feedback = f"Successfully played {card_to_str(card)}."
        if rank == 5 and state["info_tokens"] < MAX_INFO:
            state["info_tokens"] += 1
            feedback += f" [+1 info token for completing {color}]"
        if state["score"] == max_score(state):
            state["is_complete"] = True
            feedback += "\n\nPerfect Game! All fireworks completed!"
    else:
        state["life_tokens"] -= 1
        state["discard_pile"].append(card)
        feedback = f"Played {card_to_str(card)}, but {color} needs {level + 1}. Lost 1 life."
        if state["life_tokens"] <= 0:
            state["is_complete"] = True
            return f"{feedback} Game Over"
    _shift_and_draw(state, pid, position)
    return feedback


def discard_card(state, pid, position) -> str:
    hand = state["hands"][pid]
    if position < 0 or position >= len(hand):
        return f"Tried to discard invalid position {position}. Must be 0-{len(hand) - 1}."
    if state["info_tokens"] >= MAX_INFO:
        return f"Tried to discard but already at {MAX_INFO} info tokens."
    card = hand[position]
    if card is None:
        return f"Tried to discard position {position} which has no card."
    state["discard_pile"].append(card)
    state["info_tokens"] += 1
    feedback = f"Discarded {card_to_str(card)}. Gained 1 info token."
    _shift_and_draw(state, pid, position)
    return feedback


def give_hint(state, pid, target_player, hint_value) -> str:
    if state["info_tokens"] <= 0:
        return "Tried to give hint but no info tokens available."
    n = len(state["hands"])
    if target_player < 0 or target_player >= n:
        return f"Tried to hint invalid target player {target_player}. Must be 0-{n - 1}."
    if target_player == pid:
        return "Tried to give hint to themselves."
    target_hand = state["hands"][target_player]
    matching = []
    if hint_value in colors(state):
        ci = ALL_COLORS.index(hint_value)
        for i, card in enumerate(target_hand):
            if card is not None and card[0] == ci:
                matching.append(i)
                state["colors_revealed"][target_player][i] = hint_value
        hint_type = hint_value
    else:
        try:
            num = int(hint_value)
            ri = num - 1
            if ri < 0 or ri >= len(RANKS):
                return f"Tried to hint invalid rank {num}. Must be 1-5."
            for i, card in enumerate(target_hand):
                if card is not None and card[1] == ri:
                    matching.append(i)
                    state["ranks_revealed"][target_player][i] = num
            hint_type = str(num)
        except ValueError:
            return f"Tried to hint invalid value '{hint_value}'. Must be a color ({'/'.join(colors(state))}) or rank (1-5)."
    if not matching:
        return f"Tried to hint {hint_type} to Player {target_player}, but they have no {hint_type} cards."
    state["info_tokens"] -= 1
    return f"Gave hint to Player {target_player}: {hint_type} at positions [{', '.join(str(p) for p in matching)}]"


def action(state, pid, action_type, position=None, target_player=None, hint_value=None) -> str:
    """HanabiEnv.action: coerce types, dispatch."""
    if position is not None:
        try:
            position = int(position)
        except (ValueError, TypeError):
            return f"Invalid position value: {position}"
    if target_player is not None:
        try:
            target_player = int(target_player)
        except (ValueError, TypeError):
            return f"Invalid target_player value: {target_player}"
    if hint_value is not None:
        hint_value = str(hint_value)
    if action_type == "play":
        if position is None:
            return "Attempted to play but no position was specified."
        return play_card(state, pid, position)
    if action_type == "discard":
        if position is None:
            return "Attempted to discard but no position was specified."
        return discard_card(state, pid, position)
    if action_type == "hint":
        if target_player is None or hint_value is None:
            return "Attempted to give hint but target_player or hint_value was not specified."
        return give_hint(state, pid, target_player, hint_value)
    return f"Attempted unknown action type '{action_type}'."


def execute_action(state, pid, action_calls: list[dict]) -> str:
    """Player.execute_action. `action_calls` = list of tool-call inputs (dicts) naming the `action` tool.

    PORT: the original receives JSON strings and maps unparseable/empty arguments to
    "Submitted an invalid action that could not be parsed."; Anthropic tool inputs arrive parsed,
    so only the empty case can occur here.
    """
    if len(action_calls) > 1:
        return "Attempted multiple actions. Only one action per turn allowed. Turn skipped."
    if len(action_calls) == 1:
        args = action_calls[0]
        if not isinstance(args, dict) or not args:
            return "Submitted an invalid action that could not be parsed."
        return action(
            state, pid,
            action_type=args.get("action_type", ""),
            position=args.get("position"),
            target_player=args.get("target_player"),
            hint_value=args.get("hint_value"),
        )
    return "Did not take any action."


# ---------------------------------------------------------------------------------------------------
# Not in the original: helpers for the "standard" and "fullscore" rule sets.

def is_rejected(feedback: str) -> bool:
    """True if the engine refused the action (nothing changed)."""
    return feedback.startswith(REJECTED_PREFIXES)


def has_legal_move(state, pid) -> bool:
    """Holding a card always allows a play; with no cards, only a hint is possible."""
    if not is_hand_empty(state, pid):
        return True
    return state["info_tokens"] > 0 and any(
        not is_hand_empty(state, p) for p in range(len(state["hands"])) if p != pid)


def end_of_turn(state):
    """Call once after every turn (skipped turns included). Returns the end reason or None."""
    n = len(state["hands"])
    if state["score"] == max_score(state):
        reason = "All fireworks completed"
    elif state["life_tokens"] <= 0:
        reason = "Lost all lives"
    elif state["rules"] == "standard" and len(state["deck"]) == 0 and state["final_round_turns"] is None:
        state["final_round_turns"] = n  # the last card was drawn this turn: every player gets one more turn
        reason = None
    elif state["rules"] == "standard" and state["final_round_turns"] is not None:
        state["final_round_turns"] -= 1
        reason = "Final round complete" if state["final_round_turns"] <= 0 else None
    else:
        reason = None
    if reason is None and state["rules"] == "fullscore" and max_achievable(state) < max_score(state):
        reason = f"{max_score(state)} no longer reachable"  # every copy of a needed card is in the discard pile
    if reason is None and all(is_hand_empty(state, p) for p in range(n)):
        reason = "Every hand is empty"
    if reason:
        state["is_complete"] = True
    return reason


COPIES = (3, 2, 2, 2, 1)


def max_achievable(state) -> int:
    """Highest score still reachable given the discard pile (copies lost to discards or misplays)."""
    total = 0
    for ci, col in enumerate(colors(state)):
        r = state["fireworks"][col]  # rank index r = card rank r+1 is next
        while r < 5 and sum(1 for c in state["discard_pile"] if c == (ci, r)) < COPIES[r]:
            r += 1
        total += r
    return total
