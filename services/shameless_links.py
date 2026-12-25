"""Liens de draft : texte des messages et envoi en MP, communs aux vrais liens et à leur test."""
from __future__ import annotations

import discord

from services.shameless_client import RETRYABLE_STATUSES

# Raisons d'un MP non parti (contrat de `dm-echec`)
NOT_LINKED = "compte_non_lie"
DM_CLOSED = "dm_ferme"
OTHER = "autre"


def captain_message(team: str, url: str) -> str:
    return f"👑 Tu es Capitaine de l'Équipe {team}. Ton lien de draft, à garder pour toi : {url}"


def spectator_message(url: str) -> str:
    return f"👀 La draft se suit en direct ici : {url}"


async def send_dm(bot, discord_id: int, text: str) -> str | None:
    """Envoie le MP. None s'il est parti, sinon la raison ; une panne de Discord remonte."""
    try:
        user = bot.get_user(discord_id) or await bot.fetch_user(discord_id)
        await user.send(text)
    except discord.Forbidden:
        return DM_CLOSED
    except discord.HTTPException as error:
        if error.status in RETRYABLE_STATUSES or error.status >= 500:
            raise  # Discord injoignable : Shameless retente
        return OTHER
    return None
