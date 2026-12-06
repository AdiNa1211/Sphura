"""Small per-game selection defaults (plan 5.8): which formats each game cares about.

One shared table: `planner.py` scores its plans from it and `ranking.py` gives a
moment a small bonus for its game's own formats. Defaults, never hard rules - a great
moment from the wrong category still ranks. Game detection stays in
`pipeline.trending.detect_game`; this module only holds the bias both consumers read.
"""

from __future__ import annotations

# Game priorities from the brief: GoW leans on story and dialogue, Phantom Blade on combat
GAME_BIAS: dict[str, dict[str, float]] = {
    "gow": {"story": 0.6, "lore": 0.5, "boss": 0.4, "unexpected": 0.4, "combat": 0.1},
    "pbz": {"combat": 0.6, "boss": 0.5, "unexpected": 0.3, "discovery": 0.2, "story": 0.1},
}
