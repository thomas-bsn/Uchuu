"""Mode troll : permissions, targets en base, état conservé après redémarrage."""
from types import SimpleNamespace

import pytest
from discord.ext import commands

from commands.troll import Troll
from main import EXTENSIONS, MyBot
from services.bot_store import BotStore, parse_targets


@pytest.fixture
def store(shameless_db_path):
    return BotStore(str(shameless_db_path))


class Ctx:
    def __init__(self):
        self.sent = []

    async def send(self, content, **kw):
        self.sent.append(content)


def user(user_id, name="Alice", bot=False):
    return SimpleNamespace(id=user_id, name=name, bot=bot)


def test_parse_targets_skips_comments_and_blank_lines():
    assert parse_targets("# a:1\n\nbob:2\n") == [(2, "bob")]


def test_file_is_imported_only_once(store):
    imported = store.targets()
    assert imported
    for user_id in imported:
        store.remove_target(user_id)

    assert BotStore(store.db_path).targets() == {}


async def test_changes_survive_a_restart(real_bot, store):
    cog = Troll(real_bot, store)
    await real_bot.remove_cog("Troll")
    await real_bot.add_cog(cog)
    assert not cog.enabled
    await cog.on.callback(cog, Ctx())
    await cog.add.callback(cog, Ctx(), user(5))

    restarted = Troll(cog.bot, BotStore(store.db_path))
    assert restarted.enabled and restarted.targets[5] == "alice"

    await cog.remove.callback(cog, Ctx(), user(5))
    assert 5 not in cog.targets


async def test_bots_cannot_be_targets(store):
    cog = Troll(SimpleNamespace(command_prefix="$$"), store)
    await cog.add.callback(cog, Ctx(), user(6, bot=True))
    assert 6 not in store.targets()


async def test_listener_only_hits_targets_when_enabled(store, monkeypatch):
    cog = Troll(SimpleNamespace(command_prefix="$$"), store)
    cog.targets = {5: "alice"}
    hits = []

    async def hit(message, name):
        hits.append((message.content, name))

    monkeypatch.setattr(cog, "random_function", hit)
    say = lambda user_id, text: SimpleNamespace(content=text, author=user(user_id))
    await cog.on_message(say(5, "avant"))
    cog.enabled = True
    for user_id, text in ((5, "salut"), (5, "$$ping"), (7, "salut")):
        await cog.on_message(say(user_id, text))

    assert hits == [("salut", "alice")]


@pytest.fixture
async def real_bot(bot_settings):
    bot = MyBot(bot_settings)
    for extension in EXTENSIONS:
        if extension.startswith("commands.") or extension == "cogs.secret_santa":
            await bot.load_extension(extension)
    yield bot
    await bot.close()


async def test_sensitive_commands_are_owner_only(real_bot):
    real_bot.owner_id = 1
    ctx = lambda uid: SimpleNamespace(bot=real_bot, command=None, author=user(uid), guild=object())
    names = ["pp", "troll", *(f"troll {c}" for c in ("on", "off", "list", "add", "remove"))]
    for name in names:
        command = real_bot.get_command(name)
        assert await command.can_run(ctx(1)), name
        with pytest.raises(commands.NotOwner):
            await command.can_run(ctx(2))


@pytest.mark.parametrize("error, expected", [
    (commands.NotOwner(), "pas autorisé"),
    (commands.NoPrivateMessage(), "uniquement sur un serveur"),
    (commands.BadArgument(), "$$help troll add"),
    (RuntimeError("x"), "voir les logs"),
])
async def test_errors_get_a_readable_answer(real_bot, error, expected):
    ctx = Ctx()
    ctx.prefix, ctx.command = "$$", real_bot.get_command("troll add")
    await real_bot.on_command_error(ctx, error)
    assert expected in ctx.sent[0]


async def test_unknown_command_stays_silent(real_bot):
    ctx = Ctx()
    await real_bot.on_command_error(ctx, commands.CommandNotFound())
    assert not ctx.sent
