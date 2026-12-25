"""teams_formed (#4) : placer les Joueurs liés et connectés dans les vocaux d'équipe.

Un seul move, à la formation des Teams : les events de Game ne redéplacent personne,
les joueurs reviennent quand ils veulent. Mapping Team -> vocal et lecture du snapshot :
services.shameless_payloads.

Fonction coupée, serveur ou vocal non réglé -> rien à faire, l'event est traité.
Erreurs :
- serveur quitté, vocal d'équipe supprimé ou interdit -> logué, l'event est traité ;
- serveur pas encore chargé, panne de Discord (5xx, réseau) -> exception, 500, Shameless retente ;
- payload mal formé (Team absente, players null, discord_id invalide) -> ignoré et logué,
  l'event est traité : un retry ne le réparerait jamais.
"""
from __future__ import annotations

import logging

import discord

from services.shameless_channels import GONE
from services.shameless_events import ShamelessEvent
from services.shameless_payloads import linked_discord_ids, team_voice_ids, teams_of

logger = logging.getLogger(__name__)


def make_teams_formed_handler(bot, settings):
    async def on_teams_formed(event: ShamelessEvent) -> None:
        voice_ids = team_voice_ids(settings)
        if not settings.moves_enabled or not settings.guild_id or not all(voice_ids.values()):
            return
        series_id = event.data.get("series_id")
        guild = bot.get_guild(settings.guild_id)
        if guild is None or guild.unavailable:
            try:
                await bot.fetch_guild(settings.guild_id)
            except GONE:
                logger.warning("shameless %s: personne n'est déplacé, le bot a quitté le serveur réglé", event.event_id)
                return
            raise RuntimeError("serveur Shameless pas encore chargé")

        # résolution AVANT tout move : move_to(None) déconnecterait le membre.
        channels = {}
        for team_key, channel_id in voice_ids.items():
            channel = guild.get_channel(channel_id)
            if channel is None:
                logger.warning("shameless %s: personne n'est déplacé, vocal de la Team %s supprimé ou interdit au bot",
                               event.event_id, team_key)
                return
            channels[team_key] = channel

        outage = None
        teams = teams_of(event.data)
        for team_key, channel in channels.items():
            team = teams.get(team_key)
            if team is None:
                logger.warning("shameless %s: Team %s absente du snapshot teams_formed", event.event_id, team_key)
                continue
            for discord_id in linked_discord_ids(team):
                member = guild.get_member(discord_id)
                # pas sur le serveur / pas en vocal : Discord ne permet pas de move.
                # Déjà dans le bon salon : no-op (un retry ne re-déplace personne).
                if member is None or member.voice is None or member.voice.channel == channel:
                    continue
                try:
                    await member.move_to(channel, reason=f"Shameless: Teams de la Série {series_id}")
                except discord.HTTPException as error:
                    # un membre bloqué ne doit pas priver les autres de leur move
                    if error.status >= 500:
                        outage = error
                    logger.exception("shameless %s: move de %s vers %s impossible", event.event_id, discord_id, channel.id)
        if outage is not None:
            raise outage  # Shameless retente : ceux déjà placés ne bougent plus

    return on_teams_formed
