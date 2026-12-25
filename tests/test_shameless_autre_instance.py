"""Relier le bot à un autre Shameless : ses Games recommencent à 1 et ne passent pas pour des doublons.
Relier la même adresse garde tout."""
import asyncio
import time

import pytest

from tests.fakes import PRONOSTICS, VOTE, game_completed, game_du_bot, game_pronostics, iso, series_pronostics
from tests.test_admin import admin, bot, web_settings  # noqa: F401 (fixtures)
from tests.test_shameless_admin import KEYS, code, link, shameless  # noqa: F401
from tests.test_shameless_essais import click, real_cogs, rows, sent_view, zoo  # noqa: F401

OLD, NEW = "https://ancien.example/api", "https://nouveau.example/api"


@pytest.fixture
async def played(admin, bot, zoo, real_cogs, fake_api, shameless, post_event):  # noqa: F811
    """La Game 1 de l'ancien Shameless est finie : vote ouvert, résultat des pronostics en attente."""
    settings = bot.settings.shameless
    settings.api_url, settings.vote_duration_seconds = OLD, 2
    fake_api.games[1] = game_du_bot(1, completed_at=iso(time.time()))
    fake_api.game_pronostics[1] = game_pronostics(1, votes_clos=False)
    fake_api.series_pronostics[1] = series_pronostics(1)
    event = game_completed("1", series_id="1")
    assert (await post_event(admin, event)).json()["status"] == "processed"
    assert len(zoo.get_channel(VOTE).sent) == 1
    return event


async def test_another_shameless_starts_from_scratch(played, admin, bot, zoo, fake_api, post_event, shameless_db_path):  # noqa: F811
    votes, pronostics = zoo.get_channel(VOTE), zoo.get_channel(PRONOSTICS)
    old_ids = sent_view(bot, votes, message=50)
    assert (await link(admin, code(NEW))).status_code == 204
    assert not any(rows(shameless_db_path).values())

    # l'ancien bulletin, toujours affiché, n'agit plus ; la clôture et la réconciliation non plus
    old = await click(bot, "vote:dofd:1", "12", user=101, message=50)
    assert "périmé" in old.content and fake_api.votes == {}
    fake_api.vote_status[1] = "clos"
    fake_api.game_pronostics[1] = game_pronostics(1, votes_clos=True)
    sent = len(pronostics.sent)
    await bot.get_cog("ShamelessPronostics").reconcile_pronostics()
    await asyncio.sleep(2.2)
    assert len(votes.sent) == 1 and len(pronostics.sent) == sent

    # la Game 1 du nouveau, même event_id : traitée comme neuve, avec ses propres boutons
    fake_api.games[1] = game_du_bot(1, completed_at="2099-01-01T00:00:00Z")
    replay = await post_event(admin, played, secret=KEYS["webhookSecret"])
    assert replay.json()["status"] == "processed" and len(votes.sent) == 2
    assert not set(old_ids) & set(sent_view(bot, votes, message=51))
    # et après un redémarrage, l'ancien message ne retrouve pas le nouveau vote
    bot._connection._view_store._views.clear()
    await bot.get_cog("ShamelessVotes").on_ready()
    assert not (await click(bot, "vote:dofd:1", "12", user=101, message=50)).replies


@pytest.mark.parametrize("address", [OLD, OLD + "/", OLD.replace("ancien", "Ancien")])
async def test_the_same_shameless_keeps_everything(played, admin, bot, zoo, fake_api, post_event, address):  # noqa: F811
    votes = zoo.get_channel(VOTE)
    assert (await link(admin, code(address))).status_code == 204

    replay = await post_event(admin, played, secret=KEYS["webhookSecret"])
    assert replay.json()["status"] == "duplicate" and len(votes.sent) == 1

    fake_api.vote_status[1] = "clos"
    await asyncio.sleep(2.2)
    assert len(votes.sent) == 2  # le vote en cours se clôt normalement


async def test_a_vote_read_while_the_link_changes_is_not_announced(played, admin, bot, zoo, fake_api, monkeypatch):  # noqa: F811
    cog = bot.get_cog("ShamelessVotes")
    get_votes = cog._api.get_votes
    fake_api.vote_status[1] = "clos"

    async def slow(game_id):
        await link(admin, code(NEW))
        return await get_votes(game_id)

    monkeypatch.setattr(cog._api, "get_votes", slow)
    await asyncio.sleep(2.2)

    assert bot.settings.shameless.api_url == NEW and len(zoo.get_channel(VOTE).sent) == 1
