"""Page /admin : accès, CSRF, réglages appliqués au bot en marche et conservés."""
import asyncio
import logging
import time
from dataclasses import replace
from types import SimpleNamespace

import discord
import httpx
import pytest
import uvicorn

from bot_settings import BotSettings, SettingsError
from controllers.admin_controller import sign
from internal_api import create_internal_api
from main import MyBot
from services.bot_store import BotStore
from services.journal import JournalHandler
from services.exchanges import Participant
from tests.conftest import TEST_ENV

PASSWORD = "un-long-mot-de-passe"


class Guild:
    icon = None
    member_count = 12
    me = None
    premium_tier, filesize_limit = 0, 25 * 1024 * 1024
    voice_channels = text_channels = ()

    def __init__(self, guild_id, name):
        self.id, self.name, self.left, self.members = guild_id, name, False, []

    def get_member(self, user_id):
        return next((m for m in self.members if m.id == user_id), None)

    async def leave(self):
        self.left = True


@pytest.fixture
def web_settings(bot_settings):
    return replace(bot_settings, internal_api=replace(bot_settings.internal_api, web_password=PASSWORD))


@pytest.fixture
async def bot(web_settings, monkeypatch):
    bot = MyBot(web_settings)
    await bot.load_extension("commands.troll")
    await bot.load_extension("cogs.exchanges")
    bot.runtime_loop = asyncio.get_running_loop()
    guild = Guild(2**60 + 1, "Zoo")
    bot._connection._guilds = {guild.id: guild}

    async def fetch_user(user_id):
        if user_id == 404:
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "unknown")
        return SimpleNamespace(id=user_id, name="Alice", bot=user_id == 99)

    monkeypatch.setattr(bot, "fetch_user", fetch_user)
    yield bot
    await bot.close()


def make_client(bot, settings, **kw):
    app = create_internal_api(bot, settings)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bot", **kw)


@pytest.fixture
async def admin(bot, web_settings):
    async with make_client(bot, web_settings, headers={"X-Uchuu": "1"}) as client:
        assert (await client.post("/admin/login", json={"password": PASSWORD})).status_code == 204
        yield client


async def test_access_needs_the_password_and_is_off_without_one(bot, bot_settings, web_settings, monkeypatch):
    monkeypatch.setattr("controllers.admin_controller.asyncio.sleep", no_sleep)
    async with make_client(bot, web_settings, headers={"X-Uchuu": "1"}) as client:
        home = await client.get("/")
        assert home.status_code == 307 and home.headers["location"] == "/admin"
        page = await client.get("/admin")
        assert page.status_code == 401 and "app.js" not in page.text  # page de connexion
        assert (await client.get("/admin/style.css")).status_code == 200
        assert (await client.post("/admin/login", json={"password": "faux"})).status_code == 401
        for path in ("app.js", "api/state"):
            assert (await client.get(f"/admin/{path}")).status_code == 401
        assert (await client.get("/admin/index.html")).status_code == 404
    async with make_client(bot, bot_settings, headers={"X-Uchuu": "1"}) as client:
        assert (await client.get("/")).status_code == 404
        assert (await client.get("/admin")).status_code == 404
        assert (await client.post("/admin/login", json={"password": ""})).status_code == 404


async def no_sleep(_seconds):
    pass


async def test_forged_expired_or_closed_sessions_are_refused(bot, web_settings):
    now = int(time.time())
    for cookie in ("", "x", f"{now + 99}.", sign("autre", now + 99), sign(PASSWORD, now - 1)):
        async with make_client(bot, web_settings, cookies={"uchuu_session": cookie}) as client:
            assert (await client.get("/admin/api/state")).status_code == 401, cookie


async def test_logout_ends_the_session(admin):
    await admin.post("/admin/logout")
    assert (await admin.get("/admin/api/state")).status_code == 401


async def test_writes_without_the_custom_header_are_refused(admin, bot):
    guild = bot.guilds[0]
    del admin.headers["X-Uchuu"]
    assert (await admin.delete(f"/admin/api/guilds/{guild.id}")).status_code == 403
    assert not guild.left


async def test_page_and_state(admin, bot):
    page = await admin.get("/admin")
    state = (await admin.get("/admin/api/state")).json()

    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert state["guilds"][0]["id"] == str(2**60 + 1)  # texte : JavaScript arrondirait le nombre
    assert state["prefix"] == "$$" and state["exchanges"]["santa"] == {"enabled": True, "late": [], "guild": None}
    names = [c["name"] for c in state["commands"]]
    assert "troll add" in names and "santa-pairs" not in names


async def test_prefix_changes_live_and_survives_a_restart(admin, bot, web_settings):
    assert (await admin.put("/admin/api/prefix", json={"prefix": "!"})).status_code == 204
    assert bot.command_prefix == "!"
    restarted = MyBot(web_settings)
    assert restarted.command_prefix == "!"
    await restarted.close()

    for bad in ("", "a b", "trop-long", "`"):
        assert (await admin.put("/admin/api/prefix", json={"prefix": bad})).status_code == 422
    assert bot.command_prefix == "!"


async def test_modules_and_targets_apply_to_the_running_bot(admin, bot):
    troll = bot.get_cog("Troll")
    await admin.put("/admin/api/troll", json={"enabled": True})
    await admin.put("/admin/api/exchanges/santa", json={"enabled": False})
    assert troll.enabled and not bot.get_cog("SecretSanta").store.is_enabled("santa")

    big_id = 2**60 + 3
    assert (await admin.post("/admin/api/targets", json={"user_id": str(big_id), "name": ""})).status_code == 204
    assert troll.targets[big_id] == "alice"
    assert (await admin.post("/admin/api/targets", json={"user_id": "99"})).status_code == 400
    assert (await admin.post("/admin/api/targets", json={"user_id": "404"})).status_code == 404
    await admin.delete(f"/admin/api/targets/{big_id}")
    assert big_id not in troll.targets


async def test_leave_guild(admin, bot):
    guild = bot.guilds[0]
    assert (await admin.delete("/admin/api/guilds/1")).status_code == 404
    assert (await admin.delete(f"/admin/api/guilds/{guild.id}")).status_code == 204
    assert guild.left


def test_short_password_is_refused():
    with pytest.raises(SettingsError, match="WEB_PASSWORD"):
        BotSettings.from_env({**TEST_ENV, "WEB_PASSWORD": "court"})


def test_journal_survives_restarts_and_stays_bounded(shameless_db_path, monkeypatch):
    monkeypatch.setattr("services.bot_store.JOURNAL_SIZE", 2)
    handler = JournalHandler(BotStore(str(shameless_db_path)))
    logger = logging.Logger("test")
    logger.addHandler(handler)
    uvicorn.Config(None)  # configure les logs et ferme les handlers existants, comme au démarrage du bot
    logger.info("un")
    logger.info("deux %s", 2)
    try:
        raise ValueError("cassé")
    except ValueError:
        logger.exception("trois")
    handler._writer.shutdown()  # attend la fin des écritures

    texts = [e["text"] for e in BotStore(str(shameless_db_path)).journal()]
    assert texts == ["trois (ValueError: cassé)", "deux 2"]


async def test_command_uses_are_counted_without_their_arguments(admin, bot):
    ctx = SimpleNamespace(author="alice", command=bot.get_command("santa"), guild=None, args=[7])
    await bot.on_command_completion(ctx)
    await bot.on_command_completion(ctx)

    (use,) = (await admin.get("/admin/api/state")).json()["command_uses"]
    assert use["command"] == "santa" and use["count"] == 2 and set(use) == {"at", "command", "count"}


async def test_status_is_saved_before_the_bot_is_ready(admin, bot):
    assert (await admin.put("/admin/api/status", json={"status": "à LoL"})).status_code == 204
    assert (await admin.get("/admin/api/state")).json()["bot"]["status"] == "à LoL"
    assert (await admin.put("/admin/api/status", json={"status": ""})).status_code == 422


class Channel:
    def __init__(self, channel_id, name, writable=True, members=()):
        self.id, self.name, self.members, self.sent = channel_id, name, list(members), []
        self.permissions = SimpleNamespace(view_channel=True, send_messages=writable, attach_files=True)

    def permissions_for(self, _me):
        return self.permissions

    async def send(self, content, files, allowed_mentions):
        self.sent.append((content, allowed_mentions, [(f.filename, f.fp.read()) for f in files]))


async def test_guild_page_and_message(admin, bot):
    guild = bot.guilds[0]
    member = SimpleNamespace(display_name="Alice", display_avatar=SimpleNamespace(with_size=lambda _: SimpleNamespace(url="u")))
    general, locked = Channel(1, "général"), Channel(2, "annonces", writable=False)
    guild.text_channels = [general, locked]
    guild.voice_channels = [Channel(3, "vide"), Channel(4, "vocal", members=[member])]
    url = f"/admin/api/guilds/{guild.id}"

    page = (await admin.get(url)).json()
    assert (await admin.get("/admin/api/state")).json()["guilds"][0]["in_voice"] == 1
    assert [c["name"] for c in page["channels"]] == ["général"]
    assert page["voice"] == [{"name": "vocal", "members": [{"name": "Alice", "avatar": "u"}]}]

    assert (await admin.post(f"{url}/messages", data={"channel_id": "1", "content": "salut @everyone"})).status_code == 204
    ((content, mentions, _),) = general.sent
    assert content == "salut @everyone" and mentions.everyone is False and mentions.roles is False
    for channel_id, text in (("2", "non"), ("9", "non"), ("1", "  ")):
        assert (await admin.post(f"{url}/messages", data={"channel_id": channel_id, "content": text})).status_code == 400
    assert not locked.sent


async def test_files_are_sent_with_or_without_text(admin, bot):
    guild, general = bot.guilds[0], Channel(1, "général")
    guild.text_channels = [general]
    url = f"/admin/api/guilds/{guild.id}"
    assert (await admin.get(url)).json()["file_limit"] == 10 * 1024 * 1024

    def send(*files, **data):
        return admin.post(f"{url}/messages", data={"channel_id": "1", **data}, files=[("files", f) for f in files])

    gif, video = ("a.gif", b"gif", "image/gif"), ("b.mov", b"mov", "video/quicktime")
    assert (await send(gif, video)).status_code == 204
    assert general.sent[0][2] == [("a.gif", b"gif"), ("b.mov", b"mov")]

    assert (await send(("page.html", b"x", "text/html"), content="non")).status_code == 400
    assert (await send(*[gif] * 11)).status_code == 400
    heavy = await send(("lourd.gif", b"x" * (10 * 1024 * 1024 + 1), "image/gif"))
    assert heavy.status_code == 413 and "lourd.gif" in heavy.json()["detail"]
    general.permissions.attach_files = False
    assert (await send(gif)).status_code == 400
    assert len(general.sent) == 1

    guild.premium_tier, guild.filesize_limit = 2, 50 * 1024 * 1024
    assert (await admin.get(url)).json()["file_limit"] == 50 * 1024 * 1024


async def test_files_are_refused_before_being_read(admin, bot, web_settings):
    """Sans session, ou trop lourd : le corps n'est jamais lu."""
    async def body():
        raise AssertionError("corps lu")
        yield b""

    url = f"/admin/api/guilds/{bot.guilds[0].id}/messages"
    headers = {"Content-Type": "multipart/form-data; boundary=x", "Content-Length": str(2**30)}
    assert (await admin.post(url, content=body(), headers=headers)).status_code == 413
    async with make_client(bot, web_settings, headers={"X-Uchuu": "1"}) as stranger:
        assert (await stranger.post(url, content=body(), headers=headers)).status_code == 401


# =========================
# SECRET SANTA ET SECRET AID
# =========================

@pytest.fixture
def inbox(bot, monkeypatch):
    """Quatre membres sur le serveur ; {id: [textes reçus en MP]}."""
    guild = bot.guilds[0]
    guild.members = [SimpleNamespace(id=i, name=f"p{i}", display_name=f"Pseudo {i}", bot=False) for i in (1, 2, 3, 4)] + [SimpleNamespace(id=9, bot=True)]
    received = {i: [] for i in (1, 2, 3, 4)}
    received["closed"] = set()

    async def fetch_user(user_id):
        async def send(content=None, embed=None, view=None):
            if user_id in received["closed"]:
                raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "MP fermés")
            received[user_id].append(content or f"{embed.title}\n{embed.description}")
        return SimpleNamespace(id=user_id, send=send)

    async def no_poster(*_args, **_kw):
        return None

    monkeypatch.setattr(bot, "fetch_user", fetch_user)
    monkeypatch.setattr("services.exchanges.SEND_DELAY_SECONDS", 0)
    monkeypatch.setattr("services.exchanges.affiche", no_poster)
    return received


class Exchange:
    """Ce que fait la page d'un échange, par la même API qu'elle."""

    def __init__(self, admin, bot, kind):
        self.admin, self.kind, self.cog = admin, kind, bot.get_cog({"santa": "SecretSanta", "aid": "SecretAid"}[kind])
        self.guild = bot.guilds[0].id
        self.url = f"/admin/api/exchanges/{kind}/{self.guild}"

    async def page(self):
        return (await self.admin.get(self.url)).json()

    async def draw(self, **body):
        response = await self.admin.post(f"{self.url}/draws", json={"name": "Tirage", "user_ids": ["1", "2", "3", "4"], **body})
        await self.sent()
        return response

    async def on_draw(self, draw_id, action, method="POST", **kw):
        response = await self.admin.request(method, f"/admin/api/draws/{draw_id}{action}", **kw)
        await self.sent()
        return response

    async def sent(self):
        async with asyncio.timeout(5):
            await asyncio.sleep(0.02)
            while self.cog.is_sending(self.guild):
                await asyncio.sleep(0.01)


@pytest.fixture
def santa(admin, bot, inbox):
    return Exchange(admin, bot, "santa")


@pytest.fixture
async def aid(admin, bot, inbox):
    assert (await admin.put("/admin/api/exchanges/aid", json={"enabled": True})).status_code == 204
    return Exchange(admin, bot, "aid")


async def test_a_draw_from_the_site_is_sent_and_stays_secret_until_closed(santa, inbox, caplog):
    inbox["closed"].add(3)
    caplog.set_level(logging.DEBUG)
    assert (await santa.draw(date="20 décembre")).status_code == 202

    page = await santa.page()
    (draw,) = page["draws"]
    assert page["current"] == draw["id"] and page["report"]["sent"] == 3
    assert page["report"]["failed"] == [{"name": "p3", "reason": "MP fermés"}]
    assert [p["sent"] for p in draw["people"]] == [True, True, False, True]
    assert all(set(p) == {"id", "name", "sent", "informed", "known"} for p in draw["people"])  # rien sur les binômes
    assert "tu offres" not in caplog.text
    state = (await santa.admin.get("/admin/api/state")).json()["exchanges"]["santa"]
    assert state["late"] == [{"guild": "Zoo", "count": 1}]

    inbox["closed"].clear()
    assert (await santa.on_draw(draw["id"], "/retry")).status_code == 202
    assert [len(inbox[i]) for i in (1, 2, 3, 4)] == [1, 1, 1, 1]  # seul p3 a été recontacté

    assert (await santa.on_draw(draw["id"], "/pairs", "PUT", json={"pairs": {}})).status_code == 409
    assert (await santa.on_draw(draw["id"], "/close")).status_code == 204
    offers = {p["id"]: p["offers"] for p in (await santa.page())["draws"][0]["people"]}
    assert all(f"**Pseudo {offers[str(i)]}** (`@p{offers[str(i)]}`)" in inbox[i][0] for i in (1, 2, 3, 4))


async def test_history_follows_people_from_one_server_to_another(santa, inbox, bot):
    """Mêmes personnes sur un autre serveur : l'historique se voit et s'évite, noms à jour, binômes ouverts cachés."""
    here, there = bot.guilds[0], Guild(2**60 + 2, "Autre")
    there.members = here.members
    bot._connection._guilds[there.id] = there
    store = santa.cog.store
    people = [Participant(i, f"ancien {i}") for i in (1, 2, 3)]
    old = store.create("santa", there.id, "Ailleurs", people, {1: 2, 2: 3, 3: 1}, manual=True)
    store.create("santa", there.id, "En cours ailleurs", people, {1: 2, 2: 3, 3: 1})
    page = await santa.page()
    assert page["current"] is None  # le tirage ouvert de l'autre serveur ne bloque pas celui-ci
    running, past = sorted(page["draws"], key=lambda d: d["status"] == "closed")
    assert past["guild"] == "Autre" and past["guild_id"] == str(there.id)
    assert "offers" not in str(running)
    assert (await santa.draw(user_ids=["1", "2", "3"], avoid=[old])).status_code == 202
    (mine,) = store.draws(here.id)
    assert store.pairs(mine.id) == {1: 3, 2: 1, 3: 2}  # le seul autre cycle possible
    del bot._connection._guilds[there.id]  # le bot a quitté l'autre serveur : son historique reste
    assert next(d for d in (await santa.page())["draws"] if d["id"] == old)["guild"] == "quitté"


async def test_a_new_cycle_can_avoid_old_pairs_even_from_the_other_exchange(santa, aid):
    await santa.draw()
    old = santa.cog.store.latest("santa").id
    pairs = set(santa.cog.store.pairs(old).items())

    assert (await santa.draw()).status_code == 409  # un seul tirage en cours
    assert (await aid.draw(avoid=[old])).status_code == 202
    new = aid.cog.store.latest("aid").id
    assert not pairs & set(aid.cog.store.pairs(new).items())
    assert (await aid.on_draw(new, "/cancel")).status_code == 202
    assert aid.cog.store.pairs(new) == {} and santa.cog.store.pairs(old)

    # trois tirages qui couvrent à eux seuls tous les binômes : refusé avant d'écrire à qui que ce soit
    people = [Participant(i, f"p{i}") for i in (1, 2, 3, 4)]
    every = [aid.cog.store.create("aid", aid.guild, "Ancien", people, pairs, manual=True)
             for pairs in ({1: 2, 2: 1, 3: 4, 4: 3}, {1: 3, 3: 1, 2: 4, 4: 2}, {1: 4, 4: 1, 2: 3, 3: 2})]
    refused = await aid.draw(avoid=every)
    assert refused.status_code == 409 and "Décoche" in refused.json()["detail"] and (await aid.page())["current"] is None
    assert (await aid.draw(avoid=[999])).status_code == 409


async def test_cancelling_warns_only_those_who_had_a_name(santa, inbox):
    inbox["closed"].add(2)
    await santa.draw()
    inbox["closed"].clear()

    await santa.on_draw((await santa.page())["current"], "/cancel")

    assert ["annulé" in "".join(inbox[i]) for i in (1, 2, 3, 4)] == [True, False, True, True]
    page = await santa.page()
    assert page["current"] is None and page["draws"][0]["status"] == "cancelled" and page["avoidable"] == []


async def test_messages_go_to_the_chosen_people(santa, inbox):
    await santa.draw(budget="20 euros")
    draw = (await santa.page())["current"]
    send = lambda **body: santa.on_draw(draw, "/messages", json=body)  # noqa: E731

    assert (await send(template="libre", content="Rendez-vous à 20 h", user_ids=["2", "4"])).status_code == 202
    assert [inbox[i][-1] == "Rendez-vous à 20 h" for i in (1, 2, 3, 4)] == [False, True, False, True]
    await santa.on_draw(draw, "/infos", "PUT", json={"name": "Noël", "budget": "10 euros", "delivery": "", "date": "le 24", "place": ""})
    for _ in range(2):  # renvoyables à tous après un changement
        assert (await send(template="infos")).status_code == 202
    assert all("10 euros" in inbox[i][-1] and "le 24" in inbox[i][-1] and "Livraison** : pas encore décidé" in inbox[i][-1] for i in (1, 2, 3, 4))
    for body in ({"content": " ", "user_ids": ["1"]}, {"content": "salut"}):
        assert (await send(template="libre", **body)).status_code == 409


async def test_past_draws_are_typed_by_hand_and_only_those_can_be_deleted(santa, inbox):
    assert (await santa.draw(name="2024", manual=True)).status_code == 202
    assert not any(inbox[i] for i in (1, 2, 3, 4))  # rien n'est envoyé
    page = await santa.page()
    (past,) = page["draws"]
    assert page["current"] is None and past["manual"]

    pairs = lambda **values: santa.on_draw(past["id"], "/pairs", "PUT", json={"pairs": values})  # noqa: E731
    assert (await pairs(**{"1": "2", "2": "1", "3": None})).status_code == 204
    double = await pairs(**{"4": "1"})  # p2 offre déjà à p1
    assert double.status_code == 409 and "p1" in double.json()["detail"]
    assert (await santa.page())["avoidable"][0]["known"] == 2

    await santa.draw()
    current = (await santa.page())["current"]
    assert (await santa.on_draw(current, "", "DELETE")).status_code == 409
    assert (await santa.on_draw(past["id"], "", "DELETE")).status_code == 204
    assert [d["id"] for d in (await santa.page())["draws"]] == [current]


async def test_a_disabled_exchange_or_an_absent_member_sends_nothing(admin, bot, santa, inbox):
    aid = Exchange(admin, bot, "aid")  # désactivé par défaut
    off = await aid.draw()
    assert off.status_code == 409 and "Active-le" in off.json()["detail"]
    assert (await santa.draw(user_ids=["1", "2", "77"])).status_code == 409
    assert (await santa.draw(user_ids=["1", "1"])).status_code == 409
    assert (await admin.get(f"/admin/api/exchanges/autre/{santa.guild}")).status_code == 404
    assert (await santa.on_draw(12345, "/close")).status_code == 404
    assert not any(inbox[i] for i in (1, 2, 3, 4))


async def test_exchange_tests_show_the_real_messages_and_save_nothing(admin, bot, inbox):
    aid = Exchange(admin, bot, "aid")  # désactivé : on teste avant d'activer
    guild = bot.guilds[0]
    clicks, dms = [], []

    async def send(content=None, embed=None, view=None):
        if 1 in inbox["closed"]:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "MP fermés")
        dms.append((content, embed, view))

    member = SimpleNamespace(id=1, display_name="p1", bot=False, send=send)
    guild.get_member = lambda user_id: member if user_id == 1 else None
    posted = []

    async def post(content=None, embed=None, allowed_mentions=None):
        posted.append((content, allowed_mentions))

    guild.text_channels = [SimpleNamespace(id=20, name="essais", send=post)]
    run = lambda name, **body: admin.post(f"{aid.url}/tests/{name}", json=body)  # noqa: E731

    for name in ("tirage", "infos", "rappel", "question", "annulation"):
        assert (await run(name, user_id="1")).status_code == 200
    assert len(dms) == 5 and all("TEST" in content for content, _, _ in dms)
    assert "**Noé** (`@noe`)" in dms[0][0] and "Budget" in dms[1][1].description

    # le menu de test répond une seule fois, et n'écrit rien
    async def reply(text, ephemeral):
        clicks.append(text)

    (select,) = dms[3][2].children
    click = SimpleNamespace(user=member, data={"custom_id": select.custom_id, "values": ["4"]}, response=SimpleNamespace(send_message=reply))
    for name in ("SecretSanta", "SecretAid"):
        await bot.get_cog(name).on_interaction(click)
    assert len(clicks) == 1 and "Hugo" in clicks[0] and "TEST" in clicks[0]

    assert (await run("merci", channel_id="20")).status_code == 200
    assert "@everyone" in posted[0][0] and posted[0][1].everyone is False
    assert "faux participants" in (await run("blanc")).json()["text"]
    assert aid.cog.store.draws(guild.id) == []

    for name, body, status in (("tirage", {}, 400), ("merci", {"channel_id": "99"}, 400), ("autre", {}, 404)):
        assert (await run(name, **body)).status_code == status
    inbox["closed"].add(1)
    assert "MP fermés" in (await run("tirage", user_id="1")).json()["detail"]


async def test_the_dry_run_never_names_a_pair(santa, inbox):
    await santa.draw()
    before = santa.cog.store.pairs((await santa.page())["current"])

    text = (await santa.admin.post(f"{santa.url}/tests/blanc", json={})).json()["text"]

    assert "4 participants" in text and not any(f"p{i}" in text for i in (1, 2, 3, 4))
    assert santa.cog.store.pairs((await santa.page())["current"]) == before


async def test_signups_from_the_page_until_the_draw(santa, bot, monkeypatch):
    posted = []

    async def send(**message):
        posted.append(message)
        return SimpleNamespace(id=4000)

    granted = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True, attach_files=True)
    async def edit(**message):
        posted.append(message)

    channel = SimpleNamespace(id=20, name="annonces", send=send, permissions_for=lambda _me: granted,
                              get_partial_message=lambda _id: SimpleNamespace(edit=edit))
    bot.guilds[0].text_channels = [channel]
    monkeypatch.setattr(bot, "get_channel", lambda _id: channel)
    url = f"{santa.url}/inscription"
    body = {"channel_id": "20", "name": "Secret Santa 2027", "hours": 24}

    assert (await santa.admin.post(url, json={**body, "channel_id": "99"})).status_code == 409
    assert (await santa.admin.post(url, json={**body, "hours": 1000})).status_code == 422
    assert (await santa.admin.post(url, json=body)).status_code == 204
    assert posted[0]["embed"].title == "🎅 Secret Santa 2027 : qui participe ?"
    signup_id = santa.cog.store.pending_signup("santa", santa.guild).id
    for i in (1, 2, 3):
        santa.cog.store.join(signup_id, i, f"p{i}")

    signup = (await santa.page())["signup"]
    infos = {"name": "Secret Santa 2027", "budget": "15 euros", "delivery": "", "date": "le 26", "place": "chez p1"}
    assert (await santa.admin.put(url, json=infos)).status_code == 204
    assert (await santa.page())["signup"]["place"] == "chez p1"
    assert signup["open"] and signup["channel"] == "annonces" and [p["id"] for p in signup["people"]] == ["1", "2", "3"]
    assert "encore ouvertes" in (await santa.draw()).json()["detail"]

    assert (await santa.admin.post(f"{url}/close")).status_code == 204
    assert "fermées" in posted[-1]["embed"].title and posted[-1]["view"] is None
    assert (await santa.admin.post(f"{url}/close")).status_code == 409
    assert (await santa.page())["signup"]["open"] is False
    assert (await santa.draw(user_ids=["1", "2", "3"])).status_code == 202
    assert (await santa.page())["signup"] is None


async def test_each_page_can_show_both_histories_without_open_pairs(santa, admin, bot):
    aid = Exchange(admin, bot, "aid")
    await santa.draw()

    (seen,) = (await aid.page())["draws"]

    assert seen["kind"] == "santa" and seen["status"] == "open" and all("offers" not in p for p in seen["people"])


async def test_the_signup_test_has_working_buttons_and_saves_nothing(admin, bot, inbox):
    aid = Exchange(admin, bot, "aid")
    shown = {}

    async def send(content=None, **message):
        shown.update(message, content=content)
        return SimpleNamespace(edit=edit)

    async def edit(**message):
        shown.update(message)

    granted = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True, attach_files=True)
    bot.guilds[0].text_channels = [SimpleNamespace(id=20, name="essais", send=send, permissions_for=lambda _me: granted)]
    assert (await admin.post(f"{aid.url}/tests/inscription", json={"channel_id": "20"})).status_code == 200
    answers = []

    async def reply(text, ephemeral):
        answers.append(text)

    click = SimpleNamespace(user=SimpleNamespace(id=77, display_name="Zoé"), response=SimpleNamespace(edit_message=edit), followup=SimpleNamespace(send=reply))
    yes, no, finish = shown["view"].children
    await yes.callback(click)
    assert "Zoé" in shown["embed"].description and "**6 participants**" in shown["embed"].description
    await no.callback(click)
    assert "Zoé" not in shown["embed"].description and all("TEST" in a for a in answers)
    await finish.callback(click)

    assert shown["view"] is None and "fermées" in shown["embed"].title and "TEST" in shown["content"]
    assert aid.cog.store.pending_signup("aid", aid.guild) is None


async def test_the_reveal_vote_from_the_page(santa, bot, inbox, monkeypatch):
    posted = []

    async def show(**message):
        posted.append(message)
        return SimpleNamespace(id=4000)

    granted = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True, attach_files=True)
    channel = SimpleNamespace(id=20, name="annonces", send=show, permissions_for=lambda _me: granted, get_partial_message=lambda _id: SimpleNamespace(edit=show))
    bot.guilds[0].text_channels = [channel]
    monkeypatch.setattr(bot, "get_channel", lambda _id: channel)
    await santa.draw()
    draw = (await santa.page())["current"]
    vote = lambda **body: santa.on_draw(draw, "/vote", json={"channel_id": "20", "dates": ["samedi", "dimanche"], **body})  # noqa: E731

    assert (await vote(dates=[" "])).status_code == 409 and (await vote(channel_id="99")).status_code == 409
    assert (await vote()).status_code == 204
    santa.cog.store.cast(santa.cog.store.last_vote(draw).id, 1, dates=[1], places=[1])
    shown = (await santa.page())["vote"]
    assert shown["open"] and shown["voters"] == 1 and shown["leading"] == "dimanche, IRL"
    assert (await santa.on_draw(draw, "/vote/close")).status_code == 204
    assert (await santa.on_draw(draw, "/vote/close")).status_code == 409

    await santa.on_draw(draw, "/messages", json={"template": "infos"})
    assert all("dimanche" in inbox[i][-1] and "IRL" in inbox[i][-1] for i in (1, 2, 3, 4))


async def test_the_vote_test_has_working_menus_and_saves_nothing(admin, bot, inbox):
    aid = Exchange(admin, bot, "aid")
    shown = {}

    async def show(content=None, **message):
        shown.update(message, content=content)
        return SimpleNamespace(edit=show)

    granted = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True, attach_files=True)
    bot.guilds[0].text_channels = [SimpleNamespace(id=20, name="essais", send=show, permissions_for=lambda _me: granted)]
    assert (await admin.post(f"{aid.url}/tests/vote", json={"channel_id": "20"})).status_code == 200
    private = {}

    async def show_private(content=None, view=None, ephemeral=True):
        private.update(content=content, view=view)

    def click(item=None, values=()):
        rows = [SimpleNamespace(children=[i._underlying for i in private["view"].children])] if private else []
        return SimpleNamespace(user=SimpleNamespace(id=77), data={"custom_id": item and item.custom_id, "values": values}, message=SimpleNamespace(components=rows),
                               response=SimpleNamespace(send_message=show_private, edit_message=show_private))

    start, finish = shown["view"].children
    await start.callback(click())
    for menu in (0, 1):
        item = private["view"].children[menu]
        await item.callback(click(item, ["1"]))
    await private["view"].children[2].callback(click())
    assert "4 sur 6 ont voté" in shown["embed"].description
    assert "dimanche, 15 h, IRL" in private["content"] and "TEST" in private["content"]
    await finish.callback(SimpleNamespace(response=SimpleNamespace(edit_message=show)))

    assert shown["view"] is None and "décidé" in shown["embed"].title and "TEST" in shown["content"]
