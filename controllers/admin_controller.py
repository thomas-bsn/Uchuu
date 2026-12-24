"""Page d'administration `/admin`, pour le propriétaire du bot. Désactivée sans WEB_PASSWORD."""
import asyncio
import hmac
from pathlib import Path

import discord
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from controllers.shameless_controller import require_bot_ready, run_on_bot_loop
from services.journal import journal

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src https://cdn.discordapp.com; frame-ancestors 'none'",
    "Cache-Control": "no-store",
}
TIMEOUT_SECONDS = 15

basic = HTTPBasic(auto_error=False)


def require_admin(request: Request, credentials: HTTPBasicCredentials | None = Depends(basic)):
    expected = request.app.state.settings.internal_api.web_password
    if not expected:
        raise HTTPException(status_code=404)
    if credentials is None or not hmac.compare_digest(credentials.password.encode(), expected.encode()):
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Uchuu"'})
    # Le navigateur renvoie le mot de passe tout seul : un autre site ne peut pas poser cet en-tête (CSRF)
    if request.method != "GET" and request.headers.get("x-uchuu") != "1":
        raise HTTPException(status_code=403)


router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)], include_in_schema=False)
api = APIRouter(prefix="/api", dependencies=[Depends(require_bot_ready)])


@router.get("")
def page():
    return FileResponse(WEB_DIR / "index.html", headers=SECURITY_HEADERS)


@router.get("/app.js")
def script():
    return FileResponse(WEB_DIR / "app.js", headers=SECURITY_HEADERS)


@router.get("/style.css")
def style():
    return FileResponse(WEB_DIR / "style.css", headers=SECURITY_HEADERS)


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
            "icon": guild.icon.with_size(64).url if guild.icon else None,
            "members": guild.member_count,
            "joined_at": guild.me.joined_at.timestamp() if guild.me and guild.me.joined_at else None,
            "shameless": guild.id == shameless.guild_id,
            "santa": progress,
        })
    return {
        "bot": {"name": str(bot.user) if bot.user else None, "online": bot.is_ready()},
        "prefix": bot.command_prefix,
        "guilds": guilds,
        "troll": {
            "enabled": troll.enabled,
            "targets": [{"id": str(user_id), "name": name} for user_id, name in troll.targets.items()],
        },
        "santa": {"enabled": await asyncio.to_thread(santa.store.is_enabled)},
        # Réglés par les variables SHAMELESS_* : affichés, pas modifiables ici
        "shameless": [
            {"name": "Annonces et récaps", "active": bool(shameless.announce_channel_id)},
            {"name": "Votes MVP / DOFD", "active": bool(shameless.vote_channel_id)},
            {"name": "Pronostics", "active": bool(shameless.pronostics_channel_id)},
            {"name": "Clips", "active": bool(shameless.clips_channel_id)},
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
