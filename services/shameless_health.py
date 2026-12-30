"""Santé de l'intégration Shameless : Discord, API et permissions de chaque fonction.

Lue par Shameless (`GET /internal/shameless/health`) et par la page /admin. Jamais de secret
ni de message d'erreur brut dans le résultat.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass

from services.shameless_client import ShamelessApiError, client_from_settings
from services.shameless_roles import roles_problem

API_TIMEOUT_SECONDS = 5
PERMISSION_NAMES = {
    "view_channel": "Voir le salon",
    "send_messages": "Envoyer des messages",
    "embed_links": "Intégrer des liens",
    "attach_files": "Joindre des fichiers",
    "read_message_history": "Voir les anciens messages",
    "connect": "Se connecter",
}
POST = ("view_channel", "send_messages", "embed_links", "attach_files")  # les affiches sont des fichiers


@dataclass(frozen=True)
class Feature:
    key: str  # l'interrupteur est `<key>_enabled` dans ShamelessSettings
    label: str
    channels: tuple[str, ...]  # réglages des salons utilisés
    permissions: tuple[str, ...]


FEATURES = (
    Feature("links", "Liens de draft", ("spectator_channel_id",), ("view_channel", "send_messages")),
    Feature("announces", "Annonces et récaps", ("announce_channel_id",), POST),
    Feature("votes", "Votes GROSSE MERDE", ("vote_channel_id",), POST),
    Feature("pronostics", "Pronostics", ("pronostics_channel_id",), POST),
    Feature("ranks", "Changements de cost", ("ranks_channel_id",), POST),
    Feature("clips", "Clips", ("clips_channel_id",), ("view_channel", "read_message_history", "send_messages")),
)


def _channel_id(settings, name: str) -> int | None:
    if name == "spectator_channel_id":
        return settings.spectator_channel_id or settings.announce_channel_id
    return getattr(settings, name)


def missing_permissions(guild, channel, feature: Feature) -> list[str]:
    granted = channel.permissions_for(guild.me)
    return [PERMISSION_NAMES[name] for name in feature.permissions if not getattr(granted, name)]


def _feature_health(settings, guild, feature: Feature) -> dict:
    enabled = getattr(settings, f"{feature.key}_enabled")
    ids = [_channel_id(settings, name) for name in feature.channels]
    channels = [guild.get_channel(channel_id) if guild and channel_id else None for channel_id in ids]
    problems = []
    if not all(ids):
        problems.append("Aucun salon choisi.")
    elif guild is None:
        problems.append("Serveur Discord introuvable.")
    elif not all(channels):
        problems.append("Salon introuvable sur le serveur.")
    for channel in filter(None, channels):
        if missing := missing_permissions(guild, channel, feature):
            problems.append(f"{channel.name}, permissions manquantes : {', '.join(missing)}.")
    first = channels[0]
    return {
        "key": feature.key,
        "label": feature.label,
        "enabled": enabled,
        "channel": {"id": str(first.id), "name": first.name} if first else None,
        # Coupée exprès : rien à signaler
        "ok": not (enabled and problems),
        "problem": " ".join(problems) if enabled and problems else None,
    }


def _roles_health(settings, guild) -> dict:
    """Seule fonction sans salon : ses droits se lisent sur le serveur."""
    problem = roles_problem(guild) if guild else "Serveur Discord introuvable."
    problem = problem if settings.roles_enabled else None  # coupée exprès : rien à signaler
    return {"key": "roles", "label": "Rôles de cost", "enabled": settings.roles_enabled, "channel": None, "ok": not problem, "problem": problem}


async def _api_health(settings) -> dict:
    error = None
    try:
        client = client_from_settings(settings)
    except ShamelessApiError:
        return {"ok": False, "error": "Le bot n'est pas lié à Shameless."}
    try:
        async with asyncio.timeout(API_TIMEOUT_SECONDS):
            await client.get_sante()
    except TimeoutError:
        error = "Shameless ne répond pas."
    except ShamelessApiError as failure:
        if failure.status is None:
            error = "Shameless est injoignable."
        elif failure.status == 401:
            error = "Shameless refuse la clé du bot : refais la liaison."
        elif failure.status == 404:
            error = "Shameless est trop ancien pour ce bot : mets-le à jour."
        else:
            error = f"Shameless a répondu {failure.status}."
    finally:
        await client.aclose()
    return {"ok": error is None, "error": error}


async def read_health(bot, settings) -> dict:
    """Répond même si le bot n'est pas encore connecté à Discord."""
    connected = bot.is_ready()
    guild = bot.get_guild(settings.guild_id) if connected and settings.guild_id else None
    return {
        "discord": {
            "connected": connected,
            "latency_ms": round(bot.latency * 1000) if math.isfinite(bot.latency) else None,
        },
        "guild": {"id": str(guild.id), "name": guild.name} if guild else None,
        "api": await _api_health(settings),
        "features": [*(_feature_health(settings, guild, feature) for feature in FEATURES), _roles_health(settings, guild)],
    }
