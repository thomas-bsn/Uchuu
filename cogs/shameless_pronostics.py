"""Cog Shameless « Pronostics » (#16).

Avant chaque Game, les Spectateurs pronostiquent dans Discord l'équipe gagnante et
le DOFD ; le bot transmet via `PUT /bot/series/{id}/pronostics` (verrouillé au
`game_started`) et, après `game_completed`, annonce les bonnes réponses (vainqueur,
DOFD séparément) lues sur `GET /bot/games/{id}/pronostics`. Aucun point, classement ni
titre Doyen.

Branchement : le dispatcher webhook chaîne plusieurs handlers par type d'event (#16
observe `teams_formed`, `game_started` et `game_completed` sans remplacer ceux de #4/#5).
L'aperçu de la Game ouverte vient de `GET /bot/series/{id}/pronostics` : sur `teams_formed`
(Game 1) et après chaque `game_completed` (Game suivante), une seule fois par (Série, Game).

SQLite et HTTP sont hors de la boucle du bot (jamais d'I/O bloquante). Un payload non
réparable est logué et acquitté ; une panne réseau / 5xx / clé à corriger n'est pas
acquittée (Shameless retente). La clé machine n'apparaît jamais dans un message.
"""
from __future__ import annotations

import asyncio
import logging
from functools import partial

import discord
from discord.ext import commands

from services.shameless_channels import post
from services.shameless_client import ShamelessApiClient, ShamelessApiError, client_from_settings
from services.shameless_events import (
    EVENT_GAME_COMPLETED,
    EVENT_GAME_STARTED,
    EVENT_TEAMS_FORMED,
    ShamelessEvent,
    get_dispatcher,
)
from services.shameless_payloads import game_id_of, series_id_of
from services.shameless_pronostics import (
    Composition,
    PronosticChoice,
    PronosticsView,
    composition_of,
    confirmation,
    pronostics_message,
    results_message,
)
from services.shameless_pronostics_store import TITLE_DOFD, TITLE_EQUIPE, TITLES, PronosticsStore
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)


class ShamelessPronostics(commands.Cog):
    def __init__(
        self,
        bot,
        settings: ShamelessSettings,
        api: ShamelessApiClient | None = None,
        store: PronosticsStore | None = None,
    ):
        self.bot = bot
        self.settings = settings
        self.store = store or PronosticsStore(settings.db_path)
        self._api = api  # client injecté en test ; sinon construit au premier appel
        self._task: asyncio.Task | None = None

    @property
    def enabled(self) -> bool:
        """Relu à chaque usage : l'interrupteur et le salon changent depuis /admin."""
        return self.settings.pronostics_enabled and self.settings.pronostics_channel_id is not None

    async def cog_load(self):
        dispatcher = get_dispatcher(self.bot)
        dispatcher.register(EVENT_TEAMS_FORMED, self.on_teams_formed)
        dispatcher.register(EVENT_GAME_COMPLETED, self.on_game_completed)
        dispatcher.register(EVENT_GAME_STARTED, self.on_game_started)
        await self._reconcile()  # redémarrage : rattrape bulletins ouverts et résultats en attente
        if self.settings.pronostics_reconcile_seconds > 0:
            self._task = asyncio.create_task(self._reconcile_loop())

    @commands.Cog.listener()
    async def on_ready(self):
        # (re)connexion / redémarrage : relit les bulletins ouverts et les résultats en attente
        await self._reconcile()

    async def cog_unload(self):
        dispatcher = get_dispatcher(self.bot)
        dispatcher.unregister(EVENT_TEAMS_FORMED, self.on_teams_formed)
        dispatcher.unregister(EVENT_GAME_COMPLETED, self.on_game_completed)
        dispatcher.unregister(EVENT_GAME_STARTED, self.on_game_started)
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self._api is not None:
            await self._api.aclose()

    # =========================
    # HANDLERS WEBHOOK
    # =========================

    async def on_teams_formed(self, event: ShamelessEvent) -> None:
        if not self.enabled:
            return
        series_id = series_id_of(event.data)
        if series_id is None:
            logger.warning("shameless: series_id absent ou invalide, pronostics non proposés : %r",
                           event.data.get("series_id"))
            return
        await self._open_pronostics(series_id)

    async def on_game_started(self, event: ShamelessEvent) -> None:
        data = event.data
        series_id = series_id_of(data)
        game_number = data.get("game_number")
        if series_id is None or isinstance(game_number, bool) or not isinstance(game_number, int):
            return
        # verrou local : la Game lancée ferme les pronostics de son numéro (l'API 409 aussi)
        await asyncio.to_thread(self.store.lock, series_id, game_number)

    async def on_game_completed(self, event: ShamelessEvent) -> None:
        if not self.enabled:
            return
        data = event.data
        game_id = game_id_of(data)
        series_id = series_id_of(data)
        if game_id is not None:
            await self._announce_results(game_id, series_id, winner=data.get("winner"))
        if series_id is not None:
            # la Game suivante est ouverte aux pronostics jusqu'à son game_started
            await self._open_pronostics(series_id)

    # =========================
    # PROPOSITION DU BULLETIN
    # =========================

    async def _open_pronostics(self, series_id: int) -> None:
        link = self.settings.link_id
        try:
            preview = await self._api_client().get_series_pronostics(series_id)
        except ShamelessApiError as error:
            if error.is_permanent:
                logger.warning("shameless: aperçu des pronostics de la Série %s refusé : %s", series_id, error)
                return
            raise  # panne réseau, 5xx ou clé à corriger : Shameless retente
        composition = composition_of(preview, series_id)
        if composition is None or link != self.settings.link_id:
            return  # aucune Game ouverte, ou bot relié ailleurs pendant l'appel : rien à proposer

        view = PronosticsView(composition, on_submit=partial(self._submit, link), key=self.settings.scoped(series_id))
        if await asyncio.to_thread(self.store.claim_bulletin, series_id, composition.game_number):
            posted = False
            try:
                posted = await post(
                    self.bot, self.settings.pronostics_channel_id, "bulletin de pronostics",
                    **await pronostics_message(composition, view),
                )
            finally:
                if not posted:  # on libère pour qu'un prochain essai publie
                    await asyncio.shield(
                        asyncio.to_thread(self.store.release_bulletin, series_id, composition.game_number)
                    )
            if not posted:
                return
        # publié ou déjà publié : la vue persistante est réenregistrée pour rester cliquable
        # après un redémarrage (les menus survivent à la reconnexion)
        self._register_view(view)

    def _register_view(self, view: PronosticsView) -> None:
        add_view = getattr(self.bot, "add_view", None)
        if callable(add_view):
            add_view(view)

    # =========================
    # SOUMISSION D'UN PRONOSTIC (interactions)
    # =========================

    async def _submit(self, link: str, interaction, composition: Composition, choice: PronosticChoice) -> None:
        if link != self.settings.link_id:
            await self._reply(interaction, "🕰️ Ce bulletin est périmé : le bot est relié à un autre Shameless.")
            return
        if not self.enabled:
            await self._reply(interaction, "🔇 Les pronostics sont coupés pour le moment.")
            return
        user_id = str(interaction.user.id)
        if user_id in composition.linked_discord_ids:
            await self._reply(
                interaction,
                "🙅 Les pronostics sont réservés aux Spectateurs : les Joueurs de la Série ne pronostiquent pas.",
            )
            return
        if not choice.is_valid_for(composition):
            await self._reply(
                interaction,
                "❌ Choix invalide : la GROSSE MERDE doit être un Joueur de la Série, "
                "et l'équipe gagnante « A » ou « B ».",
            )
            return
        if await asyncio.to_thread(self.store.is_locked, composition.series_id, composition.game_number):
            await self._reply(interaction, "🔒 La game a commencé, les pronostics sont fermés.")
            return

        try:
            await self._api_client().put_pronostic(
                composition.series_id,
                discord_id=user_id,
                nom=self._display_name(interaction),
                game_number=composition.game_number,
                equipe_gagnante=choice.equipe_gagnante,
                dofd_player_id=choice.dofd_player_id,
                avatar_url=self._avatar_url(interaction),
            )
        except ShamelessApiError as error:
            if error.is_permanent:
                # 400/409 : l'API explique déjà pourquoi (Game lancée, Joueur, mauvais numéro)
                await self._reply(interaction, f"❌ Pronostic refusé par Shameless : {error}")
                return
            logger.warning("shameless: pronostic de %s non transmis : %s", user_id, error)
            await self._reply(interaction, "📡 Ton pronostic n'est pas parti : Shameless ne répond pas. Réessaie dans une minute.")
            return

        await self._reply(interaction, confirmation(composition, choice))

    async def _reply(self, interaction, content: str) -> None:
        await interaction.response.send_message(content, ephemeral=True)

    @staticmethod
    def _display_name(interaction) -> str | None:
        user = interaction.user
        return getattr(user, "display_name", None) or getattr(user, "name", None)

    @staticmethod
    def _avatar_url(interaction) -> str | None:
        """La photo Discord du membre, affichée sur le site à côté de son pronostic."""
        avatar = getattr(interaction.user, "display_avatar", None)
        return avatar.with_size(64).url if avatar else None

    # =========================
    # ANNONCE DES RÉSULTATS
    # =========================

    async def _announce_results(self, game_id: int, series_id: int | None, winner: str | None = None) -> None:
        link = self.settings.link_id
        try:
            result = await self._api_client().get_game_pronostics(game_id)
        except ShamelessApiError as error:
            if error.is_permanent:
                logger.warning("shameless: pronostics de la Game %s refusés : %s", game_id, error)
                return
            raise
        if not isinstance(result, dict) or link != self.settings.link_id:
            return

        known = [title for title in TITLES if self._result_available(title, result)]
        new = [title for title in known if await asyncio.to_thread(self.store.claim_result, game_id, title)]
        if new:
            try:
                # salon perdu : la réservation reste, sinon la boucle réessaierait chaque minute
                await self._publish_results(game_id, known, result, winner)
            except BaseException:
                for title in new:
                    await asyncio.shield(asyncio.to_thread(self.store.release_result, game_id, title))
                raise
        if len(known) < len(TITLES):
            if series_id is not None:
                await asyncio.to_thread(self.store.mark_pending, game_id, series_id, result.get("gameNumber"))
        else:
            await asyncio.to_thread(self.store.clear_pending, game_id)

    async def _publish_results(self, game_id: int, titles: list[str], result: dict, winner: str | None) -> None:
        """Un seul message par Game : publié avec le vainqueur, complété à la clôture du vote."""
        published = await asyncio.to_thread(self.store.result_message, game_id)
        channel_id = self.settings.pronostics_channel_id
        message = await results_message(titles, result, winner or (published and published[1]))
        if published and (channel := self.bot.get_channel(channel_id)):
            try:
                await channel.get_partial_message(published[0]).edit(embed=message["embed"])
                return
            except (discord.NotFound, discord.Forbidden):
                pass  # message supprimé, ou d'un ancien salon : on en publie un nouveau
        if sent := await post(self.bot, channel_id, "résultat des pronostics", **message):
            await asyncio.to_thread(self.store.save_result_message, game_id, sent.id, winner)

    @staticmethod
    def _result_available(title: str, result: dict) -> bool:
        # le vainqueur se connaît à la clôture de la Game, le DOFD à la clôture des votes
        return result.get("votesClos") is True if title == TITLE_DOFD else result.get("vainqueurConnu") is True

    async def reconcile_pronostics(self) -> None:
        """Re-vérifie les Games en attente : le DOFD arrive après la clôture des votes."""
        if not self.enabled:
            # abandonnés : sinon ils sortiraient des jours plus tard, une fois la fonction rallumée
            await asyncio.to_thread(self.store.forget_pending)
            return
        for game_id, series_id, _game_number in await asyncio.to_thread(self.store.pending):
            await self._announce_results(game_id, series_id)

    async def _reconcile(self) -> None:
        """Au boot et à chaque `on_ready` : rattrape ce qui a pu se perdre pendant l'arrêt.

        Re-vérifie les résultats en attente, puis rouvre les bulletins des Séries connues :
        la Game suivante a pu s'ouvrir pendant l'arrêt (aucun event reçu), ou le bulletin
        d'une Game ouverte n'avait pas pu être publié. Chaque échec est logué sans casser
        le chargement du cog."""
        try:
            await self.reconcile_pronostics()
        except Exception:
            logger.exception("shameless: re-vérification des résultats de pronostics échouée")
        if not self.enabled:
            return
        try:
            series_ids = await asyncio.to_thread(self.store.bulletin_series)
        except Exception:
            logger.exception("shameless: lecture des Séries à rouvrir échouée")
            return
        for series_id in series_ids:
            try:
                await self._open_pronostics(series_id)
            except Exception:
                logger.exception("shameless: réouverture du bulletin de la Série %s échouée", series_id)

    async def _reconcile_loop(self) -> None:
        interval = self.settings.pronostics_reconcile_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                await self.reconcile_pronostics()
            except Exception:  # une itération ratée ne tue pas la boucle
                logger.exception("shameless: réconciliation des pronostics échouée")

    # =========================
    # HELPERS
    # =========================

    def _api_client(self) -> ShamelessApiClient:
        if self._api is None:
            self._api = client_from_settings(self.settings)
        return self._api


async def setup(bot):
    await bot.add_cog(ShamelessPronostics(bot, bot.settings.shameless))
