"""Échanges de cadeaux : `$$santa` et `$$aid`, deux cogs qui ne diffèrent que par leur `Kind`.

La commande seule ouvre le panneau à boutons ; chaque bouton existe aussi en sous-commande. La page
/admin passe par les mêmes méthodes (section LOGIQUE).

Une commande à préfixe n'a pas de réponse éphémère : tout ce qui n'est pas anodin (liste des
participants, statut, confirmation, résultats) part en MP à celui qui a lancé la commande, le
salon ne reçoit qu'un accusé de réception. Aucune réponse, aucun message de salon, aucun log ne
dit qui offre à qui avant la clôture (voir services/exchanges.py).
Le tirage passe toujours par une confirmation explicite par bouton.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import aiohttp
import discord
from discord.ext import commands

import services.exchanges as exchanges
from services.exchanges import (
    AID,
    KINDS,
    MAX_DATES,
    MAX_SIGNUP_HOURS,
    MIN_PARTICIPANTS,
    SANTA,
    SIGNUP_HOURS,
    SIGNUP_TEXT,
    TEST_DRAW_ID,
    TEST_PEOPLE,
    DeliveryReport,
    Draw,
    ExchangeError,
    ExchangeStore,
    Kind,
    Participant,
    Person,
    Signup,
    Vote,
    ask_message,
    ballot_message,
    cancelled_message,
    check_can_post,
    deliver,
    draw_pairs,
    gift_message,
    info_message,
    read_signups,
    read_ballot,
    remind_message,
    send_dm,
    signup_answer,
    signup_box,
    signup_message,
    thanks_message,
    vote_answer,
    vote_box,
    vote_message,
    vote_result,
)
from shameless_config import ShamelessSettings

logger = logging.getLogger(__name__)

# Seuls ces comptes peuvent utiliser les commandes. Dans un fichier texte : un ID Discord n'a pas sa place dans du code.
ORGANIZERS_FILE = Path(__file__).resolve().parent.parent / "include" / "exchange_organizers.txt"


def load_organizer_ids(path: Path = ORGANIZERS_FILE) -> frozenset[int]:
    lines = (line.split("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    return frozenset(int(line) for line in lines if line)


ORGANIZER_IDS = load_organizer_ids()

CONFIRM_TIMEOUT_SECONDS = 300
PANEL_TIMEOUT_SECONDS = 1800
SIGNUP_CHECK_SECONDS = 30  # retard maximal à la fermeture des inscriptions
MAX_LISTED = 40  # noms affichés avant « … et N autres » (limite de 2000 caractères par message)

NOT_ORGANIZER = "⛔ Tu n'es pas autorisé à utiliser cette commande."
NOT_THE_ORGANIZER = "⛔ Seul l'organisateur de ce tirage peut relancer les envois."
DM_CLOSED_FOR_ORGANIZER = "❌ Je ne peux pas t'écrire en MP, et mes réponses sont privées. Ouvre tes MP et relance la commande."
NO_DRAW = "🤷 Aucun tirage sur ce serveur."


def format_names(names: list[str]) -> str:
    shown = ", ".join(map(discord.utils.escape_markdown, names[:MAX_LISTED]))
    return shown + (f" … et {len(names) - MAX_LISTED} autres" if len(names) > MAX_LISTED else "")


def summary(report: DeliveryReport, retry: str = "") -> str:
    """Bilan d'un envoi : combien l'ont reçu, et qui ne l'a pas reçu."""
    text = f"📬 **{report.sent} MP reçus sur {report.total}.**"
    if report.failed:
        shown = [f"⚠️ <@{user_id}> ({discord.utils.escape_markdown(name)}) : {reason.value}" for user_id, name, reason in report.failed[:MAX_LISTED // 2]]
        more = len(report.failed) - len(shown)
        text += "\n" + "\n".join(shown + ([f"… et {more} autres"] if more else [])) + (f"\n{retry}" if retry else "")
    return text


class ConfirmView(discord.ui.View):
    """Bouton de confirmation : seul celui qui a lancé la commande peut cliquer, usage unique.
    `action()` renvoie le texte final ; une exception inattendue affiche `error_text`."""

    def __init__(self, organizer_id: int, action, confirm_label: str, error_text: str):
        super().__init__(timeout=CONFIRM_TIMEOUT_SECONDS)
        self.organizer_id = organizer_id
        self.action = action
        self.error_text = error_text
        self.used = False
        self.confirm.label = confirm_label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.organizer_id:
            await interaction.response.send_message("⛔ Ce bouton ne t'est pas destiné.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirmer", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:  # double clic
            await interaction.response.send_message("Déjà en cours.", ephemeral=True)
            return
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="⏳ En cours…", embed=None, view=None)
        try:
            text = await self.action()
        except ExchangeError as error:
            text = f"❌ {error}"
        except Exception:
            logger.exception("échange : échec inattendu pendant l'action confirmée")
            text = self.error_text
        await interaction.edit_original_response(content=text)

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="Annulé. Rien n'a été envoyé.", embed=None, view=None)


@dataclass(frozen=True)
class PanelContext:
    """Contexte des commandes lancées par un bouton du panneau : toute réponse part en MP."""

    guild: discord.Guild
    author: discord.Member
    channel: discord.abc.Messageable  # salon où le panneau a été demandé (message de remerciement)
    prefix: str

    async def send(self, content: str = None, **kwargs) -> None:
        await self.author.send(content, **kwargs)


class PanelView(discord.ui.View):
    """Boutons du panneau : chacun lance la sous-commande correspondante."""

    def __init__(self, cog: ExchangeCog, ctx: PanelContext):
        super().__init__(timeout=PANEL_TIMEOUT_SECONDS)
        self.cog = cog
        self.ctx = ctx

    def _button(self, label: str, emoji: str, callback) -> None:
        button = discord.ui.Button(label=label, emoji=emoji)
        button.callback = callback
        self.add_item(button)

    def add(self, label: str, emoji: str, command: commands.Command) -> None:
        self._button(label, emoji, lambda interaction: self.run(interaction, command))

    def add_modal(self, label: str, emoji: str, modal: type[discord.ui.Modal]) -> None:
        self._button(label, emoji, lambda interaction: interaction.response.send_modal(modal(self)))

    async def run(self, interaction: discord.Interaction, command: commands.Command, *args, **kwargs) -> None:
        await interaction.response.defer()
        try:
            await command(self.ctx, *args, **kwargs)
        except Exception:
            logger.exception("échange : échec inattendu depuis le panneau")
            await self.ctx.send("❌ Erreur inattendue, voir les logs du bot.")
        embed, view = await self.cog.panel(self.ctx)
        await interaction.edit_original_response(embed=embed, view=view)
        self.stop()


class DrawModal(discord.ui.Modal, title="Tirage"):
    url = discord.ui.TextInput(label="Lien du message d'inscription")
    emoji = discord.ui.TextInput(label="Emoji d'inscription")

    def __init__(self, panel: PanelView):
        super().__init__()
        self.panel = panel
        self.emoji.default = panel.cog.kind.emoji

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.panel.run(interaction, self.panel.cog.draw, self.url.value, self.emoji.value.strip())


class SignupModal(discord.ui.Modal, title="Inscriptions"):
    hours = discord.ui.TextInput(label="Durée en heures", default=str(SIGNUP_HOURS), max_length=3)

    def __init__(self, panel: PanelView):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not self.hours.value.strip().isdecimal():
            await interaction.response.send_message("❌ Il faut un nombre d'heures, par exemple 24.")
            return
        await self.panel.run(interaction, self.panel.cog.signup, int(self.hours.value))


class VoteModal(discord.ui.Modal, title="Vote pour la révélation"):
    dates = discord.ui.TextInput(label="Dates proposées, une par ligne", style=discord.TextStyle.paragraph,
                                 placeholder="samedi 2 janvier, 21 h\ndimanche 3 janvier, 15 h", max_length=1100)

    def __init__(self, panel: PanelView):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.panel.run(interaction, self.panel.cog.vote, dates=self.dates.value)


class RemindModal(discord.ui.Modal, title="Rappel"):
    days = discord.ui.TextInput(label="Jours avant l'échange", placeholder="13", max_length=3)

    def __init__(self, panel: PanelView):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not self.days.value.strip().isdecimal():
            await interaction.response.send_message("❌ Il faut un nombre de jours, par exemple 13.")
            return
        await self.panel.run(interaction, self.panel.cog.remind, int(self.days.value))


def can_use(ctx) -> bool:
    """Organisateurs partout ; les participants en MP, pour répondre à `ask`."""
    return ctx.guild is None or ctx.author.id in ORGANIZER_IDS


class ExchangeCog(commands.Cog):
    """Dans l'aide des commandes, {cmd} et {title} prennent les valeurs du `Kind`."""

    kind: Kind

    def __init__(self, bot, settings: ShamelessSettings):
        self.bot = bot
        self.store = ExchangeStore(settings.db_path, lambda user_id: getattr(bot.get_user(user_id), "name", None))
        self._locks: dict[int, asyncio.Lock] = {}
        self._message_lock = asyncio.Lock()  # une modification du message à la fois : la dernière affiche le bon état
        self._closer: asyncio.Task | None = None
        self.reports: dict[int, dict] = {}  # dernier envoi par serveur, pour la page /admin
        # discord.py a déjà copié les commandes de la classe pour ce cog : l'autre garde les siennes
        self.group.name = self.kind.key
        self.group.aliases = [self.kind.title.lower().replace(" ", "-")]
        self.show_pairs.name = f"{self.kind.key}-pairs"
        for command in self.walk_commands():
            command.help = self._fill(command.help)
            command.extras = {
                key: [self._fill(v) for v in value] if isinstance(value, list) else self._fill(value)
                for key, value in command.extras.items()
            }

    async def cog_load(self) -> None:
        self._closer = asyncio.create_task(self._close_loop())

    async def cog_unload(self) -> None:
        self._closer.cancel()

    async def _close_loop(self) -> None:
        while True:
            await asyncio.sleep(SIGNUP_CHECK_SECONDS)
            if not self.bot.is_ready():
                continue
            try:
                await self.close_expired()
            except Exception:  # une itération ratée ne tue pas la boucle
                logger.exception("%s : fermeture des inscriptions échouée", self.kind.title)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Garde en base le dernier nom d'utilisateur connu, pour ceux qui quitteront tous les serveurs du bot."""
        if self.kind is not SANTA:  # une seule base pour les deux échanges
            return
        for user_id in await asyncio.to_thread(self.store.user_ids):
            try:
                user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            except (discord.HTTPException, aiohttp.ClientError, OSError):
                continue  # compte supprimé ou Discord en panne : l'ancien nom reste
            await asyncio.to_thread(self.store.rename, user_id, user.name)

    def _pseudos(self, guild_id: int, people: list) -> dict[int, str]:
        """Le pseudo du moment sur ce serveur, celui que les participants connaissent. Les organisateurs voient les noms d'utilisateur."""
        guild = self.bot.get_guild(guild_id)
        return {p.id: member.display_name if guild and (member := guild.get_member(p.id)) else p.name for p in people}

    def _fill(self, text: str) -> str:
        return text.format(cmd=self.kind.key, title=self.kind.title, emoji=self.kind.emoji)

    # =========================
    # LOGIQUE (commandes et page /admin)
    # =========================

    def is_sending(self, guild_id: int) -> bool:
        return guild_id in self._locks and self._locks[guild_id].locked()

    async def _send_all(self, guild_id: int, label: str, select, build, mark=None) -> DeliveryReport:
        """Un envoi à la fois par serveur. `select()` choisit les personnes une fois son tour venu :
        deux relances d'affilée n'écrivent donc jamais deux fois à la même."""
        async with self._locks.setdefault(guild_id, asyncio.Lock()):
            people = await asyncio.to_thread(select)
            state = self.reports[guild_id] = {"label": label, "at": time.time(), "total": len(people), "sent": 0, "failed": [], "running": True}

            def progress(report: DeliveryReport) -> None:
                state.update(sent=report.sent, failed=[{"name": name, "reason": reason.value} for _, name, reason in report.failed])

            try:
                report = await deliver(people, self.bot.fetch_user, build, mark, progress)
            finally:
                state["running"] = False
        logger.info("%s : %s, %s envoyés, %s en échec", self.kind.title, label, report.sent, len(report.failed))
        return report

    async def free_name(self, guild_id: int) -> str:
        """« Secret Aid 2027 », puis « Secret Aid 2027 n°2 » : il y a deux Aïd par an."""
        taken = {d.name for d in await asyncio.to_thread(self.store.draws, guild_id, self.kind.key) if d.status != "cancelled"}
        name, number = f"{self.kind.title} {datetime.now().year}", 1
        while (candidate := name if number == 1 else f"{name} n°{number}") in taken:
            number += 1
        return candidate

    async def create_draw(self, guild_id: int, name: str, participants: list[Participant], avoid: list[int], **infos) -> Draw:
        """Tire et enregistre, sans rien envoyer. `avoid` : les tirages dont aucun binôme ne doit revenir."""
        def create() -> Draw:
            signup = self.store.pending_signup(self.kind.key, guild_id)
            if signup and signup.open:
                raise ExchangeError("Les inscriptions sont encore ouvertes. Ferme-les d'abord.")
            forbidden = {pair for draw_id in avoid for pair in self.store.pairs(draw_id).items()}
            pairs = draw_pairs([p.id for p in participants], forbidden)
            draw_id = self.store.create(self.kind.key, guild_id, name, participants, pairs, **infos)
            if draw_id is None:
                raise ExchangeError("Un tirage est déjà en cours sur ce serveur. Clôture-le ou annule-le d'abord.")
            return self.store.draw(draw_id)

        return await asyncio.to_thread(create)

    async def _post(self, channel, message, undo) -> discord.Message:
        """Poste un message suivi en base ; s'il ne part pas, `undo()` n'y laisse rien."""
        try:
            return await channel.send(**await message)
        except BaseException as error:
            await asyncio.to_thread(undo)
            if isinstance(error, discord.HTTPException):
                raise ExchangeError("Discord a refusé le message.")
            raise

    async def _update(self, posted: Signup | Vote, box: dict) -> None:
        if not posted.message_id:
            return
        try:
            channel = self.bot.get_channel(posted.channel_id) or await self.bot.fetch_channel(posted.channel_id)
            await channel.get_partial_message(posted.message_id).edit(**box)
        except (discord.HTTPException, aiohttp.ClientError, OSError) as error:  # message supprimé, ou panne : un clic le remettra à jour
            logger.warning("%s : message non mis à jour (%s)", self.kind.title, type(error).__name__)

    async def open_signup(self, guild, channel, name: str, hours: int, text: str = SIGNUP_TEXT) -> Signup:
        """Poste le message d'inscription. S'il ne part pas, rien ne reste en base."""
        if not 1 <= hours <= MAX_SIGNUP_HOURS:
            raise ExchangeError(f"La durée va de 1 à {MAX_SIGNUP_HOURS} heures.")
        check_can_post(guild, channel)
        latest = await asyncio.to_thread(self.store.latest, self.kind.key, guild.id)
        if latest and latest.status == "open":
            raise ExchangeError(f"{latest.name} est encore en cours. Clôture-le d'abord.")
        signup = await asyncio.to_thread(self.store.open_signup, self.kind.key, guild.id, channel.id, name, text, hours, date=self.kind.reveal)
        if signup is None:
            raise ExchangeError("Des inscriptions sont déjà ouvertes.")
        message = await self._post(channel, signup_message(self.kind, signup, self.bot.command_prefix), lambda: self.store.delete_signup(signup.id))
        await asyncio.to_thread(self.store.set_signup_message, signup.id, message.id)
        logger.info("%s : inscriptions ouvertes pour %s h", self.kind.title, hours)
        return signup

    async def close_signup(self, signup: Signup) -> list[Participant]:
        """Ferme et retire les boutons. Les inscrits attendent le tirage, que l'organisateur lance."""
        async with self._message_lock:
            if not await asyncio.to_thread(self.store.close_signup, signup.id):
                raise ExchangeError("Ces inscriptions sont déjà fermées.")
            signup = await asyncio.to_thread(self.store.signup, signup.id)
            people = await asyncio.to_thread(self.store.signup_people, signup.id)
            await self._update(signup, signup_box(self.kind, signup, list(self._pseudos(signup.guild_id, people).values()), self.bot.command_prefix))
        logger.info("%s : inscriptions fermées, %s participants", self.kind.title, len(people))
        return people

    async def close_expired(self) -> None:
        for signup in await asyncio.to_thread(self.store.expired_signups, self.kind.key):
            try:
                await self.close_signup(signup)
            except ExchangeError:
                pass  # fermées à la main entre-temps
        for vote in await asyncio.to_thread(self.store.expired_votes, self.kind.key):
            try:
                await self.close_vote(vote)
            except ExchangeError:
                pass

    async def open_vote(self, guild, channel, draw: Draw, dates: list[str], hours: int) -> None:
        """Poste le vote de la révélation : les participants choisissent parmi `dates`, et vocal ou IRL."""
        dates = list(dict.fromkeys(filter(None, (date.strip() for date in dates))))
        if not 1 <= len(dates) <= MAX_DATES:
            raise ExchangeError(f"Propose de 1 à {MAX_DATES} dates.")
        if any(len(date) > 100 for date in dates):
            raise ExchangeError("Une date fait 100 caractères au plus.")
        if not 1 <= hours <= MAX_SIGNUP_HOURS:
            raise ExchangeError(f"La durée va de 1 à {MAX_SIGNUP_HOURS} heures.")
        check_can_post(guild, channel)
        if draw.status != "open":
            raise ExchangeError("Il faut un tirage en cours.")
        vote = await asyncio.to_thread(self.store.open_vote, draw.id, channel.id, dates, hours)
        if vote is None:
            raise ExchangeError("Un vote est déjà ouvert.")
        total = len(await asyncio.to_thread(self.store.people, draw.id))
        message = await self._post(channel, vote_message(self.kind, draw, vote, total), lambda: self.store.delete_vote(vote.id))
        await asyncio.to_thread(self.store.set_vote_message, vote.id, message.id)
        logger.info("%s : vote de la révélation ouvert pour %s h", self.kind.title, hours)

    async def close_vote(self, vote: Vote) -> str:
        """Ferme et met la date et le lieu choisis dans les infos du tirage. L'organisateur les renvoie quand il veut."""
        async with self._message_lock:
            if not await asyncio.to_thread(self.store.close_vote, vote.id):
                raise ExchangeError("Ce vote est déjà fermé.")
            vote = await asyncio.to_thread(self.store.vote, vote.id)
            draw = await asyncio.to_thread(self.store.draw, vote.draw_id)
            ballots = await asyncio.to_thread(self.store.ballots, vote.id)
            date, place = vote_result(vote, ballots) if draw.status == "open" else (None, None)
            if date or place:
                await asyncio.to_thread(self.store.set_infos, draw.id, draw.name, draw.budget, draw.delivery, date or draw.date, place or draw.place)
            total = len(await asyncio.to_thread(self.store.people, draw.id))
            await self._update(vote, vote_box(self.kind, draw, vote, ballots, total))
        logger.info("%s : vote de la révélation fermé", self.kind.title)
        return ", ".join(filter(None, [date, place]))

    async def infos_message(self, exchange: Draw | Signup) -> dict:
        def read():
            if isinstance(exchange, Draw):
                return self.store.people(exchange.id), self.store.last_vote(exchange.id)
            return self.store.signup_people(exchange.id), None

        people, vote = await asyncio.to_thread(read)
        return info_message(self.kind, exchange, list(self._pseudos(exchange.guild_id, people).values()), self.bot.command_prefix, vote)

    async def send_gifts(self, draw: Draw) -> DeliveryReport:
        """Envoie son nom à chaque participant qui ne l'a pas encore reçu. Ne tire jamais."""
        async def build(person: Person):
            recipient = (await asyncio.to_thread(self.store.pairs, draw.id))[person.id]
            return await gift_message(self.kind, draw.name, pseudos[recipient], names[recipient])

        people = await asyncio.to_thread(self.store.people, draw.id)
        names, pseudos = {p.id: p.name for p in people}, self._pseudos(draw.guild_id, people)
        return await self._send_all(
            draw.guild_id, "tirage", lambda: [p for p in self.store.people(draw.id) if p.known and not p.sent],
            build, lambda user_id: self.store.mark_sent(draw.id, user_id))

    async def send_infos(self, draw: Draw, everyone: bool = False) -> DeliveryReport:
        """Les infos du moment, à ceux qui ne les ont pas reçues (ou à tous)."""
        message = await self.infos_message(draw)

        async def build(_person: Person):
            return message

        return await self._send_all(
            draw.guild_id, "infos", lambda: [p for p in self.store.people(draw.id) if everyone or not p.informed],
            build, lambda user_id: self.store.mark_informed(draw.id, user_id))

    async def send_message(self, draw: Draw, label: str, message: dict, user_ids: set[int] | None = None) -> DeliveryReport:
        """Le même message à tous les participants, ou seulement à `user_ids`."""
        # shortcut: pas de suivi par personne, relancer récrit à tout le monde ; à suivre en base si on relance souvent
        async def build(_person: Person):
            return message

        return await self._send_all(
            draw.guild_id, label, lambda: [p for p in self.store.people(draw.id) if user_ids is None or p.id in user_ids], build)

    async def send_question(self, draw: Draw, prefix: str) -> DeliveryReport:
        """« À qui as-tu offert ? », à ceux dont le bot ignore le binôme."""
        people = await asyncio.to_thread(self.store.people, draw.id)
        message = ask_message(self.kind, draw, people, prefix, self._pseudos(draw.guild_id, people))

        async def build(_person: Person):
            return message

        return await self._send_all(
            draw.guild_id, "question", lambda: [p for p in self.store.people(draw.id) if not p.known], build)

    async def finish(self, draw: Draw, status: str) -> None:
        if self.is_sending(draw.guild_id):
            raise ExchangeError("Un envoi est en cours, attends qu'il se termine.")
        if not await asyncio.to_thread(self.store.finish, draw.id, status):
            raise ExchangeError("Ce tirage n'est plus en cours.")
        vote = await asyncio.to_thread(self.store.last_vote, draw.id)
        if vote and not vote.closed:
            await self.close_vote(vote)
        logger.info("%s : tirage %s (%s)", self.kind.title, "clôturé" if status == "closed" else "annulé", draw.name)

    async def send_cancelled(self, draw: Draw) -> DeliveryReport:
        """Prévient ceux qui avaient déjà reçu un nom."""
        async def build(_person: Person):
            return cancelled_message(self.kind, draw)

        return await self._send_all(draw.guild_id, "annulation", lambda: [p for p in self.store.people(draw.id) if p.sent], build)

    async def answer(self, draw: Draw, giver_id: int, recipient_id: int) -> str:
        names = {p.id: p.name for p in await asyncio.to_thread(self.store.people, draw.id)}
        if giver_id not in names or recipient_id not in names:
            return "🤷 Tu ne participais pas à ce tirage."
        if giver_id == recipient_id:
            return "😄 Ça, c'est toi. Choisis la personne à qui tu as offert."
        if not await asyncio.to_thread(self.store.declare, draw.id, giver_id, recipient_id):
            return "👌 Pas besoin de me le dire, je le sais déjà."
        return f"✅ C'est noté : tu as offert à **{discord.utils.escape_markdown(names[recipient_id])}**. Merci !"

    # =========================
    # ENTRÉES DISCORD
    # =========================

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Le menu « À qui as-tu offert ? » : il doit marcher même après un redémarrage du bot."""
        data = interaction.data or {}
        prefix, _, draw_id = str(data.get("custom_id")).partition(":")
        if prefix == "inscription":
            await self._signup_click(interaction, *draw_id.split(":"))
            return
        if prefix == "reveal":
            await self._vote_click(interaction, *draw_id.split(":"))
            return
        if prefix != "echange" or not draw_id.isdecimal():
            return
        if int(draw_id) == TEST_DRAW_ID:
            if self.kind is SANTA:  # les deux cogs entendent le clic, un seul répond
                name = next(p.name for p in TEST_PEOPLE if str(p.id) == data["values"][0])
                await interaction.response.send_message(f"✅ C'est noté : tu as offert à **{name}**. Merci !\n-# TEST : rien n'est enregistré.", ephemeral=True)
            return
        draw = await asyncio.to_thread(self.store.draw, int(draw_id))
        if draw is None or draw.kind != self.kind.key:
            return  # l'autre échange répond
        text = await self.answer(draw, interaction.user.id, int(data["values"][0])) if draw.status != "cancelled" else "🚫 Ce tirage a été annulé."
        await interaction.response.send_message(text, ephemeral=True)

    async def _signup_click(self, interaction: discord.Interaction, signup_id: str, choice: str) -> None:
        signup = await asyncio.to_thread(self.store.signup, int(signup_id))
        if signup is None or signup.kind != self.kind.key:
            return  # l'autre échange répond
        await interaction.response.defer()
        user, joining = interaction.user, choice == "oui"
        async with self._message_lock:
            change = (self.store.join, signup.id, user.id, user.name) if joining else (self.store.leave, signup.id, user.id)
            changed = await asyncio.to_thread(*change)
            signup = await asyncio.to_thread(self.store.signup, signup.id)
            people = await asyncio.to_thread(self.store.signup_people, signup.id)
            names = list(self._pseudos(signup.guild_id, people).values())
            try:
                await interaction.edit_original_response(**signup_box(self.kind, signup, names, self.bot.command_prefix))
            except discord.HTTPException:  # l'inscription compte quand même : la réponse doit partir
                logger.warning("%s : message d'inscription non mis à jour", self.kind.title)
        await interaction.followup.send(signup_answer(self.kind, signup, joining, changed), ephemeral=True)

    async def _vote_click(self, interaction: discord.Interaction, vote_id: str, action: str) -> None:
        """« Voter » ouvre un bulletin privé ; ses menus gardent les choix, son bouton les enregistre."""
        def read():
            vote = self.store.vote(int(vote_id))
            draw = self.store.draw(vote.draw_id) if vote else None
            return (vote, draw, self.store.people(draw.id), self.store.ballots(vote.id)) if draw else (None, None, [], {})

        vote, draw, people, ballots = await asyncio.to_thread(read)
        if draw is None or draw.kind != self.kind.key:
            return  # l'autre échange répond
        user, response, private = interaction.user, interaction.response, interaction.message.flags.ephemeral
        refusal = ("🔒 Le vote est fermé." if not vote.open else
                   f"🤷 Ce vote est réservé aux participants de **{draw.name}**." if user.id not in {p.id for p in people} else None)
        key, voted = f"reveal:{vote.id}", user.id in ballots
        if not private:  # le message du salon
            message = {"content": refusal} if refusal else ballot_message(vote, key, ballots.get(user.id, ([], [])), voted)
            await response.send_message(**message, ephemeral=True)
            return
        ballot = read_ballot(interaction.message, action, interaction.data.get("values", ()))
        if not refusal and action != "voter":
            await response.edit_message(**ballot_message(vote, key, ballot, voted))
            return
        if not refusal and not await asyncio.to_thread(self.store.cast, vote.id, user.id, *ballot):
            refusal = "🔒 Le vote est fermé."
        await response.edit_message(content=refusal or vote_answer(vote, ballot), view=None)
        if refusal:
            return
        async with self._message_lock:
            vote, draw, people, ballots = await asyncio.to_thread(read)
            await self._update(vote, vote_box(self.kind, draw, vote, ballots, len(people)))

    @staticmethod
    def _is_admin(ctx) -> bool:
        return ctx.guild is not None and ctx.author.id in ORGANIZER_IDS

    async def _allowed(self, ctx) -> bool:
        """Organisateur autorisé ET échange activé ; répond sinon."""
        if not self._is_admin(ctx):
            await ctx.send(NOT_ORGANIZER)
            return False
        if not await asyncio.to_thread(self.store.is_enabled, self.kind.key):
            await ctx.send(f"🔒 {self.kind.title} désactivé. `{ctx.prefix}{self.kind.key} on` pour l'activer.")
            return False
        return True

    async def _latest(self, ctx) -> Draw | None:
        """Le tirage dont parle une commande, si l'auteur y a droit ; répond sinon."""
        if not await self._allowed(ctx):
            return None
        draw = await asyncio.to_thread(self.store.latest, self.kind.key, ctx.guild.id)
        if draw is None:
            await ctx.send(NO_DRAW)
        return draw

    async def _private(self, ctx, content: str = None, **kwargs) -> bool:
        """Envoie en MP à l'auteur de la commande ; accusé de réception dans le salon."""
        try:
            await ctx.author.send(content, **kwargs)
        except discord.HTTPException:
            await ctx.send(DM_CLOSED_FOR_ORGANIZER)
            return False
        if not isinstance(ctx, PanelContext):  # le panneau est déjà en MP
            await ctx.send("📬 Réponse envoyée en MP.")
        return True

    async def _confirm(self, ctx, label: str, action, content: str, *, unsure: str = "une partie des MP a pu partir.", **preview) -> None:
        view = ConfirmView(ctx.author.id, action, label, f"❌ Erreur inattendue : {unsure}")
        await self._private(ctx, content, view=view, **preview)

    # =========================
    # COMMANDES
    # =========================

    @commands.group(
        name="echange",
        invoke_without_command=True,
        help="{title} : le panneau des organisateurs. En MP, `{cmd} <numéro>` dit à qui tu as offert",
        usage="[numéro]",
    )
    @commands.check(can_use)
    async def group(self, ctx, number: int = None):
        if number is not None:
            if ctx.guild is not None:  # la réponse révélerait le binôme à tout le salon
                raise commands.PrivateMessageOnly()
            draw = await asyncio.to_thread(self.store.participation, self.kind.key, ctx.author.id)
            people = await asyncio.to_thread(self.store.people, draw.id) if draw else []
            if not draw:
                await ctx.send(f"🤷 Tu ne participes à aucun {self.kind.title}.")
            elif not 1 <= number <= len(people):
                await ctx.send(f"❌ Numéro invalide : choisis entre 1 et {len(people)}.")
            else:
                await ctx.send(await self.answer(draw, ctx.author.id, people[number - 1].id))
        elif ctx.guild is None:
            await ctx.send(f"✉️ En MP : `{ctx.prefix}{self.kind.key} <numéro>`. Le panneau s'ouvre depuis le serveur.")
        elif not self._is_admin(ctx):
            await ctx.send(NOT_ORGANIZER)
        else:
            embed, view = await self.panel(PanelContext(ctx.guild, ctx.author, ctx.channel, ctx.prefix))
            await self._private(ctx, embed=embed, view=view)

    def _state(self, draw: Draw, people: list[Person]) -> str:
        sent = [p for p in people if p.sent]
        waiting = [p.name for p in people if p.known and not p.sent]
        lines = ["🔓 Clôturé" if draw.status == "closed" else "🔒 En cours : personne ne peut voir qui offre à qui"]
        lines.append(f"📬 **{len(sent)} tirages reçus sur {len(people)}**" + (f". Il manque {format_names(waiting)}." if waiting else ""))
        if unknown := sum(not p.known for p in people):
            lines.append(f"💬 **{unknown} binômes inconnus** : demande, ou saisis-les sur la page /admin")
        return "\n".join(lines)

    async def panel(self, ctx: PanelContext) -> tuple[discord.Embed, PanelView]:
        """L'état de l'échange, et les boutons utiles à ce moment-là."""
        view = PanelView(self, ctx)
        embed = discord.Embed(colour=self.kind.colour)
        if not await asyncio.to_thread(self.store.is_enabled, self.kind.key):
            view.add("Activer", "🔓", self.on)
            embed.title, embed.description = f"{self.kind.emoji} {self.kind.title}", "🔒 Désactivé."
            return embed, view

        draw = await asyncio.to_thread(self.store.latest, self.kind.key, ctx.guild.id)
        signup = None
        if draw is None or draw.status == "closed":
            signup = await asyncio.to_thread(self.store.pending_signup, self.kind.key, ctx.guild.id)
            if signup and not signup.closed:
                view.add("Fermer les inscriptions", "🔒", self.signup_close)
            else:
                view.add_modal("Inscriptions", "📝", SignupModal)
                if signup:
                    view.add("Tirage", "🎁", self.draw)
                else:
                    view.add_modal("Tirage", "🎁", DrawModal)
        view.add("Tester les MP", "✉️", self.test)
        if draw is None:
            embed.title, embed.description = f"{self.kind.emoji} {self.kind.title}", "Pas encore de tirage."
        else:
            people = await asyncio.to_thread(self.store.people, draw.id)
            embed.title, embed.description = f"{self.kind.emoji} {draw.name}", self._state(draw, people)
            if any(p.known and not p.sent for p in people) and draw.status == "open" and draw.organizer_id in (None, ctx.author.id):
                view.add("Relancer les échecs", "🔁", self.retry)
            if draw.status == "open":
                if not all(p.informed for p in people):
                    view.add("Envoyer les infos", "ℹ️", self.share_infos)
                vote = await asyncio.to_thread(self.store.last_vote, draw.id)
                if vote and not vote.closed:
                    view.add("Fermer le vote", "🗳️", self.vote_close)
                else:
                    view.add_modal("Vote de la révélation", "🗳️", VoteModal)
                view.add_modal("Rappel", "🔔", RemindModal)
                view.add("Clôturer", "🔓", self.close)
            else:
                view.add("Voir qui avait qui", "👀", self.show_pairs)
            if not all(p.known for p in people):
                view.add("Demander qui avait qui", "❓", self.ask)
            view.add("Remercier @everyone", "❤️", self.thanks)
        if signup:
            count = len(await asyncio.to_thread(self.store.signup_people, signup.id))
            state = "fermées" if signup.closed else f"ouvertes, fin <t:{int(signup.ends_at)}:R>"
            embed.description += f"\n\n📝 **{signup.name}** : inscriptions {state}, {count} inscrits"
        view.add("Désactiver", "🔒", self.off)
        return embed, view

    @group.command(
        name="test",
        help="Envoie un MP de test, sans rien tirer",
        usage="[membre]",
        extras={
            "params": "membre : la personne à contacter, toi par défaut",
            "examples": ["{cmd} test", "{cmd} test @Alice"],
            "permission": "Organisateur",
        },
    )
    async def test(self, ctx, user: discord.User = None):
        if not await self._allowed(ctx):
            return
        target = user or ctx.author
        if target.bot:
            await ctx.send("❌ Un bot ne reçoit pas de MP.")
            return
        reason = await send_dm(target, {"content": f"{self.kind.emoji} Test du {self.kind.title} : tes MP marchent. Aucun tirage n'a eu lieu."})
        if reason is None:
            await ctx.send(f"✅ {target.mention} a reçu le MP de test.")
            return
        text = f"❌ MP de test impossible pour {target.mention} : {reason.value}."
        if reason is exchanges.FailureReason.DMS_CLOSED:
            text += "\nÀ changer dans Discord : Paramètres de confidentialité du serveur, « Autoriser les messages privés »."
        await ctx.send(text)

    @group.command(
        name="signup",
        help="Poste dans ce salon un message d'inscription avec ses boutons, qui se ferme tout seul",
        usage="[heures]",
        extras={
            "params": f"heures : la durée, de 1 à {MAX_SIGNUP_HOURS} ({SIGNUP_HOURS} par défaut)",
            "examples": ["{cmd} signup", "{cmd} signup 48"],
            "permission": "Organisateur ; le bot doit pouvoir écrire et joindre des fichiers ici",
        },
    )
    async def signup(self, ctx, hours: int = SIGNUP_HOURS):
        if not await self._allowed(ctx):
            return
        try:
            await self.open_signup(ctx.guild, ctx.channel, await self.free_name(ctx.guild.id), hours)
        except ExchangeError as error:
            await ctx.send(f"❌ {error}")

    @group.command(name="signup-close", help="Ferme les inscriptions avant l'heure",
                   extras={"examples": ["{cmd} signup-close"], "permission": "Organisateur"})
    async def signup_close(self, ctx):
        if not await self._allowed(ctx):
            return
        signup = await asyncio.to_thread(self.store.pending_signup, self.kind.key, ctx.guild.id)
        try:
            if signup is None:
                raise ExchangeError("Aucune inscription ouverte.")
            people = await self.close_signup(signup)
        except ExchangeError as error:
            await ctx.send(f"❌ {error}")
            return
        await ctx.send(f"🔒 Inscriptions fermées, {len(people)} inscrits. `{ctx.prefix}{self.kind.key} draw` pour tirer au sort.")

    async def _signed_up(self, guild) -> tuple[Signup, list[Participant], int]:
        """Les inscriptions, les inscrits encore sur le serveur, et combien l'ont quitté."""
        signup = await asyncio.to_thread(self.store.pending_signup, self.kind.key, guild.id)
        if signup is None:
            raise ExchangeError(f"Pas d'inscriptions en attente. Commence par `{self.bot.command_prefix}{self.kind.key} signup`.")
        if not signup.closed:
            raise ExchangeError("Les inscriptions sont encore ouvertes. Ferme-les d'abord.")
        people = await asyncio.to_thread(self.store.signup_people, signup.id)
        here = [Participant(p.id, member.name) for p in people if (member := guild.get_member(p.id))]
        return signup, here, len(people) - len(here)

    @group.command(
        name="draw",
        help="Tire au sort parmi les inscrits, après confirmation",
        usage="[lien_du_message] [emoji]",
        extras={
            "params": "rien : les inscrits du message du bot. Sinon le lien de ton propre message, puis l'emoji des réactions",
            "examples": ["{cmd} draw", "{cmd} draw https://discord.com/channels/123/456/789 {emoji}"],
            "permission": "Organisateur ; le bot doit voir le salon et lire son historique",
        },
    )
    async def draw(self, ctx, message_url: str = None, emoji: str = None):
        if not await self._allowed(ctx):
            return
        latest = await asyncio.to_thread(self.store.latest, self.kind.key, ctx.guild.id)
        if latest and latest.status == "open":
            await ctx.send(f"⛔ **{latest.name}** est encore en cours. `{ctx.prefix}{self.kind.key} close` pour le clôturer.")
            return
        try:
            if message_url:
                name, infos = await self.free_name(ctx.guild.id), {"date": self.kind.reveal}
                participants, skipped = await read_signups(ctx.guild, message_url, emoji or self.kind.emoji)
            else:
                signup, participants, skipped = await self._signed_up(ctx.guild)
                name, infos = signup.name, {key: getattr(signup, key) for key in ("budget", "delivery", "date", "place")}
        except ExchangeError as error:
            await ctx.send(f"❌ {error}")
            return
        if len(participants) < MIN_PARTICIPANTS:
            await ctx.send(f"❌ Il faut au moins {MIN_PARTICIPANTS} participants (trouvés : {len(participants)}).")
            return
        # Le dernier Secret Santa compte aussi pour le Secret Aid, et l'inverse
        lasts = [d for key in KINDS if (d := await asyncio.to_thread(self.store.latest, key, ctx.guild.id))]

        async def run() -> str:
            draw = await self.create_draw(ctx.guild.id, name, participants, [d.id for d in lasts], organizer_id=ctx.author.id, **infos)
            return summary(await self.send_gifts(draw), f"À relancer avec `{ctx.prefix}{self.kind.key} retry`.")

        await self._confirm(
            ctx, "Lancer le tirage", run,
            f"{self.kind.emoji} **{name} : {len(participants)} participants**"
            + (f" ({skipped} partis du serveur, ignorés)" if skipped else "")
            + f"\n{format_names([p.name for p in participants])}\n\n"
            + (f"♻️ Aucun binôme connu de {' ni de '.join(f'**{d.name}**' for d in lasts)} ne reviendra.\n" if lasts else "")
            + "Les MP partent tout de suite. Personne ne verra qui offre à qui, toi compris.",
            unsure=f"regarde `{ctx.prefix}{self.kind.key} status`, puis `{ctx.prefix}{self.kind.key} retry` si le tirage est enregistré.",
        )

    @group.command(name="status", help="Où en est l'échange, sans dire qui offre à qui",
                   extras={"examples": ["{cmd} status"], "permission": "Organisateur"})
    async def status(self, ctx):
        if draw := await self._latest(ctx):
            people = await asyncio.to_thread(self.store.people, draw.id)
            await self._private(ctx, embed=discord.Embed(title=f"{self.kind.emoji} {draw.name}", description=self._state(draw, people), colour=self.kind.colour))

    @group.command(name="retry", help="Renvoie seulement les MP en échec, sans nouveau tirage",
                   extras={"examples": ["{cmd} retry"], "permission": "L'organisateur de ce tirage"})
    async def retry(self, ctx):
        if not (draw := await self._latest(ctx)):
            return
        if draw.organizer_id not in (None, ctx.author.id):
            await ctx.send(NOT_THE_ORGANIZER)
            return
        if draw.status != "open":
            await ctx.send("🔓 Ce tirage est clôturé.")
            return
        report = await self.send_gifts(draw)
        if not report.total:
            await ctx.send("✅ Tout le monde a déjà reçu son tirage.")
            return
        await self._private(ctx, summary(report, f"À relancer avec `{ctx.prefix}{self.kind.key} retry`."))

    @group.command(name="infos", aliases=["info"], help="T'envoie en MP les infos pratiques : participants, budget, livraison, date et lieu",
                   extras={"examples": ["{cmd} infos"], "permission": "Tout le monde, sur le serveur ou en MP"})
    async def infos(self, ctx):
        def find() -> Draw | Signup | None:
            if ctx.guild:
                draw = self.store.latest(self.kind.key, ctx.guild.id)
                return draw if draw and draw.status == "open" else self.store.pending_signup(self.kind.key, ctx.guild.id)
            # En MP, le serveur n'est pas connu : l'échange auquel cette personne participe
            draw = self.store.participation(self.kind.key, ctx.author.id)
            return draw if draw and draw.status == "open" else self.store.signed_up(self.kind.key, ctx.author.id)

        exchange = await asyncio.to_thread(find)
        if exchange is None:
            await ctx.send(f"🤷 Pas de {self.kind.title} en cours.")
        elif ctx.guild is None:
            await ctx.send(**await self.infos_message(exchange))
        else:
            await self._private(ctx, **await self.infos_message(exchange))

    @group.command(
        name="vote", help="Poste dans ce salon le vote de la révélation : dates, et vocal ou IRL. Ouvert 24 heures", usage="<dates>",
        extras={"params": f"dates : {MAX_DATES} au plus, séparées par « ; » ou une par ligne",
                "examples": ["{cmd} vote samedi 2 janvier, 21 h ; dimanche 3 janvier, 15 h"],
                "permission": "Organisateur ; il faut un tirage en cours. Autre durée : page /admin"})
    async def vote(self, ctx, *, dates: str):
        if not (draw := await self._latest(ctx)):
            return
        try:
            await self.open_vote(ctx.guild, ctx.channel, draw, re.split(r"[;\n]", dates), SIGNUP_HOURS)
        except ExchangeError as error:
            await ctx.send(f"❌ {error}")

    @group.command(name="vote-close", help="Ferme le vote avant l'heure et met la date choisie dans les infos",
                   extras={"examples": ["{cmd} vote-close"], "permission": "Organisateur"})
    async def vote_close(self, ctx):
        if not (draw := await self._latest(ctx)):
            return
        vote = await asyncio.to_thread(self.store.last_vote, draw.id)
        try:
            if vote is None:
                raise ExchangeError("Aucun vote ouvert.")
            result = await self.close_vote(vote)
        except ExchangeError as error:
            await ctx.send(f"❌ {error}")
            return
        await ctx.send(f"🗳️ Révélation : **{result}**. `{ctx.prefix}{self.kind.key} send-infos` pour prévenir tout le monde." if result
                       else "🗳️ Vote fermé, personne n'a voté : rien ne change.")

    @group.command(name="send-infos", help="Envoie les infos pratiques à ceux qui ne les ont pas reçus, après confirmation",
                   extras={"examples": ["{cmd} send-infos"], "permission": "Organisateur ; il faut un tirage. Les textes se règlent sur la page /admin"})
    async def share_infos(self, ctx):
        if not (draw := await self._latest(ctx)):
            return
        waiting = [p for p in await asyncio.to_thread(self.store.people, draw.id) if not p.informed]
        if not waiting:
            await ctx.send("✅ Tout le monde a déjà reçu les infos.")
            return

        async def run() -> str:
            return summary(await self.send_infos(draw), f"À relancer avec `{ctx.prefix}{self.kind.key} send-infos`.")

        await self._confirm(ctx, f"Envoyer à {len(waiting)} personnes", run, "ℹ️ Voici le message :", **await self.infos_message(draw))

    @group.command(
        name="remind", help="Rappelle à tous les participants que l'échange approche, après confirmation", usage="<jours>",
        extras={"params": "jours : combien de jours avant l'échange", "examples": ["{cmd} remind 13"], "permission": "Organisateur ; il faut un tirage"})
    async def remind(self, ctx, days: int):
        if not (draw := await self._latest(ctx)):
            return
        if days < 0:
            await ctx.send("❌ Le nombre de jours doit être positif.")
            return
        people = await asyncio.to_thread(self.store.people, draw.id)

        async def run() -> str:
            return summary(await self.send_message(draw, "rappel", remind_message(self.kind, days)))

        await self._confirm(ctx, f"Envoyer à {len(people)} personnes", run,
                            f"🔔 Rappel pour {format_names([p.name for p in people])} :", **remind_message(self.kind, days))

    @group.command(name="thanks", help="Remercie @everyone dans ce salon, après confirmation",
                   extras={"examples": ["{cmd} thanks"], "permission": "Organisateur ; le bot doit pouvoir mentionner @everyone"})
    async def thanks(self, ctx):
        if not await self._allowed(ctx):
            return

        async def run() -> str:
            await ctx.channel.send(**thanks_message(self.kind), allowed_mentions=discord.AllowedMentions(everyone=True))
            return "✅ Message posté."

        await self._confirm(ctx, "Poster avec @everyone", run, f"❤️ À poster dans {ctx.channel.mention} :",
                            unsure="vérifie que le bot peut écrire dans ce salon.", embed=thanks_message(self.kind)["embed"])

    @group.command(name="ask", help="Après l'échange, demande à qui ils ont offert à ceux dont le binôme manque",
                   extras={"examples": ["{cmd} ask"], "permission": "Organisateur ; il faut un tirage"})
    async def ask(self, ctx):
        if not (draw := await self._latest(ctx)):
            return
        people = await asyncio.to_thread(self.store.people, draw.id)
        unknown = [p for p in people if not p.known]
        if not unknown:
            await ctx.send("✅ Je connais déjà tous les binômes.")
            return

        async def run() -> str:
            return summary(await self.send_question(draw, ctx.prefix))

        await self._confirm(ctx, f"Envoyer à {len(unknown)} personnes", run, "❓ Voici la question :",
                            embed=ask_message(self.kind, draw, people, ctx.prefix, {})["embed"])

    @group.command(name="close", help="Clôture le tirage après l'échange : les organisateurs peuvent alors voir qui avait qui",
                   extras={"examples": ["{cmd} close"], "permission": "Organisateur"})
    async def close(self, ctx):
        if not (draw := await self._latest(ctx)):
            return
        if draw.status == "closed":
            await ctx.send("🔓 Ce tirage est déjà clôturé.")
            return

        async def run() -> str:
            await self.finish(draw, "closed")
            return f"🔓 **{draw.name}** est clôturé. En MP, `{ctx.prefix}{self.show_pairs.name}` montre qui avait qui."

        await self._confirm(ctx, "Clôturer", run, f"🎁 L'échange **{draw.name}** a eu lieu ? Clôturer rend les binômes visibles, sans retour possible.",
                            unsure="regarde les logs du bot.")

    @commands.command(name="echange-pairs", hidden=True, help="En MP, organisateurs : qui avait qui au dernier {title} clôturé")
    @commands.dm_only()
    async def show_pairs(self, ctx):
        if ctx.author.id not in ORGANIZER_IDS:
            await ctx.send(NOT_ORGANIZER)
            return
        # Depuis le panneau, le serveur est connu ; en MP, on prend le dernier tirage
        draw = await asyncio.to_thread(self.store.latest, self.kind.key, ctx.guild.id if ctx.guild else None)
        if draw is None:
            await ctx.send("🤷 Aucun tirage enregistré.")
            return
        if draw.status != "closed":
            await ctx.send(f"🔒 **{draw.name}** est encore en cours : je ne montre rien avant sa clôture.")
            return
        people = await asyncio.to_thread(self.store.people, draw.id)
        pairs = await asyncio.to_thread(self.store.pairs, draw.id)
        names = {p.id: discord.utils.escape_markdown(p.name) for p in people}
        lines = [f"🎁 **{names[g]}** a offert à **{names.get(r, 'quelqu’un')}**" for g, r in pairs.items()]
        if unknown := [p.name for p in people if not p.known]:
            lines.append(f"❓ Binôme inconnu : {format_names(unknown)}")
        await ctx.send(embed=discord.Embed(title=f"{self.kind.emoji} {draw.name}", description="\n".join(lines)[:4096], colour=self.kind.colour))

    async def _toggle(self, ctx, enabled: bool, text: str) -> None:
        if not self._is_admin(ctx):
            await ctx.send(NOT_ORGANIZER)
            return
        await asyncio.to_thread(self.store.set_enabled, self.kind.key, enabled)
        await ctx.send(text)

    @group.command(name="off", help="Désactive {title}", extras={"examples": ["{cmd} off"], "permission": "Organisateur"})
    async def off(self, ctx):
        await self._toggle(ctx, False, f"🔒 {self.kind.title} désactivé. `{ctx.prefix}{self.kind.key} on` pour l'activer.")

    @group.command(name="on", help="Active {title}", extras={"examples": ["{cmd} on"], "permission": "Organisateur"})
    async def on(self, ctx):
        await self._toggle(ctx, True, f"🔓 {self.kind.title} activé.")


class SecretSanta(ExchangeCog, description="🎅 Secret Santa"):
    kind = SANTA


class SecretAid(ExchangeCog, description="🌙 Secret Aid"):
    kind = AID


async def setup(bot):
    for cog in (SecretSanta, SecretAid):
        await bot.add_cog(cog(bot, bot.settings.shameless))
