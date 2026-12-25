"""Secret Santa et Secret Aid : tirage, exclusions, MP en échec, clôture, confidentialité, reprise de
l'ancienne base, commandes et help. Aucun appel Discord réel : tout passe par des fakes."""
import logging
import random
import sqlite3
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace

import discord
import pytest
from discord.ext import commands

import services.exchanges as exchanges
from services.exchanges import (
    AID,
    SANTA,
    ExchangeError,
    ExchangeStore,
    Participant,
    check_pairs,
    collect_participants,
    draw_pairs,
    parse_message_url,
)

GUILD_ID = 1000
ORGANIZER_ID = 1
YEAR = 2026


@pytest.fixture(autouse=True)
def fast_sending(monkeypatch):
    async def no_poster(_draw, *_words, alt):
        return SimpleNamespace(description=alt)

    monkeypatch.setattr(exchanges, "SEND_DELAY_SECONDS", 0)
    monkeypatch.setattr(exchanges, "affiche", no_poster)  # dessinées pour de vrai dans test_affiches.py


# =========================
# FAKES
# =========================

def http_error(cls):
    return cls(SimpleNamespace(status=403 if cls is discord.Forbidden else 500, reason="x"), "boom")


def text_of(content, embed) -> str:
    return "\n".join(filter(None, [content, *((embed.title, embed.description) if embed else ())]))


@dataclass(eq=False)
class FakeUser:
    id: int
    name: str = ""
    bot: bool = False
    dms: list = field(default_factory=list)
    views: list = field(default_factory=list)
    failure: type | None = None

    def __post_init__(self):
        self.name = self.name or f"user{self.id}"

    @property
    def display_name(self):
        return self.name

    @property
    def mention(self):
        return f"<@{self.id}>"

    async def send(self, content=None, *, embed=None, file=None, view=None):
        if self.failure:
            raise http_error(self.failure)
        self.dms.append(text_of(content, embed))
        self.views.append(view)


class FakeReaction:
    def __init__(self, emoji, users):
        self.emoji = emoji
        self._users = users

    async def users(self):
        for user in self._users:
            yield user


class FakeGuild:
    def __init__(self, members, left=()):
        self.id = GUILD_ID
        self.me = SimpleNamespace()
        self.members = {m.id: m for m in members}
        self.left = set(left)
        self.channel = None

    def get_member(self, user_id):
        return self.members.get(user_id)

    async def fetch_member(self, user_id):
        if user_id in self.members:
            return self.members[user_id]
        raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "unknown member")

    def get_channel_or_thread(self, channel_id):
        return self.channel if self.channel and self.channel.id == channel_id else None


class FakeChannel:
    id = 2000
    mention = "<#2000>"

    def __init__(self, message, can_read=True):
        self.message = message
        self.can_read = can_read

    def permissions_for(self, _me):
        return SimpleNamespace(view_channel=self.can_read, read_message_history=self.can_read)

    async def fetch_message(self, message_id):
        return self.message


class FakeInteraction:
    """Clic sur un bouton : enregistre ce que l'utilisateur verrait."""

    def __init__(self, guild, user):
        self.guild = guild
        self.user = user
        self.outputs: list[tuple[str, bool]] = []  # (texte, éphémère)
        outer = self

        class Response:
            async def send_message(self, content=None, *, ephemeral=False, **kw):
                outer.outputs.append((content, ephemeral))

            async def defer(self):
                pass

            async def edit_message(self, *, content=None, embed=None, view=None):
                outer.outputs.append((text_of(content, embed), True))

        self.response = Response()

    async def edit_original_response(self, *, content=None, embed=None, view=None):
        self.view = view
        self.outputs.append((text_of(content, embed), True))

    @property
    def texts(self):
        return [text for text, _ in self.outputs]


class FakeAuthor:
    """ctx.author : ses MP vont dans ctx.outputs (pas dans user.dms, réservé aux MP de tirage)."""

    def __init__(self, ctx, user, authorized):
        self._ctx = ctx
        self._user = user
        self.id = user.id if authorized else 9999  # 9999 : hors de la liste des organisateurs

    def __getattr__(self, name):
        return getattr(self._user, name)

    async def send(self, content=None, view=None, embed=None, **kw):
        if self._ctx.dm_closed:
            raise http_error(discord.Forbidden)
        self._ctx.record("dm", text_of(content, embed), view)


class FakePostChannel:
    mention = "<#3000>"

    def __init__(self):
        self.posts = []

    async def send(self, content=None, embed=None, **kw):
        self.posts.append(text_of(content, embed))


class FakeCtx:
    """Contexte d'une commande à préfixe : outputs = [(\"channel\"|\"dm\", texte)]."""

    prefix = "$$"

    def __init__(self, guild, user, authorized=True, dm_closed=False):
        self.guild = guild
        self.dm_closed = dm_closed
        self.outputs: list[tuple[str, str]] = []
        self.views: list = []
        self.author = FakeAuthor(self, user, authorized)
        self.channel = FakePostChannel()

    def record(self, where, content, view=None):
        self.outputs.append((where, content))
        if view is not None:
            self.views.append(view)

    async def send(self, content=None, embed=None, **kw):
        self.record("channel", text_of(content, embed))

    def texts_in(self, where):
        return [text for w, text in self.outputs if w == where]

    @property
    def texts(self):
        return [text for _, text in self.outputs]


def make_users(n):
    return [FakeUser(ORGANIZER_ID + i, name=f"Pseudo{i}") for i in range(n)]


@pytest.fixture
async def bot(bot_settings, monkeypatch):
    instance = commands.Bot(command_prefix="$$", intents=discord.Intents.none())
    instance.settings = bot_settings
    await instance.load_extension("cogs.exchanges")
    # Le module est rechargé à chaque test (décharger l'extension le retire de sys.modules) :
    # on patche celui que le cog utilise réellement.
    cog_module = sys.modules["cogs.exchanges"]
    monkeypatch.setattr(cog_module, "ORGANIZER_IDS", frozenset(range(1, 500)))
    monkeypatch.setattr(cog_module, "datetime", SimpleNamespace(now=lambda: SimpleNamespace(year=YEAR)))
    await instance.load_extension("commands.help")
    instance.users_by_id = {}

    async def fetch_user(user_id):
        return instance.users_by_id[user_id]

    instance.fetch_user = fetch_user
    yield instance
    await instance.close()


@pytest.fixture
def cog(bot):
    return bot.get_cog("SecretSanta")


@pytest.fixture
def aid(bot):
    cog = bot.get_cog("SecretAid")
    cog.store.set_enabled("aid", True)
    return cog


def latest(cog):
    return cog.store.latest(cog.kind.key, GUILD_ID)


def waiting(cog):
    return [p.id for p in cog.store.people(latest(cog).id) if not p.sent]


async def close(cog):
    await cog.finish(latest(cog), "closed")


def setup_server(bot, users, *, emoji="🎅", extra_reactors=(), can_read=True):
    """Serveur avec un message d'inscription ; renvoie (guild, url)."""
    guild = FakeGuild(users)
    reaction = FakeReaction(emoji, list(users) + list(extra_reactors))
    guild.channel = FakeChannel(SimpleNamespace(reactions=[reaction]), can_read=can_read)
    bot.users_by_id.update({u.id: u for u in users})
    return guild, f"https://discord.com/channels/{GUILD_ID}/2000/3000"


async def prepare_draw(cog, bot, users, **kw):
    """Joue `$$santa draw` et renvoie (ctx, vue de confirmation)."""
    guild, url = setup_server(bot, users, **kw)
    ctx = FakeCtx(guild, users[0])
    await cog.draw.callback(cog, ctx, url, "🎅")
    return ctx, (ctx.views[0] if ctx.views else None)


async def full_draw(cog, bot, users, **kw):
    """Tirage confirmé ; renvoie l'interaction du clic (ce que voit l'organisateur à la fin)."""
    ctx, view = await prepare_draw(cog, bot, users, **kw)
    interaction = FakeInteraction(ctx.guild, users[0])
    await view.confirm.callback(interaction)
    return interaction


def received(users):
    """{donneur: nom du destinataire} d'après les MP reçus (lecture dans le test uniquement)."""
    return {u.id: dm.split("(`@")[-1].split("`)")[0] for u in users for dm in u.dms if "tu offres un cadeau à" in dm}


# =========================
# ALGORITHME
# =========================

def test_ten_participants_give_ten_unique_assignments():
    ids = list(range(1, 11))

    result = draw_pairs(ids)

    assert set(result) == set(ids)
    assert sorted(result.values()) == ids  # chacun reçoit exactement un cadeau


def test_nobody_draws_themselves_over_many_draws():
    for _ in range(500):
        for n in (2, 3, 5, 10):
            result = draw_pairs(list(range(n)))
            assert all(giver != receiver for giver, receiver in result.items())


def test_two_participants_swap():
    assert draw_pairs([5, 9]) == {5: 9, 9: 5}


def test_a_draw_needs_two_distinct_participants():
    for ids in ([1], [1, 1]):
        with pytest.raises(ExchangeError):
            draw_pairs(ids)


def test_all_draws_are_reachable():
    # 4 participants : 9 tirages possibles (6 boucles, 3 doubles échanges), tous doivent sortir
    seen = {tuple(sorted(draw_pairs([0, 1, 2, 3]).items())) for _ in range(1000)}
    assert len(seen) == 9


def test_forbidden_pairs_never_come_back_even_when_one_draw_is_left():
    ids = list(range(8))
    # tout est interdit sauf « chacun offre au suivant » : le hasard seul ne le trouverait presque jamais
    forbidden = {(g, r) for g in ids for r in ids if r != (g + 1) % 8}
    assert draw_pairs(ids, forbidden) == {g: (g + 1) % 8 for g in ids}

    for seed in range(200):
        rng = random.Random(seed)
        old = {pair for _ in range(3) for pair in draw_pairs(ids, rng=rng).items()}
        new = draw_pairs(ids, old, rng)
        assert sorted(new.values()) == ids and not old & set(new.items()) and all(g != r for g, r in new.items())


def test_an_impossible_draw_is_refused_with_a_way_out():
    with pytest.raises(ExchangeError, match="Décoche"):
        draw_pairs([1, 2, 3], {(1, 2), (1, 3)})


# =========================
# PARTICIPANTS
# =========================

def test_message_url_parsing():
    assert parse_message_url("https://discord.com/channels/1/2/3") == (1, 2, 3)
    assert parse_message_url(" https://ptb.discord.com/channels/1/2/3 ") == (1, 2, 3)
    assert parse_message_url("https://evil.example/channels/1/2/3") is None
    assert parse_message_url("n'importe quoi") is None


async def test_bots_and_duplicates_are_excluded():
    humans = make_users(3)
    bot_user = FakeUser(99, bot=True)
    guild = FakeGuild(humans + [bot_user])
    reaction = FakeReaction("🎅", [humans[0], bot_user, humans[1], humans[0], humans[2], humans[1]])
    message = SimpleNamespace(reactions=[reaction, FakeReaction("🎄", [FakeUser(50)])])

    participants, skipped, found = await collect_participants(message, guild, "🎅")

    assert found
    assert sorted(p.id for p in participants) == [u.id for u in humans]
    assert skipped == 0


async def test_all_reactors_are_read_beyond_one_page():
    users = [FakeUser(i, name=f"u{i}") for i in range(1, 251)]
    guild = FakeGuild(users)
    message = SimpleNamespace(reactions=[FakeReaction("🎅", users)])

    participants, _, _ = await collect_participants(message, guild, "🎅")

    assert len(participants) == 250


async def test_members_who_left_are_skipped_and_counted():
    present, gone = make_users(2)
    guild = FakeGuild([present])
    message = SimpleNamespace(reactions=[FakeReaction("🎅", [present, gone])])

    participants, skipped, _ = await collect_participants(message, guild, "🎅")

    assert [p.id for p in participants] == [present.id]
    assert skipped == 1


async def test_emoji_variation_selector_and_missing_emoji():
    users = make_users(2)
    guild = FakeGuild(users)
    message = SimpleNamespace(reactions=[FakeReaction("❤️", users)])

    assert (await collect_participants(message, guild, "❤"))[2] is True
    assert (await collect_participants(message, guild, "🎅"))[2] is False


# =========================
# $$santa draw : workflow et confirmation
# =========================

async def test_draw_command_lists_participants_privately_and_does_not_draw(cog, bot):
    users = make_users(4)

    ctx, view = await prepare_draw(cog, bot, users, extra_reactors=[FakeUser(99, bot=True)])

    (listing,) = ctx.texts_in("dm")  # la liste part en MP à l'organisateur
    assert "4 participants" in listing and all(u.name in listing for u in users)
    assert not any(u.name in text for u in users for text in ctx.texts_in("channel"))  # pas dans le salon
    assert view is not None
    assert all(not u.dms for u in users)  # aucun MP de tirage avant confirmation
    assert latest(cog) is None


async def test_draw_needs_two_participants(cog, bot):
    ctx, view = await prepare_draw(cog, bot, make_users(1))

    assert view is None and "au moins 2" in ctx.texts[-1]


async def test_draw_with_closed_dms_explains_and_draws_nothing(cog, bot):
    users = make_users(3)
    guild, url = setup_server(bot, users)
    ctx = FakeCtx(guild, users[0], dm_closed=True)

    await cog.draw.callback(cog, ctx, url, "🎅")

    assert "Ouvre tes MP" in ctx.texts[-1] and not ctx.views
    assert latest(cog) is None


async def test_cancel_sends_nothing(cog, bot):
    users = make_users(3)
    ctx, view = await prepare_draw(cog, bot, users)

    await view.cancel.callback(FakeInteraction(ctx.guild, users[0]))

    assert all(not u.dms for u in users)
    assert latest(cog) is None


async def test_confirmation_is_reserved_to_the_organizer(cog, bot):
    users = make_users(3)
    _, view = await prepare_draw(cog, bot, users)

    assert await view.interaction_check(FakeInteraction(FakeGuild([]), FakeUser(777))) is False
    assert await view.interaction_check(FakeInteraction(FakeGuild([]), users[0])) is True


async def test_draw_requires_permission_and_bot_access(cog, bot):
    users = make_users(3)
    guild, url = setup_server(bot, users, can_read=False)

    denied = FakeCtx(guild, users[0], authorized=False)
    await cog.draw.callback(cog, denied, url, "🎅")
    no_access = FakeCtx(guild, users[0])
    await cog.draw.callback(cog, no_access, url, "🎅")

    assert "pas autorisé" in denied.texts[-1]
    assert "Lire l'historique" in no_access.texts[-1]
    assert not no_access.views


async def test_draw_rejects_bad_or_foreign_links(cog, bot):
    users = make_users(3)
    guild, _ = setup_server(bot, users)
    bad = FakeCtx(guild, users[0])
    foreign = FakeCtx(guild, users[0])

    await cog.draw.callback(cog, bad, "pas un lien", "🎅")
    await cog.draw.callback(cog, foreign, "https://discord.com/channels/999/2000/3000", "🎅")

    assert "Lien invalide" in bad.texts[-1]
    assert "pas sur ce serveur" in foreign.texts[-1]


async def test_confirmed_draw_sends_every_dm_with_the_right_format(cog, bot):
    users = make_users(10)

    interaction = await full_draw(cog, bot, users)

    gifts = received(users)
    assert len(gifts) == 10
    assert sorted(gifts.values()) == sorted(u.name for u in users)  # un cadeau reçu chacun
    assert all(gifts[u.id] != u.name for u in users)  # personne ne se tire
    assert all(f"Secret Santa {YEAR}" in u.dms[0] and "Garde le secret" in u.dms[0] for u in users)
    assert "10 MP reçus sur 10" in interaction.texts[-1]


async def test_double_execution_is_refused(cog, bot):
    users = make_users(4)
    first = await full_draw(cog, bot, users)
    dms_after_first = [len(u.dms) for u in users]
    assignments_after_first = received(users)

    second_ctx, second_view = await prepare_draw(cog, bot, users)

    assert second_view is None and "encore en cours" in second_ctx.texts[-1]
    # Même en contournant la vérification amont (deux confirmations simultanées) :
    with pytest.raises(ExchangeError, match="déjà en cours"):
        await cog.create_draw(GUILD_ID, "Encore", [Participant(u.id, u.name) for u in users], [])
    assert [len(u.dms) for u in users] == dms_after_first
    assert received(users) == assignments_after_first
    assert "4 MP reçus sur 4" in first.texts[-1]


async def test_double_click_on_confirm_draws_once(cog, bot):
    users = make_users(3)
    ctx, view = await prepare_draw(cog, bot, users)
    interaction = FakeInteraction(ctx.guild, users[0])

    await view.confirm.callback(interaction)
    await view.confirm.callback(interaction)

    assert [len(u.dms) for u in users] == [1, 1, 1]


# =========================
# ÉCHEC DE MP ET RETRY
# =========================

async def test_failed_dm_keeps_assignments_and_never_redraws(cog, bot):
    users = make_users(5)
    users[2].failure = discord.Forbidden

    interaction = await full_draw(cog, bot, users)

    result = interaction.texts[-1]
    assert "4 MP reçus sur 5" in result and users[2].name in result and "MP fermés" in result
    assert "$$santa retry" in result  # le préfixe du bot, pas un slash
    assert len(received(users)) == 4
    assert waiting(cog) == [users[2].id]


async def test_retry_resends_only_failed_dms_without_new_draw(cog, bot):
    users = make_users(5)
    users[2].failure = discord.Forbidden
    await full_draw(cog, bot, users)
    secret = f"Pseudo{cog.store.pairs(latest(cog).id)[users[2].id] - ORGANIZER_ID}"
    before = {u.id: list(u.dms) for u in users}
    users[2].failure = None  # l'utilisateur a rouvert ses MP

    retry = FakeCtx(FakeGuild(users), users[0])
    await cog.retry.callback(cog, retry)

    assert "1 MP reçus sur 1" in retry.texts_in("dm")[-1]
    assert users[2].dms and f"(`@{secret}`)" in users[2].dms[0]  # l'attribution d'origine
    assert all(u.dms == before[u.id] for u in users if u is not users[2])  # personne d'autre re-contacté
    assert waiting(cog) == []

    again = FakeCtx(FakeGuild(users), users[0])
    await cog.retry.callback(cog, again)
    assert "déjà reçu" in again.texts[-1] and len(users[2].dms) == 1


async def test_retry_is_reserved_to_the_organizer(cog, bot):
    users = make_users(3)
    users[1].failure = discord.HTTPException
    await full_draw(cog, bot, users)
    users[1].failure = None

    other = FakeCtx(FakeGuild(users), users[2])  # admin, mais pas l'organisateur
    await cog.retry.callback(cog, other)
    no_perm = FakeCtx(FakeGuild(users), users[0], authorized=False)
    await cog.retry.callback(cog, no_perm)

    assert "organisateur" in other.texts[-1]
    assert "pas autorisé" in no_perm.texts[-1]
    assert not users[1].dms


async def test_an_unknown_account_does_not_block_the_others(cog, bot):
    users = make_users(3)
    bot.users_by_id.update({u.id: u for u in users})
    fetch = bot.fetch_user

    async def fetch_user(user_id):
        if user_id == users[0].id:
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")
        return await fetch(user_id)

    bot.fetch_user = fetch_user
    draw = await cog.create_draw(GUILD_ID, "Test", [Participant(u.id, u.name) for u in users], [])
    report = await cog.send_gifts(draw)

    assert report.sent == 2 and [f[0] for f in report.failed] == [users[0].id]
    assert cog.reports[GUILD_ID]["failed"] == [{"name": users[0].name, "reason": "compte introuvable"}]


# =========================
# CONFIDENTIALITÉ
# =========================

async def test_pairs_are_kept_but_never_shown_before_the_draw_is_closed(cog, bot, caplog):
    users = make_users(10)
    users[4].failure = discord.Forbidden
    caplog.set_level(logging.DEBUG)

    draw = await full_draw(cog, bot, users)
    ctxs = []
    for command, args in ((cog.status, ()), (cog.group, ()), (cog.ask, ()), (cog.retry, ())):
        ctxs.append(FakeCtx(FakeGuild(users), users[0]))
        await command.callback(cog, ctxs[-1], *args)
    hidden = FakeCtx(None, users[0])
    await cog.show_pairs.callback(cog, hidden)

    pairs = cog.store.pairs(latest(cog).id)
    assert len(pairs) == 10  # en base, pour les tirages suivants
    assert "je ne montre rien" in hidden.texts[-1] and not any(u.name in hidden.texts[-1] for u in users)
    infos = FakeCtx(FakeGuild(users), users[0])
    await cog.infos.callback(cog, infos)
    assert ", ".join(u.name for u in users) in infos.texts_in("dm")[0]  # la liste, dans un ordre qui ne dit rien
    # Seul le nom de la personne aux MP fermés est cité, jamais celui à qui elle offre
    everything = "\n".join([*draw.texts, *(text for ctx in ctxs for text in ctx.texts), caplog.text])
    assert not any(u.name in everything for u in users if u is not users[4])

    await close(cog)
    shown = FakeCtx(None, users[0])
    await cog.show_pairs.callback(cog, shown)
    assert all(f"**{u.name}** a offert à **Pseudo{pairs[u.id] - ORGANIZER_ID}**" in shown.texts[-1] for u in users)


async def test_a_cancelled_draw_forgets_its_pairs_and_warns_who_had_a_name(cog, bot):
    users = make_users(4)
    users[3].failure = discord.Forbidden
    await full_draw(cog, bot, users)
    draw = latest(cog)

    await cog.finish(draw, "cancelled")
    await cog.send_cancelled(draw)

    assert cog.store.pairs(draw.id) == {} and latest(cog) is None
    assert ["tirage annulé" in "".join(u.dms) for u in users] == [True, True, True, False]
    users[3].failure = None
    await full_draw(cog, bot, users)  # un nouveau tirage est possible tout de suite
    assert latest(cog).name == f"Secret Santa {YEAR}"


# =========================
# SECRET AID, ET LES TIRAGES SUIVANTS
# =========================

async def test_the_next_draw_avoids_the_last_pairs_and_gets_its_own_name(cog, bot):
    users = make_users(3)  # 2 tirages possibles seulement : éviter le premier impose l'autre
    for _ in range(5):
        await full_draw(cog, bot, users)
        await close(cog)

    first, second, *_ = (cog.store.pairs(d.id) for d in reversed(cog.store.draws(GUILD_ID, "santa")))
    assert not set(first.items()) & set(second.items())
    assert [d.name for d in cog.store.draws(GUILD_ID)][-3:] == [f"Secret Santa {YEAR} n°3", f"Secret Santa {YEAR} n°2", f"Secret Santa {YEAR}"]


async def test_secret_aid_has_its_own_commands_texts_and_draws(cog, aid, bot):
    users = make_users(4)
    await full_draw(cog, bot, users)
    guild, url = setup_server(bot, users, emoji="🌙")
    ctx = FakeCtx(guild, users[0])

    await aid.draw.callback(aid, ctx, url, "🌙")
    await ctx.views[0].confirm.callback(FakeInteraction(guild, users[0]))

    assert all(f"**Secret Aid {YEAR}**" in u.dms[-1] and "Garde le secret" in u.dms[-1] for u in users)
    assert latest(aid).kind == "aid" and latest(cog).kind == "santa"  # les deux ouverts en même temps
    help_text = "\n".join(f"{c.help} {c.extras}" for c in aid.walk_commands())
    assert "aid draw" in help_text and "santa" not in help_text.lower() and "{cmd}" not in help_text
    assert "santa draw" in str(cog.draw.extras)


def test_secret_aid_starts_disabled_and_the_switches_are_separate(shameless_db_path):
    store = ExchangeStore(str(shameless_db_path))
    assert store.is_enabled("santa") and not store.is_enabled("aid")
    store.set_enabled("santa", False)
    store.set_enabled("aid", True)

    restarted = ExchangeStore(str(shameless_db_path))
    assert not restarted.is_enabled("santa") and restarted.is_enabled("aid")


async def test_status_without_draw_and_with_progress(cog, bot):
    users = make_users(3)
    before = FakeCtx(FakeGuild(users), users[0])
    await cog.status.callback(cog, before)
    await full_draw(cog, bot, users)
    after = FakeCtx(FakeGuild(users), users[0])
    await cog.status.callback(cog, after)

    assert "Aucun tirage" in before.texts[-1]
    assert "3 tirages reçus sur 3" in after.texts_in("dm")[-1]
    assert not any("3 tirages" in text for text in after.texts_in("channel"))  # le salon ne reçoit qu'un accusé


async def test_status_requires_permission(cog):
    ctx = FakeCtx(FakeGuild([]), FakeUser(1), authorized=False)

    await cog.status.callback(cog, ctx)

    assert "pas autorisé" in ctx.texts[-1] and not ctx.texts_in("dm")


# =========================
# $$santa test
# =========================

async def test_test_command_sends_the_test_dm_and_changes_no_state(cog):
    target = FakeUser(42, name="Cible")
    ctx = FakeCtx(FakeGuild([target]), FakeUser(1))

    await cog.test.callback(cog, ctx, target)

    assert len(target.dms) == 1 and "Aucun tirage" in target.dms[0]
    assert "a reçu" in ctx.texts[-1] and latest(cog) is None


async def test_test_command_defaults_to_the_caller(cog):
    ctx = FakeCtx(FakeGuild([]), FakeUser(1, name="Moi"))

    await cog.test.callback(cog, ctx, None)

    assert "Aucun tirage" in ctx.texts_in("dm")[0]  # envoyé à celui qui a lancé la commande


@pytest.mark.parametrize("failure, expected", [(discord.Forbidden, "MP fermés"), (discord.HTTPException, "erreur Discord")])
async def test_test_command_reports_explicit_dm_error(cog, failure, expected):
    target = FakeUser(42, failure=failure)
    ctx = FakeCtx(FakeGuild([target]), FakeUser(1))

    await cog.test.callback(cog, ctx, target)

    assert "❌" in ctx.texts[-1] and expected in ctx.texts[-1]


async def test_test_command_is_restricted(cog):
    target = FakeUser(42)
    ctx = FakeCtx(FakeGuild([target]), FakeUser(1), authorized=False)

    await cog.test.callback(cog, ctx, target)

    assert not target.dms and "pas autorisé" in ctx.texts[-1]


# =========================
# $$santa send-infos et on / off
# =========================

def infos_received(users):
    return {u.id: [dm for dm in u.dms if "Budget" in dm] for u in users}


async def run_info(cog, users, user=None, confirm=True):
    ctx = FakeCtx(FakeGuild(users), user or users[0])
    await cog.share_infos.callback(cog, ctx)
    if confirm and ctx.views:
        await ctx.views[0].confirm.callback(FakeInteraction(ctx.guild, users[0]))
    return ctx


async def test_info_previews_then_sends_to_every_participant_once(cog, bot):
    users = make_users(5)
    await full_draw(cog, bot, users)

    preview = await run_info(cog, users, confirm=False)

    (text,) = preview.texts_in("dm")  # l'aperçu part en MP à l'organisateur
    assert "Budget** : libre" in text and "en main propre ou par la poste" in text
    assert "Date** : à la fin de Noël" in text and "Lieu** : pas encore décidé" in text and "**5 participants**" in text
    assert not any(infos_received(users).values())  # rien n'est parti avant confirmation

    await run_info(cog, users)

    assert all(len(v) == 1 for v in infos_received(users).values())
    again = await run_info(cog, users)
    assert "déjà reçu" in again.texts[-1]
    assert all(len(v) == 1 for v in infos_received(users).values())  # jamais deux fois


async def test_info_retry_only_contacts_participants_who_failed(cog, bot):
    users = make_users(4)
    await full_draw(cog, bot, users)
    users[2].failure = discord.Forbidden
    await run_info(cog, users)
    users[2].failure = None
    first = {u.id: len(v) for u, v in zip(users, infos_received(users).values())}

    await run_info(cog, users)

    after = infos_received(users)
    assert [len(after[u.id]) for u in users] == [1, 1, 1, 1]
    assert first[users[2].id] == 0 and first[users[0].id] == 1


async def test_info_never_reveals_or_changes_assignments(cog, bot):
    users = make_users(4)
    await full_draw(cog, bot, users)
    gifts = received(users)

    await run_info(cog, users)

    assert received(users) == gifts
    assert all("tu offres un cadeau" not in dm for u in users for dm in infos_received(users)[u.id])
    assert waiting(cog) == []


async def test_info_needs_a_draw_and_authorization(cog, bot):
    users = make_users(3)
    no_draw = await run_info(cog, users)
    await full_draw(cog, bot, users)
    second_admin = await run_info(cog, users, user=users[1])  # autre ID autorisé : ok
    denied = FakeCtx(FakeGuild(users), users[0], authorized=False)
    await cog.share_infos.callback(cog, denied)

    assert "Aucun tirage" in no_draw.texts[-1]
    assert second_admin.views
    assert "pas autorisé" in denied.texts[-1]


async def test_off_blocks_every_command_and_on_restores_them(cog, bot):
    users = make_users(3)
    await full_draw(cog, bot, users)
    off = FakeCtx(FakeGuild(users), users[0])
    await cog.off.callback(cog, off)

    blocked = []
    for command, args in ((cog.test, (None,)), (cog.status, ()), (cog.retry, ())):
        ctx = FakeCtx(FakeGuild(users), users[0])
        await command.callback(cog, ctx, *args)
        blocked.append(ctx)
    draw_ctx = FakeCtx(*(setup_server(bot, users)[0], users[0]))
    await cog.draw.callback(cog, draw_ctx, "https://discord.com/channels/1000/2000/3000", "🎅")
    info_ctx = FakeCtx(FakeGuild(users), users[0])
    await cog.share_infos.callback(cog, info_ctx)

    assert "désactivé" in off.texts[-1]
    assert all("désactivé" in ctx.texts[-1] for ctx in [*blocked, draw_ctx, info_ctx])
    assert not any(ctx.views or ctx.texts_in("dm") for ctx in [*blocked, draw_ctx, info_ctx])

    on = FakeCtx(FakeGuild(users), users[0])
    await cog.on.callback(cog, on)
    status = FakeCtx(FakeGuild(users), users[0])
    await cog.status.callback(cog, status)

    assert "activé" in on.texts[-1] and "3 tirages" in status.texts_in("dm")[-1]


async def test_off_and_on_are_restricted(cog):
    for command in (cog.off, cog.on):
        ctx = FakeCtx(FakeGuild([]), FakeUser(1), authorized=False)
        await command.callback(cog, ctx)
        assert "pas autorisé" in ctx.texts[-1]
    assert cog.store.is_enabled("santa")


# =========================
# ENREGISTREMENT ET help
# =========================

def test_commands_registered_on_the_bot_prefix_group(bot):
    group = bot.get_command("santa")

    assert {c.name for c in group.commands} == {"signup", "signup-close", "test", "draw", "status", "retry", "infos", "send-infos", "vote", "vote-close", "remind", "thanks", "ask", "close", "on", "off"}
    assert not bot.tree.get_commands()  # plus aucune slash command
    assert list(bot.get_command("santa draw").clean_params) == ["message_url", "emoji"]
    assert list(bot.get_command("santa test").clean_params) == ["user"]


class FakeHelpCtx:
    def __init__(self, bot, user_id=ORGANIZER_ID, guild=True):
        self.bot = bot
        self.command = None
        self.author = SimpleNamespace(id=user_id)
        self.guild = SimpleNamespace(id=GUILD_ID) if guild else None
        self.sent = []

    async def send(self, content=None, embed=None):
        self.sent.append(text_of(content, embed))


async def test_names_follow_discord_and_survive_a_departure(cog, bot, monkeypatch):
    people = [Participant(i, f"vieux{i}") for i in (1, 2, 3)]
    draw_id = cog.store.create(SANTA.key, GUILD_ID, "Santa", people, {1: 2, 2: 3, 3: 1})
    known = {1: SimpleNamespace(name="nouveau1")}

    async def fetch_user(user_id):
        if user_id == 3:
            raise http_error(discord.NotFound)
        return SimpleNamespace(name=f"nouveau{user_id}")

    monkeypatch.setattr(bot, "get_user", known.get)
    monkeypatch.setattr(bot, "fetch_user", fetch_user)
    names = lambda: {p.id: p.name for p in cog.store.people(draw_id)}
    assert names() == {1: "nouveau1", 2: "vieux2", 3: "vieux3"}
    await cog.on_ready()
    known.clear()
    assert names() == {1: "nouveau1", 2: "nouveau2", 3: "vieux3"}  # gardé en base, sauf compte supprimé


async def test_help_lists_secret_santa_and_details_it(bot):
    helper = bot.get_cog("Help")

    overview = FakeHelpCtx(bot)
    await helper.help_command.callback(helper, overview)
    detail = FakeHelpCtx(bot)
    await helper.help_command.callback(helper, detail, "santa")

    assert "santa" in "\n".join(overview.sent)
    text = "\n".join(detail.sent)
    for expected in ("santa test", "santa draw [lien_du_message] [emoji]", "santa signup [heures]", "santa status",
                     "santa retry", "💡 `$$santa draw", "🔑", "✏️"):
        assert expected in text
    assert all(len(chunk) <= 2000 for chunk in overview.sent + detail.sent)


async def test_help_overview_hides_what_the_user_cannot_run(bot):
    helper = bot.get_cog("Help")
    stranger, in_dm = FakeHelpCtx(bot, user_id=9999), FakeHelpCtx(bot, user_id=9999, guild=False)

    await helper.help_command.callback(helper, stranger)
    await helper.help_command.callback(helper, in_dm)

    assert "$$santa" not in stranger.sent[0] and "$$help" in stranger.sent[0]
    assert "$$santa`" in in_dm.sent[0] and "santa-pairs" not in in_dm.sent[0]


async def test_only_help_exists_not_helps(bot):
    assert bot.get_command("help") and bot.get_command("helps") is None


async def test_help_detail_of_a_subcommand_and_unknown_command(bot):
    helper = bot.get_cog("Help")
    sub, unknown = FakeHelpCtx(bot), FakeHelpCtx(bot)

    await helper.help_command.callback(helper, sub, "santa", "retry")
    await helper.help_command.callback(helper, unknown, "nimportequoi")

    assert "L'organisateur de ce tirage" in sub.sent[0]
    assert "`$$nimportequoi` n'existe pas" in unknown.sent[0]


# =========================
# PERSISTANCE ET REPRISE DE L'ANCIENNE BASE
# =========================

PEOPLE = [Participant(i, f"p{i}") for i in range(1, 5)]
RING = {1: 2, 2: 3, 3: 4, 4: 1}


def test_state_survives_restart_and_only_one_draw_stays_open(shameless_db_path):
    first = ExchangeStore(str(shameless_db_path))
    draw_id = first.create("santa", GUILD_ID, "A", PEOPLE, RING, organizer_id=1)

    restarted = ExchangeStore(str(shameless_db_path))

    assert restarted.pairs(draw_id) == RING
    assert restarted.create("santa", GUILD_ID, "B", PEOPLE, RING) is None  # rien d'écrit
    assert restarted.create("aid", GUILD_ID, "C", PEOPLE, RING) and restarted.create("santa", 2000, "D", PEOPLE, RING)
    assert restarted.latest("santa", GUILD_ID).organizer_id == 1
    assert (shameless_db_path.stat().st_mode & 0o077) == 0


def test_the_old_santa_tables_are_imported_once_with_what_is_left_of_the_pairs(shameless_db_path):
    with sqlite3.connect(shameless_db_path) as conn:
        conn.executescript("""
            CREATE TABLE secret_santa_draws (guild_id, year, organizer_id, created_at);
            CREATE TABLE secret_santa_assignments (guild_id, year, giver_id, giver_name, recipient_id, recipient_name, sent_at);
            CREATE TABLE secret_santa_reveals (guild_id, year, giver_id, recipient_id, answered_at);
            CREATE TABLE secret_santa_settings (key, value);
            INSERT INTO secret_santa_settings VALUES ('enabled', '0');
            INSERT INTO secret_santa_draws VALUES (1000, 2025, 1, 5), (1000, 2026, 1, 9);
            INSERT INTO secret_santa_assignments VALUES (1000, 2025, 1, 'p1', NULL, NULL, 6), (1000, 2026, 1, 'p1', NULL, NULL, 10),
                (1000, 2026, 2, 'p2', 1, 'p1', NULL), (1000, 2026, 3, 'p3', NULL, NULL, 10);
            INSERT INTO secret_santa_reveals VALUES (1000, 2026, 1, 3, 20);
        """)

    for _ in range(2):  # le second démarrage n'importe rien de plus
        store = ExchangeStore(str(shameless_db_path))

    new, old = store.draws(GUILD_ID)
    assert (new.name, new.status, old.name, old.status) == ("Secret Santa 2026", "open", "Secret Santa 2025", "closed")
    assert "20 décembre" in new.date and not store.is_enabled("santa")
    assert store.pairs(new.id) == {1: 3, 2: 1}  # déclaré par p1, MP de p2 en échec, p3 perdu
    assert [(p.sent, p.known, p.declared) for p in store.people(new.id)] == [(True, True, True), (False, True, False), (True, False, True)]


def test_hand_typed_pairs_must_be_possible(shameless_db_path):
    store = ExchangeStore(str(shameless_db_path))
    people = store.people(store.create("santa", GUILD_ID, "Avant", PEOPLE, {}, manual=True))

    check_pairs(people, {1: 2, 2: 1, 3: None})
    for pairs, reason in (({1: 1}, "s'offrir"), ({1: 2, 3: 2}, "tous les deux à p2"), ({1: 77}, "ne participait pas"), ({77: 1}, "ne participait pas")):
        with pytest.raises(ExchangeError, match=reason):
            check_pairs(people, pairs)


def test_organizers_file_lists_only_valid_discord_ids():
    from cogs.exchanges import load_organizer_ids

    ids = load_organizer_ids()

    assert ids and all(isinstance(i, int) and i > 10**16 for i in ids)


# =========================
# RAPPEL
# =========================

async def test_remind_previews_participants_then_sends_only_after_confirmation(cog, bot):
    users = make_users(3)
    await full_draw(cog, bot, users)
    gifts = received(users)
    ctx = FakeCtx(FakeGuild(users), users[0])

    await cog.remind.callback(cog, ctx, 13)

    (preview,) = ctx.texts_in("dm")
    assert all(u.name in preview for u in users) and "dans 13 jours" in preview
    assert all(not any("dans 13 jours" in dm for dm in u.dms) for u in users)  # rien avant confirmation

    await ctx.views[0].confirm.callback(FakeInteraction(ctx.guild, users[0]))

    assert all("L'échange, c'est dans 13 jours" in u.dms[-1] for u in users)
    assert received(users) == gifts  # aucune attribution touchée


async def test_remind_without_draw_or_authorization_sends_nothing(cog, bot):
    users = make_users(2)
    no_draw = FakeCtx(FakeGuild(users), users[0])
    await cog.remind.callback(cog, no_draw, 13)
    denied = FakeCtx(FakeGuild(users), users[1], authorized=False)
    await cog.remind.callback(cog, denied, 13)

    assert "Aucun tirage" in no_draw.texts[-1]
    assert "pas autorisé" in denied.texts[-1]
    assert not users[0].dms and not users[1].dms


async def test_thanks_posts_everyone_only_after_an_organizer_confirms(cog, bot):
    users = make_users(2)
    ctx = FakeCtx(FakeGuild(users), users[0])
    await cog.thanks.callback(cog, ctx)
    assert not ctx.channel.posts

    await ctx.views[0].confirm.callback(FakeInteraction(ctx.guild, users[0]))
    denied = FakeCtx(FakeGuild(users), users[1], authorized=False)
    await cog.thanks.callback(cog, denied)

    (text,) = ctx.channel.posts
    assert text.startswith("@everyone") and "Merci à tous" in text
    assert "pas autorisé" in denied.texts[-1] and not denied.views


# =========================
# PANNEAU
# =========================

def labels(view):
    return [button.label for button in view.children]


async def open_panel(cog, users, user=None, **kw):
    ctx = FakeCtx(FakeGuild(users), user or users[0], **kw)
    await cog.group.callback(cog, ctx)
    return ctx


async def click(ctx, view, label):
    interaction = FakeInteraction(ctx.guild, ctx.author)
    await next(b for b in view.children if b.label == label).callback(interaction)
    return interaction


async def test_panel_only_offers_what_makes_sense_now(cog, bot):
    users = make_users(3)
    before = await open_panel(cog, users)
    users[1].failure = discord.Forbidden
    await full_draw(cog, bot, users)
    organizer = await open_panel(cog, users)
    other = await open_panel(cog, users, user=users[2])

    assert labels(before.views[0]) == ["Inscriptions", "Tirage", "Tester les MP", "Désactiver"]
    assert "Tirage" not in labels(organizer.views[0]) and "Relancer les échecs" in labels(organizer.views[0])
    assert "2 tirages reçus sur 3" in organizer.texts_in("dm")[0] and users[1].name in organizer.texts_in("dm")[0]
    assert "Relancer les échecs" not in labels(other.views[0])


async def test_panel_is_private_and_reserved_to_organizers(cog, bot):
    users = make_users(2)
    ctx = await open_panel(cog, users)
    denied = await open_panel(cog, users, authorized=False)

    assert ctx.texts_in("channel") == ["📬 Réponse envoyée en MP."]
    assert "pas autorisé" in denied.texts[-1] and not denied.views


async def test_panel_button_runs_the_command_in_dm_and_refreshes(cog, bot):
    users = make_users(3)
    users[1].failure = discord.Forbidden
    await full_draw(cog, bot, users)
    users[1].failure = None
    ctx = await open_panel(cog, users)

    interaction = await click(ctx, ctx.views[0], "Relancer les échecs")

    assert "1 MP reçus sur 1" in ctx.texts_in("dm")[-1] and len(users[1].dms) == 1
    assert len(ctx.texts_in("channel")) == 1  # rien de plus dans le salon que l'accusé d'ouverture
    assert "3 tirages reçus sur 3" in interaction.texts[-1] and "Relancer les échecs" not in labels(interaction.view)


async def test_panel_toggles_off_then_on(cog, bot):
    ctx = await open_panel(cog, make_users(2))

    off = await click(ctx, ctx.views[0], "Désactiver")
    assert labels(off.view) == ["Activer"] and not cog.store.is_enabled("santa")

    await click(ctx, off.view, "Activer")
    assert cog.store.is_enabled("santa")


async def test_draw_modal_leads_to_the_usual_confirmation(cog, bot):
    users = make_users(3)
    guild, url = setup_server(bot, users)
    ctx = FakeCtx(guild, users[0])
    await cog.group.callback(cog, ctx)
    modal = sys.modules["cogs.exchanges"].DrawModal(ctx.views[0])
    modal.url._value, modal.emoji._value = url, "🎅"

    await modal.on_submit(FakeInteraction(guild, users[0]))

    assert "3 participants" in ctx.texts_in("dm")[-1] and latest(cog) is None


async def test_answer_in_a_channel_is_refused(cog, bot):
    users = make_users(2)
    with pytest.raises(commands.PrivateMessageOnly):
        await cog.group.callback(cog, FakeCtx(FakeGuild(users), users[0]), 1)


# =========================
# APRÈS L'ÉCHANGE : QUI AVAIT QUI
# =========================

async def imported_draw(cog, users):
    """Un tirage d'avant : tout le monde a reçu son MP, mais le bot n'a gardé aucun binôme."""
    cog.bot.users_by_id.update({u.id: u for u in users})
    draw_id = cog.store.create("santa", GUILD_ID, "Secret Santa 2026", [Participant(u.id, u.name) for u in users], {})
    for user in users:
        cog.store.mark_sent(draw_id, user.id)
    return cog.store.draw(draw_id)


async def test_the_question_is_answered_by_menu_or_number_and_can_be_corrected(cog, aid, bot):
    users = make_users(3)
    draw = await imported_draw(cog, users)
    ctx = FakeCtx(FakeGuild(users), users[0])
    await cog.ask.callback(cog, ctx)
    await ctx.views[0].confirm.callback(FakeInteraction(ctx.guild, users[0]))

    assert "À qui as-tu offert" in users[1].dms[-1]
    (select,) = users[1].views[-1].children
    assert [o.label for o in select.options] == ["Pseudo0", "Pseudo1", "Pseudo2"]

    async def choose(giver, value):
        click = FakeInteraction(None, giver)
        click.data = {"custom_id": select.custom_id, "values": [value]}
        for listener in (cog, aid):  # les deux cogs entendent le clic, un seul répond
            await listener.on_interaction(click)
        (text,) = click.texts
        return text

    assert "Pseudo2" in await choose(users[1], "3")
    assert "Pseudo0" in await choose(users[1], "1")  # corrigé
    assert "c'est toi" in await choose(users[2], "3")
    assert "ne participais pas" in await choose(FakeUser(77), "1")
    for giver, number, expected in ((users[0], 2, "Pseudo1"), (users[2], 9, "invalide")):
        answer = FakeCtx(None, giver)
        await cog.group.callback(cog, answer, number)
        assert expected in answer.texts[-1]

    assert cog.store.pairs(draw.id) == {1: 2, 2: 1}


async def test_nobody_can_overwrite_a_pair_the_bot_drew(cog, bot):
    users = make_users(3)
    await full_draw(cog, bot, users)
    before = cog.store.pairs(latest(cog).id)

    answer = FakeCtx(None, users[0])
    await cog.group.callback(cog, answer, 2)

    assert "je le sais déjà" in answer.texts[-1] and cog.store.pairs(latest(cog).id) == before


async def test_answer_from_non_participant(cog, bot):
    stranger = FakeCtx(None, FakeUser(77))
    await cog.group.callback(cog, stranger, 1)
    assert "aucun Secret Santa" in stranger.texts[-1]


async def test_a_custom_message_only_reaches_the_chosen_people(cog, bot):
    users = make_users(3)
    await full_draw(cog, bot, users)

    await cog.send_message(latest(cog), "message", {"content": "Rendez-vous à 20 h"}, {users[1].id})

    assert [u.dms[-1] == "Rendez-vous à 20 h" for u in users] == [False, True, False]


# =========================
# INSCRIPTIONS
# =========================

class SignupChannel:
    """Salon où le bot poste ; `message` est le texte affiché, `buttons` ceux qui restent."""

    id, name, mention = 3000, "annonces", "<#3000>"

    def __init__(self, denied=(), failure=None):
        self.denied, self.failure = denied, failure
        self.embed = self.view = None

    def permissions_for(self, _me):
        return SimpleNamespace(**{name: name not in self.denied for name in ("view_channel", "send_messages", "embed_links", "attach_files")})

    async def send(self, content=None, *, embed, view, file=None):
        if self.failure:
            raise self.failure
        self.embed, self.view = embed, view
        return SimpleNamespace(id=4000)

    def get_partial_message(self, message_id):
        assert message_id == 4000
        return SimpleNamespace(edit=self.edit)

    async def edit(self, *, embed, view):
        self.embed, self.view = embed, view

    @property
    def message(self):
        return f"{self.embed.title}\n{self.embed.description}"


@pytest.fixture
def board(bot, monkeypatch):
    channel = SignupChannel()
    monkeypatch.setattr(bot, "get_channel", lambda channel_id: channel if channel_id == channel.id else None)
    return channel


async def press(bot, channel, user, label=None, custom_id=None, values=()):
    """Clic sur un bouton : les deux cogs l'entendent. Renvoie les réponses privées."""
    answers = []

    async def defer():
        pass

    async def reply(text, ephemeral):
        assert ephemeral
        answers.append(text)

    custom_id = custom_id or next(b.custom_id for b in channel.view.children if b.label == label)
    interaction = SimpleNamespace(user=user, data={"custom_id": custom_id, "values": list(values)}, response=SimpleNamespace(defer=defer),
                                  edit_original_response=channel.edit, followup=SimpleNamespace(send=reply))
    for cog in ("SecretSanta", "SecretAid"):
        await bot.get_cog(cog).on_interaction(interaction)
    return answers


async def test_people_join_and_leave_then_the_message_closes_by_itself(aid, bot, board, monkeypatch):
    users = make_users(4)
    guild = FakeGuild(users)
    await aid.open_signup(guild, board, "Secret Aid 2027", 24)
    join = board.view.children[0].custom_id

    for user in users:
        (answer,) = await press(bot, board, user, "Je participe")  # un seul des deux cogs répond
        assert "C'est noté" in answer
    assert "déjà" in (await press(bot, board, users[0], "Je participe"))[0]
    assert "ne participes plus" in (await press(bot, board, users[3], "Je me retire"))[0]
    assert "ne participais pas" in (await press(bot, board, users[3], "Je me retire"))[0]
    assert "**3 participants**" in board.message and "Pseudo3" not in board.message

    await aid.close_expired()
    assert board.view is not None  # pas encore l'heure
    later = aid.store.pending_signup("aid", GUILD_ID).ends_at + 1
    monkeypatch.setattr(exchanges.time, "time", lambda: later)
    assert "fermées" in (await press(bot, board, users[3], None, join))[0]  # l'heure est passée, la boucle pas encore
    await aid.close_expired()

    assert "inscriptions fermées" in board.message and "Pseudo2" in board.message and board.view is None
    signup = aid.store.pending_signup("aid", GUILD_ID)
    assert signup.closed and [p.id for p in aid.store.signup_people(signup.id)] == [1, 2, 3]


async def test_signups_feed_the_draw_command_once(aid, cog, bot, board):
    users = make_users(4)
    guild, _url = setup_server(bot, users)
    ctx = FakeCtx(guild, users[0])
    ctx.channel = board

    await aid.draw.callback(aid, ctx)
    assert "aid signup" in ctx.texts[-1]  # rien à tirer
    await aid.signup.callback(aid, ctx, 48)
    for user in users:
        await press(bot, board, user, "Je participe")
    await aid.draw.callback(aid, ctx)
    assert "encore ouvertes" in ctx.texts[-1] and not ctx.views
    with pytest.raises(ExchangeError, match="encore ouvertes"):  # la page /admin passe par là
        await aid.create_draw(GUILD_ID, "x", [Participant(u.id, u.name) for u in users], [])
    await aid.signup_close.callback(aid, ctx)
    del guild.members[4]  # inscrit, puis parti du serveur

    await aid.draw.callback(aid, ctx)
    assert "3 participants" in ctx.texts_in("dm")[-1] and "1 partis du serveur" in ctx.texts_in("dm")[-1]
    await ctx.views[-1].confirm.callback(FakeInteraction(guild, users[0]))

    assert len(received(users)) == 3
    await aid.finish(latest(aid), "closed")
    assert aid.store.pending_signup("aid", GUILD_ID) is None  # ces inscriptions ont servi


async def test_a_cancelled_draw_gives_the_signups_back(cog, bot, board):
    users = make_users(3)
    await cog.open_signup(FakeGuild(users), board, "S", 1)
    for user in users:
        await press(bot, board, user, "Je participe")
    await cog.close_signup(cog.store.pending_signup("santa", GUILD_ID))
    draw = await cog.create_draw(GUILD_ID, "S", cog.store.signup_people(1), [])
    assert cog.store.pending_signup("santa", GUILD_ID) is None

    await cog.finish(draw, "cancelled")

    assert len(cog.store.signup_people(cog.store.pending_signup("santa", GUILD_ID).id)) == 3


async def test_signups_that_cannot_be_posted_leave_nothing(cog, bot, board):
    guild = FakeGuild(make_users(2))
    with pytest.raises(ExchangeError, match="Joindre des fichiers"):
        await cog.open_signup(guild, SignupChannel(denied=("attach_files",)), "S", 24)
    with pytest.raises(ExchangeError, match="refusé"):
        await cog.open_signup(guild, SignupChannel(failure=http_error(discord.Forbidden)), "S", 24)
    with pytest.raises(ExchangeError, match="durée"):
        await cog.open_signup(guild, board, "S", 0)
    assert cog.store.pending_signup("santa", GUILD_ID) is None

    await cog.open_signup(guild, board, "S", 24)
    with pytest.raises(ExchangeError, match="déjà ouvertes"):
        await cog.open_signup(guild, board, "S", 24)


async def test_a_deleted_message_does_not_keep_signups_open(cog, bot, board):
    await cog.open_signup(FakeGuild(make_users(2)), board, "S", 24)

    async def gone(**_kw):
        raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "message supprimé")

    board.edit = gone
    await cog.close_signup(cog.store.pending_signup("santa", GUILD_ID))
    assert cog.store.pending_signup("santa", GUILD_ID).closed


async def test_the_aid_draw_avoids_the_last_santa_too(cog, aid, bot):
    users = make_users(3)  # un seul autre tirage possible
    await full_draw(cog, bot, users)
    guild, url = setup_server(bot, users, emoji="🌙")
    ctx = FakeCtx(guild, users[0])
    await aid.draw.callback(aid, ctx, url)
    await ctx.views[0].confirm.callback(FakeInteraction(guild, users[0]))

    assert f"**Secret Santa {YEAR}**" in ctx.texts_in("dm")[0]
    assert not set(cog.store.pairs(latest(cog).id).items()) & set(aid.store.pairs(latest(aid).id).items())


async def test_a_crowded_signup_message_fits_in_an_embed():
    signup = exchanges.Signup(1, "santa", 1, 1, 1, "S" * 60, "x" * 500, 0, 9e9, "", "", "", "", False)
    embed = exchanges.signup_box(SANTA, signup, ["*" * 32] * 200, "$$")["embed"]
    assert len(embed.description) <= 4096 and "160 autres" in embed.description and len(embed.title) <= 256


# =========================
# INFOS ET VOTE DE LA RÉVÉLATION
# =========================

class Ballot:
    """Une personne devant le vote : elle clique, choisit, valide. Le bulletin est ce que Discord garderait affiché."""

    def __init__(self, bot, channel, user):
        self.bot, self.channel, self.user = bot, channel, user
        self.text, self.view = None, None

    async def click(self, custom_id, values=(), private=True):
        async def show(content=None, view=None, ephemeral=True):
            assert ephemeral
            self.text, self.view = content, view

        rows = [SimpleNamespace(children=[item._underlying for item in self.view.children])] if private and self.view else []
        message = SimpleNamespace(components=rows, flags=SimpleNamespace(ephemeral=private))
        interaction = SimpleNamespace(user=self.user, message=message, data={"custom_id": custom_id, "values": [str(v) for v in values]},
                                      response=SimpleNamespace(send_message=show, edit_message=show))
        for cog in ("SecretSanta", "SecretAid"):
            await self.bot.get_cog(cog).on_interaction(interaction)
        return self.text

    async def open(self):
        return await self.click("reveal:1:ouvrir", private=False)

    async def vote(self, dates, places):
        await self.open()
        await self.click("reveal:1:dates", dates)
        await self.click("reveal:1:lieux", places)
        return await self.click("reveal:1:voter")

    def ticked(self):
        return [[int(o.value) for o in select.options if o.default] for select in self.view.children[:2]]


async def infos_of(cog, guild, user):
    ctx = FakeCtx(guild, user, authorized=guild is None)  # en MP, l'identité compte ; sur le serveur, tout le monde a le droit
    await cog.infos.callback(cog, ctx)
    return ctx.texts[0]


async def test_infos_fill_up_from_the_signups_to_the_reveal(aid, bot, board):
    users = make_users(4)
    guild, _url = setup_server(bot, users)
    ctx = FakeCtx(guild, users[0])
    ctx.channel = board
    assert "Pas de Secret Aid" in await infos_of(aid, guild, users[1])

    await aid.signup.callback(aid, ctx)
    assert "`$$aid infos`" in board.message
    for user in users[:3]:
        await press(bot, board, user, "Je participe")
    text = await infos_of(aid, guild, users[3])  # même sans être inscrit
    assert "Inscriptions ouvertes" in text and "à la fin de l'Aïd" in text and "**3 participants**\nPseudo0, Pseudo1, Pseudo2" in text
    assert "Inscriptions ouvertes" in await infos_of(aid, None, users[1])  # en MP : l'échange où l'on est inscrit
    assert "Pas de Secret Aid" in await infos_of(aid, None, users[3])
    signup = aid.store.pending_signup("aid", GUILD_ID)
    aid.store.set_signup_infos(signup.id, "Aïd 2027", "20 euros", "sur place", "fin mars", "")
    await aid.signup_close.callback(aid, ctx)

    await aid.draw.callback(aid, ctx)
    await ctx.views[-1].confirm.callback(FakeInteraction(guild, users[0]))
    text = await infos_of(aid, guild, users[1])
    assert "Aïd 2027" in text and "20 euros" in text and "fin mars" in text and "tirage est fait" in text  # réglées avant le tirage, gardées après

    await aid.vote.callback(aid, ctx, dates="samedi, 21 h ; dimanche, 15 h ;")
    assert "Vote pour la date" in await infos_of(aid, guild, users[1])
    await Ballot(bot, board, users[1]).vote([1], [1])
    await aid.vote_close.callback(aid, ctx)
    text = await infos_of(aid, guild, users[1])
    assert "Date** : dimanche, 15 h" in text and "Lieu** : IRL" in text and "Vote pour" not in text
    await aid.finish(latest(aid), "closed")
    assert "Pas de Secret Aid" in await infos_of(aid, guild, users[1])


@pytest.fixture
async def voting(cog, bot, board):
    """Un vote ouvert entre trois participants ; un quatrième membre n'en est pas."""
    users = make_users(4)
    await full_draw(cog, bot, users[:3])
    await run_info(cog, users[:3])
    await cog.open_vote(FakeGuild(users), board, latest(cog), ["samedi", " dimanche ", "samedi", ""], 24)
    return users


async def test_participants_choose_everything_then_vote_and_can_change(cog, bot, board, voting):
    ballot = Ballot(bot, board, voting[0])
    await ballot.open()
    assert [option.label for option in ballot.view.children[0].options] == ["samedi", "dimanche"]
    assert ballot.view.children[2].disabled
    await ballot.click("reveal:1:dates", [1, 0])
    assert ballot.view.children[2].disabled and ballot.ticked() == [[0, 1], []]  # il manque le lieu
    await ballot.click("reveal:1:lieux", [0, 1])
    assert not ballot.view.children[2].disabled and ballot.ticked() == [[0, 1], [0, 1]]
    assert cog.store.ballots(1) == {} and "0 sur 3 ont voté" in board.message  # rien ne compte avant le bouton
    assert "samedi, dimanche, En vocal, IRL" in await ballot.click("reveal:1:voter")
    assert "1 sur 3 ont voté" in board.message

    await ballot.open()
    assert ballot.ticked() == [[0, 1], [0, 1]] and ballot.view.children[2].label == "Modifier mon vote"
    await ballot.click("reveal:1:dates", [1])
    await ballot.click("reveal:1:voter")
    await Ballot(bot, board, voting[1]).vote([1], [0])
    assert "**0** · samedi" in board.message and "**2** · dimanche" in board.message and "2 sur 3 ont voté" in board.message

    outsider = Ballot(bot, board, voting[3])
    assert "réservé aux participants" in await outsider.open() and outsider.view is None
    assert "réservé" in await outsider.click("reveal:1:voter")

    late = Ballot(bot, board, voting[2])
    await late.open()
    await late.click("reveal:1:dates", [0])
    await late.click("reveal:1:lieux", [1])
    assert await cog.close_vote(cog.store.vote(1)) == "dimanche, En vocal"
    draw = latest(cog)
    assert (draw.date, draw.place, draw.budget) == ("dimanche", "En vocal", exchanges.BUDGET)
    assert not any(p.informed for p in cog.store.people(draw.id))  # les nouvelles infos sont à renvoyer
    assert "c’est décidé" in board.message and board.view is None
    assert "fermé" in await late.click("reveal:1:voter") and "fermé" in await late.open()  # bulletin resté ouvert
    assert len(cog.store.ballots(1)) == 2


async def test_a_vote_closes_by_itself_and_an_empty_one_changes_nothing(cog, board, voting, monkeypatch):
    before = latest(cog)
    monkeypatch.setattr(exchanges.time, "time", lambda now=cog.store.vote(1).ends_at + 1: now)

    await cog.close_expired()

    assert cog.store.vote(1).closed and latest(cog) == before
    assert "Personne n'a voté" in board.message and all(p.informed for p in cog.store.people(before.id))


async def test_ending_the_draw_ends_its_vote_without_setting_a_date(cog, bot, board, voting):
    await Ballot(bot, board, voting[0]).vote([1], [0])
    draw = latest(cog)

    await cog.finish(draw, "cancelled")

    assert cog.store.vote(1).closed and cog.store.draw(draw.id).date == draw.date
    assert "terminé" in board.message and board.view is None


async def test_impossible_votes_are_refused(cog, board, voting):
    guild, draw = FakeGuild(voting), latest(cog)
    with pytest.raises(ExchangeError, match="déjà ouvert"):
        await cog.open_vote(guild, board, draw, ["lundi"], 24)
    await cog.close_vote(cog.store.vote(1))
    for dates, hours, reason in (([" "], 24, "dates"), ([str(i) for i in range(11)], 24, "dates"), (["x" * 101], 24, "100"), (["lundi"], 0, "durée")):
        with pytest.raises(ExchangeError, match=reason):
            await cog.open_vote(guild, board, draw, dates, hours)
    with pytest.raises(ExchangeError, match="refusé"):
        await cog.open_vote(guild, SignupChannel(failure=http_error(discord.Forbidden)), draw, ["lundi"], 24)
    assert cog.store.last_vote(draw.id).id == 1  # rien n'est resté


def test_a_database_from_the_previous_version_gains_the_new_columns(shameless_db_path):
    store = ExchangeStore(shameless_db_path)
    draw_id = store.create("santa", GUILD_ID, "S", [Participant(1, "a"), Participant(2, "b")], {1: 2, 2: 1})
    with sqlite3.connect(shameless_db_path) as conn:
        conn.execute("ALTER TABLE exchange_draws DROP COLUMN place")
        for column in ("budget", "delivery", "date", "place"):
            conn.execute(f"ALTER TABLE exchange_signups DROP COLUMN {column}")

    again = ExchangeStore(shameless_db_path)

    assert again.draw(draw_id).place == "" and again.pairs(draw_id) == {1: 2, 2: 1}
    assert again.open_signup("aid", GUILD_ID, 1, "A", "", 24).budget == exchanges.BUDGET
