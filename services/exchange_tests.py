"""Les tests des pages Secret Santa et Secret Aid : les vrais messages, avec de faux noms.

Ils marchent même échange désactivé, pour regarder avant d'activer. Rien n'est enregistré ; seul le
tirage à blanc lit la base, et il ne dit jamais qui offrirait à qui.
"""
from __future__ import annotations

import asyncio

import discord

from services.exchanges import (
    DELIVERY,
    BUDGET,
    TEST_DRAW_ID,
    TEST_PEOPLE,
    Draw,
    ExchangeError,
    ask_message,
    cancelled_message,
    draw_pairs,
    gift_message,
    info_message,
    remind_message,
    send_dm,
    thanks_message,
)
from services.shameless_tests import EssaiError, EssaiForm, marked, test_member

NOTE = "TEST : aucun tirage n'a eu lieu, rien n'est enregistré."


async def _dm(cog, guild, form: EssaiForm, message: dict) -> str:
    member = test_member(guild, form)
    if reason := await send_dm(member, marked(message, NOTE)):
        raise EssaiError(f"{member.display_name} n'a rien reçu : {reason.value}.")
    return f"MP envoyé à {member.display_name}."


async def _draw(cog, guild) -> Draw:
    """Les infos du tirage en cours s'il y en a un, pour relire les vraies."""
    real = await asyncio.to_thread(cog.store.latest, cog.kind.key, guild.id)
    if real and real.status == "open":
        return real
    name = await cog.free_name(guild.id)
    return Draw(TEST_DRAW_ID, cog.kind.key, guild.id, name, None, 0, "open", BUDGET, DELIVERY, "date à régler", False)


async def _tirage(cog, guild, form) -> str:
    return await _dm(cog, guild, form, await gift_message(cog.kind, (await _draw(cog, guild)).name, "Noé"))


async def _infos(cog, guild, form) -> str:
    return await _dm(cog, guild, form, info_message(cog.kind, await _draw(cog, guild)))


async def _rappel(cog, guild, form) -> str:
    return await _dm(cog, guild, form, remind_message(cog.kind, 5))


async def _question(cog, guild, form) -> str:
    fake = Draw(TEST_DRAW_ID, cog.kind.key, guild.id, (await _draw(cog, guild)).name, None, 0, "open", "", "", "", False)
    return await _dm(cog, guild, form, ask_message(cog.kind, fake, TEST_PEOPLE, cog.bot.command_prefix))


async def _annulation(cog, guild, form) -> str:
    return await _dm(cog, guild, form, cancelled_message(cog.kind, await _draw(cog, guild)))


async def _merci(cog, guild, form) -> str:
    channel = next((c for c in guild.text_channels if c.id == form.channel_id), None)
    if channel is None:
        raise EssaiError(f"Choisis un salon texte de {guild.name}.")
    await channel.send(**marked(thanks_message(cog.kind), NOTE), allowed_mentions=discord.AllowedMentions.none())
    return f"Posté dans #{channel.name}. Personne n'a été notifié."


async def _blanc(cog, guild, form) -> str:
    """Un tirage calculé puis oublié : les participants du dernier, sans refaire ses binômes."""
    def run() -> str:
        last = cog.store.latest(cog.kind.key, guild.id)
        people = cog.store.people(last.id) if last else TEST_PEOPLE
        draw_pairs([p.id for p in people], set(cog.store.pairs(last.id).items()) if last else set())
        if last:
            return f"OK : les {len(people)} participants de {last.name} peuvent être tirés à nouveau sans refaire un binôme connu."
        return f"OK : tirage réussi entre {len(people)} faux participants."

    try:
        return await asyncio.to_thread(run)
    except ExchangeError as error:
        raise EssaiError(str(error))


TESTS = {
    "tirage": _tirage, "infos": _infos, "rappel": _rappel, "question": _question,
    "annulation": _annulation, "merci": _merci, "blanc": _blanc,
}
