"""Rôles « Cost D » à « Cost SS » : le bot les crée et les aligne sur la liste de Shameless.

Un rôle est reconnu à son nom exact. Seuls ces six rôles sont donnés ou retirés, jamais un autre.
"""
from __future__ import annotations

import logging

import discord

logger = logging.getLogger(__name__)

# Du plus bas au plus haut, aux couleurs du site
COLOURS = {"D": 0x8B8B94, "C": 0xCBD5E1, "B": 0x4C9AFF, "A": 0x3ECF8E, "S": 0xF2C14E, "SS": 0xFF5A4F}
# Membres affichés à part dans la liste, et rôle que tout le monde peut mentionner
OPTIONS = {"hoist": True, "mentionable": True}
REASON = "Cost Shameless"


def role_name(tier: str) -> str:
    return f"Cost {tier}"


def existing_roles(guild) -> dict[str, discord.Role]:
    by_name = {role.name: role for role in guild.roles}
    return {tier: by_name[role_name(tier)] for tier in COLOURS if role_name(tier) in by_name}


def roles_problem(guild) -> str | None:
    """Ce qui empêche le bot de donner les rôles, en clair ; None si tout est bon."""
    if not guild.me.guild_permissions.manage_roles:
        return "Permission manquante sur le serveur : Gérer les rôles."
    above = [role.name for role in existing_roles(guild).values() if role >= guild.me.top_role]
    if above:
        return f"Place le rôle du bot au-dessus de : {', '.join(above)}."
    return None


async def _create_missing(guild) -> dict[str, discord.Role]:
    roles = existing_roles(guild)
    missing = [tier for tier in COLOURS if tier not in roles]
    if not missing:
        return roles
    for tier in missing:
        roles[tier] = await guild.create_role(
            name=role_name(tier), colour=discord.Colour(COLOURS[tier]), permissions=discord.Permissions.none(), reason=REASON, **OPTIONS
        )
    # Discord crée un rôle tout en bas, et la couleur d'un pseudo vient de son rôle le plus haut :
    # on les monte juste sous le bot, une seule fois, pour respecter un rangement fait à la main ensuite
    # La liste entière, sans trou : Discord peut donner la même place à plusieurs rôles
    ours, top = {role.id for role in roles.values()}, guild.me.top_role
    others = [role for role in guild.roles if role.id not in ours]
    below = [role for role in others if role < top]
    order = [*below, *(roles[tier] for tier in COLOURS), *others[len(below):]]
    try:
        await guild.edit_role_positions({role: position for position, role in enumerate(order)}, reason=REASON)
    except discord.HTTPException as error:  # mal placés, les rôles marchent quand même
        logger.warning("shameless: rôles de cost créés mais pas placés sous le bot : %s", error)
    return roles


async def _put_in_order(guild, roles: dict[str, discord.Role]) -> None:
    """Les rôles de cost de D (en bas) à SS (en haut), aux places qu'ils occupent déjà : un bloc rangé à la main reste où il est.

    Discord crée chaque rôle tout en bas : sans ce rangement, le dernier créé (SS) finissait le plus bas."""
    wanted = [roles[tier] for tier in COLOURS if tier in roles]
    if sorted(wanted) == wanted:
        return
    # La liste entière, sans trou : Discord peut donner la même place à plusieurs rôles
    order, ours = list(guild.roles), iter(wanted)
    order = [next(ours) if role in wanted else role for role in order]
    try:
        await guild.edit_role_positions({role: position for position, role in enumerate(order)}, reason=REASON)
    except discord.HTTPException as error:  # mal rangés, les rôles marchent quand même
        logger.warning("shameless: rôles de cost pas remis dans l'ordre : %s", error)


async def sync_roles(guild, tiers: dict[int, str]) -> None:
    """Donne à chaque membre le rôle de son tier et retire les autres rôles de cost.

    `tiers` : compte Discord -> tier. Un compte absent n'est pas lié : il n'a aucun rôle de cost."""
    if roles_problem(guild):
        return  # affiché dans la santé ; repris dès que c'est réglé
    roles = await _create_missing(guild)
    await _put_in_order(guild, roles)
    ours = {role.id for role in roles.values()}
    for member in guild.members:
        wanted = roles.get(tiers.get(member.id))
        held = [role for role in member.roles if role.id in ours]
        extra = [role for role in held if role != wanted]
        try:
            if wanted and wanted not in held:
                await member.add_roles(wanted, reason=REASON)
            if extra:
                await member.remove_roles(*extra, reason=REASON)
        except discord.HTTPException as error:  # parti entre-temps… : les autres membres continuent
            logger.warning("shameless: rôle de cost non mis à jour pour %s (Discord %s)", member.id, error.status)
    # En dernier : un refus ici n'empêche pas de donner les rôles
    for role in roles.values():
        if not (role.hoist and role.mentionable):
            await role.edit(**OPTIONS, reason=REASON)
