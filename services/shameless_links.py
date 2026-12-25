"""Liens de draft : texte des messages et envoi en MP, communs aux vrais liens et à leur test."""
from __future__ import annotations

from typing import Any

import discord

from services.affiches import carte, lien
from services.shameless_client import RETRYABLE_STATUSES

# Raisons d'un MP non parti (contrat de `dm-echec`)
NOT_LINKED = "compte_non_lie"
DM_CLOSED = "dm_ferme"
OTHER = "autre"


async def captain_message(team: str, url: str) -> dict[str, Any]:
    text = "La draft démarre quand les deux Capitaines sont prêts.\n🤫 Ce lien est pour toi seul."
    return await carte("capitaine", "Tu es Capitaine", f"Équipe {team}", text, lien("Ouvrir ma draft", "⚔️", url))


async def spectator_message(url: str) -> dict[str, Any]:
    return await carte("spectateurs", "La draft est en direct", "Bans et picks sous tes yeux",
                       "Ouvre la page pour suivre la draft.", lien("Regarder la draft", "👀", url))


async def send_dm(bot, discord_id: int, message: dict[str, Any]) -> str | None:
    """Envoie le MP. None s'il est parti, sinon la raison ; une panne de Discord remonte."""
    try:
        user = bot.get_user(discord_id) or await bot.fetch_user(discord_id)
        await user.send(**message)
    except discord.Forbidden:
        return DM_CLOSED
    except discord.HTTPException as error:
        if error.status in RETRYABLE_STATUSES or error.status >= 500:
            raise  # Discord injoignable : Shameless retente
        return OTHER
    return None
