"""Envoi dans un salon réglé : un salon perdu est passé, une panne de Discord est retentée."""
from __future__ import annotations

import logging

import discord

logger = logging.getLogger(__name__)

# Supprimé, interdit au bot, ou sur un serveur qu'il a quitté : réessayer n'y changerait rien
GONE = (discord.NotFound, discord.Forbidden)


async def post(bot, channel_id: int, what: str, content: str | None = None, **message) -> discord.Message | None:
    """Envoie le message et le renvoie. None si le salon est perdu : c'est journalisé et l'event continue.

    Toute autre erreur (5xx, réseau) remonte : le webhook répond 500 et Shameless retente. Un salon
    absent du cache est demandé à Discord, car au démarrage son serveur peut ne pas être chargé."""
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        try:
            return await channel.send(content, **message)
        except discord.Forbidden:
            if "file" not in message:
                raise
            # Sans « Joindre des fichiers », l'affiche est refusée : son texte alternatif dit la même chose
            alt = message.pop("file").description
            return await channel.send("\n".join(filter(None, [alt, content]))[:2000], **message)
    except GONE as error:
        logger.warning("shameless: %s non publié, salon supprimé ou interdit au bot (Discord %s)", what, error.status)
        return None
