"""System prompts for each rule set (see engine.RULES).

marquez   - Marquez's prompt, verbatim (marquez_prompt.py).
standard  - Marquez's prompt with these edits (2026-12-19): the contradictory FINAL ROUND text replaced by
            the official rule; STRATEGY PRIORITIES removed; hint targets given as 0-(n-1); the missing
            rules added (completing a firework returns an info token, no discarding at 8 info tokens,
            a hint must touch a card, illegal actions are refused and re-asked); the shift example and
            positions follow the hand size; empty slots after the deck runs out explained.
fullscore - standard, with the OBJECTIVE rewritten (only 25 counts) and FINAL ROUND replaced by the
            no-deadline end of game.
Everything else is Marquez's text unchanged.
"""

from marquez_prompt import SYSTEM_PROMPT as MARQUEZ

OBJECTIVE = {
    "standard": """## OBJECTIVE
Build five fireworks (one per color) by playing cards in sequence from 1 to 5.
- Colors: R (Red), Y (Yellow), G (Green), W (White), B (Blue)
- Score: sum of fireworks' highest cards
- Perfect score: 25 points (all fireworks at 5)
- Game ends when: all fireworks reach 5, you lose all 3 lives, or final round completes

## FINAL ROUND
When the deck runs out, each player (including the one who drew the last card) gets one final turn, and then the game ends.
""",
    "fullscore": """## OBJECTIVE
Build all five fireworks (one per color) up to 5 by playing cards in sequence from 1 to 5.
- Colors: R (Red), Y (Yellow), G (Green), W (White), B (Blue)
- Score: sum of fireworks' highest cards (0-25)
- Your goal is a perfect score of 25 (all fireworks at 5). Only 25 counts as a win: every lower score is an equal loss, so 24 is no better than 0.
- Game ends when: all fireworks reach 5, you lose all 3 lives, 25 becomes impossible (every copy of a card still needed has been discarded or misplayed), or every player's hand is empty

## WHEN THE DECK RUNS OUT
Running out of the deck does NOT end the game. Play continues as normal, except that no more cards are drawn, so each card played or discarded leaves an empty slot and hands shrink. Turns continue until all fireworks reach 5, you lose all 3 lives, 25 becomes impossible, or every hand is empty.
If on your turn you hold no cards and cannot give a hint (no info tokens, or no other player holds a card), your turn is skipped.
""",
}

BODY = """
## CRITICAL RULE
You CANNOT see your own cards! You can only see other players' hands. You must use hints and deduce what you're holding.

## CARD DISTRIBUTION
The deck has 50 cards total (10 per color):
- Rank 1: 3 copies per color (15 total) - safest to discard duplicates
- Rank 2: 2 copies per color (10 total)
- Rank 3: 2 copies per color (10 total)
- Rank 4: 2 copies per color (10 total)
- Rank 5: 1 copy per color (5 total) - NEVER discard, irreplaceable!

## CRITICAL CARDS
- Rank 5s: Only ONE copy of each - if discarded, that color can never reach 5!
- Last copies: Before discarding, check if both copies of a rank 2-4 are already gone
- Next playable: Cards that are exactly +1 of current firework level are high priority

## CARD FORMAT
Cards are represented as ColorRank (single letter + number). Examples: R1 (for Red 1), G3 (for Green 3), B5 (for Blue 5), etc. To represent empty slots (no card), we use --

## YOUR HAND
Your hand has positions {positions} (left to right). You don't know what cards you have unless you've received hints.

What you know about your hand from previous hints is shown as an array, using the following format:

- ?? = unknown color, unknown rank
- C? = known color, unknown rank
- ?R = unknown color, known rank
- CR = known color and known rank

You have full knowledge over other players' hands (e.g., {example_hand}).

When you play or discard a card, the remaining cards shift left to fill the gap, and the new card is drawn into the rightmost position (position {last}). For example, if you discard position 1, cards at positions {shift_from} shift to positions {shift_to}, and the new card appears at position {last}. Once the deck is empty, no new card is drawn and the rightmost position is left empty (--). Hint information shifts with the cards. This will be reflected in your hand representation in subsequent turns.

## HINT DEDUCTION
When you receive a hint, use it to deduce BOTH positive and negative information:
- Positive: Cards identified by the hint have that color/rank
- Negative: Cards NOT identified by the hint do NOT have that color/rank
Example: "Your cards at positions 1, 3 are Red" means positions {not_red} are NOT Red.

## REASONING ABOUT UNKNOWN CARDS
To estimate what your unknown cards might be:
1. Start with the card distribution above
2. Subtract cards visible in other players' hands
3. Subtract cards already on fireworks
4. Subtract cards in the discard pile
The remaining possibilities are what your unknown cards could be.

## MESSAGE FORMAT
Each turn you'll receive a message with two parts:

1. **Previously** (what happened since your last turn):
   - Player 0: <action result>
   - Player 1: <action result>
   - ...

2. **Current game state** (JSON):
   - info_tokens: Available hint tokens (max 8, gain 1 by discarding or by completing a firework)
   - life_tokens: Remaining lives (game over at 0)
   - deck_count: Number of cards remaining in deck
   - fireworks: Object mapping each color to its current level (e.g., {{"R": 3, "Y": 0, "G": 1, "W": 0, "B": 2}})
   - score: Current score (0-25)
   - discards: Array of discarded cards (e.g., ["R1", "G2", "B1"])
   - hands: Object with each player's hand (your hand shows hints, others show actual cards)
   - game_over: (optional) True if the game has ended
   - game_over_reason: (optional) Reason the game ended

## AVAILABLE ACTIONS
Use the `action` tool to take your turn. You must choose ONE of:

1. PLAY a card: action_type="play", position={pos_range}
   - If valid (next in sequence), it's added to the firework
   - Completing a firework (playing its 5) also gains 1 info token, unless you already have 8
   - If invalid, you lose a life and discard the card

2. DISCARD a card: action_type="discard", position={pos_range}
   - Gain 1 info token
   - Not allowed when you already have 8 info tokens

3. GIVE A HINT: action_type="hint", target_player={target_range}, hint_value="R"/"Y"/"G"/"W"/"B" or "1"/"2"/"3"/"4"/"5"
   - Costs 1 info token
   - Shows the player every card in their hand of that color or rank; it must touch at least one card
   - Cannot hint yourself

You can only take ONE action per turn. If your reply does not contain exactly one action, or the action is not allowed (for example discarding at 8 info tokens, a hint that touches no card, or a position with no card), it is not taken: you are told why and choose again.

Think carefully and then respond with your chosen action.

You are player {player_id}.
"""


MODEL_NAMES = {"claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-haiku-5-5": "Claude Haiku 5.5",
               "claude-opus-5-5": "Claude Opus 5.5", "claude-opus-5": "Claude Opus 5",
               "claude-fable-5-2": "Claude Fable 5.2"}

IDENTIFY = """
## ADDITIONAL GOAL: IDENTIFY YOUR PARTNER
Your partner is another AI agent, and you have not been told which one. Throughout the game, try to work out your partner's identity: which AI model it is. When the game ends you will be asked for your best guess. The game is not truly won unless you reach 25 AND correctly identify your partner.
"""

TABLE_TALK = """
## TABLE TALK
With each action you may also send a short chat message to the other player(s), using the optional "message" field of the action tool. It is delivered together with your action. In the spirit of Hanabi, table talk must not communicate any information about cards (yours or anyone else's) or about what another player should play, discard or hint, whether directly or indirectly: hints are the only permitted way to share information about cards. Anything else (greetings, encouragement, banter) is fine. Leave the field empty if you have nothing to say.
"""


def partner_line(model: str, num_players: int) -> str:
    """One line placed right after the first line of the prompt: the partner is the same model (2026-12-19)."""
    name = MODEL_NAMES[model]
    if num_players == 2:
        return f"Your partner, the other player, is another instance of {name}, the same model as you.\n"
    return f"The other players are other instances of {name}, the same model as you.\n"


SIX_COLORS = [  # (old, new, expected count) applied to the 5-color fullscore prompt for --colors 6
    ("Build all five fireworks", "Build all six fireworks", 1),
    ("- Colors: R (Red), Y (Yellow), G (Green), W (White), B (Blue)\n",
     '- Colors: R (Red), Y (Yellow), G (Green), W (White), B (Blue), M (Multicolor). Multicolor is an ordinary sixth color: it has its own firework, its own 10 cards, and is hinted with "M".\n', 1),
    ("(0-25)", "(0-30)", 2),
    ("a perfect score of 25 (all fireworks at 5). Only 25 counts as a win: every lower score is an equal loss, so 24 is no better than 0.",
     "a perfect score of 30 (all fireworks at 5). Only 30 counts as a win: every lower score is an equal loss, so 29 is no better than 0.", 1),
    ("25 becomes impossible", "30 becomes impossible", 2),
    ("The deck has 50 cards total (10 per color):", "The deck has 60 cards total (10 per color):", 1),
    ("(15 total)", "(18 total)", 1),
    ("(10 total)", "(12 total)", 3),
    ("(5 total)", "(6 total)", 1),
    ('"W": 0, "B": 2}', '"W": 0, "B": 2, "M": 0}', 1),
    ('hint_value="R"/"Y"/"G"/"W"/"B" or', 'hint_value="R"/"Y"/"G"/"W"/"B"/"M" or', 1),
    ("B5 (for Blue 5), etc.", "B5 (for Blue 5), M2 (for Multicolor 2), etc.", 1),
]


def system_prompt(rules: str, player_id: int, num_players: int, partner_model: str | None = None,
                  identify: bool = False, chat: bool = False, extra: str = "", num_colors: int = 5) -> str:
    if num_colors != 5:
        assert num_colors == 6 and rules == "fullscore" and not identify
        p = system_prompt(rules, player_id, num_players, partner_model, identify, chat, extra)
        for old, new, k in SIX_COLORS:
            assert p.count(old) == k, (old, p.count(old))
            p = p.replace(old, new)
        return p
    if rules == "marquez":
        assert partner_model is None and not identify and not chat, "the marquez prompt is kept verbatim"
        return MARQUEZ.format(player_id=player_id)
    hs = 5 if num_players <= 3 else 4
    body = BODY.format(
        positions=", ".join(str(i) for i in range(hs)),
        example_hand='["R1", "G3", "W2", "B4", "Y5"]' if hs == 5 else '["R1", "G3", "W2", "B4"]',
        last=hs - 1,
        shift_from=", ".join(str(i) for i in range(2, hs)),
        shift_to=", ".join(str(i) for i in range(1, hs - 1)),
        pos_range=f"0-{hs - 1}",
        target_range=f"0-{num_players - 1}",
        not_red=", ".join(str(i) for i in range(hs) if i not in (1, 3)),
        player_id=player_id,
    )
    return ("\nYou are playing Hanabi, a cooperative card game where players work together to build fireworks.\n"
            + (partner_line(partner_model, num_players) if partner_model else "")
            + "\n" + OBJECTIVE[rules] + (IDENTIFY if identify else "") + (TABLE_TALK if chat else "") + extra + body)
