"""GET /internal/shameless/health : ce que Shameless lit pour dire si le bot va bien."""
import httpx
import pytest

from tests.conftest import SHAMELESS_BOT_API_KEY
from tests.fakes import ANNOUNCE, TEAM1, TEAM2, FakeBot, sign_webhook

HEALTH = "/internal/shameless/health"
AUTH = {"Authorization": f"Bearer {SHAMELESS_BOT_API_KEY}"}


@pytest.fixture
def shameless_online(fake_api, monkeypatch):
    """L'API appelée par un vrai client httpx du bot : la fausse, à la place du réseau."""

    async def handle(_transport, request):
        return await fake_api.transport.handle_async_request(request)

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", handle)
    return fake_api


async def read(client, headers=None):
    response = await client.get(HEALTH, headers=AUTH | (headers or {}))
    assert response.status_code == 200
    return response.json()


def feature(health, key):
    return next(f for f in health["features"] if f["key"] == key)


async def test_a_wrong_key_is_refused(client):
    assert (await client.get(HEALTH)).status_code == 401
    assert (await client.get(HEALTH, headers={"Authorization": "Bearer faux"})).status_code == 401


async def test_a_healthy_bot(client, guild, shameless_online):
    guild.get_channel(ANNOUNCE).name = "annonces"

    health = await read(client, sign_webhook(b""))

    assert health["discord"] == {"connected": True, "latency_ms": 42}
    assert health["guild"] == {"id": str(guild.id), "name": "Zoo"}
    assert health["webhook_signature_ok"] is True
    assert health["api"] == {"ok": True, "error": None}
    assert [f["key"] for f in health["features"]] == ["moves", "links", "announces", "votes", "pronostics", "clips"]
    channel = {"id": str(ANNOUNCE), "name": "annonces"}
    announces = feature(health, "announces")
    assert (announces["enabled"], announces["channel"], announces["ok"], announces["problem"]) == (True, channel, True, None)
    assert feature(health, "links")["channel"] == channel  # sans salon à lui : celui des annonces


async def test_a_wrong_signature_is_reported(client, guild, shameless_online):
    assert (await read(client))["webhook_signature_ok"] is False
    assert (await read(client, sign_webhook(b"", "autre-secret")))["webhook_signature_ok"] is False


async def test_missing_permissions_and_channels_are_named(client, guild, shameless_online, shameless_settings):
    guild.get_channel(ANNOUNCE).denied = ("send_messages", "embed_links")
    guild.get_channel(TEAM1).name = "Équipe A"
    guild.get_channel(TEAM2).name = "Équipe B"
    guild.get_channel(TEAM2).denied = ("move_members",)
    shameless_settings.vote_channel_id = 4242  # salon supprimé

    health = await read(client)

    problems = {f["key"]: f["problem"] for f in health["features"]}
    assert "Envoyer des messages, Intégrer des liens" in problems["announces"]
    assert "Équipe B" in problems["moves"] and "Déplacer des membres" in problems["moves"]
    assert "Équipe A" not in problems["moves"]
    assert "introuvable" in problems["votes"]
    assert problems["pronostics"] == "Aucun salon choisi."
    assert not any(f["ok"] for f in health["features"])


async def test_a_feature_switched_off_is_not_a_problem(client, guild, shameless_online, shameless_settings):
    shameless_settings.clips_enabled = False

    clips = feature(await read(client), "clips")

    assert (clips["enabled"], clips["ok"], clips["problem"]) == (False, True, None)


async def test_a_bot_not_connected_yet_still_answers(make_client, shameless_online):
    bot = FakeBot()
    client = await make_client(bot)
    bot.ready, bot.latency, bot.runtime_loop = False, float("nan"), None

    health = await read(client)

    assert health["discord"] == {"connected": False, "latency_ms": None}
    assert health["guild"] is None
    assert feature(health, "votes")["ok"] is False


async def test_an_api_refusing_the_key_or_unreachable_is_explained_without_secret(
    client, guild, shameless_online, shameless_settings, monkeypatch
):
    shameless_settings.bot_to_api_key = "cle-tres-secrete"
    refused = (await read(client))["api"]

    async def down(_transport, request):
        raise httpx.ConnectError(f"no route {request.headers['authorization']}")

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", down)
    unreachable = (await read(client))["api"]
    shameless_settings.api_url = None
    unlinked = (await read(client))["api"]

    assert not any(api["ok"] for api in (refused, unreachable, unlinked))
    assert "refuse" in refused["error"] and "injoignable" in unreachable["error"] and "lié" in unlinked["error"]
    assert "cle-tres-secrete" not in str((refused, unreachable, unlinked))


async def test_a_shameless_without_the_health_route_must_be_updated(client, guild, shameless_online):
    shameless_online.status = 404

    api = (await read(client))["api"]

    assert api["ok"] is False and "mets-le à jour" in api["error"]
