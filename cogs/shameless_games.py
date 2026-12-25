"""Cog Shameless « Games » (#5) : annonce de Série, récap de Game, présences vocales.

Handlers branchés sur le dispatcher webhook de #2 (game_started / game_completed).
Présences (US 24) : entre game_started et game_completed d'une Game, on note les humains
vus dans n'importe quel salon vocal du serveur Shameless (SHAMELESS_GUILD_ID), hors Joueurs
de la Game et hors bots. Tout est dans SQLite -> un redémarrage en pleine Game reprend la
fenêtre ouverte. À la clôture (#14), l'ensemble observé est transmis à l'API Shameless
(`PUT /bot/games/{id}/spectateurs`) avant la fermeture des votes.
SQLite et l'appel HTTP sont attendus hors de la boucle du bot : jamais d'I/O bloquante.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from discord.ext import commands

from services.affiches import serie_est_gagnee
from services.shameless_channels import post
from services.shameless_client import ShamelessApiClient, ShamelessApiError, client_from_settings
from services.shameless_events import EVENT_GAME_COMPLETED, EVENT_GAME_STARTED, ShamelessEvent, get_dispatcher
from services.shameless_games_store import (
    POST_GAME_RECAP,
    POST_SERIES_ANNOUNCE,
    POST_SERIES_WON,
    GameAttendanceStore,
    GamePostsStore,
)
from services.shameless_payloads import game_id_of, participant_discord_ids
from services.shameless_recap import announcement_message, recap_message, series_won_message
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)


class ShamelessGames(commands.Cog):
    def __init__(self, bot, settings: ShamelessSettings, api: ShamelessApiClient | None = None):
        self.bot = bot
        self.settings = settings
        self.posts = GamePostsStore(settings.db_path)
        self.attendance = GameAttendanceStore(settings.db_path)
        # client injecté en test ; sinon construit à la première transmission depuis la config
        self._api = api

    async def cog_load(self):
        dispatcher = get_dispatcher(self.bot)
        dispatcher.register(EVENT_GAME_STARTED, self.on_game_started)
        dispatcher.register(EVENT_GAME_COMPLETED, self.on_game_completed)

    async def cog_unload(self):
        dispatcher = get_dispatcher(self.bot)
        dispatcher.unregister(EVENT_GAME_STARTED, self.on_game_started)
        dispatcher.unregister(EVENT_GAME_COMPLETED, self.on_game_completed)
        if self._api is not None:
            await self._api.aclose()

    # =========================
    # WEBHOOK HANDLERS
    # =========================

    async def on_game_started(self, event: ShamelessEvent) -> None:
        data = event.data
        game_id = data.get("game_id")
        if game_id:
            # présences d'abord : idempotent, et indépendant d'un échec d'annonce
            participants = participant_discord_ids(data)
            await asyncio.to_thread(self.attendance.open_window, str(game_id), participants)
            await self._snapshot({str(game_id): participants})

        # annonce au premier game_started vu pour la Série (dédup par series_id), même si
        # celui de la Game 1 a été raté
        key = str(data.get("series_id") or game_id or event.event_id)
        await self._post_once(POST_SERIES_ANNOUNCE, key, lambda: announcement_message(data, self.settings.web_url))

    async def on_game_completed(self, event: ShamelessEvent) -> None:
        data = event.data
        game_id = data.get("game_id")
        if game_id:
            open_windows = await asyncio.to_thread(self.attendance.open_windows)
            if str(game_id) in open_windows:
                # dernier relevé : présents à la fin
                await self._snapshot({str(game_id): open_windows[str(game_id)]})
            await asyncio.to_thread(self.attendance.close_window, str(game_id), participant_discord_ids(data))

        key = str(game_id or event.event_id)
        await self._post_once(POST_GAME_RECAP, key, lambda: recap_message(data, self.settings.web_url))
        if serie_est_gagnee(data):
            series = str(data.get("series_id") or key)
            await self._post_once(POST_SERIES_WON, series, lambda: series_won_message(data, self.settings.web_url))

        # en dernier : un échec de transmission (500) laisse le récap déjà publié et ne fait
        # rejouer, au retry, que cette transmission (remplace l'ensemble, sans doublon)
        await self._transmit_spectators(data)

    # =========================
    # VOICE (présences)
    # =========================

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        channel = getattr(after, "channel", None)
        # mute / deafen / stream : même salon -> rien à noter
        if channel is None or channel == getattr(before, "channel", None):
            return
        # filtre en mémoire, avant tout accès SQLite : seuls les vocaux du serveur configuré
        guild = getattr(channel, "guild", None)
        if member.bot or guild is None or guild.id != self.settings.guild_id:
            return
        await asyncio.to_thread(self._record_everywhere, str(member.id))

    def _record_everywhere(self, discord_id: str) -> None:
        for game_id, participants in self.attendance.open_windows().items():
            if discord_id not in participants:
                self.attendance.record(game_id, {discord_id})

    @commands.Cog.listener()
    async def on_ready(self):
        # (re)connexion : rattrape ceux arrivés pendant que le bot était absent
        open_windows = await asyncio.to_thread(self.attendance.open_windows)
        if open_windows:
            await self._snapshot(open_windows)

    # =========================
    # HELPERS
    # =========================

    def _voice_channels(self) -> list:
        """Tous les salons vocaux (et Stages) du serveur Shameless configuré."""
        guild_id = self.settings.guild_id
        guild = self.bot.get_guild(guild_id) if guild_id is not None else None
        if guild is None:
            return []
        return [*guild.voice_channels, *getattr(guild, "stage_channels", ())]

    async def _snapshot(self, windows: dict[str, set[str]]) -> None:
        """Note les humains actuellement dans un vocal du serveur pour ces Games."""
        present = {str(m.id) for c in self._voice_channels() for m in c.members if not m.bot}

        def _record():
            for game_id, participants in windows.items():
                self.attendance.record(game_id, present - participants)

        await asyncio.to_thread(_record)

    async def _transmit_spectators(self, data: dict[str, Any]) -> None:
        """Pousse vers l'API l'ensemble observé pendant la Game (fenêtre fermée à la clôture)."""
        game_id = game_id_of(data)
        if game_id is None:
            # payload non réparable par un retry : log + event acquitté
            logger.warning("shameless: game_id absent ou invalide, Spectateurs non transmis : %r", data.get("game_id"))
            return

        spectators = await asyncio.to_thread(self.attendance.spectators, str(data["game_id"]))
        try:
            await self._api_client().put_spectateurs(game_id, spectators)
        except ShamelessApiError as error:
            if error.is_permanent:
                # votes déjà clos, payload refusé, Game inconnue : retenter n'y changerait rien
                logger.warning("shameless: Spectateurs de la Game %s refusés : %s", game_id, error)
                return
            raise  # panne réseau, 5xx ou clé à corriger : Shameless retente (le PUT remplace)

    def _api_client(self) -> ShamelessApiClient:
        # config absente -> ShamelessApiError : l'event n'est pas acquitté, Shameless retente
        if self._api is None:
            self._api = client_from_settings(self.settings)
        return self._api

    async def _post_once(self, kind: str, key: str, build) -> None:
        if not self.settings.announces_enabled or self.settings.announce_channel_id is None:
            return  # coupé ou sans salon : les présences et leur transmission continuent
        if not await asyncio.to_thread(self.posts.claim, kind, key):
            return
        posted = False
        try:
            posted = await post(self.bot, self.settings.announce_channel_id, "message d'annonce", **await build())
        finally:
            if not posted:
                # erreur, timeout ou salon perdu -> on libère pour qu'un prochain essai publie.
                # shield : la libération va au bout même si on est annulé.
                await asyncio.shield(asyncio.to_thread(self.posts.release, kind, key))


async def setup(bot):
    await bot.add_cog(ShamelessGames(bot, bot.settings.shameless))
