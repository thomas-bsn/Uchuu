"""Page d'administration `/admin`, pour le propriétaire du bot. Désactivée sans WEB_PASSWORD."""
import asyncio
import hmac
import logging
import math
import sqlite3
import time
from pathlib import Path

import aiohttp
import discord
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from controllers.shameless_controller import require_bot_ready, run_on_bot_loop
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
INVITE_PERMISSIONS = discord.Permissions(
    view_channel=True, send_messages=True, embed_links=True, attach_files=True, add_reactions=True,
    read_message_history=True, manage_messages=True, mention_everyone=True, connect=True, move_members=True,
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
    content: str = Field(min_length=1, max_length=2000)


class Liaison(BaseModel):
    code: str = Field(min_length=1, max_length=2000)
    bot_url: str = Field(max_length=300)


class ShamelessForm(BaseModel):
    """Champs de `ShamelessSettings` réglables sur la page Shameless."""

    guild_id: int | None
    team1_voice_id: int | None
    team2_voice_id: int | None
    announce_channel_id: int | None
    vote_channel_id: int | None
    pronostics_channel_id: int | None
    clips_channel_id: int | None
    spectator_channel_id: int | None
    moves_enabled: bool
    links_enabled: bool
    announces_enabled: bool
    votes_enabled: bool
    pronostics_enabled: bool
    clips_enabled: bool


VOICE_NAMES = {"team1_voice_id": "Vocal Équipe A", "team2_voice_id": "Vocal Équipe B"}
TEXT_NAMES = {
    "announce_channel_id": "Salon des annonces",
    "vote_channel_id": "Salon des votes",
    "pronostics_channel_id": "Salon des pronostics",
    "clips_channel_id": "Salon des clips",
    "spectator_channel_id": "Salon du lien spectateur",
}


class Target(BaseModel):
    user_id: int = Field(gt=0, lt=2**63)
    name: str = Field(default="", max_length=40)


async def on_bot(request: Request, coro):
    try:
        return await run_on_bot_loop(request.app.state.bot, coro, TIMEOUT_SECONDS)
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


async def read_state(bot, settings) -> dict:
    troll, santa = bot.get_cog("Troll"), bot.get_cog("SecretSanta")
    guilds = []
    for guild in sorted(bot.guilds, key=lambda g: g.name.lower()):
        draw = await asyncio.to_thread(santa.store.latest_draw, guild.id)
        progress = None
        if draw:
            sent, waiting = await asyncio.to_thread(santa.store.progress, guild.id, draw[0])
            progress = {"year": draw[0], "sent": sent, "total": sent + len(waiting)}
        guilds.append({
            "id": str(guild.id),
            "name": guild.name,
            "icon": guild.icon.with_size(128).url if guild.icon else None,
            "members": guild.member_count,
            "in_voice": sum(len(channel.members) for channel in guild.voice_channels),
            "joined_at": guild.me.joined_at.timestamp() if guild.me and guild.me.joined_at else None,
            "shameless": guild.id == settings.shameless.guild_id,
            "santa": progress,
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
        "santa": {"enabled": await asyncio.to_thread(santa.store.is_enabled)},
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


@api.put("/santa", status_code=204)
async def set_santa(request: Request, body: Toggle):
    await asyncio.to_thread(request.app.state.bot.get_cog("SecretSanta").store.set_enabled, body.enabled)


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


@api.get("/guilds/{guild_id}")
async def get_guild(request: Request, guild_id: int):
    guild = find_guild(request, guild_id)
    santa = request.app.state.bot.get_cog("SecretSanta")

    async def read():
        participants, waiting = [], set()
        if draw := await asyncio.to_thread(santa.store.latest_draw, guild.id):
            participants = await asyncio.to_thread(santa.store.participants, guild.id, draw[0])
            waiting = {giver for giver, _ in (await asyncio.to_thread(santa.store.progress, guild.id, draw[0]))[1]}
        return {
            "channels": [{"id": str(c.id), "name": c.name} for c in guild.text_channels if can_write(guild, c)],
            "voice": [
                {"name": c.name, "members": [{"name": m.display_name, "avatar": m.display_avatar.with_size(64).url} for m in c.members]}
                for c in guild.voice_channels if c.members
            ],
            # Seulement qui a reçu son MP : jamais qui offre à qui
            "santa": {
                "sending": santa.is_sending(guild.id),
                "participants": [{"name": name, "sent": giver not in waiting} for giver, name in participants],
            },
        }

    return await on_bot(request, read())


@api.post("/guilds/{guild_id}/messages", status_code=204)
async def send_message(request: Request, guild_id: int, body: Message):
    guild = find_guild(request, guild_id)
    channel = next((c for c in guild.text_channels if c.id == body.channel_id), None)
    if channel is None or not can_write(guild, channel):
        raise HTTPException(status_code=400, detail="Le bot ne peut pas écrire dans ce salon.")
    if not body.content.strip():
        raise HTTPException(status_code=400, detail="Le message est vide.")
    # Les personnes sont notifiées, jamais @everyone ni un rôle : trop facile à déclencher par erreur
    mentions = discord.AllowedMentions(everyone=False, roles=False, users=True)
    try:
        await on_bot(request, channel.send(body.content, allowed_mentions=mentions))
    except discord.HTTPException as error:
        raise HTTPException(status_code=502, detail=f"Discord a refusé le message : {error.text or error.status}")
    logger.info("message envoyé depuis le site dans #%s (%s)", channel.name, guild.name)


@api.post("/guilds/{guild_id}/santa/retry", status_code=202)
async def retry_santa(request: Request, guild_id: int):
    guild = find_guild(request, guild_id)
    bot = request.app.state.bot
    santa = bot.get_cog("SecretSanta")
    if not await asyncio.to_thread(santa.store.is_enabled):
        raise HTTPException(status_code=409, detail="Le Secret Santa est coupé. Réactive-le dans Modules.")
    draw = await asyncio.to_thread(santa.store.latest_draw, guild.id)
    if draw is None:
        raise HTTPException(status_code=404, detail="Aucun tirage sur ce serveur.")
    if santa.is_sending(guild.id):
        raise HTTPException(status_code=409, detail="Un envoi est déjà en cours.")

    async def resend():
        try:
            await santa.resend_failed(guild.id, draw[0])
        except Exception:
            logger.exception("secret santa : relance depuis le site interrompue")

    # Sans attendre : l'envoi peut durer, et l'annuler en route enverrait un MP deux fois
    asyncio.run_coroutine_threadsafe(resend(), bot.runtime_loop)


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
                {"id": str(g.id), "name": g.name, "voice": channels(g.voice_channels), "text": channels(g.text_channels)}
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
    for names, kind in ((VOICE_NAMES, "voice_channels"), (TEXT_NAMES, "text_channels")):
        known = {channel.id for channel in getattr(guild, kind)} if guild else set()
        for field, label in names.items():
            channel_id = getattr(form, field)
            if channel_id is None or channel_id in known:
                continue
            if guild is None:
                raise HTTPException(status_code=400, detail="Choisis d'abord un serveur.")
            raise HTTPException(status_code=400, detail=f"{label} : introuvable sur {guild.name}, choisis-en un autre.")
    if form.team1_voice_id and form.team1_voice_id == form.team2_voice_id:
        raise HTTPException(status_code=400, detail="Les vocaux des deux équipes doivent être différents.")


@api.put("/shameless", status_code=204)
async def set_shameless(request: Request, body: ShamelessForm):
    bot = request.app.state.bot

    async def save():
        check_channels(bot, body)
        await bot.set_shameless(body.model_dump())

    await on_bot(request, save())
    logger.info("Shameless : réglages modifiés depuis le site")


@api.get("/shameless/members/{guild_id}")
async def get_members(request: Request, guild_id: int):
    """Les personnes à choisir pour un test."""
    guild = find_guild(request, guild_id)

    async def read():
        people = sorted((m for m in guild.members if not m.bot), key=lambda m: m.display_name.lower())
        return [{"id": str(m.id), "name": m.display_name} for m in people]

    return await on_bot(request, read())


@api.post("/shameless/tests/{name}")
async def run_shameless_test(request: Request, name: str, body: EssaiForm):
    if name not in TESTS:
        raise HTTPException(status_code=404, detail="Test inconnu.")
    try:
        text = await on_bot(request, TESTS[name](request.app.state.bot, request.app.state.settings.shameless, body))
    except EssaiError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except (discord.NotFound, discord.Forbidden):
        raise HTTPException(status_code=400, detail="Discord refuse : salon supprimé, ou permission manquante.")
    except (discord.HTTPException, aiohttp.ClientError, OSError):
        raise HTTPException(status_code=502, detail="Discord ne répond pas bien, réessaie dans un instant.")
    logger.info("Shameless : test « %s » lancé depuis le site", name)
    return {"text": text}


router.include_router(api)
