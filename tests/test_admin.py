"""Page /admin : accès, CSRF, réglages appliqués au bot en marche et conservés."""
import asyncio
import logging
from dataclasses import replace
from types import SimpleNamespace

import discord
import httpx
import pytest

from bot_settings import BotSettings, SettingsError
from internal_api import create_internal_api
from main import MyBot
from services.journal import JournalHandler
from tests.conftest import TEST_ENV

PASSWORD = "un-long-mot-de-passe"


class Guild:
    icon = None
    member_count = 12
    me = None

    def __init__(self, guild_id, name):
        self.id, self.name, self.left = guild_id, name, False

    async def leave(self):
        self.left = True


@pytest.fixture
def web_settings(bot_settings):
    return replace(bot_settings, internal_api=replace(bot_settings.internal_api, web_password=PASSWORD))


@pytest.fixture
async def bot(web_settings, monkeypatch):
    bot = MyBot(web_settings)
    await bot.load_extension("commands.troll")
    await bot.load_extension("cogs.secret_santa")
    bot.runtime_loop = asyncio.get_running_loop()
    guild = Guild(2**60 + 1, "Zoo")
    bot._connection._guilds = {guild.id: guild}

    async def fetch_user(user_id):
        if user_id == 404:
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "unknown")
        return SimpleNamespace(id=user_id, name="Alice", bot=user_id == 99)

    monkeypatch.setattr(bot, "fetch_user", fetch_user)
    yield bot
    await bot.close()


def make_client(bot, settings, **kw):
    app = create_internal_api(bot, settings)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bot", **kw)


@pytest.fixture
async def admin(bot, web_settings):
    async with make_client(bot, web_settings, auth=("moi", PASSWORD), headers={"X-Uchuu": "1"}) as client:
        yield client


async def test_access_needs_the_password_and_is_off_without_one(bot, bot_settings, web_settings):
    async with make_client(bot, web_settings) as client:
        for path in ("/admin", "/admin/app.js", "/admin/api/state"):
            assert (await client.get(path)).status_code == 401
            assert (await client.get(path, auth=("moi", "faux"))).status_code == 401
    async with make_client(bot, bot_settings) as client:
        assert (await client.get("/admin", auth=("moi", ""))).status_code == 404


async def test_writes_without_the_custom_header_are_refused(bot, web_settings):
    guild = bot.guilds[0]
    async with make_client(bot, web_settings, auth=("moi", PASSWORD)) as client:
        assert (await client.delete(f"/admin/api/guilds/{guild.id}")).status_code == 403
    assert not guild.left


async def test_page_and_state(admin, bot):
    page = await admin.get("/admin")
    state = (await admin.get("/admin/api/state")).json()

    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert state["guilds"][0]["id"] == str(2**60 + 1)  # texte : JavaScript arrondirait le nombre
    assert state["prefix"] == "$$" and state["santa"]["enabled"]


async def test_prefix_changes_live_and_survives_a_restart(admin, bot, web_settings):
    assert (await admin.put("/admin/api/prefix", json={"prefix": "!"})).status_code == 204
    assert bot.command_prefix == "!"
    restarted = MyBot(web_settings)
    assert restarted.command_prefix == "!"
    await restarted.close()

    for bad in ("", "a b", "trop-long", "`"):
        assert (await admin.put("/admin/api/prefix", json={"prefix": bad})).status_code == 422
    assert bot.command_prefix == "!"


async def test_modules_and_targets_apply_to_the_running_bot(admin, bot):
    troll = bot.get_cog("Troll")
    await admin.put("/admin/api/troll", json={"enabled": True})
    await admin.put("/admin/api/santa", json={"enabled": False})
    assert troll.enabled and not bot.get_cog("SecretSanta").store.is_enabled()

    big_id = 2**60 + 3
    assert (await admin.post("/admin/api/targets", json={"user_id": str(big_id), "name": ""})).status_code == 204
    assert troll.targets[big_id] == "alice"
    assert (await admin.post("/admin/api/targets", json={"user_id": "99"})).status_code == 400
    assert (await admin.post("/admin/api/targets", json={"user_id": "404"})).status_code == 404
    await admin.delete(f"/admin/api/targets/{big_id}")
    assert big_id not in troll.targets


async def test_leave_guild(admin, bot):
    guild = bot.guilds[0]
    assert (await admin.delete("/admin/api/guilds/1")).status_code == 404
    assert (await admin.delete(f"/admin/api/guilds/{guild.id}")).status_code == 204
    assert guild.left


def test_short_password_is_refused():
    with pytest.raises(SettingsError, match="WEB_PASSWORD"):
        BotSettings.from_env({**TEST_ENV, "WEB_PASSWORD": "court"})


def test_journal_keeps_the_latest_lines_with_the_error():
    handler = JournalHandler(size=2)
    logger = logging.Logger("test")
    logger.addHandler(handler)
    logger.info("un")
    logger.info("deux %s", 2)
    try:
        raise ValueError("cassé")
    except ValueError:
        logger.exception("trois")

    assert [e["text"] for e in handler.entries] == ["deux 2", "trois (ValueError: cassé)"]
