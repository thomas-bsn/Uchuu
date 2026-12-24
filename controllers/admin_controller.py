"""Page d'administration `/admin`, pour le propriétaire du bot. Désactivée sans WEB_PASSWORD."""
import asyncio
import hmac
import time
from pathlib import Path

import discord
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from controllers.shameless_controller import require_bot_ready, run_on_bot_loop
from services.journal import journal

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' https://cdn.discordapp.com; frame-ancestors 'none'",
    "Cache-Control": "no-store",
}
TIMEOUT_SECONDS = 15

COOKIE = "uchuu_session"
SESSION_SECONDS = 30 * 24 * 3600
# La page de connexion en a besoin avant d'avoir un cookie ; le reste est privé
PUBLIC_FILES = {"style.css", "login.js", "dela.woff2", "zen-400.woff2", "zen-700.woff2"}
PRIVATE_FILES = {"app.js", "logo.png"}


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
            "joined_at": guild.me.joined_at.timestamp() if guild.me and guild.me.joined_at else None,
            "shameless": guild.id == shameless.guild_id,
            "santa": progress,
        })
    return {
        "bot": {"name": str(bot.user) if bot.user else None, "online": bot.is_ready()},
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
        "journal": list(journal.entries)[::-1],
    }


@api.get("/state")
async def get_state(request: Request):
    return await on_bot(request, read_state(request.app.state.bot, request.app.state.settings))


@api.put("/prefix", status_code=204)
async def set_prefix(request: Request, body: Prefix):
    await on_bot(request, request.app.state.bot.set_prefix(body.prefix))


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


@api.delete("/guilds/{guild_id}", status_code=204)
async def leave_guild(request: Request, guild_id: int):
    guild = request.app.state.bot.get_guild(guild_id)
    if guild is None:
        raise HTTPException(status_code=404, detail="Le bot n'est pas sur ce serveur.")
    await on_bot(request, guild.leave())


router.include_router(api)
