"""#211 liens de draft : MP au Capitaine et compte rendu à l'API, lien spectateur dans son salon.

Tout passe par le webhook signé ; Discord et l'API Shameless sont remplacés par les fakes.
"""
import logging
from dataclasses import replace

import discord
import pytest

from services.shameless_client import ShamelessApiClient
from tests.fakes import ANNOUNCE, FakeBot, captain_link, discord_error, load_links, spectator_link

CAPTAIN_URL = "https://shameless.example/draft/capitaine/lien-secret"
SPECTATOR_URL = "https://shameless.example/draft/spectateur/lien-secret"
SPECTATORS = 3004
SENT_ROUTE = "/bot/series/7/liens-capitaine/A/dm-envoye"
FAILED_ROUTE = "/bot/series/7/liens-capitaine/A/dm-echec"


@pytest.fixture
def api(fake_api):
    return ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)


@pytest.fixture
async def links(fake_bot, guild, shameless_settings, api):
    return await load_links(fake_bot, shameless_settings, api)


@pytest.fixture
def captain(fake_bot):
    return fake_bot.add_user(101)


def reports(fake_api):
    return [(call.path, call.payload) for call in fake_api.calls]


# =========================
# LIEN CAPITAINE
# =========================

async def test_the_captain_gets_the_link_and_shameless_is_told(links, captain, fake_api, client, post_event):
    response = await post_event(client, captain_link())

    assert response.json()["status"] == "processed"
    assert len(captain.dms) == 1 and CAPTAIN_URL in captain.dms[0]
    assert reports(fake_api) == [(SENT_ROUTE, None)]


async def test_a_retry_after_a_failed_report_does_not_send_the_link_again(
    links, captain, fake_api, client, post_event
):
    event = captain_link()
    fake_api.status = 503
    failed = await post_event(client, event)
    fake_api.status = None
    retry = await post_event(client, event)

    assert (failed.status_code, retry.status_code) == (500, 200)
    assert len(captain.dms) == 1
    assert reports(fake_api) == [(SENT_ROUTE, None)] * 2


async def test_an_older_shameless_without_the_sent_route_is_not_an_error(
    links, captain, fake_api, client, post_event
):
    fake_api.status = 404

    response = await post_event(client, captain_link())

    assert response.json()["status"] == "processed"
    assert len(captain.dms) == 1


@pytest.mark.parametrize("discord_id, dm_error, reason", [
    (None, None, "compte_non_lie"),
    ("101", discord_error(discord.Forbidden, 403), "dm_ferme"),
    ("101", discord_error(discord.HTTPException, 400), "autre"),
    ("999", None, "autre"),  # compte Discord inconnu
])
async def test_a_link_that_cannot_be_delivered_is_reported_with_its_reason(
    links, captain, fake_api, client, post_event, discord_id, dm_error, reason
):
    captain.dm_error = dm_error

    response = await post_event(client, captain_link(discord_id=discord_id))

    assert response.json()["status"] == "processed"
    assert captain.dms == []
    assert reports(fake_api) == [(FAILED_ROUTE, {"raison": reason})]


async def test_without_url_the_captain_gets_nothing_and_shameless_is_told(
    links, captain, fake_api, client, post_event
):
    response = await post_event(client, captain_link(url=None))

    assert response.json()["status"] == "processed"
    assert captain.dms == []
    assert reports(fake_api) == [(FAILED_ROUTE, {"raison": "autre"})]


@pytest.mark.parametrize("error", [
    discord_error(discord.DiscordServerError, 503),
    discord_error(discord.HTTPException, 429),
    OSError("réseau coupé"),
])
async def test_discord_down_is_left_to_a_retry(links, captain, fake_api, client, post_event, error):
    event = captain_link()
    captain.dm_error = error
    failed = await post_event(client, event)
    assert failed.status_code == 500
    assert fake_api.calls == []  # rien n'est annoncé tant que l'issue est inconnue

    captain.dm_error = None
    retry = await post_event(client, event)

    assert retry.json()["status"] == "processed"
    assert len(captain.dms) == 1
    assert reports(fake_api) == [(SENT_ROUTE, None)]


@pytest.mark.parametrize("broken", [{"team": "C"}, {"series_id": "s-1"}])
async def test_an_unusable_captain_event_is_acknowledged(links, captain, fake_api, client, post_event, broken):
    response = await post_event(client, captain_link(**broken))

    assert response.json()["status"] == "processed"
    assert captain.dms == [] and fake_api.calls == []


# =========================
# LIEN SPECTATEUR
# =========================

async def test_the_spectator_link_is_posted_once_in_its_channel(
    links, guild, fake_bot, shameless_settings, make_client, post_event
):
    channel = guild.add_text_channel(SPECTATORS)
    # réglé après le chargement du cog : lu à l'usage
    links.settings = replace(shameless_settings, spectator_channel_id=SPECTATORS)
    client = await make_client()

    await post_event(client, spectator_link())
    await post_event(client, spectator_link())  # republié avec un autre event_id

    assert len(channel.sent) == 1 and SPECTATOR_URL in channel.sent[0]["content"]
    assert guild.get_channel(ANNOUNCE).sent == []


async def test_without_its_own_channel_the_spectator_link_goes_to_the_announcements(
    links, guild, client, post_event
):
    await post_event(client, spectator_link())

    assert SPECTATOR_URL in guild.get_channel(ANNOUNCE).sent[0]["content"]


async def test_an_unreachable_channel_is_left_to_a_retry(shameless_settings, make_client, post_event):
    bot = FakeBot()
    await load_links(bot, shameless_settings)
    client = await make_client(bot)
    event = spectator_link()
    assert (await post_event(client, event)).status_code == 500

    channel = bot.add_guild(1).add_text_channel(ANNOUNCE)

    assert (await post_event(client, event)).json()["status"] == "processed"
    assert len(channel.sent) == 1


async def test_nothing_is_posted_without_url_or_without_channel(
    links, guild, shameless_settings, client, post_event
):
    no_url = await post_event(client, spectator_link(url=None))
    links.settings = replace(shameless_settings, announce_channel_id=None)
    no_channel = await post_event(client, spectator_link())

    assert no_url.json()["status"] == no_channel.json()["status"] == "processed"
    assert guild.get_channel(ANNOUNCE).sent == []


# =========================
# COMMUN
# =========================

async def test_links_switched_off_send_nothing_but_tell_shameless(
    links, captain, guild, fake_api, shameless_settings, client, post_event
):
    links.settings = replace(shameless_settings, links_enabled=False)

    responses = [await post_event(client, event) for event in (captain_link(), spectator_link())]

    assert [r.json()["status"] for r in responses] == ["processed"] * 2
    assert captain.dms == [] and guild.get_channel(ANNOUNCE).sent == []
    assert len(fake_api.calls) == 1 and "autre" in str(fake_api.calls[0])


async def test_draft_links_never_reach_the_logs(links, captain, guild, fake_api, client, post_event, caplog):
    caplog.set_level(logging.DEBUG)
    fake_api.status = 503
    await post_event(client, captain_link())
    captain.dm_error = OSError("réseau coupé")
    await post_event(client, captain_link(team="B"))
    fake_api.status = 409
    await post_event(client, captain_link(url=None))
    await post_event(client, spectator_link())

    assert caplog.text  # les échecs sont bien tracés
    assert "lien-secret" not in caplog.text
