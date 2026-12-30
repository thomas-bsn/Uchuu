"""Page Shameless de /admin : liaison par code et réglages, appliqués à chaud et conservés."""
import base64
import json
import sqlite3

import httpx
import pytest

from bot_settings import BotSettings
from main import MyBot
from services.bot_store import BotStore
from tests.conftest import TEST_ENV
from tests.fakes import FakeGuild
from tests.test_admin import admin, bot, web_settings  # noqa: F401 (fixtures)

KEYS = {"botApiKey": "a1" * 32, "webhookSecret": "b2" * 32, "botToApiKey": "c3" * 32}
ANSWER = {**KEYS, "webUrl": "https://shameless.example"}
PAGE = "https://bot.example"
ZOO, CLUB = 2**60 + 1, 2**60 + 2
EVERYTHING = {
    "guild_id": str(ZOO), "announce_channel_id": "20",
    "vote_channel_id": "21", "pronostics_channel_id": None, "clips_channel_id": None, "spectator_channel_id": None,
    "ranks_channel_id": "20", "ranks_enabled": True,
    "links_enabled": True, "announces_enabled": False,
    "votes_enabled": True, "pronostics_enabled": True, "clips_enabled": True,
    "roles_enabled": True,
}


def code(api="https://shameless.example/api", **changes):
    raw = json.dumps({"v": 1, "api": api, "code": "ab" * 32, **changes}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


@pytest.fixture
def shameless(monkeypatch):
    """Ce que Shameless répond à l'échange, et les requêtes qu'il a reçues."""
    class Shameless:
        response = httpx.Response(200, json=ANSWER)

    remote = Shameless()
    remote.requests = []

    async def handle(_transport, request):
        remote.requests.append(request)
        return remote.response

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", handle)
    return remote


@pytest.fixture
def guilds(bot):  # noqa: F811
    zoo, club = FakeGuild(ZOO, name="Zoo"), FakeGuild(CLUB, name="Club")
    zoo.add_voice_channel(10, name="Équipe A")
    zoo.add_voice_channel(11, name="Équipe B")
    zoo.add_text_channel(20, name="annonces")
    zoo.add_text_channel(21, name="votes")
    club.add_text_channel(30, name="ailleurs")
    bot._connection._guilds = {ZOO: zoo, CLUB: club}


def link(admin, value):  # noqa: F811
    return admin.post("/admin/api/shameless/liaison", json={"code": value, "bot_url": PAGE})


async def restarted_settings(shameless_db_path):
    settings = BotSettings.from_env({**TEST_ENV, "SHAMELESS_DB_PATH": str(shameless_db_path)})
    await MyBot(settings).close()
    return settings.shameless


async def test_a_code_links_the_bot_now_and_after_a_restart(admin, bot, shameless, shameless_db_path):  # noqa: F811
    response = await link(admin, f"  {code()}\n")

    assert response.status_code == 204
    (request,) = shameless.requests
    assert (request.method, str(request.url)) == ("POST", "https://shameless.example/api/liaison-bot")
    assert json.loads(request.content) == {"code": "ab" * 32, "botUrl": PAGE}
    for settings in (bot.settings.shameless, await restarted_settings(shameless_db_path)):
        assert settings.api_url == "https://shameless.example/api"
        assert settings.web_url == "https://shameless.example"
        assert (settings.bot_api_key, settings.webhook_secret, settings.bot_to_api_key) == tuple(KEYS.values())


async def test_secrets_never_reach_the_browser(admin, bot, shameless):  # noqa: F811
    await link(admin, code())

    for path in ("state", "shameless", "shameless/health"):
        response = await admin.get(f"/admin/api/{path}")
        assert response.status_code == 200
        assert not any(secret in response.text for secret in KEYS.values())
    assert (await admin.get("/admin/api/shameless")).json()["linked"] is True


@pytest.mark.parametrize("api", [
    "http://shameless.example/api", "http://8.8.8.8/api", "http://169.254.169.254/api",
    "http://2852039166/api", "http://0xa9fea9fe/api", "http://[fe80::1]/api", "http://[::ffff:169.254.169.254]/api",
    "http://１６９。２５４。１６９。２５４/api", "http://0.0.0.0/api", "http://224.0.0.1/api", "http://exemple.local.fr/api", "ftp://localhost/api",
    "https://user:pw@shameless.example/api", "https://shameless.example/api?x=1", "https:///api", "https://x:port/api", 7,
])
async def test_an_unsafe_address_is_never_called(admin, shameless, api):  # noqa: F811
    assert (await link(admin, code(api))).status_code == 400
    assert shameless.requests == []


@pytest.mark.parametrize("api", [
    "http://localhost:5000/api", "http://127.0.0.1/api", "http://192.168.1.4:80/api", "http://[::1]/api", "http://[fd00::4]/api",
    "http://shameless-api:8080/api", "http://nas.local/api", "http://app.localhost/api",
])
async def test_http_is_accepted_on_a_private_network(admin, shameless, api):  # noqa: F811
    assert (await link(admin, code(api))).status_code == 204


@pytest.mark.parametrize("bad", ["", "é", "abc", "bm90IGpzb24", code(v=2), code(code="court"), code()[:-4], "W10"])
async def test_a_mangled_code_is_refused(admin, shameless, bad):  # noqa: F811
    assert (await link(admin, bad)).status_code in (400, 422)
    assert shameless.requests == []


@pytest.mark.parametrize("answer", [
    httpx.Response(401), httpx.Response(400), httpx.Response(500), httpx.Response(200, text="<html>"),
    httpx.Response(302, headers={"location": "https://ailleurs.example"}),
    httpx.Response(200, json={**ANSWER, "botApiKey": "court"}),
    httpx.Response(200, json={**ANSWER, "botApiKey": KEYS["webhookSecret"]}),
    httpx.Response(200, json={**ANSWER, "webUrl": "javascript:alert(1)"}),
])
async def test_a_failed_exchange_keeps_the_previous_link(admin, bot, shameless, answer):  # noqa: F811
    shameless.response = answer

    response = await link(admin, code())

    assert response.status_code == 400
    assert len(shameless.requests) == 1  # redirection jamais suivie
    assert bot.settings.shameless.bot_api_key == TEST_ENV["SHAMELESS_BOT_API_KEY"]
    assert not any(secret in response.text for secret in KEYS.values())


async def test_settings_apply_now_and_after_a_restart(admin, bot, guilds, shameless_db_path):  # noqa: F811
    assert (await admin.put("/admin/api/shameless", json=EVERYTHING)).status_code == 204

    for settings in (bot.settings.shameless, await restarted_settings(shameless_db_path)):
        assert (settings.guild_id, settings.announce_channel_id) == (ZOO, 20)
        assert settings.pronostics_channel_id is None and settings.announces_enabled is False
        assert settings.bot_api_key == TEST_ENV["SHAMELESS_BOT_API_KEY"]  # pas lié depuis le site : variable gardée

    page = (await admin.get("/admin/api/shameless")).json()
    assert page["settings"] == EVERYTHING
    assert page["guilds"][1] == {
        "id": str(ZOO), "name": "Zoo",
        "text": [{"id": "20", "name": "annonces"}, {"id": "21", "name": "votes"}],
    }


async def test_shameless_switches_a_feature_off_for_good(admin, bot, guilds, shameless_db_path):  # noqa: F811
    path, key = "/internal/shameless/features/", {"Authorization": f"Bearer {TEST_ENV['SHAMELESS_BOT_API_KEY']}"}
    assert (await admin.put(path + "announces", json={"enabled": False})).status_code == 401
    assert (await admin.put(path + "bot_api_key", json={"enabled": False}, headers=key)).status_code == 404

    assert (await admin.put(path + "announces", json={"enabled": False}, headers=key)).status_code == 204

    for settings in (bot.settings.shameless, await restarted_settings(shameless_db_path)):
        assert (settings.announces_enabled, settings.votes_enabled) == (False, True)


@pytest.mark.parametrize("changes, reason", [
    ({"guild_id": "5"}, "serveur"),
    ({"guild_id": None}, "serveur"),
    ({"vote_channel_id": "999"}, "votes"),  # n'existe pas
    ({"vote_channel_id": "30"}, "votes"),  # sur l'autre serveur
    ({"vote_channel_id": "10"}, "votes"),  # vocal
    ({"announce_channel_id": "10"}, "Salon des annonces"),  # vocal
])
async def test_a_wrong_channel_is_refused_and_changes_nothing(admin, bot, guilds, changes, reason):  # noqa: F811
    before = bot.settings.shameless.vote_channel_id

    response = await admin.put("/admin/api/shameless", json={**EVERYTHING, **changes})

    assert response.status_code == 400 and reason in response.json()["detail"]
    assert bot.settings.shameless.vote_channel_id == before


async def test_the_page_needs_a_login(bot, admin):  # noqa: F811
    await admin.post("/admin/logout")
    assert (await admin.get("/admin/api/shameless")).status_code == 401
    assert (await admin.put("/admin/api/shameless", json=EVERYTHING)).status_code == 401
    assert (await link(admin, code())).status_code == 401


@pytest.mark.parametrize("failure, new_code", [
    (httpx.ReadTimeout("x"), True), (httpx.RemoteProtocolError("x"), True), (httpx.ConnectError("x"), False),
])
async def test_a_lost_answer_asks_for_a_new_code(admin, monkeypatch, failure, new_code):  # noqa: F811
    async def handle(_transport, _request):
        raise failure

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", handle)

    detail = (await link(admin, code())).json()["detail"]

    assert ("Crée un nouveau code dans Shameless" in detail) == new_code
    assert ("Réessaie" in detail) != new_code


async def test_a_link_that_cannot_be_saved_asks_for_a_new_code(admin, bot, shameless, monkeypatch):  # noqa: F811
    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(bot.store, "set_shameless", full)

    response = await link(admin, code())

    assert response.status_code == 500 and "Crée un nouveau code dans Shameless" in response.json()["detail"]
    assert bot.settings.shameless.bot_api_key == TEST_ENV["SHAMELESS_BOT_API_KEY"]


async def test_an_unreadable_setting_is_ignored_and_reported(shameless_db_path):
    store = BotStore(str(shameless_db_path))
    store.set_shameless({"vote_channel_id": 21, "announce_channel_id": 20})
    with sqlite3.connect(shameless_db_path) as conn:
        conn.execute("UPDATE bot_settings SET value = '{cassé' WHERE key = 'shameless.vote_channel_id'")

    settings = await restarted_settings(shameless_db_path)

    assert settings.announce_channel_id == 20
    assert settings.vote_channel_id == int(TEST_ENV["SHAMELESS_VOTE_CHANNEL_ID"])
    assert "vote_channel_id" in store.journal()[0]["text"] and store.journal()[0]["level"] == "WARNING"
