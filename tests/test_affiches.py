"""Les affiches se dessinent avec des données bancales, et leur panne n'empêche jamais un message."""
import io

import pytest
from PIL import Image

from services import affiches
from services.affiches import annonce, bandeau, cadeau_aid, cadeau_santa, changement_de_cost, grosse_merde, recap, serie_est_gagnee, serie_gagnee
from services.exchanges import AID, SANTA, gift_message


@pytest.mark.parametrize("draw, args, animated", [
    (cadeau_santa, ("Noé",), True),
    (cadeau_aid, ("꧁ঔৣ Jean-Christophe du 93 le magnifique ঔৣ꧂",), True),
    (grosse_merde, ("Inès", "5 voix sur 8", "Champion Inconnu"), True),
    (recap, ({"winner": "A", "team_a": {"players": [{"name": None, "kills": "x"}]}, "team_b": {"players": [{}]}},), True),
    (annonce, ({"team_a": {"players": [{"name": "Noé"}], "picks": "x"}, "team_b": {"players": [{}], "picks": [None] * 5}},), True),
    (serie_gagnee, ({"winner": "B", "series_score": {"A": 0, "B": 2}, "team_a": {"players": [{}]}, "team_b": {"players": [{}]}},), True),
    (changement_de_cost, ("꧁ঔৣ Jean-Christophe du 93 le magnifique ঔৣ꧂", "S", "SS", 5.4, 5.5, None), True),
    (changement_de_cost, ("Noé", "C", "D", 1.5, 1.4, "../x"), True),
    (bandeau, ("vote", "Qui ?", "Game 1"), False),
])
def test_every_poster_survives_odd_data_and_fits_discord(draw, args, animated):
    data, ext = draw(*args)

    image = Image.open(io.BytesIO(data))
    assert getattr(image, "is_animated", False) == animated and ext == ("gif" if animated else "png")
    assert len(data) < 8_000_000  # sous la limite d'envoi de Discord


@pytest.mark.parametrize("kind", [SANTA, AID])
async def test_the_gift_message_always_names_the_person(kind, monkeypatch):
    message = await gift_message(kind, "Échange 2027", "Noé*", "noe_93")
    assert message["file"].filename.endswith(".gif") and message["file"].description == "Tu offres un cadeau à Noé*"
    assert "**Noé\\*** (`@noe_93`)" in message["content"]

    unreadable = await gift_message(kind, "Échange 2027", "꧁꧂", "noe_93")  # aucun caractère dessinable
    assert "file" not in unreadable and "꧁꧂" in unreadable["content"]


async def test_a_broken_drawing_returns_nothing_instead_of_raising():
    def broken():
        raise MemoryError

    assert await affiches.affiche(broken, alt="x") is None


@pytest.mark.parametrize("best_of, a, b, won", [(3, 2, 0, True), (3, 1, 1, False), (5, 3, 2, True), (5, 2, 0, False), (1, 1, 0, False)])
def test_when_a_series_is_won(best_of, a, b, won):
    assert bool(serie_est_gagnee({"best_of": best_of, "winner": "A", "series_score": {"A": a, "B": b}})) is won


def test_the_announcement_shows_the_ten_drafted_champions_or_two_rivals(monkeypatch):
    seen = []
    monkeypatch.setattr(affiches, "_champion", lambda name, kind: seen.append(name) or Image.new("RGB", (1280, 720)))
    blue, red = ["Zed", "Vi", "Jinx", "Thresh", "Garen"], ["Ahri", "Sion", "Lux", "Ezreal", "Leona"]
    game = {"series_id": "s-1", "team_a": {"players": [{}], "picks": blue}, "team_b": {"players": [{}], "picks": red}}

    affiches.annonce(game)
    assert sorted(seen) == sorted(blue + red)

    seen.clear()
    del game["team_b"]["picks"]
    affiches.annonce(game)
    assert tuple(sorted(seen)) in [tuple(sorted(name for name, _ in duel)) for duel in affiches.RIVALS]
