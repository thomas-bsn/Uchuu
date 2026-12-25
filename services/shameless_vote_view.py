"""Rendu Discord et vue persistante du vote GROSSE MERDE (le `dofd` de l'API) d'une Game (#15).

Les Joueurs viennent de `GET /bot/games/{id}` (source de vérité de l'API) : ce module ne
décide ni de l'éligibilité ni du résultat. Le bulletin n'affiche **aucun** décompte ni
gagnant — les résultats (`GET /bot/games/{id}/votes`) ne sont lus qu'après la clôture.

La vue est persistante (tous les composants portent un `custom_id` stable incluant la Game) :
au redémarrage, le cog la reconstruit depuis SQLite et l'enregistre à nouveau.
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

import discord

from services.affiches import affiche, carte, grosse_merde
from services.shameless_payloads import players_of, teams_of

logger = logging.getLogger(__name__)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# =========================
# custom_id STABLES (persistance de la vue)
# =========================

def dofd_custom_id(game_id: str | int) -> str:
    return f"vote:dofd:{game_id}"


# =========================
# LECTURE DU CONTEXTE (GameDuBot)
# =========================

def players_of_context(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Les dix Joueurs du contexte : `[{playerId, prenom, discordId}]` (les mieux formés)."""
    players: list[dict[str, Any]] = []
    for key in ("teamA", "teamB"):
        team = game.get(key)
        if not isinstance(team, list):
            continue
        for raw in team:
            if not isinstance(raw, dict):
                continue
            player_id = raw.get("playerId")
            if isinstance(player_id, bool) or not isinstance(player_id, int):
                continue
            discord_id = raw.get("discordId")
            players.append(
                {
                    "playerId": player_id,
                    "prenom": str(raw.get("prenom") or f"Joueur {player_id}"),
                    "discordId": str(discord_id) if discord_id is not None else None,
                }
            )
    return players


def linked_player_id(players: list[dict[str, Any]], discord_id: int | str) -> int | None:
    """Le `playerId` du votant s'il est l'un des Joueurs de la Game (compte Discord lié)."""
    for player in players:
        if player.get("discordId") is not None and player["discordId"] == str(discord_id):
            return player["playerId"]
    return None


def _game_label(game: dict[str, Any]) -> str:
    number = game.get("gameNumber")
    return f"Game {number}" if number else "Game"


def with_champions(players: list[dict[str, Any]], data: dict[str, Any]) -> list[dict[str, Any]]:
    """Ajoute le champion joué, lu dans l'event `game_completed` (le contexte de l'API ne le donne pas)."""
    played = [p for team in teams_of(data).values() for p in players_of(team)]
    by_id = {str(p["discord_id"]): p.get("champion") for p in played if p.get("discord_id")}
    by_name = {p.get("name"): p.get("champion") for p in played}
    return [{**p, "champion": by_id.get(p["discordId"]) or by_name.get(p["prenom"])} for p in players]


# =========================
# MESSAGES
# =========================

async def bulletin_message(game: dict[str, Any], view: discord.ui.View, deadline: float | None = None) -> dict[str, Any]:
    """Bulletin : jamais un décompte."""
    text = "Tu peux changer d'avis jusqu'à la fin du vote."
    if deadline is not None:
        text = f"⏳ Fin du vote <t:{int(deadline)}:R>. Tu peux changer d'avis jusque-là."
    return await carte("vote", "Qui est LA GROSSE MERDE ?", f"{_game_label(game)}, à toi de voter", text, view)


MEDALS = ("💩", "🥈", "🥉")


def _tally(rows: list[dict[str, Any]]) -> str:
    """« 💩 **Jules** 5   🥈 **Inès** 2 » : les ex æquo partagent leur médaille."""
    votes = sorted({row.get("voix") or 0 for row in rows}, reverse=True)
    places = {count: MEDALS[i] if i < len(MEDALS) else "▫️" for i, count in enumerate(votes)}
    return "   ".join(f"{places[row.get('voix') or 0]} **{row.get('prenom') or row.get('playerId')}** {row.get('voix')}" for row in rows)


async def results_message(results: dict[str, Any], players: list[dict[str, Any]], game_number: int | None = None) -> dict[str, Any]:
    """Résultats de clôture : tous les Joueurs à égalité sont élus."""
    titre = results.get("dofd") if isinstance(results.get("dofd"), dict) else {}
    rows = titre.get("decompte") or []
    game = _game_label({"gameNumber": game_number}).lower()
    names = {row.get("playerId"): str(row.get("prenom") or f"Joueur {row.get('playerId')}") for row in rows}
    winners = titre.get("gagnants") or []
    if not winners:
        return {"content": f"💩 Personne n'a voté : pas de GROSSE MERDE pour la {game}."}
    elected = " et ".join(names.get(pid, f"Joueur {pid}") for pid in winners)
    best = max((row.get("voix") or 0 for row in rows), default=0)
    total = sum(row.get("voix") or 0 for row in rows)
    champion = next((p.get("champion") for p in players if p.get("playerId") == winners[0]), None)
    subtitle = f"{best} voix sur {total}, {game}"
    file = await affiche(grosse_merde, elected, subtitle, champion, alt=f"{elected}, LA GROSSE MERDE de la {game}")
    if file:
        return {"file": file, "content": _clip(_tally(rows), 2000)}
    return {"content": _clip(f"💩 **{elected}**, LA GROSSE MERDE de la {game}\n{_tally(rows)}", 2000)}


# =========================
# VUE PERSISTANTE
# =========================

# on_submit(interaction, dofd_player_id)
SubmitHandler = Callable[[discord.Interaction, int | None], Awaitable[None]]


class _ChoiceSelect(discord.ui.Select):
    def __init__(self, *, custom_id: str, placeholder: str, options: list[discord.SelectOption], on_choice):
        super().__init__(
            custom_id=custom_id, placeholder=placeholder, options=options, min_values=0, max_values=1
        )
        self._on_choice = on_choice

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._on_choice(interaction, list(self.values))


class BulletinDeVote(discord.ui.View):
    """Bulletin GROSSE MERDE d'une Game : le vote part dès le choix, `on_submit` parle à l'API."""

    def __init__(self, *, game_id: str, players: list[dict[str, Any]], on_submit: SubmitHandler):
        super().__init__(timeout=None)
        self.game_id = game_id
        self.players = list(players)
        self._on_submit = on_submit
        self.add_item(
            _ChoiceSelect(
                custom_id=dofd_custom_id(game_id),
                placeholder="💩 Choisis un joueur",
                options=[
                    discord.SelectOption(label=p["prenom"][:100], value=str(p["playerId"])) for p in self.players
                ],
                on_choice=self._choose,
            )
        )

    async def _choose(self, interaction: discord.Interaction, values: list[str]) -> None:
        await self._on_submit(interaction, int(values[0]) if values else None)


def vote_confirmation(players: list[dict[str, Any]], dofd_player_id: int | None) -> str:
    name = next((p["prenom"] for p in players if p["playerId"] == dofd_player_id), None)
    return f"💩 Vote compté : **{name}**." if name else "🗑️ Vote retiré."
