"""Lore Studio works with any game: games added by name, found in video titles, with an
optional community wiki."""

from __future__ import annotations

from sphura.pipeline import lore as L


def test_a_game_added_by_name_is_found_in_titles() -> None:
    key = L.game_key("Onimusha: Way of the Sword")
    assert key == "onimusha-way-of-the-sword"
    L.register(key, "Onimusha: Way of the Sword")
    try:
        assert L.game_of("ONIMUSHA_ WAY OF THE SWORD Day 2 - LIVE Gameplay") == key
        assert L.game_of("Phantom Blade Zero Day 2") == "pbz"  # built-ins first
        assert L.game_of("Some other stream") is None
        assert "Characters who can appear" not in L.frame_prompt(key, [0.0], [])
        assert "Game: Onimusha: Way of the Sword." in L.frame_prompt(key, [0.0], [])
    finally:
        L.GAMES.pop(key, None)


def test_wiki_links_become_their_api() -> None:
    assert (
        L.wiki_api("https://onimusha.fandom.com/wiki/Musashi")
        == "https://onimusha.fandom.com/api.php"
    )
    assert (
        L.wiki_api("https://wiki.example.org/wiki/Main_Page")
        == "https://wiki.example.org/w/api.php"
    )
    assert L.wiki_api("not a link") is None
