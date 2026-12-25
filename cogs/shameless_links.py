"""Cog Shameless « Liens de draft » (#211) : lien capitaine en MP, lien spectateur dans un salon.

Un lien de draft est un secret : jamais dans un log, un message d'erreur ou la base.
Les réglages sont lus à chaque event, jamais gardés au chargement.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord
from discord.ext import commands

from services.shameless_client import RETRYABLE_STATUSES, ShamelessApiClient, ShamelessApiError, client_from_settings
from services.shameless_events import EVENT_CAPTAIN_LINK, EVENT_SPECTATOR_LINK, ShamelessEvent, get_dispatcher
from services.shameless_games_store import POST_CAPTAIN_LINK, POST_SPECTATOR_LINK, GamePostsStore
from services.shameless_payloads import TEAM_KEYS, parse_discord_id, series_id_of
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)

# Raisons d'un MP non parti (contrat de `dm-echec`)
NOT_LINKED = "compte_non_lie"
DM_CLOSED = "dm_ferme"
OTHER = "autre"


class ShamelessLinks(commands.Cog):
    def __init__(self, bot, settings: ShamelessSettings, api: ShamelessApiClient | None = None):
        self.bot = bot
        self.settings = settings
        self.posts = GamePostsStore(settings.db_path)
        self._api = api  # client injecté en test ; sinon construit à chaque compte rendu

    async def cog_load(self):
        dispatcher = get_dispatcher(self.bot)
        dispatcher.register(EVENT_CAPTAIN_LINK, self.on_captain_link)
        dispatcher.register(EVENT_SPECTATOR_LINK, self.on_spectator_link)

    async def cog_unload(self):
        dispatcher = get_dispatcher(self.bot)
        dispatcher.unregister(EVENT_CAPTAIN_LINK, self.on_captain_link)
        dispatcher.unregister(EVENT_SPECTATOR_LINK, self.on_spectator_link)

    # =========================
    # WEBHOOK HANDLERS
    # =========================

    async def on_captain_link(self, event: ShamelessEvent) -> None:
        series_id, team = series_id_of(event.data), event.data.get("team")
        if series_id is None or team not in TEAM_KEYS:
            # payload non réparable par un retry : log + event acquitté
            logger.warning("shameless: lien capitaine sans Série ou Équipe valide, ignoré")
            return
        # Liens coupés : le dire quand même, sinon l'organisateur attend un MP qui ne partira pas
        failure = await self._send_to_captain(series_id, team, event.data) if self.settings.links_enabled else OTHER
        await self._report(series_id, team, failure)

    async def on_spectator_link(self, event: ShamelessEvent) -> None:
        settings = self.settings
        channel_id = settings.spectator_channel_id or settings.announce_channel_id
        url = event.data.get("url")
        if not settings.links_enabled or channel_id is None or not url:
            return
        key = str(event.data.get("series_id") or event.event_id)
        if await asyncio.to_thread(self.posts.is_posted, POST_SPECTATOR_LINK, key):
            return
        # salon introuvable ou Discord injoignable -> exception, Shameless retente
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        await channel.send(f"👀 La draft se suit en direct ici : {url}")
        await asyncio.to_thread(self.posts.claim, POST_SPECTATOR_LINK, key)

    # =========================
    # HELPERS
    # =========================

    async def _send_to_captain(self, series_id: int, team: str, data: dict[str, Any]) -> str | None:
        """Envoie le lien en MP. None s'il est parti (maintenant ou avant), sinon la raison."""
        url, captain = data.get("url"), data.get("captain")
        if not url:
            return OTHER
        discord_id = parse_discord_id(captain.get("discord_id")) if isinstance(captain, dict) else None
        if discord_id is None:
            return NOT_LINKED
        # par Capitaine : s'il change entre deux essais, le nouveau reçoit bien le lien
        key = f"{series_id}:{team}:{discord_id}"
        if await asyncio.to_thread(self.posts.is_posted, POST_CAPTAIN_LINK, key):
            return None
        try:
            user = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)
            await user.send(f"👑 Tu es Capitaine de l'Équipe {team}. Ton lien de draft, à garder pour toi : {url}")
        except discord.Forbidden:
            return DM_CLOSED
        except discord.HTTPException as error:
            if error.status in RETRYABLE_STATUSES or error.status >= 500:
                raise  # Discord injoignable : Shameless retente
            return OTHER
        # noté après l'envoi : « dm-envoye » n'est jamais annoncé pour un MP qui n'est pas parti
        await asyncio.to_thread(self.posts.claim, POST_CAPTAIN_LINK, key)
        return None

    async def _report(self, series_id: int, team: str, failure: str | None) -> None:
        api = self._api or client_from_settings(self.settings)
        try:
            if failure is None:
                await api.post_dm_envoye(series_id, team)
            else:
                await api.post_dm_echec(series_id, team, failure)
        except ShamelessApiError as error:
            if not error.is_permanent:
                raise  # Shameless retente ; un MP déjà parti n'est pas renvoyé
            # 404 : Shameless plus ancien, sans `dm-envoye`. Retenter n'y changerait rien.
            logger.info("shameless: compte rendu du lien capitaine non pris en compte : %s", error)
        finally:
            if api is not self._api:
                await api.aclose()


async def setup(bot):
    await bot.add_cog(ShamelessLinks(bot, bot.settings.shameless))
