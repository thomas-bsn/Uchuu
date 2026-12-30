"""Config de l'intégration Shameless (une Instance par déploiement).

Sous-section de `bot_settings.BotSettings` (`settings.shameless`), lue depuis les variables
SHAMELESS_* par `BotSettings.from_env`. Un seul objet, partagé par les cogs et l'API : la
page /admin le modifie sur place et le changement vaut tout de suite, donc toujours lire
l'attribut à l'usage, jamais une copie gardée au démarrage. Pas d'IDs communautaires ni de secrets dans le dépôt.
Voir .env.example et docs/shameless.md.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ShamelessSettings:
    # Secret HMAC des webhooks API -> bot (distinct de bot_api_key)
    webhook_secret: str | None = None
    # Change quand le bot est relié à un autre Shameless : ses numéros de Game et de Série recommencent à 1
    link_id: str = ""
    # SQLite local (dédup des webhooks, présences...) -> volume persistant en Docker
    db_path: str = "data/shameless.sqlite3"
    # Fenêtre max entre X-Shameless-Timestamp et maintenant
    webhook_tolerance_seconds: int = 300
    # Délai max d'exécution d'un handler sur la boucle du bot
    handler_timeout_seconds: float = 30.0
    # Durée d'une réservation "processing" : passé ce délai (crash / timeout), un retry
    # la reprend. Doit rester > handler_timeout_seconds.
    claim_lease_seconds: float = 120.0

    # Clé des requêtes authentifiées API -> bot (voice candidates)
    bot_api_key: str | None = None
    # Client HTTP bot -> API (routes /bot) : URL de l'API et clé machine dédiée
    api_url: str | None = None
    bot_to_api_key: str | None = None
    guild_id: int | None = None
    announce_channel_id: int | None = None
    # Salon des bulletins de vote (#15)
    vote_channel_id: int | None = None
    # Durée du vote : la clôture est annoncée `CompletedAt` + cette durée (10 min)
    vote_duration_seconds: float = 600.0
    web_url: str | None = None
    # Salon du lien spectateur de la draft. Vide -> celui des annonces.
    spectator_channel_id: int | None = None
    # Interrupteurs de /admin : une fonction coupée ne fait rien et n'échoue pas
    links_enabled: bool = True
    announces_enabled: bool = True
    votes_enabled: bool = True
    pronostics_enabled: bool = True
    clips_enabled: bool = True
    roles_enabled: bool = True
    ranks_enabled: bool = True
    # Salon des changements de tier de cost. Vide -> rien n'est annoncé.
    ranks_channel_id: int | None = None
    # #16 : salon des bulletins de pronostics. Vide -> la fonctionnalité est désactivée.
    pronostics_channel_id: int | None = None
    # Intervalle de re-vérification des résultats de pronostics (DOFD après clôture
    # des votes). <= 0 : pas de boucle (les events et le démarrage suffisent).
    pronostics_reconcile_seconds: float = 60.0
    # Salon des clips : absent = dépôt des vidéos désactivé
    clips_channel_id: int | None = None
    # Taille max d'une vidéo déposée : `Clips:MaxFileSizeBytes` côté API (500 Mo par défaut)
    clips_max_bytes: int = 500 * 1024 * 1024

    def scoped(self, number: int | str) -> str:
        """Numéro de Game ou de Série pour un `custom_id`, distinct d'un Shameless à l'autre."""
        return f"{self.link_id}-{number}" if self.link_id else str(number)
