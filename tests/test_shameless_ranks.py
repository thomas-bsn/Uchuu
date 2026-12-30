"""Annonce d'un Joueur qui change de tier de cost, reçue par le webhook signé."""
from dataclasses import replace

import discord
import pytest

from cogs.shameless_ranks import ShamelessRanks
from tests.fakes import discord_error, make_event

GENERAL = 3010


def change(**data):
    return make_event("cost_tier_changed", {
        "player_id": "22", "player_name": "Wakes", "champion": None,
        "old_tier": "B", "new_tier": "A", "old_cost": 3.4, "new_cost": 3.6, **data,
    })


@pytest.fixture
def channel(guild):
    guild.add_text_channel(GENERAL)
    return guild.get_channel(GENERAL)


@pytest.fixture
async def ranks(fake_bot, channel, shameless_settings):
    cog = ShamelessRanks(fake_bot, replace(shameless_settings, ranks_channel_id=GENERAL))
    await cog.cog_load()
    return cog


async def test_a_promotion_and_a_demotion_are_announced_without_pinging_anyone(ranks, channel, client, post_event):
    await post_event(client, change())
    await post_event(client, change(player_name="@everyone", old_tier="A", new_tier="B", old_cost=3.7, new_cost=3.4))

    up, down = channel.sent
    assert up["content"] == "**Wakes** monte en **A** ! Son cost passe de 3,40 à 3,60."
    assert down["content"] == "**@everyone** descend en **B**. Son cost passe de 3,70 à 3,40."
    assert all(m["file"].filename == "changement_de_cost.gif" for m in (up, down))
    assert down["allowed_mentions"].everyone is False


async def test_an_outage_is_retried_and_the_announcement_stays_unique(ranks, channel, client, post_event):
    event, send = change(), channel.send

    async def down(*_args, **_kwargs):
        raise discord_error(discord.DiscordServerError, 503)

    channel.send = down
    assert (await post_event(client, event)).status_code == 500
    channel.send = send
    assert (await post_event(client, event)).json()["status"] == "processed"
    await post_event(client, event)
    assert len(channel.sent) == 1


@pytest.mark.parametrize("settings", [{"ranks_enabled": False}, {"ranks_channel_id": None}])
async def test_switched_off_or_without_channel_nothing_is_posted(ranks, channel, client, post_event, settings):
    ranks.settings = replace(ranks.settings, **settings)

    assert (await post_event(client, change())).json()["status"] == "processed"
    assert channel.sent == []


async def test_an_unreadable_change_is_acknowledged(ranks, channel, client, post_event):
    assert (await post_event(client, change(new_tier="Z"))).json()["status"] == "processed"
    assert channel.sent == []
