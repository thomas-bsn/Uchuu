"""Les dix tests de la page Shameless de /admin (#212).

Mêmes rendus que les vrais messages, avec de faux joueurs. Rien ici ne touche l'API Shameless (sauf
la santé) ni les bases des votes et pronostics : les choix d'un test restent en mémoire. Les
`custom_id` d'un test contiennent `test-…`, jamais un numéro de Game ou de Série : après un
redémarrage, ses boutons ne peuvent pas retomber sur la vue persistante d'un vrai bulletin.
"""
from __future__ import annotations

import secrets
import time
from collections import Counter
from typing import Literal

import discord
from pydantic import BaseModel

from services.shameless_health import FEATURES, missing_permissions, read_health
from services.shameless_links import DM_CLOSED, NOT_LINKED, OTHER, captain_message, send_dm, spectator_message
from services.shameless_pronostics import PronosticsView, composition_of, confirmation, pronostics_message
from services.shameless_pronostics import results_message as pronostics_results
from services.shameless_pronostics_store import TITLES
from services.shameless_ranks import CostChange, cost_change_message
from services.shameless_recap import announcement_message, recap_message, series_won_message
from services.shameless_voice import pick_voice_candidates
from services.shameless_vote_view import BulletinDeVote, bulletin_message, players_of_context, results_message, vote_confirmation

VIEW_SECONDS = 3600  # un bulletin de test oublié ne reste pas en mémoire
LINK = "https://example.com/lien-de-test"
NOTHING_SAVED = "TEST : rien n'est enregistré sur Shameless."

NAMES = ("Ada", "Basile", "Chloé", "Driss", "Emma"), ("Farid", "Gaëlle", "Hugo", "Inès", "Jules")
PICKS = ("Garen", "Vi", "Ahri", "Jinx", "Lulu"), ("Darius", "LeeSin", "Zed", "Caitlyn", "Thresh")
ROLES = ("TOP", "JUNGLE", "MID", "ADC", "SUPPORT")
PLAYERS = [[{"playerId": 5 * t + i, "prenom": name, "discordId": None} for i, name in enumerate(names, 1)]
           for t, names in enumerate(NAMES)]
GAME = {"gameNumber": 1, "bestOf": 3, "teamA": PLAYERS[0], "teamB": PLAYERS[1]}


def _team(index: int, side: str) -> dict:
    return {"name": f"Équipe {'AB'[index]}", "side": side, "players": [
        {"name": name, "champion": champion, "role": role, "kills": 8 - i, "deaths": 2 + i, "assists": 5 + i,
         "cs_per_min": 8.2 - i, "kill_participation": 0.6, "damage": 24000 - 3000 * i, "performance_score": 92 - 8 * i - 25 * index}
        for i, (name, champion, role) in enumerate(zip(NAMES[index], PICKS[index], ROLES))
    ]}


SNAPSHOT = {
    "best_of": 3, "game_number": 1, "winner": "A", "series_score": {"A": 1, "B": 0}, "duration_seconds": 1834,
    "team_a": _team(0, "blue"), "team_b": _team(1, "red"),
}


class EssaiError(Exception):
    """Test refusé ou raté : le message s'affiche tel quel à côté du bouton."""


class EssaiForm(BaseModel):
    guild_id: int | None = None
    channel_id: int | None = None
    user_id: int | None = None
    mode: Literal["envoyer", "compte_non_lie", "dm_ferme"] = "envoyer"


# =========================
# VÉRIFICATIONS
# =========================

def _guild(bot, form: EssaiForm):
    guild = bot.get_guild(form.guild_id) if form.guild_id else None
    if guild is None or guild.unavailable:
        raise EssaiError("Choisis un serveur où se trouve le bot.")
    return guild


def _channel(guild, form: EssaiForm, feature_key: str):
    """Le salon choisi, du bon type, où le bot a les permissions de la fonction testée."""
    channel = next((c for c in guild.text_channels if c.id == form.channel_id), None)
    if channel is None:
        raise EssaiError(f"Choisis un salon texte de {guild.name}.")
    feature = next(f for f in FEATURES if f.key == feature_key)
    if missing := missing_permissions(guild, channel, feature):
        raise EssaiError(f"Permissions manquantes dans {channel.name} : {', '.join(missing)}.")
    return channel


def test_member(guild, form: EssaiForm):
    member = guild.get_member(form.user_id) if form.user_id else None
    if member is None or member.bot:
        raise EssaiError(f"Choisis une personne de {guild.name}.")
    return member


# =========================
# BULLETINS
# =========================

class FinishButton(discord.ui.Button):
    def __init__(self, label: str, test_id: str, on_click):
        super().__init__(label=label, style=discord.ButtonStyle.secondary, custom_id=f"{test_id}:fin")
        self._on_click = on_click

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._on_click(interaction)
        self.view.stop()


def marked(message: dict, note: str = NOTHING_SAVED) -> dict:
    text = message.get("content")
    return {**message, "content": f"-# {note}" + (f"\n{text}" if text else "")}


def _replacing(message: dict) -> dict:
    """Le même message, pour remplacer un bulletin : son image et ses boutons partent."""
    file = message.get("file")
    return {"content": message.get("content"), "embed": message.get("embed"), "attachments": [file] if file else [], "view": None}


def _tally(ballots: dict[int, int | None], names: dict[int, str]) -> dict:
    """`ResultatDuTitre` de l'API : décompte trié et tous les ex æquo."""
    rows = Counter(choice for choice in ballots.values() if choice is not None).most_common()
    return {
        "gagnants": [player_id for player_id, votes in rows if votes == rows[0][1]],
        "decompte": [{"playerId": player_id, "prenom": names[player_id], "voix": votes} for player_id, votes in rows],
    }


async def _run_vote(bot, settings, form: EssaiForm) -> str:
    channel = _channel(_guild(bot, form), form, "votes")
    test_id = f"test-{secrets.token_hex(6)}"
    players = players_of_context(GAME)
    names = {p["playerId"]: p["prenom"] for p in players}
    ballots: dict[int, int | None] = {}

    async def submit(interaction, dofd: int | None) -> None:
        ballots[interaction.user.id] = dofd
        await interaction.response.send_message(f"{vote_confirmation(players, dofd)}\n{NOTHING_SAVED}", ephemeral=True)

    async def close(interaction) -> None:
        await interaction.response.defer()  # l'affiche peut prendre plus de 3 secondes
        results = {"gameId": 1, "dofd": _tally(ballots, names)}
        champions = dict(zip(names, PICKS[0] + PICKS[1]))
        elected = [{**p, "champion": champions[p["playerId"]]} for p in players]
        await interaction.edit_original_response(**_replacing(marked(await results_message(results, elected, 1))))

    view = BulletinDeVote(game_id=test_id, players=players, on_submit=submit)
    view.timeout = VIEW_SECONDS
    view.add_item(FinishButton("Clore maintenant", test_id, close))
    await channel.send(**marked(await bulletin_message(GAME, view)))
    return f"Bulletin posté dans #{channel.name}. Vote dans Discord, puis clique sur « Clore maintenant »."


async def _run_pronostics(bot, settings, form: EssaiForm) -> str:
    channel = _channel(_guild(bot, form), form, "pronostics")
    test_id = f"test-{secrets.token_hex(6)}"
    dofd = PLAYERS[1][4]
    composition = composition_of(GAME, 1)
    names = {p.player_id: p.prenom for p in composition.players}

    def judged(name: str, team: str | None, dofd_id: int | None) -> dict:
        """`PronosticEvalue` de l'API."""
        return {
            "pronostiqueurNom": name,
            "equipeGagnante": {"equipe": team, "correct": team == "A"},
            "dofd": {"prenom": names.get(dofd_id), "correct": dofd_id == dofd["playerId"]},
        }

    # un faux spectateur a tout juste : les bonnes réponses s'affichent même si personne d'autre n'a trouvé
    guesses = {0: judged("Camille (faux spectateur)", "A", dofd["playerId"])}

    async def submit(interaction, composition, choice) -> None:
        user = interaction.user
        guesses[user.id] = judged(user.display_name, choice.equipe_gagnante, choice.dofd_player_id)
        await interaction.response.send_message(f"{confirmation(composition, choice)}\n{NOTHING_SAVED}", ephemeral=True)

    async def finish(interaction) -> None:
        await interaction.response.defer()
        result = {"gameNumber": 1, "pronostics": list(guesses.values())}
        await interaction.edit_original_response(**_replacing(marked(await pronostics_results(list(TITLES), result, winner="A"))))

    view = PronosticsView(composition, on_submit=submit, key=test_id)
    view.timeout = VIEW_SECONDS
    view.add_item(FinishButton("Voir les bonnes réponses", test_id, finish))
    await channel.send(**marked(await pronostics_message(composition, view)))
    return f"Bulletin posté dans #{channel.name}. Pronostique, puis clique sur « Voir les bonnes réponses »."


# =========================
# MESSAGES
# =========================

async def _run_annonce(bot, settings, form: EssaiForm) -> str:
    channel = _channel(_guild(bot, form), form, "announces")
    for message in (announcement_message(SNAPSHOT), recap_message(SNAPSHOT),
                    series_won_message({**SNAPSHOT, "game_number": 3, "series_score": {"A": 2, "B": 1}})):
        await channel.send(**marked(await message))
    return f"Annonce, récap et Série gagnée postés dans #{channel.name}."


COST_CHANGES = (
    CostChange(player_name=NAMES[0][2], champion="Ahri", old_tier="B", new_tier="A", old_cost=3.4, new_cost=3.6),
    CostChange(player_name=NAMES[1][0], champion="Darius", old_tier="A", new_tier="B", old_cost=3.7, new_cost=3.4),
)


async def _run_cost(bot, settings, form: EssaiForm) -> str:
    channel = _channel(_guild(bot, form), form, "ranks")
    for change in COST_CHANGES:
        await channel.send(**marked(await cost_change_message(change)))
    return f"Promotion et rétrogradation postées dans #{channel.name}."


CAPTAIN_FAILURES = {
    NOT_LINKED: "Compte non lié : aucun MP ne part, et Shameless dit à l'organisateur d'envoyer le lien lui-même.",
    DM_CLOSED: "MP fermés : Discord refuse le message, et Shameless dit à l'organisateur d'envoyer le lien lui-même.",
    OTHER: "Discord a refusé le MP.",
}


async def _run_capitaine(bot, settings, form: EssaiForm) -> str:
    guild = _guild(bot, form)
    if form.mode != "envoyer":
        return f"Simulation. {CAPTAIN_FAILURES[form.mode]}"
    member = test_member(guild, form)
    if failure := await send_dm(bot, member.id, marked(await captain_message("A", LINK))):
        raise EssaiError(CAPTAIN_FAILURES[failure])
    return f"MP envoyé à {member.display_name}."


async def _run_spectateur(bot, settings, form: EssaiForm) -> str:
    channel = _channel(_guild(bot, form), form, "links")
    await channel.send(**marked(await spectator_message(LINK)))
    return f"Lien posté dans #{channel.name}."


# =========================
# VOCAL ET CLIPS
# =========================

async def _run_vocal(bot, settings, form: EssaiForm) -> str:
    guild = _guild(bot, form)
    found = pick_voice_candidates(guild)
    if found["channel_id"] is None:
        return "Personne en vocal : le bot ne proposerait personne."
    names = [guild.get_member(int(member_id)).display_name for member_id in found["member_ids"]]
    return f"Le bot choisirait {guild.get_channel(int(found['channel_id'])).name}, avec {', '.join(names)}. Personne n'a bougé."


async def _run_clips(bot, settings, form: EssaiForm) -> str:
    channel = _channel(_guild(bot, form), form, "clips")
    bot.get_cog("ShamelessClips").judge_next(channel.id)
    return f"Poste une vidéo dans #{channel.name} d'ici 10 minutes : le bot y répondra si elle serait acceptée, sans l'envoyer."


# =========================
# CONNEXION ET PERMISSIONS
# =========================

async def _run_connexion(bot, settings, form: EssaiForm) -> str:
    api = (await read_health(bot, settings))["api"]
    at, signature_ok = getattr(bot, "shameless_last_call", None) or (None, False)
    if at is None:
        incoming = "Shameless n'a pas encore appelé le bot depuis son démarrage. Ouvre Admin > Bot dans Shameless, puis réessaie."
    elif not signature_ok:
        incoming = "la signature de Shameless est fausse : refais la liaison."
    else:
        minutes = int(time.time() - at) // 60
        incoming = f"OK, dernier appel il y a {minutes} min." if minutes else "OK, appel reçu à l'instant."
    text = f"Uchuu vers Shameless : {'OK.' if api['ok'] else api['error']}\nShameless vers Uchuu : {incoming}"
    if not (api["ok"] and signature_ok):
        raise EssaiError(text)
    return text


async def _run_permissions(bot, settings, form: EssaiForm) -> str:
    guild = _guild(bot, form)
    channels = [c for c in guild.text_channels if form.channel_id in (None, c.id)]
    if not channels:
        raise EssaiError(f"Choisis un salon de {guild.name}.")
    lines = []
    for channel in channels:
        needed: dict[str, list[str]] = {}
        for feature in FEATURES:
            for name in missing_permissions(guild, channel, feature):
                needed.setdefault(name, []).append(feature.label)
        if needed:
            details = " ; ".join(f"{name} ({', '.join(labels)})" for name, labels in needed.items())
            lines.append(f"#{channel.name} : {details}")
    if lines:
        raise EssaiError("Il manque au bot :\n" + "\n".join(lines))
    return "Rien ne manque dans ce salon." if form.channel_id else "Rien ne manque, dans aucun salon."


TESTS = {
    "vote": _run_vote,
    "pronostics": _run_pronostics,
    "annonce": _run_annonce,
    "cost": _run_cost,
    "capitaine": _run_capitaine,
    "spectateur": _run_spectateur,
    "vocal": _run_vocal,
    "clips": _run_clips,
    "connexion": _run_connexion,
    "permissions": _run_permissions,
}
