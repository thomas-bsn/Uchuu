# Configuration du bot — guide opérateur

Toute la configuration vient de l'environnement (`.env` en local, `env_file` en Docker ; modèle : `.env.example`). Elle est lue **une seule fois** au démarrage par `bot_settings.BotSettings.from_env`, dans `main.py`, puis passée explicitement aux cogs et à l'API HTTP interne. Aucun ID communautaire ni secret n'est commité ; les textes des messages restent dans le code.

Si une variable requise manque ou si une valeur n'a pas le bon type, le bot refuse de démarrer et affiche **toutes** les variables fautives dans un seul message. Une variable vide compte comme absente.

## Discord

| Variable | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `DISCORD_TOKEN` | oui | | Token du bot. |
| `BOT_PREFIX` | | `$$` | Préfixe des commandes, tant qu'aucun autre n'a été choisi sur `/admin`. |
| `BOT_STATUS` | | `Online` | Statut affiché, tant qu'aucun autre n'a été choisi sur `/admin`. |

## Salons

IDs Discord (clic droit > *Copier l'identifiant*, mode développeur activé).

| Variable | Requis | Rôle |
| --- | --- | --- |
| `CHANNEL_MATCH_HISTORY_ID` | oui | Salon par défaut des images d'historique de match (`POST /internal/matches/history-image` sans `channel_id`). Ancien nom accepté en repli : `CHANNEL_LOGS_ID`. |

## API HTTP interne

| Variable | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `INTERNAL_API_KEY` | oui | | Valeur attendue dans `X-Internal-Key` (route match history). Générez-la (`openssl rand -hex 32`). |
| `INTERNAL_API_HOST` | | `127.0.0.1` | Interface d'écoute (`0.0.0.0` en Docker). |
| `INTERNAL_API_PORT` | | `9000` | Port d'écoute. |
| `WEB_PASSWORD` | | | Mot de passe de la page `/admin`, 16 caractères minimum (`openssl rand -hex 32`). Vide : page désactivée. |
| `FORWARDED_ALLOW_IPS` | | | Lu directement par uvicorn : IPs du reverse proxy autorisées à poser `X-Forwarded-*`. |

## Page d'administration

`https://<hôte public du bot>/admin` : serveurs (vocaux, envoi de message avec photos, gifs et vidéos, départ), Shameless (liaison, réglages, santé), Secret Santa, Secret Aid (voir `docs/echanges.md`), troll et targets, commandes, journal, préfixe et statut Discord. Connexion avec `WEB_PASSWORD`, valable 30 jours ; changer le mot de passe déconnecte partout. La racine `/` y redirige. À n'ouvrir qu'en HTTPS. Le journal (500 dernières lignes) et le compte des commandes (14 jours, sans auteur ni argument) sont dans `SHAMELESS_DB_PATH`.

## Shameless

Variables `SHAMELESS_*`, toutes optionnelles : valeurs de départ, les réglages faits sur `/admin` passent avant. Voir `docs/shameless.md`.

## Persistance

Le volume Docker monté sur `/data` contient `shameless.sqlite3` (voir `docs/shameless.md`). Il doit survivre aux redéploiements (dédup Shameless, réglages et clés de la liaison).

Le système de vote (admission Invité → Membre, promotion Confiance) a été retiré : les variables `GUILD_ID`, `ROLE_*`, `CHANNEL_VALIDATION_ID`, `*_VOTE_*`, `CONFIANCE_*` et `VOTES_DB_PATH` ne sont plus lues et peuvent être supprimées de votre `.env`. Un ancien fichier `/data/votes.sqlite3` n'est plus utilisé et peut être effacé.
