"""Rendu Discord d'un changement de tier de cost (`cost_tier_changed`)."""
from __future__ import annotations

from typing import Any, Literal

import discord
from pydantic import BaseModel, Field

from services.affiches import affiche, changement_de_cost, points

Tier = Literal["D", "C", "B", "A", "S", "SS"]


class CostChange(BaseModel):
    """`data` de l'event."""

    player_name: str = Field(min_length=1)
    champion: str | None = None
    old_tier: Tier
    new_tier: Tier
    old_cost: float
    new_cost: float


async def cost_change_message(change: CostChange) -> dict[str, Any]:
    name, costs = discord.utils.escape_markdown(change.player_name), f"de {points(change.old_cost)} à {points(change.new_cost)}"
    if change.new_cost > change.old_cost:
        text = f"**{name}** monte en **{change.new_tier}** ! Son cost passe {costs}."
        title = "Promotion"
    else:
        text = f"**{name}** descend en **{change.new_tier}**. Son cost passe {costs}."
        title = "Rétrogradation"
    file = await affiche(changement_de_cost, change.player_name, change.old_tier, change.new_tier, change.old_cost, change.new_cost,
                         change.champion, alt=f"{title} en {change.new_tier}")
    # Un prénom comme « @everyone » ne doit prévenir personne
    return {"content": text, "allowed_mentions": discord.AllowedMentions.none(), **({"file": file} if file else {})}
