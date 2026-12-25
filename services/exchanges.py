"""Échanges de cadeaux (Secret Santa, Secret Aid) : tirage, persistance et envoi des MP. Aucune dépendance au cog.

Confidentialité (voulue par l'organisateur, qui participe) : qui offre à qui reste en base, pour
éviter les mêmes binômes au tirage suivant, mais rien ne le montre tant que le tirage n'est pas
clôturé : ni commande, ni page /admin, ni log. Seul `ExchangeStore.pairs` lit les binômes ; il sert
à envoyer les MP, à exclure des binômes, et à montrer un tirage clôturé.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import aiohttp
import discord

from services.affiches import SIGNUP_INTRO, affiche, cadeau_aid, cadeau_santa
from services.shameless_health import PERMISSION_NAMES, POST
from services.sqlite_store import SqliteStore

MIN_PARTICIPANTS = 2
MAX_CHOICES = 25  # noms dans un menu Discord
MAX_NAMES = 40  # inscrits affichés dans le message : un cadre Discord s'arrête à 4096 caractères
SIGNUP_HOURS = 24
MAX_SIGNUP_HOURS = 168
MAX_DATES = 10
PLACES = ("En vocal", "IRL")
SIGNUP_TEXT = "Chacun offre un cadeau à une personne tirée au sort, et personne ne sait qui offre à qui."
# Pause entre deux MP : discord.py gère les 429, mais l'envoi en rafale de MP à des inconnus
# est ce qui fait flagger un bot par l'anti-spam de Discord.
SEND_DELAY_SECONDS = 1.0

BUDGET = "libre, même une chaussette."
DELIVERY = "en main propre ou par la poste."

_MESSAGE_URL = re.compile(
    r"^https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?$"
)


class ExchangeError(Exception):
    """Refus à montrer tel quel à l'organisateur."""


@dataclass(frozen=True)
class Kind:
    key: str  # en base, dans l'adresse de la page, et nom de la commande
    title: str
    emoji: str  # emoji d'inscription proposé
    colour: int
    poster: Callable[..., tuple[bytes, str]]
    thanks: str
    reveal: str  # la révélation, tant que la date n'est pas votée


SANTA = Kind("santa", "Secret Santa", "🎅", 0xD8484F, cadeau_santa,
             "Tout le monde a joué le jeu. On remet ça l'année prochaine, encore plus nombreux.",
             "à la fin de Noël")
AID = Kind("aid", "Secret Aid", "🌙", 0x1F9D6B, cadeau_aid,
           "Aïd moubarak ! Tout le monde a joué le jeu. On remet ça au prochain Aïd, encore plus nombreux.",
           "à la fin de l'Aïd")
KINDS = {kind.key: kind for kind in (SANTA, AID)}


@dataclass(frozen=True)
class Participant:
    id: int
    name: str


@dataclass(frozen=True)
class Draw:
    id: int
    kind: str
    guild_id: int
    name: str
    organizer_id: int | None  # None : lancé depuis la page /admin
    created_at: float
    status: str  # open, closed, cancelled
    budget: str
    delivery: str
    date: str
    place: str
    manual: bool  # tirage passé, saisi à la main


@dataclass(frozen=True)
class Signup:
    """Un message d'inscription posté par le bot."""

    id: int
    kind: str
    guild_id: int
    channel_id: int
    message_id: int | None  # None : pas encore posté
    name: str
    text: str
    created_at: float
    ends_at: float
    budget: str
    delivery: str
    date: str
    place: str
    closed: bool

    @property
    def open(self) -> bool:
        return not self.closed and time.time() < self.ends_at


@dataclass(frozen=True)
class Vote:
    """Le vote pour la date et le lieu de la révélation. Un bulletin : {user_id: (dates, lieux)}, en numéros."""

    id: int
    draw_id: int
    channel_id: int
    message_id: int | None
    dates: list[str]
    ends_at: float
    closed: bool

    @property
    def open(self) -> bool:
        return not self.closed and time.time() < self.ends_at


Ballot = tuple[list[int], list[int]]
Ballots = dict[int, Ballot]


@dataclass(frozen=True)
class Person(Participant):
    sent: bool  # a reçu le nom de la personne à qui offrir
    informed: bool  # a reçu les infos (budget, livraison, date)
    known: bool  # son binôme est en base
    declared: bool  # binôme saisi après coup, donc corrigeable


# La question envoyée depuis les tests de /admin : aucun tirage n'a ce numéro en base
TEST_DRAW_ID = 0
TEST_PEOPLE = [Person(i, name, False, False, False, False) for i, name in enumerate(("Ada", "Basile", "Chloé", "Hugo", "Noé"), 1)]


# =========================
# MESSAGES
# =========================

def _box(kind: Kind, title: str, text: str) -> dict[str, Any]:
    return {"embed": discord.Embed(title=title, description=text, colour=kind.colour)}


async def gift_message(kind: Kind, draw_name: str, recipient: str, username: str) -> dict[str, Any]:
    """Le pseudo change, le nom d'utilisateur identifie la personne. Le nom est aussi en toutes lettres : l'affiche peut manquer, ou abréger un pseudo décoré."""
    file = await affiche(kind.poster, recipient, alt=f"Tu offres un cadeau à {recipient}")
    text = (f"🎁 **{draw_name}** : tu offres un cadeau à **{discord.utils.escape_markdown(recipient)}** (`@{username}`).\n"
            "🤫 Garde le secret jusqu'à l'échange.")
    return {"content": text, **({"file": file} if file else {})}


def check_can_post(guild, channel) -> None:
    granted = channel.permissions_for(guild.me)
    if missing := [PERMISSION_NAMES[name] for name in POST if not getattr(granted, name)]:
        raise ExchangeError(f"Il manque au bot dans #{channel.name} : {', '.join(missing)}.")


def signup_view(kind: Kind, key: str, timeout: float | None = None) -> discord.ui.View:
    view = discord.ui.View(timeout=timeout)
    view.add_item(discord.ui.Button(label="Je participe", emoji=kind.emoji, style=discord.ButtonStyle.primary, custom_id=f"{key}:oui"))
    view.add_item(discord.ui.Button(label="Je me retire", emoji="❌", custom_id=f"{key}:non"))
    return view


def _listed(names: list[str]) -> str:
    if not names:
        return "👥 **Personne pour l'instant**"
    shown = ", ".join(discord.utils.escape_markdown(name) for name in names[:MAX_NAMES])
    more = f" … et {len(names) - MAX_NAMES} autres" if len(names) > MAX_NAMES else ""
    return f"👥 **{len(names)} participant{'s' if len(names) > 1 else ''}**\n{shown}{more}"


def signup_box(kind: Kind, signup: Signup, names: list[str], prefix: str) -> dict[str, Any]:
    """Le texte et les boutons, à jour. L'affiche ne change pas : on n'y touche pas en modifiant le message."""
    listed = _listed(names)
    if signup.open:
        text = (f"{signup.text}\n\n⏳ Les inscriptions ferment <t:{int(signup.ends_at)}:R>\n"
                f"ℹ️ Budget, date, lieu : tape `{prefix}{kind.key} infos`\n\n{listed}")
        return {**_box(kind, f"{kind.emoji} {signup.name} : qui participe ?", text), "view": signup_view(kind, f"inscription:{signup.id}")}
    return {**_box(kind, f"{kind.emoji} {signup.name} : inscriptions fermées", f"🎁 Le tirage arrive en MP.\n\n{listed}"), "view": None}


async def signup_message(kind: Kind, signup: Signup, prefix: str) -> dict[str, Any]:
    file = await affiche(kind.poster, kind.title, SIGNUP_INTRO, alt=f"Inscris-toi au {kind.title}")
    return {**signup_box(kind, signup, [], prefix), **({"file": file} if file else {})}


def signup_answer(kind: Kind, signup: Signup, joining: bool, changed: bool) -> str:
    if not signup.open:
        return "🔒 Les inscriptions sont fermées."
    if joining:
        return (f"{kind.emoji} C'est noté, tu participes au **{signup.name}**. Garde tes MP ouverts : le nom de la personne à qui offrir arrivera là."
                if changed else "👌 Tu participes déjà.")
    return "👋 Tu ne participes plus. Tu peux revenir tant que les inscriptions sont ouvertes." if changed else "👌 Tu ne participais pas."


def _count(choices: list[list[int]], total: int) -> list[int]:
    found = Counter(index for chosen in choices for index in chosen)
    return [found[index] for index in range(total)]


def vote_result(vote: Vote, ballots: Ballots) -> tuple[str | None, str | None]:
    """(date, lieu) en tête ; None pour ce que personne n'a choisi. À égalité, le premier proposé."""
    def first(labels, choices: list[list[int]]) -> str | None:
        counts = _count(choices, len(labels))
        return labels[counts.index(max(counts))] if any(counts) else None

    return first(vote.dates, [b[0] for b in ballots.values()]), first(PLACES, [b[1] for b in ballots.values()])


def vote_view(key: str, timeout: float | None = None) -> discord.ui.View:
    return discord.ui.View(timeout=timeout).add_item(
        discord.ui.Button(label="Voter", emoji="🗳️", style=discord.ButtonStyle.primary, custom_id=f"{key}:ouvrir"))


def ballot_message(vote: Vote, key: str, ballot: Ballot, voted: bool, timeout: float | None = None) -> dict[str, Any]:
    """Le bulletin privé. Les choix en cours sont ceux cochés dans le message : rien ne compte avant le bouton."""
    view = discord.ui.View(timeout=timeout)
    for name, placeholder, labels, chosen in (("dates", "📅 Les dates qui te vont", vote.dates, ballot[0]), ("lieux", "📍 En vocal ou IRL ?", PLACES, ballot[1])):
        view.add_item(discord.ui.Select(
            custom_id=f"{key}:{name}", placeholder=placeholder, min_values=0, max_values=len(labels),
            options=[discord.SelectOption(label=label, value=str(index), default=index in chosen) for index, label in enumerate(labels)]))
    view.add_item(discord.ui.Button(label="Modifier mon vote" if voted else "Voter", emoji="🗳️", style=discord.ButtonStyle.success,
                                    custom_id=f"{key}:voter", disabled=not all(ballot)))
    text = "Prends tout ce qui te va dans les deux menus, puis valide."
    return {"content": text + (" Ton vote actuel est déjà coché." if voted else ""), "view": view}


def read_ballot(message: discord.Message, menu: str = "", values: list[str] = ()) -> Ballot:
    """Les choix cochés dans un bulletin privé, une fois `menu` changé en `values`."""
    chosen = {"dates": [], "lieux": []}
    for select in (item for row in message.components for item in row.children if hasattr(item, "options")):
        chosen[select.custom_id.rpartition(":")[2]] = [int(option.value) for option in select.options if option.default]
    if menu in chosen:
        chosen[menu] = sorted(map(int, values))
    return chosen["dates"], chosen["lieux"]


def vote_box(kind: Kind, draw: Draw, vote: Vote, ballots: Ballots, total: int) -> dict[str, Any]:
    """Le vote à jour, décompte compris. L'affiche du message ne change pas."""
    if draw.status != "open":
        return {**_box(kind, f"{kind.emoji} {draw.name} : vote fermé", "Ce tirage est terminé."), "view": None}

    def lines(labels, choices) -> str:
        return "\n".join(f"**{count}** · {discord.utils.escape_markdown(label)}" for label, count in zip(labels, _count(choices, len(labels))))

    voters = sum(bool(dates or places) for dates, places in ballots.values())
    counts = (f"📅 **Quand**\n{lines(vote.dates, [b[0] for b in ballots.values()])}\n\n"
              f"📍 **Où**\n{lines(PLACES, [b[1] for b in ballots.values()])}\n\n🗳️ {voters} sur {total} ont voté")
    if vote.open:
        text = f"Plusieurs dates possibles, et vocal, IRL ou les deux. Ton vote se change jusqu'à la fermeture.\n⏳ Le vote ferme <t:{int(vote.ends_at)}:R>\n\n{counts}"
        return {**_box(kind, f"{kind.emoji} {draw.name} : on ouvre quand ?", text), "view": vote_view(f"reveal:{vote.id}")}
    result = vote_result(vote, ballots)
    text = f"🎙️ **Révélation** : {discord.utils.escape_markdown(', '.join(filter(None, result)))}" if any(result) else "Personne n'a voté : rien ne change."
    return {**_box(kind, f"{kind.emoji} {draw.name} : {'c’est décidé' if any(result) else 'vote fermé'}", f"{text}\n\n{counts}"), "view": None}


async def vote_message(kind: Kind, draw: Draw, vote: Vote, total: int) -> dict[str, Any]:
    file = await affiche(kind.poster, "les cadeaux ?", "On ouvre quand", alt="On ouvre quand les cadeaux ?")
    return {**vote_box(kind, draw, vote, {}, total), **({"file": file} if file else {})}


def vote_answer(vote: Vote, ballot: Ballot) -> str:
    chosen = [vote.dates[i] for i in ballot[0]] + [PLACES[i] for i in ballot[1]]
    return f"✅ A voté : {discord.utils.escape_markdown(', '.join(chosen))}.\nTu peux changer d'avis jusqu'à la fermeture, avec le même bouton."


def default_draw(kind: Kind, guild_id: int, name: str) -> Draw:
    """Les infos de départ, quand aucun tirage n'a encore eu lieu. Son numéro n'existe pas en base."""
    return Draw(TEST_DRAW_ID, kind.key, guild_id, name, None, 0, "open", BUDGET, DELIVERY, kind.reveal, "", False)


def info_message(kind: Kind, exchange: Draw | Signup, names: list[str], prefix: str, vote: Vote | None = None) -> dict[str, Any]:
    """Tout ce qu'on sait à ce moment-là, des inscriptions à la révélation."""
    if isinstance(exchange, Draw):
        state = "🎁 Le tirage est fait : le nom de la personne à qui offrir est dans tes MP."
    elif exchange.open:
        state = f"📝 Inscriptions ouvertes dans <#{exchange.channel_id}>, elles ferment <t:{int(exchange.ends_at)}:R>."
    else:
        state = "📝 Inscriptions fermées, le tirage arrive."
    lines = (("💰 **Budget**", exchange.budget), ("📦 **Livraison**", exchange.delivery), ("📅 **Date**", exchange.date), ("📍 **Lieu**", exchange.place))
    parts = [state, "\n".join(f"{label} : {value or 'pas encore décidé'}" for label, value in lines)]
    if vote and vote.open:
        parts.append(f"🗳️ Vote pour la date et le lieu en cours dans <#{vote.channel_id}>, fin <t:{int(vote.ends_at)}:R>.")
    message = _box(kind, f"{kind.emoji} {exchange.name} : les infos", "\n\n".join([*parts, _listed(names)]))
    message["embed"].set_footer(text=f"Pour les revoir : {prefix}{kind.key} infos")
    return message


def remind_message(kind: Kind, days: int) -> dict[str, Any]:
    when = {0: "aujourd'hui", 1: "demain"}.get(days, f"dans {days} jours")
    return _box(kind, f"🔔 L'échange, c'est {when}", "Pense à ton cadeau.")


def thanks_message(kind: Kind) -> dict[str, Any]:
    return {"content": "@everyone", **_box(kind, f"❤️ Merci à tous pour ce {kind.title}", kind.thanks)}


def ask_message(kind: Kind, draw: Draw, people: list[Person], prefix: str, pseudos: dict[int, str]) -> dict[str, Any]:
    """« À qui as-tu offert ? », avec un menu, ou des numéros au-delà de 25 participants."""
    text = f"{draw.name} : ta réponse évite de refaire les mêmes binômes la prochaine fois."
    if len(people) <= MAX_CHOICES:
        view = discord.ui.View(timeout=None).add_item(discord.ui.Select(
            custom_id=f"echange:{draw.id}", placeholder="Choisis un nom",
            options=[discord.SelectOption(label=p.name[:100], description=pseudos.get(p.id), value=str(p.id)) for p in people],
        ))
        return {**_box(kind, f"{kind.emoji} À qui as-tu offert ton cadeau ?", text), "view": view}
    text += f"\nRéponds ici avec `{prefix}{kind.key} <numéro>` :\n" + "\n".join(f"`{i}` {discord.utils.escape_markdown(p.name)}" for i, p in enumerate(people, 1))
    return _box(kind, f"{kind.emoji} À qui as-tu offert ton cadeau ?", text[:4096])


def cancelled_message(kind: Kind, draw: Draw) -> dict[str, Any]:
    return _box(kind, f"🚫 {draw.name} : tirage annulé",
                "Oublie le nom que tu as reçu. S'il y a un nouveau tirage, tu recevras un autre message.")


# =========================
# PARTICIPANTS
# =========================

def parse_message_url(url: str) -> tuple[int, int, int] | None:
    """(guild_id, channel_id, message_id) d'un lien de message Discord, sinon None."""
    match = _MESSAGE_URL.match(url.strip())
    return tuple(int(g) for g in match.groups()) if match else None


def _normalize_emoji(value: str) -> str:
    # ❤ et ❤️ ne diffèrent que par le sélecteur de variation U+FE0F
    return value.strip().replace("\ufe0f", "")


async def collect_participants(message, guild, emoji: str) -> tuple[list[Participant], int, bool]:
    """(participants, ignorés, emoji_trouvé) pour les réactions `emoji` du message.

    `reaction.users()` pagine seul (pages de 100) tant qu'on ne lui donne pas de limite.
    Exclut les bots et les doublons ; ignore (et compte) ceux qui ont quitté le serveur.
    """
    wanted = _normalize_emoji(emoji)
    reactions = [r for r in message.reactions if _normalize_emoji(str(r.emoji)) == wanted]
    if not reactions:
        return [], 0, False

    seen: dict[int, Participant] = {}
    skipped_ids: set[int] = set()
    for reaction in reactions:
        async for user in reaction.users():
            if user.bot or user.id in seen or user.id in skipped_ids:
                continue
            member = guild.get_member(user.id)
            if member is None:
                try:
                    member = await guild.fetch_member(user.id)
                except discord.NotFound:
                    member = None
            if member is None or member.bot:
                skipped_ids.add(user.id)
                continue
            seen[user.id] = Participant(user.id, member.name)
    return sorted(seen.values(), key=lambda p: p.name.casefold()), len(skipped_ids), True


async def read_signups(guild, message_url: str, emoji: str) -> tuple[list[Participant], int]:
    """Les inscrits d'un message du serveur, et combien l'ont quitté depuis."""
    parsed = parse_message_url(message_url)
    if parsed is None:
        raise ExchangeError("Lien invalide. Clic droit sur le message, puis « Copier le lien du message ».")
    guild_id, channel_id, message_id = parsed
    if guild_id != guild.id:
        raise ExchangeError("Ce message n'est pas sur ce serveur.")
    channel = guild.get_channel_or_thread(channel_id)
    if channel is None:
        raise ExchangeError("Salon introuvable ou invisible pour le bot.")
    permissions = channel.permissions_for(guild.me)
    wanted = (("Voir le salon", permissions.view_channel), ("Lire l'historique des messages", permissions.read_message_history))
    if missing := [label for label, ok in wanted if not ok]:
        raise ExchangeError(f"Il manque au bot dans ce salon : {', '.join(missing)}.")
    try:
        message = await channel.fetch_message(message_id)
        participants, skipped, found = await collect_participants(message, guild, emoji)
    except discord.NotFound:
        raise ExchangeError("Message introuvable.")
    except discord.Forbidden:
        raise ExchangeError("Discord refuse au bot l'accès à ce message.")
    except discord.HTTPException:
        raise ExchangeError("Discord répond mal, réessaie dans un instant.")
    if not found:
        raise ExchangeError(f"Aucune réaction {emoji} sur ce message.")
    return participants, skipped


# =========================
# TIRAGE
# =========================

def draw_pairs(ids: list[int], forbidden: set[tuple[int, int]] = frozenset(), rng=None) -> dict[int, int]:
    """donneur -> destinataire : personne ne se tire, et aucun binôme de `forbidden` ne revient.

    On mélange (CSPRNG) jusqu'à un tirage valable : tous restent alors également probables. Avec
    beaucoup de binômes interdits, ce hasard peut ne jamais tomber juste : on construit alors un
    tirage de proche en proche, ce qui dit aussi avec certitude quand il n'en existe aucun.
    """
    givers = list(dict.fromkeys(ids))
    if len(givers) < MIN_PARTICIPANTS:
        raise ExchangeError(f"Il faut au moins {MIN_PARTICIPANTS} participants.")
    rng = rng or secrets.SystemRandom()

    def allowed(giver: int, recipient: int) -> bool:
        return giver != recipient and (giver, recipient) not in forbidden

    recipients = list(givers)
    for _ in range(500):
        rng.shuffle(recipients)
        if all(map(allowed, givers, recipients)):
            return dict(zip(givers, recipients))

    giver_of: dict[int, int] = {}

    def place(giver: int, tried: set[int]) -> bool:
        for recipient in rng.sample(givers, len(givers)):
            if recipient in tried or not allowed(giver, recipient):
                continue
            tried.add(recipient)
            if recipient not in giver_of or place(giver_of[recipient], tried):
                giver_of[recipient] = giver
                return True
        return False

    if not all(place(giver, set()) for giver in rng.sample(givers, len(givers))):
        raise ExchangeError("Impossible d'éviter tous ces anciens binômes. Décoche un ancien tirage, ou ajoute des participants.")
    return {giver: recipient for recipient, giver in giver_of.items()}


# =========================
# PERSISTANCE
# =========================

_SIGNUP = "id, kind, guild_id, channel_id, message_id, name, text, created_at, ends_at, budget, delivery, date, place, closed"
_VOTE = "id, draw_id, channel_id, message_id, dates, ends_at, closed"
_DRAW = "id, kind, guild_id, name, organizer_id, created_at, status, budget, delivery, date, place, manual"


class ExchangeStore(SqliteStore):
    """Un seul tirage ouvert par (échange, serveur) : c'est le garde-fou anti-double tirage.

    L'ID Discord identifie une personne. Son nom d'utilisateur est demandé à `username` à chaque
    lecture ; celui en base ne sert que si Discord ne la connaît plus."""

    def __init__(self, db_path: str, username: Callable[[int], str | None] = lambda _user_id: None) -> None:
        self.username = username
        super().__init__(db_path)

    SCHEMA = (
        """
        CREATE TABLE IF NOT EXISTS exchange_draws (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            kind         TEXT NOT NULL,
            guild_id     INTEGER NOT NULL,
            name         TEXT NOT NULL,
            organizer_id INTEGER,
            created_at   REAL NOT NULL,
            status       TEXT NOT NULL,
            budget       TEXT NOT NULL,
            delivery     TEXT NOT NULL,
            date         TEXT NOT NULL,
            place        TEXT NOT NULL DEFAULT '',
            manual       INTEGER NOT NULL DEFAULT 0
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS exchange_one_open ON exchange_draws (kind, guild_id) WHERE status = 'open'",
        """
        CREATE TABLE IF NOT EXISTS exchange_participants (
            draw_id      INTEGER NOT NULL,
            user_id      INTEGER NOT NULL,
            name         TEXT NOT NULL,
            recipient_id INTEGER,  -- secret tant que le tirage est ouvert
            declared     INTEGER NOT NULL DEFAULT 0,
            sent_at      REAL,
            info_sent_at REAL,
            PRIMARY KEY (draw_id, user_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS exchange_signups (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            kind       TEXT NOT NULL,
            guild_id   INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER,
            name       TEXT NOT NULL,
            text       TEXT NOT NULL,
            created_at REAL NOT NULL,
            ends_at    REAL NOT NULL,
            budget     TEXT NOT NULL DEFAULT '',
            delivery   TEXT NOT NULL DEFAULT '',
            date       TEXT NOT NULL DEFAULT '',
            place      TEXT NOT NULL DEFAULT '',
            closed     INTEGER NOT NULL DEFAULT 0
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS exchange_one_signup ON exchange_signups (kind, guild_id) WHERE NOT closed",
        """
        CREATE TABLE IF NOT EXISTS exchange_signup_members (
            signup_id INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            name      TEXT NOT NULL,
            PRIMARY KEY (signup_id, user_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS exchange_votes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            draw_id    INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER,
            dates      TEXT NOT NULL,  -- liste JSON
            ends_at    REAL NOT NULL,
            closed     INTEGER NOT NULL DEFAULT 0
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS exchange_one_vote ON exchange_votes (draw_id) WHERE NOT closed",
        """
        CREATE TABLE IF NOT EXISTS exchange_ballots (
            vote_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            dates   TEXT NOT NULL DEFAULT '[]',  -- numéros choisis, liste JSON
            places  TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY (vote_id, user_id)
        )
        """,
        "CREATE TABLE IF NOT EXISTS exchange_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    )

    def create_schema(self) -> None:
        super().create_schema()
        try:  # le fichier contient les binômes : lecture réservée au bot
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for table in ("exchange_draws", "exchange_signups"):  # base d'une version sans ces colonnes
                    known = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    for column in ("budget", "delivery", "date", "place"):
                        if column not in known:
                            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
                if conn.execute("INSERT OR IGNORE INTO exchange_settings VALUES ('santa_imported', '1')").rowcount:
                    self._import_old_santa(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    @staticmethod
    def _import_old_santa(conn) -> None:
        """Reprend une fois les tables d'avant, laissées en place. Le bot y effaçait chaque binôme après
        l'envoi : seuls restent les MP en échec et ce que les participants ont déclaré."""
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'secret_santa_draws'").fetchone():
            return
        for table, columns in (  # absentes d'une base d'avant ces fonctions
            ("settings", "key, value"), ("infos", "guild_id, year, giver_id, sent_at"), ("reveals", "guild_id, year, giver_id, recipient_id"),
        ):
            conn.execute(f"CREATE TABLE IF NOT EXISTS secret_santa_{table} ({columns})")
        conn.execute("INSERT INTO exchange_settings SELECT 'enabled.santa', value FROM secret_santa_settings WHERE key = 'enabled'")
        draws = conn.execute("SELECT guild_id, year, organizer_id, created_at FROM secret_santa_draws ORDER BY year").fetchall()
        latest = {guild_id: year for guild_id, year, *_ in draws}
        for guild_id, year, organizer_id, created_at in draws:
            draw_id = conn.execute(
                "INSERT INTO exchange_draws (kind, guild_id, name, organizer_id, created_at, status, budget, delivery, date)"
                " VALUES ('santa', ?, ?, ?, ?, ?, ?, ?, ?)",
                (guild_id, f"Secret Santa {year}", organizer_id, created_at,
                 "open" if latest[guild_id] == year else "closed", BUDGET, DELIVERY,
                 "dimanche 20 décembre, en vocal. Pas grave si tu ne peux pas venir." if year == 2026 else ""),
            ).lastrowid
            conn.execute(
                "INSERT INTO exchange_participants (draw_id, user_id, name, recipient_id, declared, sent_at, info_sent_at)"
                " SELECT ?, a.giver_id, a.giver_name, COALESCE(a.recipient_id, r.recipient_id), a.recipient_id IS NULL, a.sent_at, i.sent_at"
                " FROM secret_santa_assignments a"
                " LEFT JOIN secret_santa_reveals r USING (guild_id, year, giver_id)"
                " LEFT JOIN secret_santa_infos i USING (guild_id, year, giver_id)"
                " WHERE a.guild_id = ? AND a.year = ?",
                (draw_id, guild_id, year),
            )

    def is_enabled(self, kind: str) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM exchange_settings WHERE key = ?", (f"enabled.{kind}",)).fetchone()
        return row[0] == "1" if row else kind == SANTA.key

    def set_enabled(self, kind: str, enabled: bool) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO exchange_settings VALUES (?, ?)", (f"enabled.{kind}", "1" if enabled else "0"))

    def create(
        self,
        kind: str,
        guild_id: int,
        name: str,
        participants: list[Participant],
        pairs: dict[int, int],
        *,
        organizer_id: int | None = None,
        budget: str = BUDGET,
        delivery: str = DELIVERY,
        date: str = "",
        place: str = "",
        manual: bool = False,
    ) -> int | None:
        """Enregistre le tirage en une transaction. None si un tirage est déjà ouvert : rien n'est alors écrit."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO exchange_draws (kind, guild_id, name, organizer_id, created_at, status, budget, delivery, date, place, manual)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (kind, guild_id, name, organizer_id, time.time(), "closed" if manual else "open", budget, delivery, date, place, manual),
                )
                if cur.rowcount != 1:
                    conn.execute("ROLLBACK")
                    return None
                conn.executemany(
                    "INSERT INTO exchange_participants (draw_id, user_id, name, recipient_id, declared) VALUES (?, ?, ?, ?, ?)",
                    [(cur.lastrowid, p.id, p.name, pairs.get(p.id), manual) for p in participants],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return cur.lastrowid

    def _draws(self, where: str, args: tuple) -> list[Draw]:
        with self._conn() as conn:
            rows = conn.execute(f"SELECT {_DRAW} FROM exchange_draws WHERE {where} ORDER BY created_at DESC, id DESC", args).fetchall()
        return [Draw(*row[:-1], bool(row[-1])) for row in rows]

    def draw(self, draw_id: int) -> Draw | None:
        return next(iter(self._draws("id = ?", (draw_id,))), None)

    def user_ids(self) -> set[int]:
        with self._conn() as conn:
            return {row[0] for row in conn.execute("SELECT user_id FROM exchange_participants UNION SELECT user_id FROM exchange_signup_members")}

    def rename(self, user_id: int, name: str) -> None:
        with self._conn() as conn:
            for table in ("exchange_participants", "exchange_signup_members"):
                conn.execute(f"UPDATE {table} SET name = ? WHERE user_id = ? AND name != ?", (name, user_id, name))

    def draws(self, guild_id: int | None = None, kind: str | None = None) -> list[Draw]:
        """Tous les tirages, ou ceux d'un serveur, le plus récent d'abord."""
        found = self._draws("? IS NULL OR guild_id = ?", (guild_id, guild_id))
        return [d for d in found if kind in (None, d.kind)]

    def latest(self, kind: str, guild_id: int | None = None) -> Draw | None:
        """Le tirage ouvert, sinon le dernier clôturé ; tous serveurs confondus sans `guild_id`."""
        found = self._draws("kind = ? AND status != 'cancelled' AND NOT manual AND (? IS NULL OR guild_id = ?)", (kind, guild_id, guild_id))
        return next((d for d in found if d.status == "open"), found[0] if found else None)

    def participation(self, kind: str, user_id: int) -> Draw | None:
        """Le dernier tirage auquel cette personne a participé."""
        return next(iter(self._draws(
            "kind = ? AND status != 'cancelled' AND NOT manual"
            " AND id IN (SELECT draw_id FROM exchange_participants WHERE user_id = ?)", (kind, user_id))), None)

    def people(self, draw_id: int) -> list[Person]:
        """Les participants, sans jamais dire à qui ils offrent."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT user_id, name, sent_at IS NOT NULL, info_sent_at IS NOT NULL, recipient_id IS NOT NULL, declared"
                " FROM exchange_participants WHERE draw_id = ? ORDER BY user_id", (draw_id,)).fetchall()
        return [Person(user_id, self.username(user_id) or name, *map(bool, flags)) for user_id, name, *flags in rows]

    def pairs(self, draw_id: int) -> dict[int, int]:
        """SECRET, {donneur: destinataire} : pour envoyer, exclure, ou montrer un tirage clôturé. Rien d'autre."""
        with self._conn() as conn:
            return dict(conn.execute(
                "SELECT user_id, recipient_id FROM exchange_participants WHERE draw_id = ? AND recipient_id IS NOT NULL", (draw_id,)))

    # --- Inscriptions ---

    def open_signup(self, kind: str, guild_id: int, channel_id: int, name: str, text: str, hours: float, *, budget: str = BUDGET,
                    delivery: str = DELIVERY, date: str = "", place: str = "") -> Signup | None:
        """None si des inscriptions sont déjà ouvertes."""
        now = time.time()
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO exchange_signups (kind, guild_id, channel_id, name, text, created_at, ends_at, budget, delivery, date, place)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (kind, guild_id, channel_id, name, text, now, now + hours * 3600, budget, delivery, date, place))
        return self.signup(cur.lastrowid) if cur.rowcount == 1 else None

    def _signups(self, where: str, args: tuple) -> list[Signup]:
        with self._conn() as conn:
            rows = conn.execute(f"SELECT {_SIGNUP} FROM exchange_signups WHERE {where} ORDER BY id DESC", args).fetchall()
        return [Signup(*row[:-1], bool(row[-1])) for row in rows]

    def signup(self, signup_id: int) -> Signup | None:
        return next(iter(self._signups("id = ?", (signup_id,))), None)

    def pending_signup(self, kind: str, guild_id: int) -> Signup | None:
        """Les dernières inscriptions, tant qu'elles n'ont pas servi à un tirage (un tirage annulé les rend)."""
        signup = next(iter(self._signups("kind = ? AND guild_id = ?", (kind, guild_id))), None)
        draw = self.latest(kind, guild_id)
        return None if signup and draw and draw.created_at > signup.created_at else signup

    def signed_up(self, kind: str, user_id: int) -> Signup | None:
        """Les inscriptions en attente où figure cette personne."""
        found = self._signups("kind = ? AND id IN (SELECT signup_id FROM exchange_signup_members WHERE user_id = ?)", (kind, user_id))
        return next((s for s in found if self.pending_signup(kind, s.guild_id) == s), None)

    def expired_signups(self, kind: str) -> list[Signup]:
        return self._signups("kind = ? AND NOT closed AND ends_at <= ?", (kind, time.time()))

    def set_signup_message(self, signup_id: int, message_id: int) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE exchange_signups SET message_id = ? WHERE id = ?", (message_id, signup_id))

    def delete_signup(self, signup_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM exchange_signups WHERE id = ?", (signup_id,))

    def close_signup(self, signup_id: int) -> bool:
        with self._conn() as conn:
            return conn.execute("UPDATE exchange_signups SET closed = 1 WHERE id = ? AND NOT closed", (signup_id,)).rowcount == 1

    def join(self, signup_id: int, user_id: int, name: str) -> bool:
        with self._conn() as conn:
            return conn.execute(
                "INSERT OR IGNORE INTO exchange_signup_members SELECT id, ?, ? FROM exchange_signups WHERE id = ? AND NOT closed AND ends_at > ?",
                (user_id, name, signup_id, time.time())).rowcount == 1

    def leave(self, signup_id: int, user_id: int) -> bool:
        with self._conn() as conn:
            return conn.execute(
                "DELETE FROM exchange_signup_members WHERE user_id = ? AND signup_id IN"
                " (SELECT id FROM exchange_signups WHERE id = ? AND NOT closed AND ends_at > ?)",
                (user_id, signup_id, time.time())).rowcount == 1

    def signup_people(self, signup_id: int) -> list[Participant]:
        with self._conn() as conn:
            rows = conn.execute("SELECT user_id, name FROM exchange_signup_members WHERE signup_id = ?", (signup_id,)).fetchall()
        return sorted((Participant(user_id, self.username(user_id) or name) for user_id, name in rows), key=lambda p: p.name.casefold())

    # --- Vote de la révélation ---

    def open_vote(self, draw_id: int, channel_id: int, dates: list[str], hours: float) -> Vote | None:
        """None si un vote est déjà ouvert pour ce tirage."""
        with self._conn() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO exchange_votes (draw_id, channel_id, dates, ends_at) VALUES (?, ?, ?, ?)",
                               (draw_id, channel_id, json.dumps(dates), time.time() + hours * 3600))
        return self.vote(cur.lastrowid) if cur.rowcount == 1 else None

    def _votes(self, where: str, args: tuple) -> list[Vote]:
        with self._conn() as conn:
            rows = conn.execute(f"SELECT {_VOTE} FROM exchange_votes WHERE {where} ORDER BY id DESC", args).fetchall()
        return [Vote(*row[:4], json.loads(row[4]), row[5], bool(row[6])) for row in rows]

    def vote(self, vote_id: int) -> Vote | None:
        return next(iter(self._votes("id = ?", (vote_id,))), None)

    def last_vote(self, draw_id: int) -> Vote | None:
        return next(iter(self._votes("draw_id = ?", (draw_id,))), None)

    def expired_votes(self, kind: str) -> list[Vote]:
        return self._votes("NOT closed AND ends_at <= ? AND draw_id IN (SELECT id FROM exchange_draws WHERE kind = ?)", (time.time(), kind))

    def set_vote_message(self, vote_id: int, message_id: int) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE exchange_votes SET message_id = ? WHERE id = ?", (message_id, vote_id))

    def delete_vote(self, vote_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM exchange_votes WHERE id = ?", (vote_id,))

    def cast(self, vote_id: int, user_id: int, dates: list[int], places: list[int]) -> bool:
        """Remplace le bulletin précédent. False si le vote est fermé."""
        with self._conn() as conn:
            return conn.execute(
                "INSERT OR REPLACE INTO exchange_ballots SELECT id, ?, ?, ? FROM exchange_votes WHERE id = ? AND NOT closed AND ends_at > ?",
                (user_id, json.dumps(dates), json.dumps(places), vote_id, time.time())).rowcount == 1

    def ballots(self, vote_id: int) -> Ballots:
        with self._conn() as conn:
            rows = conn.execute("SELECT user_id, dates, places FROM exchange_ballots WHERE vote_id = ?", (vote_id,)).fetchall()
        return {user_id: (json.loads(dates), json.loads(places)) for user_id, dates, places in rows}

    def close_vote(self, vote_id: int) -> bool:
        with self._conn() as conn:
            return conn.execute("UPDATE exchange_votes SET closed = 1 WHERE id = ? AND NOT closed", (vote_id,)).rowcount == 1

    def _mark(self, column: str, draw_id: int, user_id: int) -> None:
        with self._conn() as conn:
            conn.execute(f"UPDATE exchange_participants SET {column} = ? WHERE draw_id = ? AND user_id = ?", (time.time(), draw_id, user_id))

    def mark_sent(self, draw_id: int, user_id: int) -> None:
        self._mark("sent_at", draw_id, user_id)

    def mark_informed(self, draw_id: int, user_id: int) -> None:
        self._mark("info_sent_at", draw_id, user_id)

    def set_infos(self, draw_id: int, name: str, budget: str, delivery: str, date: str, place: str) -> None:
        """Des infos qui changent sont à renvoyer : plus personne n'est noté comme les ayant reçues."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE exchange_participants SET info_sent_at = NULL WHERE draw_id = ? AND EXISTS"
                         " (SELECT 1 FROM exchange_draws WHERE id = ? AND (budget, delivery, date, place) != (?, ?, ?, ?))",
                         (draw_id, draw_id, budget, delivery, date, place))
            conn.execute("UPDATE exchange_draws SET name = ?, budget = ?, delivery = ?, date = ?, place = ? WHERE id = ?",
                         (name, budget, delivery, date, place, draw_id))
            conn.execute("COMMIT")

    def set_signup_infos(self, signup_id: int, name: str, budget: str, delivery: str, date: str, place: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE exchange_signups SET name = ?, budget = ?, delivery = ?, date = ?, place = ? WHERE id = ?",
                         (name, budget, delivery, date, place, signup_id))

    def finish(self, draw_id: int, status: str) -> bool:
        """Clôture ou annule un tirage ouvert. Annuler efface les binômes : ils n'ont pas eu lieu."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            done = conn.execute("UPDATE exchange_draws SET status = ? WHERE id = ? AND status = 'open'", (status, draw_id)).rowcount == 1
            if done and status == "cancelled":
                conn.execute("UPDATE exchange_participants SET recipient_id = NULL WHERE draw_id = ?", (draw_id,))
            conn.execute("COMMIT")
        return done

    def declare(self, draw_id: int, giver_id: int, recipient_id: int) -> bool:
        """« J'ai offert à X ». False si le bot connaît déjà le binôme tiré."""
        with self._conn() as conn:
            return conn.execute(
                "UPDATE exchange_participants SET recipient_id = ?, declared = 1"
                " WHERE draw_id = ? AND user_id = ? AND (recipient_id IS NULL OR declared)",
                (recipient_id, draw_id, giver_id)).rowcount == 1

    def set_pairs(self, draw_id: int, pairs: dict[int, int | None]) -> None:
        """Binômes saisis à la main sur un tirage clôturé."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "UPDATE exchange_participants SET recipient_id = ?, declared = 1 WHERE draw_id = ? AND user_id = ? AND recipient_id IS NOT ?",
                [(recipient, draw_id, giver, recipient) for giver, recipient in pairs.items()])
            conn.execute("COMMIT")

    def delete_manual(self, draw_id: int) -> bool:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            done = conn.execute("DELETE FROM exchange_draws WHERE id = ? AND manual", (draw_id,)).rowcount == 1
            if done:
                conn.execute("DELETE FROM exchange_participants WHERE draw_id = ?", (draw_id,))
            conn.execute("COMMIT")
        return done


def check_pairs(people: list[Person], pairs: dict[int, int | None]) -> None:
    """Refuse une saisie impossible : un inconnu, soi-même, ou deux personnes qui offrent à la même."""
    names = {p.id: p.name for p in people}
    seen: dict[int, int] = {}
    for giver, recipient in pairs.items():
        if giver not in names or (recipient is not None and recipient not in names):
            raise ExchangeError("Cette personne ne participait pas à ce tirage.")
        if recipient is None:
            continue
        if giver == recipient:
            raise ExchangeError(f"{names[giver]} ne peut pas s'offrir un cadeau.")
        if recipient in seen:
            raise ExchangeError(f"{names[seen[recipient]]} et {names[giver]} ne peuvent pas offrir tous les deux à {names[recipient]}.")
        seen[recipient] = giver


# =========================
# ENVOI DES MP
# =========================

class FailureReason(Enum):
    DMS_CLOSED = "MP fermés"
    NOT_FOUND = "compte introuvable"
    DISCORD_ERROR = "erreur Discord"


@dataclass(frozen=True)
class DeliveryReport:
    sent: int
    failed: list[tuple[int, str, FailureReason]]  # (id, nom, raison) : jamais le destinataire

    @property
    def total(self) -> int:
        return self.sent + len(self.failed)


async def send_dm(user, message: dict[str, Any]) -> FailureReason | None:
    """None si Discord a accepté le MP, sinon la raison de l'échec."""
    try:
        await user.send(**message)
    except discord.Forbidden:
        return FailureReason.DMS_CLOSED
    except (discord.HTTPException, aiohttp.ClientError, OSError):
        return FailureReason.DISCORD_ERROR
    return None


async def deliver(
    people: list[Person],
    resolve_user: Callable[[int], Awaitable],
    build: Callable[[Person], Awaitable[dict[str, Any]]],
    mark: Callable[[int], None] | None = None,
    progress: Callable[[DeliveryReport], None] = lambda _report: None,
) -> DeliveryReport:
    """Un MP par personne ; `mark` note chacun dès que Discord l'accepte, pour ne jamais le renvoyer."""
    report = DeliveryReport(0, [])
    for index, person in enumerate(people):
        if index:
            await asyncio.sleep(SEND_DELAY_SECONDS)
        try:
            reason = await send_dm(await resolve_user(person.id), await build(person))
        except discord.NotFound:
            reason = FailureReason.NOT_FOUND
        except (discord.HTTPException, aiohttp.ClientError, OSError):
            reason = FailureReason.DISCORD_ERROR
        if reason is None and mark:
            await asyncio.to_thread(mark, person.id)
        report = DeliveryReport(report.sent + (reason is None), report.failed + ([(person.id, person.name, reason)] if reason else []))
        progress(report)
    return report
