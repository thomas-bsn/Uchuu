"""Page /admin : accès, CSRF, réglages appliqués au bot en marche et conservés."""
import asyncio
import logging
import time
from dataclasses import replace
from types import SimpleNamespace

import discord
import httpx
import pytest
import uvicorn

from bot_settings import BotSettings, SettingsError
from controllers.admin_controller import sign
from internal_api import create_internal_api
from main import MyBot
from services.bot_store import BotStore
from services.journal import JournalHandler
from services.secret_santa import Participant
from tests.conftest import TEST_ENV

PASSWORD = "un-long-mot-de-passe"


class Guild:
    icon = None
    member_count = 12
    me = None
    voice_channels = text_channels = ()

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
    async with make_client(bot, web_settings, headers={"X-Uchuu": "1"}) as client:
        assert (await client.post("/admin/login", json={"password": PASSWORD})).status_code == 204
        yield client


async def test_access_needs_the_password_and_is_off_without_one(bot, bot_settings, web_settings, monkeypatch):
    monkeypatch.setattr("controllers.admin_controller.asyncio.sleep", no_sleep)
    async with make_client(bot, web_settings, headers={"X-Uchuu": "1"}) as client:
        home = await client.get("/")
        assert home.status_code == 307 and home.headers["location"] == "/admin"
        page = await client.get("/admin")
        assert page.status_code == 401 and "app.js" not in page.text  # page de connexion
        assert (await client.get("/admin/style.css")).status_code == 200
        assert (await client.post("/admin/login", json={"password": "faux"})).status_code == 401
        for path in ("app.js", "api/state"):
            assert (await client.get(f"/admin/{path}")).status_code == 401
        assert (await client.get("/admin/index.html")).status_code == 404
    async with make_client(bot, bot_settings, headers={"X-Uchuu": "1"}) as client:
        assert (await client.get("/")).status_code == 404
        assert (await client.get("/admin")).status_code == 404
        assert (await client.post("/admin/login", json={"password": ""})).status_code == 404


async def no_sleep(_seconds):
    pass


async def test_forged_expired_or_closed_sessions_are_refused(bot, web_settings):
    now = int(time.time())
    for cookie in ("", "x", f"{now + 99}.", sign("autre", now + 99), sign(PASSWORD, now - 1)):
        async with make_client(bot, web_settings, cookies={"uchuu_session": cookie}) as client:
            assert (await client.get("/admin/api/state")).status_code == 401, cookie


async def test_logout_ends_the_session(admin):
    await admin.post("/admin/logout")
    assert (await admin.get("/admin/api/state")).status_code == 401


async def test_writes_without_the_custom_header_are_refused(admin, bot):
    guild = bot.guilds[0]
    del admin.headers["X-Uchuu"]
    assert (await admin.delete(f"/admin/api/guilds/{guild.id}")).status_code == 403
    assert not guild.left


async def test_page_and_state(admin, bot):
    page = await admin.get("/admin")
    state = (await admin.get("/admin/api/state")).json()

    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert state["guilds"][0]["id"] == str(2**60 + 1)  # texte : JavaScript arrondirait le nombre
    assert state["prefix"] == "$$" and state["santa"]["enabled"]
    names = [c["name"] for c in state["commands"]]
    assert "troll add" in names and "santa-pairs" not in names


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


def test_journal_survives_restarts_and_stays_bounded(shameless_db_path, monkeypatch):
    monkeypatch.setattr("services.bot_store.JOURNAL_SIZE", 2)
    handler = JournalHandler(BotStore(str(shameless_db_path)))
    logger = logging.Logger("test")
    logger.addHandler(handler)
    uvicorn.Config(None)  # configure les logs et ferme les handlers existants, comme au démarrage du bot
    logger.info("un")
    logger.info("deux %s", 2)
    try:
        raise ValueError("cassé")
    except ValueError:
        logger.exception("trois")
    handler._writer.shutdown()  # attend la fin des écritures

    texts = [e["text"] for e in BotStore(str(shameless_db_path)).journal()]
    assert texts == ["trois (ValueError: cassé)", "deux 2"]


async def test_command_uses_are_counted_without_their_arguments(admin, bot):
    ctx = SimpleNamespace(author="alice", command=bot.get_command("santa"), guild=None, args=[7])
    await bot.on_command_completion(ctx)
    await bot.on_command_completion(ctx)

    (use,) = (await admin.get("/admin/api/state")).json()["command_uses"]
    assert use["command"] == "santa" and use["count"] == 2 and set(use) == {"at", "command", "count"}


async def test_status_is_saved_before_the_bot_is_ready(admin, bot):
    assert (await admin.put("/admin/api/status", json={"status": "à LoL"})).status_code == 204
    assert (await admin.get("/admin/api/state")).json()["bot"]["status"] == "à LoL"
    assert (await admin.put("/admin/api/status", json={"status": ""})).status_code == 422


class Channel:
    def __init__(self, channel_id, name, writable=True, members=()):
        self.id, self.name, self.members, self.sent = channel_id, name, list(members), []
        self.permissions = SimpleNamespace(view_channel=True, send_messages=writable)

    def permissions_for(self, _me):
        return self.permissions

    async def send(self, content, allowed_mentions):
        self.sent.append((content, allowed_mentions))


async def test_guild_page_and_message(admin, bot):
    guild = bot.guilds[0]
    member = SimpleNamespace(display_name="Alice", display_avatar=SimpleNamespace(with_size=lambda _: SimpleNamespace(url="u")))
    general, locked = Channel(1, "général"), Channel(2, "annonces", writable=False)
    guild.text_channels = [general, locked]
    guild.voice_channels = [Channel(3, "vide"), Channel(4, "vocal", members=[member])]
    url = f"/admin/api/guilds/{guild.id}"

    page = (await admin.get(url)).json()
    assert (await admin.get("/admin/api/state")).json()["guilds"][0]["in_voice"] == 1
    assert [c["name"] for c in page["channels"]] == ["général"]
    assert page["voice"] == [{"name": "vocal", "members": [{"name": "Alice", "avatar": "u"}]}]

    assert (await admin.post(f"{url}/messages", json={"channel_id": "1", "content": "salut @everyone"})).status_code == 204
    ((content, mentions),) = general.sent
    assert content == "salut @everyone" and mentions.everyone is False and mentions.roles is False
    for channel_id, text in (("2", "non"), ("9", "non"), ("1", "  ")):
        assert (await admin.post(f"{url}/messages", json={"channel_id": channel_id, "content": text})).status_code == 400
    assert not locked.sent


async def test_santa_page_hides_pairs_and_resends_only_failures(admin, bot, monkeypatch):
    monkeypatch.setattr("services.secret_santa.SEND_DELAY_SECONDS", 0)
    guild = bot.guilds[0]
    guild.text_channels = guild.voice_channels = []
    store = bot.get_cog("SecretSanta").store
    people = [Participant(i, f"p{i}") for i in (1, 2, 3)]
    store.create_draw(guild.id, 2026, 1, people, {1: 2, 2: 3, 3: 1})
    for giver in (1, 2):
        store.mark_sent(guild.id, 2026, giver)
    received = []

    async def fetch_user(user_id):
        async def send(text):
            received.append(user_id)
        return SimpleNamespace(id=user_id, send=send)

    monkeypatch.setattr(bot, "fetch_user", fetch_user)
    url = f"/admin/api/guilds/{guild.id}"

    before = (await admin.get(url)).json()["santa"]
    assert before == {"sending": False, "participants": [
        {"name": "p1", "sent": True}, {"name": "p2", "sent": True}, {"name": "p3", "sent": False}]}

    store.set_enabled(False)
    assert (await admin.post(f"{url}/santa/retry")).status_code == 409
    store.set_enabled(True)
    assert (await admin.post(f"{url}/santa/retry")).status_code == 202
    async with asyncio.timeout(5):
        while store.progress(guild.id, 2026)[1]:
            await asyncio.sleep(0.01)
    assert received == [3]
