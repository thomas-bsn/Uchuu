"""Les tests des pages Secret Santa et Secret Aid : les vrais messages, avec de faux noms.

Ils marchent même échange désactivé, pour regarder avant d'activer. Rien n'est enregistré ; seul le
tirage à blanc lit la base, et il ne dit jamais qui offrirait à qui.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import replace

import discord

from services.exchanges import (
    TEST_DRAW_ID,
    TEST_PEOPLE,
    SIGNUP_TEXT,
    Draw,
    ExchangeError,
    Signup,
    Vote,
    ask_message,
    ballot_message,
    cancelled_message,
    check_can_post,
    default_draw,
    draw_pairs,
    gift_message,
    info_message,
    read_ballot,
    remind_message,
    send_dm,
    signup_answer,
    signup_box,
    signup_message,
    signup_view,
    thanks_message,
    vote_answer,
    vote_box,
    vote_message,
    vote_view,
)
from services.shameless_tests import VIEW_SECONDS, EssaiError, EssaiForm, FinishButton, marked, test_member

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
    return default_draw(cog.kind, guild.id, name)


async def _tirage(cog, guild, form) -> str:
    return await _dm(cog, guild, form, await gift_message(cog.kind, (await _draw(cog, guild)).name, "Noé", "noe"))


async def _infos(cog, guild, form) -> str:
    draw = await _draw(cog, guild)
    message = await cog.infos_message(draw) if draw.id else info_message(cog.kind, draw, [p.name for p in TEST_PEOPLE], cog.bot.command_prefix)
    return await _dm(cog, guild, form, message)


async def _rappel(cog, guild, form) -> str:
    return await _dm(cog, guild, form, remind_message(cog.kind, 5))


async def _question(cog, guild, form) -> str:
    fake = Draw(TEST_DRAW_ID, cog.kind.key, guild.id, (await _draw(cog, guild)).name, None, 0, "open", "", "", "", "", False)
    return await _dm(cog, guild, form, ask_message(cog.kind, fake, TEST_PEOPLE, cog.bot.command_prefix, {}))


async def _annulation(cog, guild, form) -> str:
    return await _dm(cog, guild, form, cancelled_message(cog.kind, await _draw(cog, guild)))


def _channel(guild, form: EssaiForm):
    channel = next((c for c in guild.text_channels if c.id == form.channel_id), None)
    if channel is None:
        raise EssaiError(f"Choisis un salon texte de {guild.name}.")
    return channel


async def _inscription(cog, guild, form) -> str:
    """Le vrai message, avec de vrais boutons ; les inscrits restent en mémoire."""
    channel = _channel(guild, form)
    try:
        check_can_post(guild, channel)
    except ExchangeError as error:
        raise EssaiError(str(error))
    now, key = time.time(), f"test-{secrets.token_hex(6)}"
    signup = Signup(0, cog.kind.key, guild.id, channel.id, None, await cog.free_name(guild.id), SIGNUP_TEXT, now, now + VIEW_SECONDS, "", "", "", "", False)
    people = {p.id: p.name for p in TEST_PEOPLE}
    view = signup_view(cog.kind, key, VIEW_SECONDS)

    def shown(state: Signup) -> dict:
        return marked({**signup_box(cog.kind, state, sorted(people.values(), key=str.casefold), cog.bot.command_prefix), "view": view if state.open else None}, NOTE)

    def answer(joining: bool):
        async def callback(interaction: discord.Interaction) -> None:
            user = interaction.user
            changed = (user.id in people) != joining
            if joining:
                people[user.id] = user.display_name
            else:
                people.pop(user.id, None)
            await interaction.response.edit_message(**shown(signup))
            await interaction.followup.send(f"{signup_answer(cog.kind, signup, joining, changed)}\n-# {NOTE}", ephemeral=True)
        return callback

    for button, joining in zip(view.children, (True, False)):
        button.callback = answer(joining)
    await _finishable(channel, view, key, await signup_message(cog.kind, signup, cog.bot.command_prefix), lambda closed: shown(replace(signup, closed=closed)))
    return f"Posté dans #{channel.name}. Clique sur les boutons, puis sur « Fermer maintenant »."


async def _vote(cog, guild, form) -> str:
    """Le vrai vote, avec son vrai bulletin ; les bulletins restent en mémoire."""
    channel = _channel(guild, form)
    try:
        check_can_post(guild, channel)
    except ExchangeError as error:
        raise EssaiError(str(error))
    key, draw = f"test-{secrets.token_hex(6)}", default_draw(cog.kind, guild.id, await cog.free_name(guild.id))
    vote = Vote(0, 0, channel.id, None, ["samedi, 21 h", "dimanche, 15 h", "dimanche, 21 h"], time.time() + VIEW_SECONDS, False)
    ballots = {1: ([0, 2], [0]), 2: ([2], [0, 1]), 3: ([1, 2], [1])}
    view = vote_view(key, VIEW_SECONDS)

    def shown(state: Vote) -> dict:
        total = len(TEST_PEOPLE) + sum(user_id > len(TEST_PEOPLE) for user_id in ballots)
        return marked({**vote_box(cog.kind, draw, state, ballots, total), "view": view if state.open else None}, NOTE)

    def private(user_id: int, ballot) -> dict:
        """Le bulletin privé, dont les menus et le bouton répondent."""
        message = ballot_message(vote, key, ballot, user_id in ballots, VIEW_SECONDS)
        dates, places, button = message["view"].children

        async def choose(interaction: discord.Interaction) -> None:
            menu = interaction.data["custom_id"].rpartition(":")[2]
            await interaction.response.edit_message(**private(user_id, read_ballot(interaction.message, menu, interaction.data["values"])))

        async def submit(interaction: discord.Interaction) -> None:
            ballots[user_id] = read_ballot(interaction.message)
            await interaction.response.edit_message(content=f"{vote_answer(vote, ballots[user_id])}\n-# {NOTE}", view=None)
            await posted.edit(**shown(vote))

        dates.callback = places.callback = choose
        button.callback = submit
        return message

    async def start(interaction: discord.Interaction) -> None:
        user_id = interaction.user.id
        await interaction.response.send_message(**private(user_id, ballots.get(user_id, ([], []))), ephemeral=True)

    view.children[0].callback = start
    posted = await _finishable(channel, view, key, await vote_message(cog.kind, draw, vote, 0), lambda closed: shown(replace(vote, closed=closed)))
    return f"Posté dans #{channel.name}. Vote, puis clique sur « Fermer maintenant »."


async def _finishable(channel, view: discord.ui.View, key: str, message: dict, shown) -> discord.Message:
    """Poste le message avec « Fermer maintenant » ; il se ferme aussi tout seul, une heure après le dernier clic."""
    async def finish(interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(**shown(True))

    async def on_timeout() -> None:
        try:
            await posted.edit(**shown(True))
        except discord.HTTPException:
            pass  # message de test supprimé

    view.add_item(FinishButton("Fermer maintenant", key, finish))
    view.on_timeout = on_timeout
    posted = await channel.send(**{**message, **shown(False)})
    return posted


async def _merci(cog, guild, form) -> str:
    channel = _channel(guild, form)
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
    "inscription": _inscription, "vote": _vote, "tirage": _tirage, "infos": _infos, "rappel": _rappel, "question": _question,
    "annulation": _annulation, "merci": _merci, "blanc": _blanc,
}
