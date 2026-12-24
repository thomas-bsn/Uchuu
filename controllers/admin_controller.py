"""Page d'administration `/admin`, pour le propriétaire du bot. Désactivée sans WEB_PASSWORD."""
import asyncio
import hmac
import logging
import math
import time
from pathlib import Path

import discord
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from controllers.shameless_controller import require_bot_ready, run_on_bot_loop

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
    shameless = settings.shameless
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
            "shameless": guild.id == shameless.guild_id,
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
        # Réglés par les variables SHAMELESS_* : affichés, pas modifiables ici
        "shameless": [
            {"name": "Annonces et récaps", "setting": "SHAMELESS_ANNOUNCE_CHANNEL_ID", "active": bool(shameless.announce_channel_id)},
            {"name": "Votes MVP / DOFD", "setting": "SHAMELESS_VOTE_CHANNEL_ID", "active": bool(shameless.vote_channel_id)},
            {"name": "Pronostics", "setting": "SHAMELESS_PRONOSTICS_CHANNEL_ID", "active": bool(shameless.pronostics_channel_id)},
            {"name": "Clips", "setting": "SHAMELESS_CLIPS_CHANNEL_ID", "active": bool(shameless.clips_channel_id)},
        ],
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


router.include_router(api)
