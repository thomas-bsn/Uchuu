"""Rôles de cost : ce que Shameless dit, le serveur Discord le montre, et rien d'autre ne bouge."""
import discord
import pytest

from cogs.shameless_roles import ShamelessRoles
from services.shameless_client import ShamelessApiClient, ShamelessApiError
from services.shameless_health import _roles_health

NAMES = ["Cost D", "Cost C", "Cost B", "Cost A", "Cost S", "Cost SS"]


@pytest.fixture
def cog(fake_bot, guild, fake_api, shameless_settings):
    client = ShamelessApiClient(fake_api.base_url, fake_api.api_key, transport=fake_api.transport)
    return ShamelessRoles(fake_bot, shameless_settings, api=client)


def roles_of(member):
    return [role.name for role in member.roles]


async def test_missing_roles_are_created_once_just_below_the_bot_without_permissions(cog, guild):
    await cog.sync()
    await cog.sync()

    assert [r.name for r in guild.roles] == ["@everyone", "Potes", *NAMES, "Uchuu", "Admin"]
    assert all(r.permissions == discord.Permissions.none() for r in guild.roles if r.name in NAMES)
    assert guild.roles[-3].colour == discord.Colour(0xFF5A4F)


async def test_roles_created_in_disorder_are_put_back_from_d_up_to_ss_where_they_stand(cog, guild):
    # créés à la main ou mal placés : Discord met chaque nouveau rôle en bas, le dernier (SS) finit le plus bas
    for name in NAMES:
        await guild.create_role(name=name, colour=None, permissions=None, hoist=True, mentionable=True)
    assert [r.name for r in guild.roles if r.name in NAMES] == NAMES[::-1]

    await cog.sync()

    assert [r.name for r in guild.roles] == ["@everyone", *NAMES, "Potes", "Uchuu", "Admin"]


async def test_roles_are_shown_apart_and_mentionable_even_when_created_before(cog, guild):
    old = await guild.create_role(name="Cost C", colour=None, permissions=None, hoist=False, mentionable=False)

    await cog.sync()

    assert all(r.hoist and r.mentionable for r in guild.roles if r.name in NAMES)
    assert old in guild.roles and len(guild.roles) == 4 + len(NAMES)
    assert not any(r.hoist or r.mentionable for r in guild.roles if r.name not in NAMES)


async def test_a_member_follows_the_cost_from_link_to_unlink_and_keeps_other_roles(cog, guild, fake_api):
    linked, stranger = guild.add_member(1), guild.add_member(2)
    linked.roles.append(guild.roles[1])

    fake_api.costs = {"1": "C", "999": "S"}  # 999 : lié, mais pas sur ce serveur
    await cog.sync()
    assert (roles_of(linked), roles_of(stranger)) == (["Potes", "Cost C"], [])

    fake_api.costs = {"1": "B"}
    await cog.sync()
    assert roles_of(linked) == ["Potes", "Cost B"]

    fake_api.costs = {}
    await cog.sync()
    assert roles_of(linked) == ["Potes"]


async def test_nothing_moves_when_shameless_fails_or_the_feature_is_off(cog, guild, fake_api, shameless_settings):
    member = guild.add_member(1)
    fake_api.costs = {"1": "C"}
    await cog.sync()

    fake_api.status = 500
    with pytest.raises(ShamelessApiError):
        await cog.sync()
    fake_api.status, fake_api.costs = None, {}
    shameless_settings.roles_enabled = False
    await cog.sync()

    assert roles_of(member) == ["Cost C"]


async def test_a_member_discord_refuses_does_not_block_the_others(cog, guild, fake_api, monkeypatch):
    gone, member = guild.add_member(1), guild.add_member(2)
    fake_api.costs = {"1": "C", "2": "A"}

    async def refuse(*_roles, **_kwargs):
        raise discord.NotFound(type("R", (), {"status": 404, "reason": "Not Found"})(), "Unknown Member")

    monkeypatch.setattr(gone, "add_roles", refuse)
    await cog.sync()

    assert roles_of(member) == ["Cost A"]


async def test_roles_are_given_even_when_discord_refuses_to_place_them(cog, guild, fake_api, monkeypatch):
    member = guild.add_member(1)
    fake_api.costs = {"1": "C"}

    async def refuse(*_args, **_kwargs):
        raise discord.Forbidden(type("R", (), {"status": 403, "reason": "Forbidden"})(), "Missing Permissions")

    monkeypatch.setattr(guild, "edit_role_positions", refuse)
    await cog.sync()

    assert roles_of(member) == ["Cost C"]


async def test_a_missing_right_is_explained_and_stops_everything(cog, guild, fake_api, shameless_settings):
    member = guild.add_member(1)
    fake_api.costs = {"1": "C"}
    guild.me.guild_permissions = discord.Permissions.none()
    await cog.sync()
    assert len(guild.roles) == 4
    assert "Gérer les rôles" in _roles_health(shameless_settings, guild)["problem"]

    guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    await cog.sync()
    assert _roles_health(shameless_settings, guild)["ok"] is True

    guild.me.top_role = guild.roles[1]  # le rôle du bot redescend sous les siens
    fake_api.costs = {"1": "SS"}
    await cog.sync()
    assert roles_of(member) == ["Cost C"]
    assert "au-dessus de : Cost D" in _roles_health(shameless_settings, guild)["problem"]
