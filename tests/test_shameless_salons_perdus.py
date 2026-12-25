"""Un salon ou un serveur réglé puis supprimé, interdit ou quitté : journalisé et passé, sans bloquer
les autres fonctions. Une panne passagère de Discord échoue toujours, pour que Shameless retente."""
from dataclasses import replace

import discord
import pytest

from services.shameless_votes_store import GameVoteStore
from tests.fakes import (
    ANNOUNCE, CLIPS, PRONOSTICS, VOTE, clip_attachment, clip_message, discord_error, game_completed, game_du_bot,
    game_pronostics, game_started, load_clips, load_games, load_links, load_pronostics, load_votes, series_pronostics,
    said, spectator_link, teams_formed,
)

GONE = [(discord.NotFound, 404), (discord.Forbidden, 403)]
DOWN = discord_error(discord.DiscordServerError, 503)


def failing(error):
    async def fail(*_args, **_kwargs):
        raise error
    return fail


@pytest.fixture
def settings(shameless_settings):
    return replace(shameless_settings, pronostics_channel_id=PRONOSTICS, clips_channel_id=CLIPS)


@pytest.fixture
async def everything(fake_bot, guild, fake_api, settings):
    """Toutes les fonctions branchées comme au démarrage, sur un serveur complet."""
    from services.shameless_client import ShamelessApiClient

    guild.add_text_channel(PRONOSTICS)
    guild.add_text_channel(CLIPS)
    fake_api.games[1] = game_du_bot(1)
    fake_api.series_pronostics[1] = series_pronostics(1)
    fake_api.game_pronostics[1] = game_pronostics(1)
    api = ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)
    cogs = [await load(fake_bot, settings, api=api) for load in (load_games, load_links, load_pronostics, load_votes)]
    yield guild
    for cog in cogs:
        await cog.cog_unload()


def lose(bot, guild, channel_id, error, where):
    channel = guild.get_channel(channel_id)
    if where == "envoi":  # encore en cache, mais Discord refuse le message
        channel.send = failing(error)
    else:
        guild.text_channels.remove(channel)
        bot.fetch_channel = failing(error)


EVENTS = {
    ANNOUNCE: lambda: game_started("1", series_id="1"),
    VOTE: lambda: game_completed("1", series_id="1"),
    PRONOSTICS: lambda: teams_formed("1"),
}


@pytest.mark.parametrize("where", ["lecture", "envoi"])
@pytest.mark.parametrize("kind, status", GONE)
@pytest.mark.parametrize("channel_id", EVENTS)
async def test_a_lost_channel_is_logged_and_skipped(everything, fake_bot, client, post_event, caplog, channel_id, kind, status, where):
    lose(fake_bot, everything, channel_id, discord_error(kind, status), where)

    response = await post_event(client, EVENTS[channel_id]())

    assert response.json()["status"] == "processed"
    assert "supprimé ou interdit" in caplog.text


@pytest.mark.parametrize("where", ["lecture", "envoi"])
@pytest.mark.parametrize("channel_id", EVENTS)
async def test_a_discord_outage_still_asks_for_a_retry(everything, fake_bot, client, post_event, channel_id, where):
    fetch, channel = fake_bot.fetch_channel, everything.get_channel(channel_id)
    lose(fake_bot, everything, channel_id, DOWN, where)
    event = EVENTS[channel_id]()

    assert (await post_event(client, event)).status_code == 500

    if where == "envoi":
        del channel.send
    else:
        fake_bot.fetch_channel = fetch
        everything.text_channels.append(channel)
    assert (await post_event(client, event)).json()["status"] == "processed"
    assert channel.sent


async def test_the_other_functions_of_the_event_still_run(everything, fake_bot, fake_api, client, post_event):
    lose(fake_bot, everything, ANNOUNCE, discord_error(discord.NotFound, 404), "lecture")

    await post_event(client, game_completed("1", series_id="1"))

    assert fake_api.spectateurs == {1: []}
    assert everything.get_channel(VOTE).sent and everything.get_channel(PRONOSTICS).sent


async def test_a_spectator_link_for_a_lost_channel_is_skipped_without_showing_the_link(
    everything, fake_bot, client, post_event, caplog
):
    lose(fake_bot, everything, ANNOUNCE, discord_error(discord.Forbidden, 403), "envoi")

    assert (await post_event(client, spectator_link())).json()["status"] == "processed"
    assert "supprimé ou interdit" in caplog.text and "lien-secret" not in caplog.text


async def test_vote_results_for_a_lost_channel_are_dropped_not_retried_forever(everything, fake_bot, fake_api, settings):
    from services.shameless_client import ShamelessApiClient

    store = GameVoteStore(settings.db_path)
    store.open_window("1", 0, [])
    fake_api.vote_status[1] = "clos"
    lose(fake_bot, everything, VOTE, discord_error(discord.NotFound, 404), "lecture")

    api = ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)
    cog = await load_votes(fake_bot, settings, api=api)

    assert store.pending() == [] and cog._closers == {}
    await cog.cog_unload()


async def test_a_clip_that_discord_no_longer_serves_does_not_block_the_next_one(everything, fake_bot, fake_api, settings, caplog):
    from services.shameless_client import ShamelessApiClient

    api = ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)
    cog = await load_clips(fake_bot, settings, api=api)
    deleted, refused, good = clip_attachment(1), clip_attachment(2, filename="x.png", content_type="image/png"), clip_attachment(3)
    deleted.read = failing(discord_error(discord.NotFound, 404))
    message = clip_message(everything.get_channel(CLIPS), attachments=[deleted, refused, good])
    message.reply = failing(discord_error(discord.Forbidden, 403))

    await cog.on_message(message)

    assert list(fake_api.clips) == ["3"]
    assert "clip 1" in caplog.text


async def test_pronostic_results_survive_an_outage(everything, client, post_event):
    channel = everything.get_channel(PRONOSTICS)
    channel.send = failing(DOWN)
    event = game_completed("1", series_id="1")
    assert (await post_event(client, event)).status_code == 500

    del channel.send
    await post_event(client, event)

    assert "vu juste" in said(channel.sent[0])


async def test_without_the_right_to_attach_files_the_recap_is_posted_as_text(everything, client, post_event):
    channel = everything.get_channel(ANNOUNCE)
    send = channel.send

    async def no_files(content=None, **message):
        if "file" in message:
            raise discord_error(discord.Forbidden, 403)
        return await send(content, **message)

    channel.send = no_files
    await post_event(client, game_completed("1", series_id="1"))

    assert "Les Chauves" in channel.sent[0]["content"] and "Zed Main" in channel.sent[0]["content"]
