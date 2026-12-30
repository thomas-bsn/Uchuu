"""Cog Shameless « Changements de cost » : annonce un Joueur qui change de tier (D à SS) après une Game.

Les réglages sont lus à chaque event, jamais gardés au chargement.
"""
from __future__ import annotations

import asyncio
import logging

from discord.ext import commands
from pydantic import ValidationError

from services.shameless_channels import post
from services.shameless_events import EVENT_COST_TIER_CHANGED, ShamelessEvent, get_dispatcher
from services.shameless_games_store import POST_COST_TIER, GamePostsStore
from services.shameless_ranks import CostChange, cost_change_message
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)


class ShamelessRanks(commands.Cog):
    def __init__(self, bot, settings: ShamelessSettings):
        self.bot = bot
        self.settings = settings
        self.posts = GamePostsStore(settings.db_path)

    async def cog_load(self):
        get_dispatcher(self.bot).register(EVENT_COST_TIER_CHANGED, self.on_cost_tier_changed)

    async def cog_unload(self):
        get_dispatcher(self.bot).unregister(EVENT_COST_TIER_CHANGED, self.on_cost_tier_changed)

    async def on_cost_tier_changed(self, event: ShamelessEvent) -> None:
        channel_id = self.settings.ranks_channel_id
        if not self.settings.ranks_enabled or channel_id is None:
            return
        try:
            change = CostChange.model_validate(event.data)
        except ValidationError as error:
            # payload non réparable par un retry : log + event acquitté
            logger.warning("shameless: changement de cost illisible, ignoré (%s erreurs)", error.error_count())
            return
        if await asyncio.to_thread(self.posts.is_posted, POST_COST_TIER, event.event_id):
            return
        if await post(self.bot, channel_id, "changement de cost", **await cost_change_message(change)):
            await asyncio.to_thread(self.posts.claim, POST_COST_TIER, event.event_id)


async def setup(bot):
    await bot.add_cog(ShamelessRanks(bot, bot.settings.shameless))
