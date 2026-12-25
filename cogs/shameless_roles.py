"""Cog Shameless « Rôles de cost » : chaque minute, relit les tiers sur Shameless et aligne les rôles.

Relire toute la liste, plutôt qu'attendre un event, couvre d'un coup un lien, une déliaison, un cost
qui change, un membre qui arrive et tout ce qui a eu lieu pendant un arrêt du bot.
"""
from __future__ import annotations

import logging

from discord.ext import commands, tasks

from services.shameless_client import ShamelessApiClient, client_from_settings
from services.shameless_roles import sync_roles
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)


class ShamelessRoles(commands.Cog):
    def __init__(self, bot, settings: ShamelessSettings, api: ShamelessApiClient | None = None):
        self.bot = bot
        self.settings = settings
        self._api = api  # client injecté en test ; sinon construit à chaque passage
        self._last_error: str | None = None

    async def cog_load(self):
        self.loop.start()

    async def cog_unload(self):
        self.loop.cancel()

    @tasks.loop(minutes=1)
    async def loop(self):
        try:
            await self.sync()
            self._last_error = None
        except Exception as error:  # un passage raté ne tue pas la boucle
            if str(error) != self._last_error:  # une panne qui dure n'est notée qu'une fois
                logger.warning("shameless: rôles de cost non mis à jour : %s", error)
            self._last_error = str(error)

    @loop.before_loop
    async def _wait_until_ready(self):
        await self.bot.wait_until_ready()

    async def sync(self) -> None:
        settings = self.settings
        guild = self.bot.get_guild(settings.guild_id) if settings.guild_id else None
        if not settings.roles_enabled or not settings.api_url or guild is None or guild.unavailable:
            return
        await sync_roles(guild, await self._tiers())

    async def _tiers(self) -> dict[int, str]:
        """Toute erreur remonte : sans liste sûre, aucun rôle ne bouge."""
        api = self._api or client_from_settings(self.settings)
        try:
            return {int(cost["discordId"]): cost["tier"] for cost in await api.get_costs()}
        finally:
            if api is not self._api:
                await api.aclose()


async def setup(bot):
    await bot.add_cog(ShamelessRoles(bot, bot.settings.shameless))
