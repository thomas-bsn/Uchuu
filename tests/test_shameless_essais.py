"""Les dix tests de la page Shameless de /admin : effets visibles dans Discord, et surtout rien
qui atteigne l'API Shameless ni les votes et pronostics réels."""
import asyncio
import sqlite3
from types import SimpleNamespace

import discord
import httpx
import pytest

from cogs.shameless_clips import ShamelessClips
from cogs.shameless_pronostics import ShamelessPronostics
from cogs.shameless_votes import ShamelessVotes
from services.shameless_client import ShamelessApiClient
from services.shameless_events import ShamelessEvent, get_dispatcher
from tests.conftest import SHAMELESS_BOT_API_KEY
from tests.fakes import (
    PRONOSTICS, TEAM1, TEAM2, VOTE, FakeGuild, FakeInteraction, FakeUser, clip_attachment, clip_message, discord_error,
    game_completed, game_du_bot, said, series_pronostics, sign_webhook, teams_formed,
)
from tests.test_admin import admin, bot, web_settings  # noqa: F401 (fixtures)

ZOO, CLUB = 1000, 5000
SELECT, BUTTON = discord.ComponentType.select.value, discord.ComponentType.button.value


@pytest.fixture
def zoo(bot):  # noqa: F811
    """Serveur de test, distinct des réglages : aucun salon réglé n'y est utilisé."""
    zoo, club = FakeGuild(ZOO, name="Zoo"), FakeGuild(CLUB, name="Club")
    zoo.add_text_channel(20, name="essais")
    zoo.add_voice_channel(TEAM1, name="Équipe A")
    zoo.add_voice_channel(TEAM2, name="Équipe B")
    club.add_text_channel(30, name="ailleurs")
    bot._connection._guilds = {ZOO: zoo, CLUB: club}
    return zoo


@pytest.fixture
async def real_cogs(bot, zoo, fake_api):  # noqa: F811
    """Votes, pronostics et clips réels, branchés sur une fausse API qui note chaque appel."""
    settings = bot.settings.shameless
    settings.pronostics_channel_id = PRONOSTICS
    zoo.add_text_channel(VOTE)
    zoo.add_text_channel(PRONOSTICS)
    for cog in (ShamelessVotes, ShamelessPronostics, ShamelessClips):
        client = ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)
        await bot.add_cog(cog(bot, settings, api=client))


def run(admin, name, **body):  # noqa: F811
    return admin.post(f"/admin/api/shameless/tests/{name}", json={"guild_id": str(ZOO), **body})


async def click(bot, custom_id, *values, user=7, message=1):  # noqa: F811
    """Passe par le vrai aiguillage de discord.py : lui seul retrouve la vue d'un `custom_id`."""
    interaction = FakeInteraction(user=FakeUser(user), message=SimpleNamespace(id=message, interaction_metadata=None))
    interaction.data = {"values": list(values)}
    kind = SELECT if values else BUTTON
    bot._connection._view_store.dispatch_view(kind, custom_id, interaction)
    await asyncio.sleep(0.05)
    for _ in range(100):  # une affiche se dessine après l'accusé de réception
        if interaction.replies or not interaction.response.deferred:
            break
        await asyncio.sleep(0.05)
    return interaction


def sent_view(bot, channel, message=1):  # noqa: F811
    """La vue du dernier message, retenue par discord.py comme après un vrai `send`."""
    view = channel.sent[-1]["view"]
    bot._connection._view_store.add_view(view, message)
    return [item.custom_id for item in view.children]


async def test_a_vote_test_counts_the_ballots_and_shows_the_result(admin, bot, zoo):  # noqa: F811
    channel = zoo.get_channel(20)
    assert (await run(admin, "vote", channel_id="20")).status_code == 200

    text = said(channel.sent[0])
    assert "TEST" in channel.sent[0]["content"] and "GROSSE MERDE" in text and "MVP" not in text
    dofd, close = sent_view(bot, channel)
    options = channel.sent[0]["view"].children[0].options
    assert len(options) == 10

    for user in (7, 8):
        ballot = await click(bot, dofd, options[0].value, user=user)
        assert "TEST" in ballot.content and ballot.replies[0]["ephemeral"]
    closed = await click(bot, close)

    result = closed.replies[0]
    assert result["view"] is None and "TEST" in result["content"]
    assert f"💩 **{options[0].label}** 2" in said(result) and result["attachments"]


async def test_a_pronostics_test_shows_the_right_answers(admin, bot, zoo):  # noqa: F811
    channel = zoo.get_channel(20)
    await run(admin, "pronostics", channel_id="20")
    assert "TEST" in channel.sent[0]["content"]
    team_a, team_b, _dofd, close = sent_view(bot, channel)

    assert "TEST" in (await click(bot, team_a, user=7)).content
    await click(bot, team_b, user=8)
    result = (await click(bot, close)).replies[0]

    text = said(result)
    assert "TEST" in result["content"] and result["view"] is None
    assert "Équipe A" in text and "Jules en GROSSE MERDE" in text and "member" in text


def rows(path):
    with sqlite3.connect(path) as conn:
        tables = [name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'") if name.startswith("shameless")]
        return {table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in tables}


async def test_test_buttons_never_reach_the_real_votes_even_after_a_restart(
    admin, bot, zoo, real_cogs, fake_api, shameless_db_path  # noqa: F811
):
    # un vrai vote et de vrais pronostics sont ouverts, avec leurs vues persistantes
    fake_api.games[1] = game_du_bot(1, completed_at="2099-01-01T00:00:00Z")
    fake_api.series_pronostics[1] = series_pronostics(1)
    for event in (game_completed("1", series_id="1"), teams_formed("1")):
        for handler in get_dispatcher(bot).handlers_for(event["type"]):
            await handler(ShamelessEvent.model_validate(event))
    assert len(bot.persistent_views) == 2
    before, calls = rows(shameless_db_path), len(fake_api.calls)

    channel = zoo.get_channel(20)
    ids = []
    for message, name in enumerate(("vote", "pronostics"), start=50):
        await run(admin, name, channel_id="20")
        ids += [(custom_id, message) for custom_id in sent_view(bot, channel, message)]
    real_ids = {item.custom_id for view in bot.persistent_views for item in view.children}
    assert not real_ids & {custom_id for custom_id, _ in ids}

    async def click_everything():
        return [await click(bot, i, *("1" if "dofd" in i else ()), message=m) for i, m in ids]

    assert any(i.replies for i in await click_everything())
    # redémarrage : discord.py a oublié les vues des tests, il ne reste que les vues persistantes
    store = bot._connection._view_store
    for _, message in ids:
        store._views.pop(message, None)
    assert not any(i.replies or i.response.deferred for i in await click_everything())

    assert len(fake_api.calls) == calls
    assert rows(shameless_db_path) == before
    # contrôle : par le même chemin, un vrai bouton atteint bien l'API
    await click(bot, "vote:dofd:1", "12", user=101)
    assert fake_api.calls[-1].path == "/bot/games/1/votes"


async def test_an_announce_test_posts_the_series_then_the_recap(admin, zoo):  # noqa: F811
    await run(admin, "annonce", channel_id="20")

    series, recap, won = zoo.get_channel(20).sent
    assert "Équipe A" in said(series) and "Victoire" in said(recap) and "GG Équipe A" in said(won)
    assert all("TEST" in m["content"] and m["file"] and "view" not in m for m in (series, recap, won))


async def test_a_cost_test_posts_a_promotion_then_a_demotion(admin, bot, zoo):  # noqa: F811
    bot.settings.shameless.ranks_enabled = False  # un test marche même si la fonction est coupée
    assert (await run(admin, "cost", channel_id="20")).status_code == 200

    up, down = zoo.get_channel(20).sent
    assert "TEST" in up["content"] and "monte en **A**" in up["content"] and up["file"]
    assert "TEST" in down["content"] and "descend en **B**" in down["content"] and down["file"]


async def test_a_captain_test_sends_a_dm_or_only_tells_what_would_happen(admin, bot, zoo, monkeypatch):  # noqa: F811
    zoo.add_member(7)
    user = FakeUser(7)
    monkeypatch.setattr(bot, "get_user", lambda _id: user)

    for mode in ("compte_non_lie", "dm_ferme"):
        response = await run(admin, "capitaine", mode=mode)
        assert response.status_code == 200 and "Simulation" in response.json()["text"]
    assert user.dms == []

    assert (await run(admin, "capitaine", user_id="7", mode="envoyer")).status_code == 200
    assert len(user.dms) == 1 and "TEST" in said(user.dms[0]) and "Capitaine" in said(user.dms[0])

    user.dm_error = discord_error(discord.Forbidden, 403)
    refused = await run(admin, "capitaine", user_id="7", mode="envoyer")
    assert refused.status_code == 400 and "MP fermés" in refused.json()["detail"]


async def test_a_spectator_test_posts_a_link(admin, zoo):  # noqa: F811
    await run(admin, "spectateur", channel_id="20")

    (message,) = zoo.get_channel(20).sent
    assert "TEST" in message["content"] and "draft" in said(message)


async def test_the_voice_test_names_the_people_and_moves_nobody(admin, zoo):  # noqa: F811
    assert "Personne" in (await run(admin, "vocal")).json()["text"]
    members = [zoo.add_member(i, voice=zoo.get_channel(TEAM2)) for i in (7, 8)]

    text = (await run(admin, "vocal")).json()["text"]

    assert "Équipe B" in text and "member-7" in text and "member-8" in text
    assert [m.moves for m in members] == [[], []]


async def test_the_clip_test_judges_one_video_without_sending_it(admin, bot, zoo, real_cogs, fake_api):  # noqa: F811
    clips, channel = bot.get_cog("ShamelessClips"), zoo.get_channel(20)
    bot.settings.shameless.clips_channel_id = 20  # même le vrai salon des clips n'envoie rien
    video = clip_attachment(1)

    assert (await run(admin, "clips", channel_id="20")).status_code == 200
    await clips.on_message(clip_message(channel, content="je poste la vidéo"))  # sans pièce jointe : on attend encore
    await clips.on_message(clip_message(channel, attachments=[video]))

    assert video.reads == 0 and fake_api.clips == {}
    assert "TEST" in channel.sent[-1]["content"] and "serait acceptée" in channel.sent[-1]["content"]

    await clips.on_message(clip_message(channel, attachments=[clip_attachment(2)]))  # le test est fini
    assert list(fake_api.clips) == ["2"]

    await run(admin, "clips", channel_id="20")
    await clips.on_message(clip_message(channel, attachments=[clip_attachment(3, filename="x.avi", content_type="video/avi")]))
    assert "n'est pas une vidéo" in channel.sent[-1]["content"]


async def test_the_connection_test_covers_both_ways(admin, monkeypatch):  # noqa: F811
    async def handle(_transport, _request):
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", handle)
    waiting = await run(admin, "connexion", guild_id=None)
    assert waiting.status_code == 400 and "Shameless n'a pas encore appelé" in waiting.json()["detail"]

    called = {"Authorization": f"Bearer {SHAMELESS_BOT_API_KEY}"}
    await admin.get("/internal/shameless/health", headers=called)
    unsigned = await run(admin, "connexion", guild_id=None)
    assert unsigned.status_code == 400 and "signature" in unsigned.json()["detail"]

    await admin.get("/internal/shameless/health", headers={**called, **sign_webhook(b"")})
    both = await run(admin, "connexion", guild_id=None)
    assert both.status_code == 200 and both.json()["text"].count("OK") == 2


async def test_missing_permissions_are_listed_by_channel(admin, zoo):  # noqa: F811
    assert "Rien ne manque" in (await run(admin, "permissions")).json()["text"]
    zoo.get_channel(20).denied = ("embed_links",)

    everywhere = (await run(admin, "permissions")).json()["detail"]
    assert "#essais" in everywhere and "Intégrer des liens" in everywhere and "Votes" in everywhere
    only = (await run(admin, "permissions", channel_id="20")).json()["detail"]
    assert "#essais" in only


@pytest.mark.parametrize("name, body", [
    ("vote", {}), ("vote", {"channel_id": "30"}), ("vote", {"channel_id": str(TEAM1)}), ("spectateur", {"channel_id": "404"}),
    ("vote", {"guild_id": "404", "channel_id": "20"}), ("vote", {"guild_id": None, "channel_id": "20"}),
    ("capitaine", {}), ("capitaine", {"user_id": "404"}), ("capitaine", {"user_id": "66"}),
    ("permissions", {"channel_id": "30"}),
])
async def test_the_server_checks_guild_channel_and_person(admin, zoo, name, body):  # noqa: F811
    zoo.add_member(7, voice=zoo.get_channel(TEAM1))
    zoo.add_member(66, bot=True)

    response = await run(admin, name, **body)

    assert response.status_code == 400 and isinstance(response.json()["detail"], str)
    assert zoo.get_channel(20).sent == []


async def test_missing_permissions_stop_a_test_before_discord_does(admin, zoo):  # noqa: F811
    zoo.get_channel(20).denied = ("send_messages",)

    response = await run(admin, "vote", channel_id="20")

    assert response.status_code == 400 and "Envoyer des messages" in response.json()["detail"]
    assert zoo.get_channel(20).sent == []


async def test_an_unknown_test_or_a_visitor_gets_nothing(admin, zoo):  # noqa: F811
    assert (await run(admin, "autre")).status_code == 404
    zoo.add_member(7)
    zoo.add_member(66, bot=True)
    people = f"/admin/api/guilds/{ZOO}/members"
    assert (await admin.get(people)).json() == [{"id": "7", "name": "member-7", "note": ""}]
    admin.cookies.clear()
    assert (await run(admin, "vocal")).status_code == 401
    assert (await admin.get(people)).status_code == 401
