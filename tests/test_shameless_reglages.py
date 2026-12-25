"""Réglages Shameless à chaud : une fonction coupée ou sans salon ne fait rien, n'échoue pas
et laisse travailler les autres ; le changement vaut dès l'événement suivant."""
import time

import pytest

from tests.fakes import (
    ANNOUNCE,
    PRONOSTICS,
    TEAM1,
    TEAM2,
    VOTE,
    FakeInteraction,
    FakeMember,
    choose,
    clip_attachment,
    clip_message,
    game_completed,
    game_du_bot,
    iso,
    load_clips,
    load_games,
    load_pronostics,
    load_votes,
    press,
    series_pronostics,
    teams_formed,
    view_of,
)
from cogs.shameless_team_moves import ShamelessTeamMovesCog
from services.shameless_client import ShamelessApiClient

CLIPS = 3003


@pytest.fixture
def api(fake_api):
    fake_api.games[1] = game_du_bot(1, completed_at=iso(time.time()))
    fake_api.series_pronostics[7] = series_pronostics(7, game_number=2)
    return ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)


@pytest.fixture
async def bot(fake_bot, guild, shameless_settings, api):
    """Le bot avec toutes ses fonctions Shameless, comme au démarrage, sans salon de pronostics."""
    guild.add_text_channel(PRONOSTICS)
    guild.add_text_channel(CLIPS)
    shameless_settings.pronostics_reconcile_seconds = 0
    await ShamelessTeamMovesCog(fake_bot, shameless_settings).cog_load()
    await load_games(fake_bot, shameless_settings, api=api)
    await load_pronostics(fake_bot, shameless_settings, api=api)
    await load_votes(fake_bot, shameless_settings, api=api)
    return fake_bot


def sent(guild, channel_id):
    return len(guild.get_channel(channel_id).sent)


@pytest.mark.parametrize("field, value", [("announces_enabled", False), ("announce_channel_id", None)])
async def test_no_announce_still_lets_the_vote_open(bot, guild, shameless_settings, client, post_event, field, value):
    setattr(shameless_settings, field, value)

    response = await post_event(client, game_completed(1, series_id=7))

    assert response.json()["status"] == "processed"
    assert (sent(guild, ANNOUNCE), sent(guild, VOTE)) == (0, 1)


@pytest.mark.parametrize("field, value", [("votes_enabled", False), ("vote_channel_id", None)])
async def test_no_vote_still_publishes_the_recap(bot, guild, shameless_settings, client, post_event, field, value):
    setattr(shameless_settings, field, value)

    response = await post_event(client, game_completed(1, series_id=7))

    assert response.json()["status"] == "processed"
    assert (sent(guild, ANNOUNCE), sent(guild, VOTE)) == (1, 0)


@pytest.mark.parametrize(
    "field, value", [("moves_enabled", False), ("guild_id", None), ("team1_voice_id", None), ("team2_voice_id", None)]
)
async def test_no_move_moves_nobody_and_does_not_fail(bot, guild, shameless_settings, client, post_event, field, value):
    member = guild.add_member(101, voice=guild.get_channel(2000))
    setattr(shameless_settings, field, value)

    response = await post_event(client, teams_formed())

    assert response.json()["status"] == "processed"
    assert member.moves == []


async def test_new_channels_apply_to_the_next_event(bot, guild, shameless_settings, client, post_event):
    member = guild.add_member(101, voice=guild.get_channel(2000))
    shameless_settings.team1_voice_id, shameless_settings.team2_voice_id = TEAM2, TEAM1
    shameless_settings.pronostics_channel_id = PRONOSTICS  # sans salon au démarrage

    assert (await post_event(client, teams_formed(series_id=7))).json()["status"] == "processed"
    assert member.moves == [TEAM2]
    assert sent(guild, PRONOSTICS) == 1

    shameless_settings.pronostics_enabled = False
    assert (await post_event(client, game_completed(1, series_id=7))).json()["status"] == "processed"
    assert sent(guild, PRONOSTICS) == 1


async def test_a_vote_cut_while_open_refuses_ballots(bot, guild, shameless_settings, client, post_event, fake_api):
    await post_event(client, game_completed(1, series_id=7))
    view = view_of(guild.get_channel(VOTE))
    shameless_settings.votes_enabled = False

    interaction = FakeInteraction(user=FakeMember(500))
    await press(view, view.children[-1].custom_id, interaction)

    assert "coupés" in interaction.content
    assert 1 not in fake_api.votes


async def test_results_of_a_vote_cut_while_open_are_not_announced(
    fake_bot, guild, shameless_settings, client, post_event, fake_api, api
):
    now = time.time()
    cog = await load_votes(fake_bot, shameless_settings, api=api, clock=lambda: now)
    await post_event(client, game_completed(1, series_id=7))
    shameless_settings.votes_enabled = False
    now += shameless_settings.vote_duration_seconds + 1
    fake_api.vote_status[1] = "clos"

    await cog.on_ready()

    assert sent(guild, VOTE) == 1  # le bulletin seul
    await cog.cog_unload()


async def test_pronostics_cut_while_open_refuse_choices(bot, guild, shameless_settings, client, post_event, fake_api):
    shameless_settings.pronostics_channel_id = PRONOSTICS
    await post_event(client, teams_formed(series_id=7))
    view = view_of(guild.get_channel(PRONOSTICS))
    shameless_settings.pronostics_enabled = False

    interaction = FakeInteraction(user=FakeMember(500))
    await choose(view, view.children[0].custom_id, interaction, ["A"])

    assert "coupés" in interaction.content
    assert fake_api.pronostics == {}


async def test_clips_follow_their_switch(fake_bot, guild, shameless_settings, fake_api, api):
    channel = guild.add_text_channel(CLIPS)
    shameless_settings.clips_channel_id = CLIPS
    cog = await load_clips(fake_bot, shameless_settings, api=api)

    shameless_settings.clips_enabled = False
    await cog.on_message(clip_message(channel, attachments=[clip_attachment(1)]))
    assert fake_api.clips == {}

    shameless_settings.clips_enabled = True
    await cog.on_message(clip_message(channel, attachments=[clip_attachment(1)]))
    assert len(fake_api.clips) == 1


async def test_a_new_link_applies_to_a_client_already_in_use(shameless_settings, fake_api, monkeypatch):
    from services.shameless_client import client_from_settings

    seen = []

    async def handle(_self, request):
        import httpx

        seen.append((str(request.url), request.headers["authorization"]))
        return httpx.Response(200, json={})

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", handle)
    client = client_from_settings(shameless_settings)
    await client.get_game(1)
    shameless_settings.api_url, shameless_settings.bot_to_api_key = "https://neuf.example/api", "neuve"
    await client.get_game(1)
    await client.aclose()

    assert seen == [
        ("https://api.shameless.example/bot/games/1", "Bearer test-bot-to-api-key"),
        ("https://neuf.example/api/bot/games/1", "Bearer neuve"),
    ]
