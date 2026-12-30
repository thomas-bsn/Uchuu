"""Page d'administration `/admin`, pour le propriétaire du bot. Désactivée sans WEB_PASSWORD."""
import asyncio
import hmac
import logging
import math
import sqlite3
import time
from pathlib import Path
from typing import Literal

import aiohttp
import discord
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.datastructures import UploadFile

from controllers.shameless_controller import require_bot_ready, run_on_bot_loop
from services.exchange_tests import TESTS as EXCHANGE_TESTS
from services.exchanges import KINDS, MAX_SIGNUP_HOURS, SIGNUP_HOURS, SIGNUP_TEXT, Draw, ExchangeError, Participant, Signup, check_pairs, read_signups, vote_result
from services.shameless_health import read_health
from services.shameless_liaison import NEW_CODE, LiaisonError, exchange_code
from services.shameless_tests import TESTS, EssaiError, EssaiForm

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' https://cdn.discordapp.com; frame-ancestors 'none'",
    "Cache-Control": "no-store",
}
TIMEOUT_SECONDS = 15
UPLOAD_TIMEOUT_SECONDS = 180  # le bot renvoie les fichiers à Discord
MAX_FILES = 10  # par message, limite de Discord
MB = 1024 * 1024
INVITE_PERMISSIONS = discord.Permissions(
    view_channel=True, send_messages=True, embed_links=True, attach_files=True, add_reactions=True,
    read_message_history=True, manage_messages=True, mention_everyone=True, manage_roles=True,
)

COOKIE = "uchuu_session"
SESSION_SECONDS = 30 * 24 * 3600
# La page de connexion en a besoin avant d'avoir un cookie ; le reste est privé
PUBLIC_FILES = {"style.css", "login.js", "logo.png"}
PRIVATE_FILES = {"app.js"}


def sign(password: str, expires: int) -> str:
    """Session sans état : changer WEB_PASSWORD déconnecte tout le monde."""
    return f"{expires}.{hmac.new(password.encode(), str(expires).encode(), 'sha256').hexdigest()}"


def is_logged_in(request: Request) -> bool:
    cookie = request.cookies.get(COOKIE, "")
    expires = cookie.partition(".")[0]
    if not (expires.isascii() and expires.isdigit()) or int(expires) < time.time():
        return False
    password = request.app.state.settings.internal_api.web_password
    return hmac.compare_digest(cookie.encode(), sign(password, int(expires)).encode())


def require_enabled(request: Request):
    if not request.app.state.settings.internal_api.web_password:
        raise HTTPException(status_code=404)


def require_same_site(request: Request):
    # Un autre site ne peut pas poser cet en-tête (CSRF)
    if request.method != "GET" and request.headers.get("x-uchuu") != "1":
        raise HTTPException(status_code=403)


def require_login(request: Request):
    if not is_logged_in(request):
        raise HTTPException(status_code=401)


router = APIRouter(
    prefix="/admin", dependencies=[Depends(require_enabled), Depends(require_same_site)], include_in_schema=False
)
api = APIRouter(prefix="/api", dependencies=[Depends(require_login), Depends(require_bot_ready)])


def web_file(name: str, status_code: int = 200) -> FileResponse:
    return FileResponse(WEB_DIR / name, status_code=status_code, headers=SECURITY_HEADERS)


@router.get("")
def page(request: Request):
    return web_file("index.html") if is_logged_in(request) else web_file("login.html", 401)


class Login(BaseModel):
    password: str = Field(max_length=200)


@router.post("/login", status_code=204)
async def login(request: Request, body: Login, response: Response):
    password = request.app.state.settings.internal_api.web_password
    if not hmac.compare_digest(body.password.encode(), password.encode()):
        await asyncio.sleep(1)
        raise HTTPException(status_code=401, detail="Mot de passe incorrect.")
    response.set_cookie(
        COOKIE, sign(password, int(time.time()) + SESSION_SECONDS), max_age=SESSION_SECONDS, path="/admin",
        httponly=True, samesite="strict", secure=request.url.scheme == "https",
    )


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(COOKIE, path="/admin")


@router.get("/{name}")
def static_file(request: Request, name: str):
    if name not in PUBLIC_FILES | PRIVATE_FILES:
        raise HTTPException(status_code=404)
    if name in PRIVATE_FILES:
        require_login(request)
    return web_file(name)


class Toggle(BaseModel):
    enabled: bool


class Prefix(BaseModel):
    prefix: str = Field(pattern=r"^[^\s`]{1,5}$")


class Status(BaseModel):
    status: str = Field(min_length=1, max_length=128)


class Message(BaseModel):
    channel_id: int
    content: str = Field(default="", max_length=2000)


class Liaison(BaseModel):
    code: str = Field(min_length=1, max_length=2000)
    bot_url: str = Field(max_length=300)


class ShamelessForm(BaseModel):
    """Champs de `ShamelessSettings` réglables sur la page Shameless."""

    guild_id: int | None
    announce_channel_id: int | None
    vote_channel_id: int | None
    pronostics_channel_id: int | None
    clips_channel_id: int | None
    spectator_channel_id: int | None
    ranks_channel_id: int | None
    links_enabled: bool
    announces_enabled: bool
    votes_enabled: bool
    pronostics_enabled: bool
    clips_enabled: bool
    roles_enabled: bool
    ranks_enabled: bool


TEXT_NAMES = {
    "announce_channel_id": "Salon des annonces",
    "vote_channel_id": "Salon des votes",
    "pronostics_channel_id": "Salon des pronostics",
    "clips_channel_id": "Salon des clips",
    "spectator_channel_id": "Salon du lien spectateur",
    "ranks_channel_id": "Salon des changements de cost",
}


class Target(BaseModel):
    user_id: int = Field(gt=0, lt=2**63)
    name: str = Field(default="", max_length=40)


async def on_bot(request: Request, coro, timeout: float = TIMEOUT_SECONDS):
    try:
        return await run_on_bot_loop(request.app.state.bot, coro, timeout)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Discord ne répond pas, réessaie.")


def avatar_url(bot, user_id: int) -> str | None:
    user = bot.get_user(user_id)
    return user.display_avatar.with_size(64).url if user else None


def list_commands(bot) -> list[dict]:
    commands = [c for c in bot.walk_commands() if not c.hidden]
    return [
        {"name": c.qualified_name, "usage": c.usage or c.signature, "help": c.help or ""}
        for c in sorted(commands, key=lambda c: c.qualified_name)
    ]


def exchange_cog(bot, kind: str):
    if kind not in KINDS:
        raise HTTPException(status_code=404)
    return bot.get_cog(KINDS[kind].title.replace(" ", ""))


async def read_exchanges(bot) -> dict:
    """Pour l'accueil : ce qui est activé, et les tirages dont des MP ne sont pas arrivés."""
    result = {}
    for kind in KINDS:
        store, late = exchange_cog(bot, kind).store, []
        for guild in bot.guilds:
            draw = await asyncio.to_thread(store.latest, kind, guild.id)
            people = await asyncio.to_thread(store.people, draw.id) if draw and draw.status == "open" else []
            if failed := sum(p.known and not p.sent for p in people):
                late.append({"guild": guild.name, "count": failed})
        last = await asyncio.to_thread(store.latest, kind)
        result[kind] = {"enabled": await asyncio.to_thread(store.is_enabled, kind), "late": late, "guild": str(last.guild_id) if last else None}
    return result


async def read_state(bot, settings) -> dict:
    troll = bot.get_cog("Troll")
    guilds = []
    for guild in sorted(bot.guilds, key=lambda g: g.name.lower()):
        guilds.append({
            "id": str(guild.id),
            "name": guild.name,
            "icon": guild.icon.with_size(128).url if guild.icon else None,
            "members": guild.member_count,
            "in_voice": sum(len(channel.members) for channel in guild.voice_channels),
            "joined_at": guild.me.joined_at.timestamp() if guild.me and guild.me.joined_at else None,
            "shameless": guild.id == settings.shameless.guild_id,
        })
    return {
        "bot": {
            "online": bot.is_ready(),
            "started_at": bot.started_at,
            "latency_ms": round(bot.latency * 1000) if math.isfinite(bot.latency) else None,
            "status": bot.store.status() or settings.discord.status,
            "invite": discord.utils.oauth_url(bot.user.id, permissions=INVITE_PERMISSIONS) if bot.user else None,
        },
        "prefix": bot.command_prefix,
        "commands": list_commands(bot),
        "guilds": guilds,
        "troll": {
            "enabled": troll.enabled,
            "targets": [{"id": str(user_id), "name": name, "avatar": avatar_url(bot, user_id)}
                        for user_id, name in troll.targets.items()],
        },
        "exchanges": await read_exchanges(bot),
        "journal": await asyncio.to_thread(bot.store.journal),
        "command_uses": await asyncio.to_thread(bot.store.command_uses),
    }


@api.get("/state")
async def get_state(request: Request):
    return await on_bot(request, read_state(request.app.state.bot, request.app.state.settings))


@api.put("/prefix", status_code=204)
async def set_prefix(request: Request, body: Prefix):
    await on_bot(request, request.app.state.bot.set_prefix(body.prefix))


@api.put("/status", status_code=204)
async def set_status(request: Request, body: Status):
    await on_bot(request, request.app.state.bot.set_status(body.status))


@api.put("/troll", status_code=204)
async def set_troll(request: Request, body: Toggle):
    await on_bot(request, request.app.state.bot.get_cog("Troll").set_enabled(body.enabled))


@api.post("/targets", status_code=204)
async def add_target(request: Request, body: Target):
    bot = request.app.state.bot

    async def add():
        user = await bot.fetch_user(body.user_id)
        return await bot.get_cog("Troll").add_target(user, body.name.strip())

    try:
        added = await on_bot(request, add())
    except discord.NotFound:
        raise HTTPException(status_code=404, detail="Aucun compte Discord avec cet ID.")
    if not added:
        raise HTTPException(status_code=400, detail="Un bot ne peut pas être une target.")


@api.delete("/targets/{user_id}", status_code=204)
async def remove_target(request: Request, user_id: int):
    await on_bot(request, request.app.state.bot.get_cog("Troll").remove_target(user_id))


def find_guild(request: Request, guild_id: int) -> discord.Guild:
    guild = request.app.state.bot.get_guild(guild_id)
    if guild is None:
        raise HTTPException(status_code=404, detail="Le bot n'est pas sur ce serveur.")
    return guild


def can_write(guild: discord.Guild, channel) -> bool:
    permissions = channel.permissions_for(guild.me)
    return permissions.view_channel and permissions.send_messages


def file_limit(guild: discord.Guild) -> int:
    """Taille maximale d'un fichier. Discord est passé à 10 Mo sans boost de niveau 2 ; discord.py annonce encore 25."""
    return guild.filesize_limit if guild.premium_tier >= 2 else 10 * MB


async def read_message(request: Request, limit: int) -> tuple[Message, list[UploadFile]]:
    """Le formulaire, lu ici et pas en paramètre de la route : FastAPI le recevrait en entier avant de vérifier la session."""
    size = request.headers.get("content-length", "")
    if not size.isdecimal():
        raise HTTPException(status_code=411, detail="Taille de l'envoi inconnue.")
    if int(size) > MAX_FILES * limit + MB:
        raise HTTPException(status_code=413, detail=f"Fichiers trop lourds : {limit // MB} Mo maximum chacun.")
    form = await request.form(max_files=MAX_FILES, max_fields=5)
    try:
        body = Message.model_validate({k: v for k, v in form.items() if isinstance(v, str)})
    except ValidationError:
        raise HTTPException(status_code=422, detail="Choisis un salon, et un message de 2000 caractères au plus.")
    files = [f for f in form.getlist("files") if isinstance(f, UploadFile) and f.filename]
    for file in files:
        if not (file.content_type or "").startswith(("image/", "video/")):
            raise HTTPException(status_code=400, detail=f"{file.filename} n'est ni une image, ni une vidéo.")
        if file.size > limit:
            raise HTTPException(status_code=413, detail=f"{file.filename} est trop lourd : {limit // MB} Mo maximum sur ce serveur.")
    return body, files


@api.get("/guilds/{guild_id}")
async def get_guild(request: Request, guild_id: int):
    guild = find_guild(request, guild_id)

    async def read():
        return {
            "channels": [{"id": str(c.id), "name": c.name} for c in guild.text_channels if can_write(guild, c)],
            "voice": [
                {"name": c.name, "members": [{"name": m.display_name, "avatar": m.display_avatar.with_size(64).url} for m in c.members]}
                for c in guild.voice_channels if c.members
            ],
            "file_limit": file_limit(guild),
        }

    return await on_bot(request, read())


@api.post("/guilds/{guild_id}/messages", status_code=204)
async def send_message(request: Request, guild_id: int):
    guild = find_guild(request, guild_id)
    body, files = await read_message(request, file_limit(guild))
    channel = next((c for c in guild.text_channels if c.id == body.channel_id), None)
    if channel is None or not can_write(guild, channel):
        raise HTTPException(status_code=400, detail="Le bot ne peut pas écrire dans ce salon.")
    if not body.content.strip() and not files:
        raise HTTPException(status_code=400, detail="Le message est vide.")
    if files and not channel.permissions_for(guild.me).attach_files:
        raise HTTPException(status_code=400, detail="Le bot n'a pas la permission « Joindre des fichiers » dans ce salon.")
    # Les personnes sont notifiées, jamais @everyone ni un rôle : trop facile à déclencher par erreur
    mentions = discord.AllowedMentions(everyone=False, roles=False, users=True)
    try:
        attached = [discord.File(f.file, f.filename) for f in files]
        await on_bot(request, channel.send(body.content, files=attached, allowed_mentions=mentions), UPLOAD_TIMEOUT_SECONDS)
    except discord.HTTPException as error:
        raise HTTPException(status_code=502, detail=f"Discord a refusé le message : {error.text or error.status}")
    logger.info("message envoyé depuis le site dans #%s (%s)", channel.name, guild.name)


# =========================
# ÉCHANGES (Secret Santa, Secret Aid)
# =========================

LINE = Field(default="", max_length=300)


class Signups(BaseModel):
    message_url: str = Field(max_length=300)
    emoji: str = Field(min_length=1, max_length=100)


class NewSignup(BaseModel):
    channel_id: int
    name: str = Field(min_length=1, max_length=60, pattern=r"\S")
    hours: int = Field(default=SIGNUP_HOURS, ge=1, le=MAX_SIGNUP_HOURS)
    text: str = Field(default=SIGNUP_TEXT, max_length=500)


class NewVote(BaseModel):
    channel_id: int
    dates: list[str] = Field(max_length=50)
    hours: int = Field(default=SIGNUP_HOURS, ge=1, le=MAX_SIGNUP_HOURS)


class Infos(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"\S")
    budget: str = LINE
    delivery: str = LINE
    date: str = LINE
    place: str = LINE


class NewDraw(Infos):
    user_ids: list[int] = Field(max_length=500)
    avoid: list[int] = Field(default=[], max_length=200)
    manual: bool = False  # un tirage passé, à compléter à la main : rien n'est tiré ni envoyé


class ExchangeMessage(BaseModel):
    template: Literal["libre", "infos", "question"]
    content: str = Field(default="", max_length=2000)
    user_ids: list[int] = Field(default=[], max_length=500)


class Pairs(BaseModel):
    pairs: dict[int, int | None]


async def on_exchange(request: Request, coro):
    try:
        return await on_bot(request, coro)
    except ExchangeError as error:
        raise HTTPException(status_code=409, detail=str(error))


def in_background(request: Request, coro) -> None:
    """Sans attendre : l'envoi peut durer, et l'annuler en route enverrait un MP deux fois."""
    async def run():
        try:
            await coro
        except Exception:
            logger.exception("échange : envoi depuis le site interrompu")

    asyncio.run_coroutine_threadsafe(run(), request.app.state.bot.runtime_loop)


async def exchange_draw(request: Request, draw_id: int, *, status: str | None = None, sending: bool = False):
    """Le cog et le tirage. `sending` : l'action envoie des MP, donc l'échange doit être activé et libre."""
    bot = request.app.state.bot
    draw = await asyncio.to_thread(exchange_cog(bot, "santa").store.draw, draw_id)
    if draw is None or (sending and bot.get_guild(draw.guild_id) is None):
        raise HTTPException(status_code=404, detail="Ce tirage n'existe plus.")
    cog = exchange_cog(bot, draw.kind)
    if status and draw.status != status:
        raise HTTPException(status_code=409, detail="Ce tirage est déjà clôturé ou annulé." if status == "open" else "Clôture d'abord ce tirage.")
    if sending:
        await check_can_send(cog, draw.guild_id)
    return cog, draw


async def check_can_send(cog, guild_id: int) -> None:
    if not await asyncio.to_thread(cog.store.is_enabled, cog.kind.key):
        raise HTTPException(status_code=409, detail=f"{cog.kind.title} est désactivé. Active-le en haut de la page.")
    if cog.is_sending(guild_id):
        raise HTTPException(status_code=409, detail="Un envoi est déjà en cours.")


def show_draw(bot, store, draw: Draw) -> dict:
    """Ce que la page sait d'un tirage. `offers` (qui offre à qui) seulement s'il est clôturé."""
    pairs = store.pairs(draw.id) if draw.status == "closed" else None
    guild = bot.get_guild(draw.guild_id)
    return {
        "guild_id": str(draw.guild_id), "guild": guild.name if guild else "quitté",
        "id": draw.id, "kind": draw.kind, "name": draw.name, "status": draw.status, "manual": draw.manual, "created_at": draw.created_at,
        "budget": draw.budget, "delivery": draw.delivery, "date": draw.date, "place": draw.place,
        "people": [{
            "id": str(p.id), "name": p.name, "sent": p.sent, "informed": p.informed, "known": p.known,
            **({"offers": str(pairs[p.id]) if p.id in pairs else None} if pairs is not None else {}),
        } for p in store.people(draw.id)],
    }


def show_vote(store, draw: Draw) -> dict | None:
    vote = store.last_vote(draw.id)
    if vote is None:
        return None
    ballots = store.ballots(vote.id)
    return {"open": not vote.closed, "ends_at": vote.ends_at, "voters": sum(any(b) for b in ballots.values()), "leading": ", ".join(filter(None, vote_result(vote, ballots)))}


def show_signup(store, guild, signup: Signup) -> dict:
    channel = next((c.name for c in guild.text_channels if c.id == signup.channel_id), None)
    return {"id": signup.id, "name": signup.name, "budget": signup.budget, "delivery": signup.delivery, "date": signup.date, "place": signup.place,
            "open": not signup.closed, "ends_at": signup.ends_at, "channel": channel,
            "people": [{"id": str(p.id), "name": p.name} for p in store.signup_people(signup.id)]}


@api.get("/exchanges/{kind}/{guild_id}")
async def get_exchange(request: Request, kind: str, guild_id: int):
    guild = find_guild(request, guild_id)
    bot = request.app.state.bot
    cog = exchange_cog(bot, kind)

    def read():
        draws = [show_draw(bot, cog.store, d) for d in cog.store.draws()]
        latest = cog.store.latest(kind, guild.id)
        signup = cog.store.pending_signup(kind, guild.id)
        return {
            "signup": show_signup(cog.store, guild, signup) if signup else None,
            "signup_text": SIGNUP_TEXT,
            "reveal": cog.kind.reveal,
            "vote": show_vote(cog.store, latest) if latest and latest.status == "open" else None,
            "enabled": cog.store.is_enabled(kind),
            "emoji": cog.kind.emoji,
            "sending": cog.is_sending(guild.id),
            "report": cog.reports.get(guild.id),
            "current": latest.id if latest and latest.status == "open" else None,
            "draws": draws,  # des deux échanges et de tous les serveurs : l'historique choisit
            # Un ancien Secret Santa peut servir à éviter des binômes au Secret Aid, et l'inverse
            "avoidable": [{"id": d["id"], "guild_id": d["guild_id"], "guild": d["guild"], "name": d["name"], "kind": d["kind"], "known": sum(p["known"] for p in d["people"]), "total": len(d["people"])}
                          for d in draws if d["status"] != "cancelled"],
        }

    latest = await asyncio.to_thread(cog.store.latest, kind, guild.id)
    preview = (await cog.infos_message(latest))["embed"].description if latest else ""
    return {**await asyncio.to_thread(read), "infos_preview": preview, "next_name": await cog.free_name(guild.id)}


@api.put("/exchanges/{kind}", status_code=204)
async def set_exchange(request: Request, kind: str, body: Toggle):
    await asyncio.to_thread(exchange_cog(request.app.state.bot, kind).store.set_enabled, kind, body.enabled)


@api.post("/exchanges/{kind}/{guild_id}/signups")
async def get_signups(request: Request, kind: str, guild_id: int, body: Signups):
    exchange_cog(request.app.state.bot, kind)
    participants, skipped = await on_exchange(request, read_signups(find_guild(request, guild_id), body.message_url, body.emoji))
    return {"ids": [str(p.id) for p in participants], "skipped": skipped}


def find_channel(guild, channel_id: int):
    channel = next((c for c in guild.text_channels if c.id == channel_id), None)
    if channel is None:
        raise HTTPException(status_code=409, detail="Ce salon n'existe plus. Recharge la page.")
    return channel


@api.post("/exchanges/{kind}/{guild_id}/inscription", status_code=204)
async def open_signup(request: Request, kind: str, guild_id: int, body: NewSignup):
    guild, cog = find_guild(request, guild_id), exchange_cog(request.app.state.bot, kind)
    channel = find_channel(guild, body.channel_id)
    await check_can_send(cog, guild.id)
    await on_exchange(request, cog.open_signup(guild, channel, body.name.strip(), body.hours, body.text.strip()))


@api.post("/exchanges/{kind}/{guild_id}/inscription/close", status_code=204)
async def close_signup(request: Request, kind: str, guild_id: int):
    guild, cog = find_guild(request, guild_id), exchange_cog(request.app.state.bot, kind)
    signup = await asyncio.to_thread(cog.store.pending_signup, kind, guild.id)
    if signup is None:
        raise HTTPException(status_code=409, detail="Ces inscriptions sont déjà fermées.")
    await on_exchange(request, cog.close_signup(signup))


@api.post("/exchanges/{kind}/{guild_id}/draws", status_code=202)
async def create_draw(request: Request, kind: str, guild_id: int, body: NewDraw):
    guild, cog = find_guild(request, guild_id), exchange_cog(request.app.state.bot, kind)
    members = {m.id: m for m in guild.members if not m.bot}
    if any(user_id not in members for user_id in body.user_ids):
        raise HTTPException(status_code=409, detail="Une personne choisie n'est plus sur le serveur. Recharge la page.")
    people = [Participant(user_id, members[user_id].name) for user_id in dict.fromkeys(body.user_ids)]
    if len(people) < 2:
        raise HTTPException(status_code=409, detail="Choisis au moins 2 participants.")
    infos = {"budget": body.budget.strip(), "delivery": body.delivery.strip(), "date": body.date.strip(), "place": body.place.strip()}
    if body.manual:
        await asyncio.to_thread(lambda: cog.store.create(kind, guild.id, body.name.strip(), people, {}, manual=True, **infos))
        return
    await check_can_send(cog, guild.id)
    known = {d.id for d in await asyncio.to_thread(cog.store.draws)}  # une personne garde son ID d'un serveur à l'autre
    if not known.issuperset(body.avoid):
        raise HTTPException(status_code=409, detail="Un des tirages à éviter n'existe plus. Recharge la page.")
    draw = await on_exchange(request, cog.create_draw(guild.id, body.name.strip(), people, body.avoid, **infos))
    in_background(request, cog.send_gifts(draw))


@api.post("/draws/{draw_id}/vote", status_code=204)
async def open_vote(request: Request, draw_id: int, body: NewVote):
    cog, draw = await exchange_draw(request, draw_id, status="open", sending=True)
    guild = find_guild(request, draw.guild_id)
    channel = find_channel(guild, body.channel_id)
    await on_exchange(request, cog.open_vote(guild, channel, draw, body.dates, body.hours))


@api.post("/draws/{draw_id}/vote/close", status_code=204)
async def close_vote(request: Request, draw_id: int):
    cog, draw = await exchange_draw(request, draw_id, status="open")
    vote = await asyncio.to_thread(cog.store.last_vote, draw.id)
    if vote is None:
        raise HTTPException(status_code=409, detail="Aucun vote ouvert.")
    await on_exchange(request, cog.close_vote(vote))


@api.put("/draws/{draw_id}/infos", status_code=204)
async def set_infos(request: Request, draw_id: int, body: Infos):
    cog, draw = await exchange_draw(request, draw_id)
    await asyncio.to_thread(cog.store.set_infos, draw.id, body.name.strip(), body.budget.strip(), body.delivery.strip(), body.date.strip(), body.place.strip())


@api.put("/exchanges/{kind}/{guild_id}/inscription", status_code=204)
async def set_signup_infos(request: Request, kind: str, guild_id: int, body: Infos):
    guild, cog = find_guild(request, guild_id), exchange_cog(request.app.state.bot, kind)
    signup = await asyncio.to_thread(cog.store.pending_signup, kind, guild.id)
    if signup is None:
        raise HTTPException(status_code=409, detail="Ces inscriptions ont déjà servi. Recharge la page.")
    await asyncio.to_thread(cog.store.set_signup_infos, signup.id, body.name.strip(), body.budget.strip(), body.delivery.strip(), body.date.strip(), body.place.strip())


@api.post("/draws/{draw_id}/messages", status_code=202)
async def message_participants(request: Request, draw_id: int, body: ExchangeMessage):
    cog, draw = await exchange_draw(request, draw_id, sending=True)
    if draw.manual or draw.status == "cancelled":
        raise HTTPException(status_code=409, detail="Ce tirage n'a pas de participants à contacter.")
    if body.template == "infos":
        in_background(request, cog.send_infos(draw, everyone=True))
    elif body.template == "question":
        in_background(request, cog.send_question(draw, request.app.state.bot.command_prefix))
    elif not body.content.strip():
        raise HTTPException(status_code=409, detail="Le message est vide.")
    elif not body.user_ids:
        raise HTTPException(status_code=409, detail="Choisis au moins une personne.")
    else:
        in_background(request, cog.send_message(draw, "message", {"content": body.content}, set(body.user_ids)))


@api.post("/draws/{draw_id}/retry", status_code=202)
async def retry_draw(request: Request, draw_id: int):
    cog, draw = await exchange_draw(request, draw_id, status="open", sending=True)
    in_background(request, cog.send_gifts(draw))


@api.post("/draws/{draw_id}/close", status_code=204)
async def close_draw(request: Request, draw_id: int):
    cog, draw = await exchange_draw(request, draw_id, status="open")
    await on_exchange(request, cog.finish(draw, "closed"))


@api.post("/draws/{draw_id}/cancel", status_code=202)
async def cancel_draw(request: Request, draw_id: int):
    cog, draw = await exchange_draw(request, draw_id, status="open")
    await on_exchange(request, cog.finish(draw, "cancelled"))
    in_background(request, cog.send_cancelled(draw))


@api.put("/draws/{draw_id}/pairs", status_code=204)
async def set_pairs(request: Request, draw_id: int, body: Pairs):
    cog, draw = await exchange_draw(request, draw_id, status="closed")

    def save():
        check_pairs(cog.store.people(draw.id), {**cog.store.pairs(draw.id), **body.pairs})
        cog.store.set_pairs(draw.id, body.pairs)

    try:
        await asyncio.to_thread(save)
    except ExchangeError as error:
        raise HTTPException(status_code=409, detail=str(error))


@api.delete("/draws/{draw_id}", status_code=204)
async def delete_draw(request: Request, draw_id: int):
    cog, draw = await exchange_draw(request, draw_id)
    if not await asyncio.to_thread(cog.store.delete_manual, draw.id):
        raise HTTPException(status_code=409, detail="Seul un tirage ajouté à la main peut être supprimé.")


@api.delete("/guilds/{guild_id}", status_code=204)
async def leave_guild(request: Request, guild_id: int):
    await on_bot(request, find_guild(request, guild_id).leave())


@api.get("/shameless")
async def get_shameless(request: Request):
    bot, shameless = request.app.state.bot, request.app.state.settings.shameless

    async def read():
        def channels(items):
            return [{"id": str(c.id), "name": c.name} for c in items]

        values = {name: getattr(shameless, name) for name in ShamelessForm.model_fields}
        return {
            # Jamais les clés : seulement si elles sont là
            "linked": all((shameless.api_url, shameless.bot_api_key, shameless.webhook_secret, shameless.bot_to_api_key)),
            "web_url": shameless.web_url,
            "settings": {k: str(v) if v is not None and k.endswith("_id") else v for k, v in values.items()},
            "guilds": [
                {"id": str(g.id), "name": g.name, "text": channels(g.text_channels)}
                for g in sorted(bot.guilds, key=lambda g: g.name.lower())
            ],
        }

    return await on_bot(request, read())


@api.get("/shameless/health")
async def get_shameless_health(request: Request):
    return await read_health(request.app.state.bot, request.app.state.settings.shameless)


@api.post("/shameless/liaison", status_code=204)
async def link_shameless(request: Request, body: Liaison):
    try:
        values = await exchange_code(body.code, body.bot_url)
    except LiaisonError as error:
        raise HTTPException(status_code=400, detail=str(error))
    try:
        await on_bot(request, request.app.state.bot.set_shameless(values))
    except (sqlite3.Error, HTTPException):  # le code a servi : le recoller ne marcherait pas
        logger.exception("Shameless : liaison reçue mais pas enregistrée")
        raise HTTPException(status_code=500, detail=f"La liaison n'a pas pu être enregistrée. {NEW_CODE}")
    request.app.state.bot.shameless_last_call = None  # l'appel noté utilisait les anciennes clés
    logger.info("Shameless : bot lié depuis le site")


def check_channels(bot, form: ShamelessForm) -> None:
    """Refuse un salon absent du serveur choisi ou du mauvais type."""
    guild = bot.get_guild(form.guild_id) if form.guild_id else None
    if form.guild_id and guild is None:
        raise HTTPException(status_code=400, detail="Le bot n'est pas sur ce serveur.")
    known = {channel.id for channel in guild.text_channels} if guild else set()
    for field, label in TEXT_NAMES.items():
        channel_id = getattr(form, field)
        if channel_id is None or channel_id in known:
            continue
        if guild is None:
            raise HTTPException(status_code=400, detail="Choisis d'abord un serveur.")
        raise HTTPException(status_code=400, detail=f"{label} : introuvable sur {guild.name}, choisis-en un autre.")


@api.put("/shameless", status_code=204)
async def set_shameless(request: Request, body: ShamelessForm):
    bot = request.app.state.bot

    async def save():
        check_channels(bot, body)
        await bot.set_shameless(body.model_dump())

    await on_bot(request, save())
    logger.info("Shameless : réglages modifiés depuis le site")


@api.get("/guilds/{guild_id}/members")
async def get_members(request: Request, guild_id: int):
    """Les personnes à choisir, pour un test ou un échange."""
    guild = find_guild(request, guild_id)

    async def read():
        people = sorted((m for m in guild.members if not m.bot), key=lambda m: m.name.lower())
        return [{"id": str(m.id), "name": m.name, "note": m.display_name if m.display_name.lower() != m.name else ""} for m in people]

    return await on_bot(request, read())


@api.post("/shameless/tests/{name}")
async def run_shameless_test(request: Request, name: str, body: EssaiForm):
    if name not in TESTS:
        raise HTTPException(status_code=404, detail="Test inconnu.")
    return await run_test(request, f"Shameless : test « {name} »", TESTS[name](request.app.state.bot, request.app.state.settings.shameless, body))


@api.post("/exchanges/{kind}/{guild_id}/tests/{name}")
async def run_exchange_test(request: Request, kind: str, guild_id: int, name: str, body: EssaiForm):
    guild, cog = find_guild(request, guild_id), exchange_cog(request.app.state.bot, kind)
    if name not in EXCHANGE_TESTS:
        raise HTTPException(status_code=404, detail="Test inconnu.")
    return await run_test(request, f"{cog.kind.title} : test « {name} »", EXCHANGE_TESTS[name](cog, guild, body))


async def run_test(request: Request, label: str, coro) -> dict:
    try:
        text = await on_bot(request, coro)
    except EssaiError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except (discord.NotFound, discord.Forbidden):
        raise HTTPException(status_code=400, detail="Discord refuse : salon supprimé, ou permission manquante.")
    except (discord.HTTPException, aiohttp.ClientError, OSError):
        raise HTTPException(status_code=502, detail="Discord ne répond pas bien, réessaie dans un instant.")
    logger.info("%s lancé depuis le site", label)
    return {"text": text}


router.include_router(api)
