"""Cog Shameless « Clips » (#17) : dépôt des vidéos publiées dans `#clips` vers l'API (ADR 0014).

Le bot ne stocke rien : il télécharge la pièce jointe du salon configuré et la transmet
au plus vite en multipart à `POST /bot/clips`, qui garde la vidéo et décide seul du
rattachement à une Game (uniquement si une Game unique est plausible).
"""
from __future__ import annotations

import asyncio
import logging
import time
from functools import partial
from typing import Any

from discord.ext import commands

from services.affiches import lien
from services.shameless_channels import GONE
from services.shameless_client import ShamelessApiClient, ShamelessApiError, client_from_settings
from services.shameless_clips import ClipRefused, published_at_iso, video_of
from services.shameless_health import API_TIMEOUT_SECONDS
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)

# Rejeu du même `attachmentId` sur une panne transitoire : borné, l'API restant idempotente
REPLAY_ATTEMPTS = 3
REPLAY_DELAY_SECONDS = 2.0

TEST_SECONDS = 600  # attente d'une vidéo après « Tester » dans /admin


def _failure_message(error: ShamelessApiError) -> str:
    """Ce que l'auteur lit dans Discord quand l'API n'a pas pris le clip.

    Un refus définitif (type, taille, payload) ne se répare pas en réessayant. Une panne
    (réseau, 5xx, clé) est, elle, rejouée par le bot avec le **même** `attachmentId` : l'API
    est idempotente dessus, le rejeu ne crée donc pas de doublon. Au-delà des rejeux, l'auteur
    doit réessayer plus tard — republier son message créerait un **nouvel** `attachmentId`,
    que l'API ne saurait pas dédupliquer.
    """
    if error.is_permanent:
        return f"🎬 **Shameless a refusé ton clip.** {error.detail or 'Le format ou la taille ne passe pas.'}"
    return "🎬 **Ton clip n'est pas arrivé sur Shameless.** Le site ne répond pas : reposte la vidéo plus tard."


class ShamelessClips(commands.Cog):
    def __init__(
        self,
        bot,
        settings: ShamelessSettings,
        api: ShamelessApiClient | None = None,
        *,
        replay_attempts: int = REPLAY_ATTEMPTS,
        replay_delay_seconds: float = REPLAY_DELAY_SECONDS,
    ):
        self.bot = bot
        self.settings = settings
        # client injecté en test ; sinon construit au premier dépôt depuis la config
        self._api = api
        self._replay_attempts = replay_attempts
        self._replay_delay_seconds = replay_delay_seconds
        self._tests: dict[int, float] = {}  # salon -> fin du test lancé depuis /admin

    async def cog_unload(self):
        if self._api is not None:
            await self._api.aclose()

    @commands.Cog.listener()
    async def on_message(self, message):
        """Chaque vidéo publiée dans le salon des clips part vers l'API."""
        if self._test_running(message):
            await self._reply(message, "\n".join([await self._verdict(a) for a in message.attachments]))
            return
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return  # jamais ses propres messages (ni ceux d'un autre bot)
        if (raison := self._ignored_because(message)) is not None:
            if message.attachments and getattr(message.channel, "name", None) == "clips":
                # un réglage perdu coupait les clips sans aucune trace
                logger.warning("shameless: vidéo de #clips ignorée (message %s) : %s", message.id, raison)
            return
        for attachment in message.attachments:
            await self._deposit(message, attachment)

    def _ignored_because(self, message) -> str | None:
        """Pourquoi le message n'est pas déposé ; None s'il l'est."""
        if not self.settings.clips_enabled:
            return "la fonction Clips est coupée dans /admin"
        if self.settings.clips_channel_id is None:
            return "aucun salon des clips n'est réglé dans /admin"
        if getattr(message.channel, "id", None) != self.settings.clips_channel_id:
            return f"le salon des clips réglé dans /admin est un autre salon ({self.settings.clips_channel_id})"
        return None

    def judge_next(self, channel_id: int) -> None:
        """Test de /admin : la prochaine vidéo du salon est jugée, jamais envoyée."""
        self._tests[channel_id] = time.monotonic() + TEST_SECONDS

    def _test_running(self, message) -> bool:
        if not message.attachments or getattr(message.author, "bot", False):
            return False
        return self._tests.pop(getattr(message.channel, "id", None), 0) > time.monotonic()

    async def _video(self, attachment):
        """La vidéo si elle est déposable, selon la plus petite des limites du bot et de Shameless."""
        check = partial(
            video_of,
            filename=getattr(attachment, "filename", None),
            content_type=getattr(attachment, "content_type", None),
            size=attachment.size,
        )
        video = check(max_bytes=self.settings.clips_max_bytes)
        limit = await self._shameless_limit()
        if limit is not None and limit < self.settings.clips_max_bytes:
            video = check(max_bytes=limit)
        return video

    async def _shameless_limit(self) -> int | None:
        """`tailleMaxClipOctets` ; None si Shameless est trop ancien ou ne répond pas : le dépôt tranchera."""
        try:
            async with asyncio.timeout(API_TIMEOUT_SECONDS):
                limit = (await self._api_client().get_sante()).get("tailleMaxClipOctets")
        except (ShamelessApiError, TimeoutError):
            return None
        return limit if type(limit) is int and limit > 0 else None

    async def _verdict(self, attachment) -> str:
        try:
            await self._video(attachment)
        except ClipRefused as refusal:
            return f"TEST · Vidéo refusée. {refusal}"
        return "TEST · Cette vidéo serait acceptée. Elle n'est pas envoyée à Shameless."

    async def _deposit(self, message, attachment) -> None:
        try:
            video = await self._video(attachment)
        except ClipRefused as refusal:
            # refus local (type, taille, vidéo vide) : rien à télécharger ni à transmettre
            await self._reply(message, str(refusal))
            return

        # la pièce jointe est lue une seule fois : les rejeux réutilisent les mêmes octets
        try:
            content = await attachment.read()
        except GONE as error:
            logger.warning("shameless: clip %s supprimé ou interdit au bot (Discord %s)", attachment.id, error.status)
            return
        try:
            deposited = await self._post_clip_with_replay(message, attachment, video, content)
        except ShamelessApiError as error:
            # listener (pas de retry côté Shameless) : l'auteur est prévenu après les rejeux
            logger.warning("shameless: dépôt du clip %s impossible : %s", attachment.id, error)
            await self._reply(message, _failure_message(error))
            return

        # 2xx (201, ou 200 au rejeu) = dépôt confirmé : l'API garde la vidéo et décide seule du
        # rattachement (automatique uniquement si une Game unique est plausible, ADR 0014)
        logger.info(
            "shameless: clip %s déposé (clipId=%s, gameId=%s, rattachement=%s)",
            attachment.id,
            deposited.get("clipId"),
            deposited.get("gameId"),
            deposited.get("rattachement"),
        )
        await self._reply(message, "🎬 **Clip enregistré sur Shameless.**", self._deposited_link(deposited))

    def _deposited_link(self, deposited: dict[str, Any]):
        """La game du clip, ou la page où la choisir ; pas de bouton sans adresse du site."""
        if not self.settings.web_url:
            return None
        site, game_id = self.settings.web_url.rstrip("/"), deposited.get("gameId")
        if game_id is not None:
            return lien("Voir la game", "📊", f"{site}/games/{game_id}")
        return lien("Choisir sa game", "🔗", f"{site}/clips?vue=soiree")

    async def _reply(self, message, text: str, view=None) -> None:
        try:
            await message.reply(text, **({"view": view} if view else {}))
        except GONE as error:  # les autres vidéos du message doivent partir quand même
            logger.warning("shameless: réponse au clip impossible, salon supprimé ou interdit au bot (Discord %s)", error.status)

    async def _post_clip_with_replay(self, message, attachment, video, content: bytes) -> dict[str, Any]:
        """Dépose le clip, en rejouant le **même** `attachmentId` sur une panne transitoire.

        Le rejeu réutilise les octets déjà lus et les mêmes métadonnées : l'API, idempotente sur
        `attachmentId`, ne crée pas de doublon. Un refus définitif (400/413/409) n'est pas rejoué."""
        error: ShamelessApiError | None = None
        for attempt in range(1, self._replay_attempts + 1):
            try:
                return await self._api_client().post_clip(
                    message_id=str(message.id),
                    attachment_id=str(attachment.id),
                    auteur_id=str(message.author.id),
                    auteur_nom=message.author.display_name,
                    publie_le=published_at_iso(message.created_at),
                    fichier=content,
                    filename=video.filename,
                    content_type=video.content_type,
                )
            except ShamelessApiError as failure:
                if failure.is_permanent:
                    raise  # un refus (type, taille, payload) ne se répare pas en rejouant
                error = failure
                if attempt < self._replay_attempts:
                    logger.warning(
                        "shameless: dépôt du clip %s échoué (tentative %s/%s), rejeu du même attachmentId : %s",
                        attachment.id, attempt, self._replay_attempts, failure,
                    )
                    if self._replay_delay_seconds:
                        await asyncio.sleep(self._replay_delay_seconds)
        assert error is not None  # la boucle ne sort que via un retour ou une exception
        raise error

    def _api_client(self) -> ShamelessApiClient:
        # config absente -> ShamelessApiError : dit à l'auteur, ne casse pas le listener
        if self._api is None:
            self._api = client_from_settings(self.settings)
        return self._api


async def setup(bot):
    await bot.add_cog(ShamelessClips(bot, bot.settings.shameless))
