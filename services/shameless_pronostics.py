"""Pronostics Shameless (#16) : composition de la Série, bulletin Discord et résultats.

Rendu et validation purs (pas d'I/O) : les appels HTTP et SQLite restent au cog. La
composition vient de l'aperçu `GET /bot/series/{id}/pronostics` — `teamA` / `teamB` de
`JoueurDuBot` (`playerId`, `prenom`, `discordId`). Les IDs Discord liés à ces Joueurs sont
exactement ceux qui ne peuvent PAS pronostiquer.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import discord

from services.affiches import carte
from services.shameless_pronostics_store import TITLE_DOFD, TITLE_EQUIPE

TEAM_KEYS = ("A", "B")
TEAM_EMOJIS = {"A": "🔵", "B": "🔴"}
_NO_CHOICE = "-"


@dataclass(frozen=True)
class PlayerChoice:
    """Un Joueur de la composition courante, tel que proposé au pronostic."""

    player_id: int
    prenom: str
    team: str  # "A" ou "B"


@dataclass(frozen=True)
class Composition:
    """La Game ouverte d'une Série et ses dix Joueurs."""

    series_id: int
    game_number: int
    best_of: int
    players: tuple[PlayerChoice, ...]
    linked_discord_ids: frozenset[str]

    @property
    def player_ids(self) -> frozenset[int]:
        return frozenset(p.player_id for p in self.players)

    def team_players(self, team: str) -> tuple[PlayerChoice, ...]:
        return tuple(p for p in self.players if p.team == team)


@dataclass(frozen=True)
class PronosticChoice:
    """Les deux choix d'un pronostic (`None` = pas de choix sur ce titre)."""

    equipe_gagnante: str | None = None
    dofd_player_id: int | None = None

    def is_valid_for(self, composition: Composition) -> bool:
        if self.equipe_gagnante not in (None, *TEAM_KEYS):
            return False
        return self.dofd_player_id is None or self.dofd_player_id in composition.player_ids


def composition_of(preview: object, series_id: int) -> Composition | None:
    """`PronosticsDeLaSerie` -> composition, ou None si aucune Game n'est ouverte.

    `gameNumber` null (Game lancée / Série terminée) ou composition illisible : rien à
    proposer (un retry ne réparerait pas le payload)."""
    if not isinstance(preview, dict):
        return None
    game_number = preview.get("gameNumber")
    if isinstance(game_number, bool) or not isinstance(game_number, int) or game_number <= 0:
        return None

    players: list[PlayerChoice] = []
    linked: set[str] = set()
    for team in TEAM_KEYS:
        raw_team = preview.get(f"team{team}")
        if not isinstance(raw_team, list):
            return None  # composition incomplète : on ne propose rien
        for raw_player in raw_team:
            if not isinstance(raw_player, dict):
                continue
            player_id = raw_player.get("playerId")
            if isinstance(player_id, bool) or not isinstance(player_id, int):
                continue
            prenom = raw_player.get("prenom")
            players.append(PlayerChoice(player_id, str(prenom or f"Joueur {player_id}"), team))
            discord_id = raw_player.get("discordId")
            if isinstance(discord_id, str) and discord_id:
                linked.add(discord_id)
    if not players:
        return None

    best_of = preview.get("bestOf")
    return Composition(
        series_id=series_id,
        game_number=game_number,
        best_of=best_of if isinstance(best_of, int) and not isinstance(best_of, bool) else 1,
        players=tuple(players),
        linked_discord_ids=frozenset(linked),
    )


async def pronostics_message(composition: Composition, view: discord.ui.View) -> dict[str, Any]:
    """Le bulletin proposé aux Spectateurs avant la Game."""
    text = "\n".join(
        f"{TEAM_EMOJIS[team]} **Équipe {team}** : {', '.join(p.prenom for p in composition.team_players(team))}" for team in TEAM_KEYS
    )
    return await carte("pronostics", f"Qui gagne la game {composition.game_number} ?", "Réservé aux spectateurs", text, view)


def results_text(titles: list[str], result: dict, winner: str | None = None) -> str:
    """Les titres déjà connus, et qui les a vus juste. Le vote se ferme après la Game : il complète le message."""
    lines = []
    for title in titles:
        if title == TITLE_EQUIPE:
            answer = f"🏆 **{_winner_answer(result, winner)}**"
        else:
            players = ", ".join(_correct_players(result, TITLE_DOFD))
            answer = f"💩 **{players} en GROSSE MERDE**" if players else "💩 **GROSSE MERDE**"
        lines.append(f"{answer} : {', '.join(_correct_predictors(result, title)) or 'personne'}")
    if TITLE_DOFD not in titles:
        lines.append("-# ⏳ La GROSSE MERDE arrive à la fin du vote.")
    return "\n".join(lines)


async def results_message(titles: list[str], result: dict, winner: str | None = None) -> dict[str, Any]:
    number = result.get("gameNumber")
    return await carte("bonnes_reponses", "Ils avaient vu juste", f"Pronostics de la game{f' {number}' if number else ''}",
                       results_text(titles, result, winner))


def confirmation(composition: Composition, choice: PronosticChoice) -> str:
    parts = [f"victoire de l'**Équipe {choice.equipe_gagnante}**"] if choice.equipe_gagnante else []
    name = next((p.prenom for p in composition.players if p.player_id == choice.dofd_player_id), None)
    parts += [f"**{name}** en GROSSE MERDE"] if name else []
    return f"🎯 Pronostic compté : {', '.join(parts)}." if parts else "🗑️ Pronostic retiré."


def _pronostics(result: dict) -> list[dict]:
    raw = result.get("pronostics")
    return [p for p in raw if isinstance(p, dict)] if isinstance(raw, list) else []


def _name_of(pronostic: dict) -> str:
    return str(pronostic.get("pronostiqueurNom") or pronostic.get("pronostiqueurDiscordId") or "?")


def _correct_choice(pronostic: dict, title: str) -> dict | None:
    choice = pronostic.get(title)
    if isinstance(choice, dict) and choice.get("correct") is True:
        return choice
    return None


def _correct_players(result: dict, title: str) -> list[str]:
    """Les Joueurs élus d'après les pronostics corrects, sans doublon."""
    prenoms: list[str] = []
    for pronostic in _pronostics(result):
        choice = _correct_choice(pronostic, title)
        if choice is None:
            continue
        prenom = choice.get("prenom")
        if isinstance(prenom, str) and prenom and prenom not in prenoms:
            prenoms.append(prenom)
    return prenoms


def _winner_answer(result: dict, winner: str | None) -> str:
    if winner in TEAM_KEYS:
        return f"Victoire de l'Équipe {winner}"
    # re-vérification tardive sans l'event : on déduit des pronostics corrects
    for pronostic in _pronostics(result):
        choice = _correct_choice(pronostic, TITLE_EQUIPE)
        if choice and choice.get("equipe") in TEAM_KEYS:
            return f"Victoire de l'Équipe {choice['equipe']}"
    return "Vainqueur"


def _correct_predictors(result: dict, title: str) -> list[str]:
    return [_name_of(p) for p in _pronostics(result) if _correct_choice(p, title) is not None]


# =========================
# BULLETIN DISCORD (menus persistants)
# =========================

class PronosticsView(discord.ui.View):
    """Bulletin persistant : chaque choix met à jour le pronostic du Spectateur et le
    transmet aussitôt (l'API remplace le pronostic entier)."""

    def __init__(self, composition: Composition, on_submit, *, key: str | None = None):
        """`key` : ce qui distingue ses `custom_id`, par défaut le numéro de Série."""
        super().__init__(timeout=None)
        self.composition = composition
        self._on_submit = on_submit
        self._choices: dict[int, PronosticChoice] = {}
        prefix = f"pronostics:{key or composition.series_id}:{composition.game_number}"
        for team in TEAM_KEYS:
            self.add_item(_TeamButton(self, f"{prefix}:{team}", team))
        self.add_item(_PlayerSelect(self, f"{prefix}:dofd", "💩 Et LA GROSSE MERDE ?"))

    async def select_winner(self, interaction, equipe_gagnante: str | None) -> None:
        await self._update(interaction, equipe_gagnante=equipe_gagnante)

    async def select_dofd(self, interaction, player_id: int | None) -> None:
        await self._update(interaction, dofd_player_id=player_id)

    async def _update(self, interaction, **changes) -> None:
        user_id = interaction.user.id
        choice = replace(self._choices.get(user_id, PronosticChoice()), **changes)
        self._choices[user_id] = choice
        await self._on_submit(interaction, self.composition, choice)


def _selected(values: list[str]) -> str | None:
    value = values[0] if values else _NO_CHOICE
    return None if value == _NO_CHOICE else value


class _TeamButton(discord.ui.Button):
    def __init__(self, view: PronosticsView, custom_id: str, team: str):
        super().__init__(
            label=f"Équipe {team}", emoji=TEAM_EMOJIS[team], custom_id=custom_id,
            style=discord.ButtonStyle.primary if team == "A" else discord.ButtonStyle.danger,
        )
        self._bulletin, self._team = view, team

    async def callback(self, interaction):
        await self._bulletin.select_winner(interaction, self._team)


class _PlayerSelect(discord.ui.Select):
    def __init__(self, view: PronosticsView, custom_id: str, placeholder: str):
        options = [discord.SelectOption(label=p.prenom, value=str(p.player_id)) for p in view.composition.players]
        options.append(discord.SelectOption(label="Aucune prédiction", value=_NO_CHOICE))
        super().__init__(
            placeholder=placeholder,
            custom_id=custom_id,
            min_values=1,
            max_values=1,
            options=options,
        )
        self._view = view

    async def callback(self, interaction):
        raw = _selected(self.values)
        await self._view.select_dofd(interaction, None if raw is None else int(raw))
