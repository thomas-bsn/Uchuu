# Intégration Shameless — guide opérateur

Une Instance Shameless par déploiement du bot. La liaison, le serveur, les salons et les interrupteurs se règlent sur la page **Shameless** de `/admin`, sans redémarrer. Les variables `SHAMELESS_*` (voir `.env.example`) donnent les valeurs de départ, lues au démarrage par `bot_settings.BotSettings.from_env` dans la sous-section `settings.shameless` (config générale du bot : `docs/configuration.md`) ; aucun ID communautaire ni secret n'est commité.

## Liaison par code

1. Dans Shameless, Admin > Bot : créer un code (valable 10 minutes, une seule fois).
2. Sur `https://<hôte public du bot>/admin`, page **Shameless** : coller le code, puis **Lier**.

Le bot appelle `POST {api}/liaison-bot` avec le code et l'adresse de la page, et reçoit trois clés neuves. Elles remplacent tout de suite `SHAMELESS_API_URL`, `SHAMELESS_WEB_URL`, `SHAMELESS_BOT_API_KEY`, `SHAMELESS_WEBHOOK_SECRET` et `SHAMELESS_BOT_TO_API_KEY`. Si Shameless est injoignable ou refuse le code, la liaison précédente reste en place. Si sa réponse se perd ou si le bot n'arrive pas à l'enregistrer, le code a servi et les anciennes clés peuvent ne plus marcher : créez un nouveau code dans Shameless.

Relier le bot à une autre adresse efface ce qui venait de l'ancien Shameless (events déjà traités, votes et pronostics en cours, messages publiés, présences) : les numéros de Game et de Série y recommencent à 1. Les anciens bulletins encore affichés dans Discord n'agissent plus. Relier la même adresse garde tout et ne republie rien.

- L'adresse contenue dans le code doit être en `https://` (`http://` accepté pour `localhost`, une IP de réseau privé, un nom sans point comme un service Docker, ou un nom en `.local` ; jamais `169.254.x.x`). Aucune redirection n'est suivie.
- Les clés sont dans `SHAMELESS_DB_PATH`, en clair comme dans un `.env` : protégez ce fichier et ses sauvegardes. Elles ne sont jamais renvoyées au navigateur.

## Réglages à chaud

Page **Shameless** de `/admin` : serveur, salons et un interrupteur par fonction. Le bot vérifie que chaque salon existe, sur le bon serveur et du bon type. Un réglage enregistré est gardé dans `SHAMELESS_DB_PATH` et passe avant sa variable `SHAMELESS_*`, même après un redémarrage. La durée du vote se règle dans Shameless.

Une fonction coupée ou sans salon ne fait rien et n'échoue pas : l'event est acquitté et les autres fonctions continuent. Un salon ou un serveur réglé puis supprimé, interdit au bot ou quitté est journalisé et passé de la même façon. Une panne passagère de Discord (`5xx`, réseau, serveur pas encore chargé au démarrage) répond `500` : Shameless retente. Un vote coupé avant sa clôture refuse les bulletins et n'annonce pas ses résultats ; des pronostics coupés abandonnent aussi les résultats en attente. Un réglage illisible en base est ignoré et signalé dans le journal.

## Santé

`GET /internal/shameless/health`, avec `Authorization: Bearer <clé API -> bot>` et les en-têtes de signature des webhooks calculés sur un corps vide. `401` si la clé est fausse, sinon toujours `200`, même si le bot n'est pas encore connecté :

```json
{
  "discord": { "connected": true, "latency_ms": 42 },
  "guild": { "id": "…", "name": "…" },
  "webhook_signature_ok": true,
  "api": { "ok": false, "error": "Shameless est injoignable." },
  "features": [{ "key": "votes", "label": "…", "enabled": true, "channel": { "id": "…", "name": "votes" },
                 "ok": false, "problem": "votes, permissions manquantes : Intégrer des liens." }]
}
```

- `api` vient d'un appel à `GET {api}/bot/sante` (5 s max). Un `404` veut dire que Shameless est trop ancien.
- `features` : `links`, `announces`, `votes`, `pronostics`, `ranks`, `clips`, `roles` (sans salon). Une fonction coupée est `ok`.

## Couper une fonction depuis Shameless

`PUT /internal/shameless/features/{key}`, même clé, corps `{"enabled": false}`. `204`, ou `404` si la fonction est inconnue. C'est le même interrupteur que sur la page **Shameless** de `/admin`. Une fonction coupée n'écrit plus rien, mais les présences en vocal restent relevées.

## Tests depuis /admin

Carte **Tests** de la page **Shameless** : choisir un serveur, puis pour chaque test un salon ou une personne. Les réglages ne changent pas et un test marche même si la fonction est coupée. `POST /admin/api/shameless/tests/{nom}`, code dans `services/shameless_tests.py`.

- Les messages portent « TEST » et passent par le même rendu que les vrais, avec de faux joueurs. Rien n'est écrit sur Shameless ni en base ; les choix d'un bulletin de test restent en mémoire, une heure au plus.
- Les boutons d'un test ont leurs propres `custom_id` (`test-…`). Après un redémarrage ils ne répondent plus, et ne peuvent pas atteindre un vrai vote.
- **Clips** : la prochaine pièce jointe du salon, dans les 10 minutes, est jugée et jamais envoyée, même dans le vrai salon des clips. Si le bot redémarre entre-temps, le test est oublié.
- **Connexion** : le sens Shameless vers Uchuu vient du dernier appel reçu sur `/internal/shameless/health` depuis le démarrage.

## Variables d'environnement

| Variable | Rôle |
| --- | --- |
| `SHAMELESS_GUILD_ID` | Serveur Discord de l'Instance. C'est le seul serveur inspecté. |
| `SHAMELESS_BOT_API_KEY` | Credential de l'identité machine de l'API Shameless pour appeler le bot. Vide = toutes les requêtes sont refusées. Distinct du secret webhook. |
| `SHAMELESS_API_URL` | URL de l'API Shameless, appelée par le bot sur les routes `/bot/...` (ex. `https://shameless.example`). Vide : la transmission échoue à l'exécution — l'event n'est pas acquitté et Shameless retente une fois la config corrigée. |
| `SHAMELESS_BOT_TO_API_KEY` | Credential de l'identité machine du bot pour appeler l'API Shameless (`Authorization: Bearer`). Même nom et même valeur que l'env `SHAMELESS_BOT_TO_API_KEY` de l'API (`Bot:ApiKey`, ADR 0013) ; distinct des deux précédents. Vide : la transmission échoue à l'exécution (même comportement que ci-dessus). |
| `SHAMELESS_WEBHOOK_SECRET` | Secret HMAC partagé avec l'API pour signer les webhooks API -> bot. Vide = le callback répond 503. |
| `SHAMELESS_WEBHOOK_TOLERANCE_SECONDS` | Écart max accepté entre `X-Shameless-Timestamp` et l'horloge du bot (défaut 300). |
| `SHAMELESS_HANDLER_TIMEOUT_SECONDS` | Délai max d'un handler Discord avant réponse 504 (défaut 30). |
| `SHAMELESS_CLAIM_LEASE_SECONDS` | Durée de réservation d'un event en cours de traitement (défaut 120). Passé ce délai (crash, timeout), un retry le reprend. Doit rester supérieur au timeout handler. |
| `SHAMELESS_DB_PATH` | Fichier SQLite local (dédup webhooks, présences). En Docker : `/data/shameless.sqlite3`. |
| `SHAMELESS_ANNOUNCE_CHANNEL_ID` | Salon texte des annonces et récaps, et du lien spectateur sans salon à lui. |
| `SHAMELESS_RANKS_CHANNEL_ID` | Salon texte des changements de tier de cost. Vide : rien n'est annoncé. |
| `SHAMELESS_VOTE_CHANNEL_ID` | Salon texte des bulletins de vote (#15). |
| `SHAMELESS_VOTE_DURATION_SECONDS` | Durée du vote après la fin de la Game (défaut 600 = 10 min), seulement si Shameless ne donne pas `votesFermentLe`. |
| `SHAMELESS_PRONOSTICS_CHANNEL_ID` | Salon texte des bulletins de pronostics (#16). Vide : la fonctionnalité est désactivée (aucun bulletin publié, aucun appel à l'API). |
| `SHAMELESS_PRONOSTICS_RECONCILE_SECONDS` | Intervalle de re-vérification des résultats de pronostics (DOFD après clôture des votes, défaut 60). `<= 0` : pas de boucle — les événements et le redémarrage rattrapent. |
| `SHAMELESS_WEB_URL` | URL publique du site (liens de récap). |
| `SHAMELESS_CLIPS_CHANNEL_ID` | Salon texte des clips (#17). Chaque vidéo qui y est publiée est déposée sur l'API. Vide = dépôt des clips désactivé. |
| `SHAMELESS_CLIPS_MAX_BYTES` | Taille max d'une vidéo déposée (défaut 500 Mo). La limite réglée dans Shameless s'applique aussi si elle est plus petite. |
| `FORWARDED_ALLOW_IPS` | IPs du reverse proxy autorisées à poser `X-Forwarded-*` (lu directement par uvicorn). |

Sens des appels : l'API Shameless appelle le bot (candidats vocaux, webhooks), et **le bot appelle aussi l'API** sur les routes `/bot/…` (présences des Spectateurs, votes, puis pronostics et clips en Phase 2) avec `Authorization: Bearer <SHAMELESS_BOT_TO_API_KEY>` et `SHAMELESS_API_URL`. Le bot n'a pas le credential inverse (`SHAMELESS_BOT_API_KEY`) dans ce sens : les deux clés sont distinctes. `SHAMELESS_WEB_URL` ne sert qu'à construire des liens affichés dans Discord.

Credentials : générez des valeurs aléatoires longues (par ex. `openssl rand -hex 32`), stockez-les dans l'env du bot et dans celle de l'API. Rotation = refaire une liaison par code, ou changer les deux env puis redémarrer si le bot n'a jamais été lié par code.

## Candidats vocaux (Picker)

`GET /internal/shameless/voice-candidates`, avec `Authorization: Bearer <SHAMELESS_BOT_API_KEY>`.

Seule l'API Shameless (côté serveur) appelle cet endpoint. Le navigateur passe par l'API et ne reçoit jamais le credential.

Réponse `200` :

```json
{ "channel_id": "123456789012345678", "member_ids": ["111...", "222..."] }
```

- Le salon retenu est le vocal du serveur configuré qui a le plus de membres humains. Les bots ne sont ni comptés ni renvoyés.
- En cas d'égalité, le salon avec le plus petit ID Discord gagne.
- Les IDs sont des chaînes (snowflakes Discord stables, triés par ordre croissant). Aucun nom ni surnom n'est renvoyé.
- Personne en vocal : `{ "channel_id": null, "member_ids": [] }`.

Erreurs : `401` si le credential est absent ou faux. `503` si le bot n'est pas prêt ou si le serveur configuré n'est pas dans son cache.

## Callback webhook

`POST /internal/shameless/webhook`, exposé en HTTPS par le reverse proxy public.
L'URL de callback à configurer côté API est `https://<hôte public du bot>/internal/shameless/webhook`
(même chemin derrière le proxy, ex. `https://bot.example.org/internal/shameless/webhook` -> `http://127.0.0.1:9000/internal/shameless/webhook`).
Idem pour `GET https://<hôte public du bot>/internal/shameless/voice-candidates`.

Headers :

- `X-Shameless-Timestamp` : timestamp Unix (secondes).
- `X-Shameless-Signature` : `sha256=` + hex(HMAC-SHA256(secret, `"{timestamp}." + body brut`)).

Enveloppe JSON (version 1) :

```json
{
  "version": 1,
  "event_id": "stable-unique-id",
  "type": "teams_formed | captain_link | spectator_link | game_started | game_completed | cost_tier_changed",
  "occurred_at": "2026-10-17T20:00:00Z",
  "data": { "...": "snapshot propre au type" }
}
```

Réponses :

| Code | Corps | Sens pour l'émetteur |
| --- | --- | --- |
| 200 | `{"status": "processed"}` | Traité. |
| 200 | `{"status": "duplicate"}` | `event_id` déjà **traité avec succès** (même après redémarrage) : rien n'est rejoué. |
| 200 | `{"status": "ignored"}` | Type sans handler : acquitté, non enregistré. |
| 401 | | Signature absente, invalide ou expirée. |
| 409 | `{"detail": "in_progress"}` | Une autre livraison de cet `event_id` est en cours : **retenter** plus tard. |
| 422 | | Enveloppe invalide ou version non supportée. |
| 500 | | Le handler a échoué : réservation annulée, **retenter**. |
| 503 | | Secret non configuré ou bot pas encore prêt : retenter. |
| 504 | | Handler trop long (annulé) : **retenter**. La réservation expire après `SHAMELESS_CLAIM_LEASE_SECONDS` (409 d'ici là), puis le retry est exécuté. |

L'`event_id` est réservé dans SQLite (`processing`) **avant** l'exécution du handler, puis marqué
`done` après succès. Seul `done` répond `duplicate` : un event en cours, échoué, interrompu par un
timeout ou par un crash du bot finit par être ré-exécuté par un retry (« au moins une fois »).
Les effets Discord restent idempotents : chaque annonce / récap est gardé par `(type, series_id | game_id)` en SQLite.

Compromis restant (« au plus une fois » pour les messages) : la garde d'un message est posée
juste avant `send`. Si Discord publie le message mais que le bot plante ou que le handler expire
avant d'avoir reçu la réponse, la garde est libérée (timeout) et le retry peut republier ce
message (doublon possible), ou bien elle est conservée (crash) et le message n'est jamais
republié. Ces cas exigent une panne au moment exact de l'envoi.

## Équipes formées (`teams_formed`)

Shameless envoie `teams_formed` quand le Picker valide les Teams et la Série, avant la Draft de champions. Le bot s'en sert pour ouvrir les pronostics ; il ne déplace personne en vocal. Snapshot attendu dans `data` :

```json
{
  "series_id": "s-1",
  "team_a": { "name": "...", "players": [{ "discord_id": "111111111111111111" }, { "discord_id": null }] },
  "team_b": { "name": "...", "players": [{ "discord_id": "222222222222222222" }] }
}
```

## Liens de draft (`captain_link` / `spectator_link`)

Cog `cogs.shameless_links`. Un lien de draft est un secret : il n'apparaît dans aucun log. Réglages `links_enabled` (coupé : rien ne part, et le bot répond `dm-echec` `autre` pour que l'organisateur envoie le lien) et `spectator_channel_id` (absent : salon d'annonce ; aucun des deux : rien n'est posté).

```json
{ "series_id": "7", "team": "A", "team_name": "Équipe A", "captain": { "name": "Zed Main", "discord_id": "101" }, "url": "https://…" }
```

- **`captain_link`** : `url` part en MP au Capitaine, puis le bot appelle `POST /bot/series/{id}/liens-capitaine/{A|B}/dm-envoye`, ou `…/dm-echec` avec `{"raison": "compte_non_lie" | "dm_ferme" | "autre"}`. `url` null : aucun MP, `dm-echec` avec `autre`.
- **`spectator_link`** (`series_id`, `url`) : `url` est postée une seule fois par Série. `url` null : rien n'est posté.
- Discord ou l'API injoignable : `500`, Shameless retente. Un MP déjà parti n'est pas renvoyé, seul le compte rendu est rejoué. Un refus définitif de l'API (`404` d'un Shameless sans `dm-envoye`, `409`) est acquitté.
- L'envoi est noté juste après `send` : un crash à cet instant exact peut le doubler, jamais faire annoncer un MP qui n'est pas parti.

## Changements de cost (`cost_tier_changed`)

Cog `cogs.shameless_ranks`. Shameless envoie l'event quand une Game fait passer un Joueur dans un autre tier de cost (D à SS), placement compris. Réglages `ranks_enabled` et `ranks_channel_id` (absent : rien n'est posté).

```json
{ "player_id": "22", "player_name": "Wakes", "champion": "JarvanIV",
  "old_tier": "B", "new_tier": "A", "old_cost": 3.4, "new_cost": 3.6 }
```

- Une phrase et l'affiche « promotion » (ou « rétrogradation ») sur le champion du Joueur, une seule fois par `event_id`. Personne n'est mentionné.
- `champion` null ou inconnu : le fond est uni. Snapshot incomplet : journalisé et acquitté, un retry n'y changerait rien.

## Annonces, récaps et présences par Game (`game_started` / `game_completed`)

Cog `cogs.shameless_games`. Messages publiés dans `SHAMELESS_ANNOUNCE_CHANNEL_ID`. Sans salon ou annonces coupées, rien n'est publié mais les présences sont suivies.

Teams au même format que `teams_formed` (`team_a` / `team_b`) ; `winner` et `series_score` utilisent `A` / `B`.

Snapshot `game_started` attendu :

```json
{
  "series_id": "s-1", "game_id": "g-1", "game_number": 1, "best_of": 3,
  "series_url": "https://…/series/s-1",
  "team_a": { "name": "Les Chauves", "side": "blue", "players": [{ "name": "Zed Main", "discord_id": "101" }],
              "picks": ["Zed", "Vi", "Jinx", "Thresh", "Garen"] },
  "team_b": { "name": "Les Barbus", "side": "red", "players": [ … ] },
  "participant_discord_ids": ["101", "…"]
}
```

Snapshot `game_completed` attendu (stats joueur = contrat Shameless #52) :

```json
{
  "series_id": "s-1", "game_id": "g-1", "game_number": 1, "best_of": 3,
  "winner": "A", "series_score": { "A": 1, "B": 0 }, "duration_seconds": 1834,
  "recap_url": "https://…/games/g-1",
  "team_a": { "name": "…", "side": "blue", "players": [{
      "name": "Zed Main", "discord_id": "101", "champion": "Zed", "role": "MID",
      "kills": 12, "deaths": 3, "assists": 7, "cs": 243, "cs_per_min": 7.9,
      "kill_participation": 0.61, "damage": 31250, "performance_score": 88 }] },
  "team_b": { … },
  "participant_discord_ids": ["101", "…"]
}
```

- **Annonce de Série** : au premier `game_started` reçu pour un `series_id` (normalement la Game n°1, mais aussi une Game suivante si celui de la Game 1 a été raté), une seule fois par `series_id`, même si l'API republie avec un autre `event_id` ou après redémarrage.
- **Picks** : `picks` donne les champions draftés par l'équipe, sans dire quel Joueur joue quoi. Sans cinq picks de chaque côté (Game sans draft), l'annonce montre un duel de rivaux tiré par `series_id`.
- **Affiches** : l'annonce, le récap et la Série gagnée sont des images dessinées par `services/affiches.py` (portraits des champions pris sur Data Dragon, gardés dans le dossier temporaire). Dessin raté ou trop long (10 s) : l'embed d'avant part à la place. Permission « Joindre des fichiers » absente : le texte alternatif de l'image part à la place.
- **Série gagnée** : après le récap de la dernière Game, une fois par `series_id`. Un BO1 n'a que son récap.
- **Récap** : une image par `game_id` (vainqueur, deux Teams, score de Série, stats fournies, lien web). Lien = `recap_url`, sinon `SHAMELESS_WEB_URL/games/{game_id}`. Tous les champs sont optionnels : ce qui manque n'est pas affiché. Le vote GROSSE MERDE (#15) est proposé dans `SHAMELESS_VOTE_CHANNEL_ID` (section suivante).
- Salon supprimé ou interdit : rien n'est publié, c'est journalisé et la suite de l'event continue. Autre échec de Discord : le webhook répond `500` et le retry republie.
- **Présences (Spectateurs)** : `game_started` ouvre une fenêtre pour `game_id`, `game_completed` la ferme. Pendant la fenêtre, les comptes humains vus dans **n'importe quel salon vocal du serveur `SHAMELESS_GUILD_ID`** (Team 1, Team 2 ou tout autre vocal ; présents au départ, arrivés ensuite, présents à la fin) sont enregistrés dans SQLite, hors `participant_discord_ids` (à défaut, les `discord_id` des Teams) et hors bots. Les vocaux des autres serveurs sont ignorés. Le bot doit avoir **View Channel** sur tous les vocaux à observer : un salon invisible pour lui n'est pas compté. Un ensemble par Game ; la fenêtre ouverte survit à un redémarrage (et au `on_ready`, les présents sont rattrapés). À la clôture, cet ensemble est transmis à l'API (section suivante).

## Spectateurs transmis à l'API (`PUT /bot/games/{id}/spectateurs`)

À la clôture d'une Game (`game_completed`), le bot pousse vers l'API l'ensemble observé, avant la fermeture des votes (10 minutes après cette clôture) :

- Route `/bot/...` uniquement, sur `SHAMELESS_API_URL`, avec `Authorization: Bearer <SHAMELESS_BOT_TO_API_KEY>`. Le `game_id` du snapshot (identifiant numérique de la Game) forme le chemin ; un `game_id` absent ou non numérique est logué et ignoré — l'event reste acquitté, un retry ne réparerait pas le payload.
- Corps `{"discordIds": ["...", ...]}` : snowflakes en texte, triés. La transmission **remplace** l'ensemble côté API : elle peut être rejouée telle quelle après un échec, sans créer de doublon.
- Le récap est publié **avant** la transmission. Un échec de transmission (réponse `500` du webhook) ne republie donc pas le récap au retry : seule la transmission est rejouée.
- Échecs : panne réseau, `5xx`, `401` ou config (`SHAMELESS_API_URL`, `SHAMELESS_BOT_TO_API_KEY`) absente -> l'event n'est pas acquitté (`500`) et Shameless retente. `400`, `404` ou `409` (votes déjà clos) -> logués puis acquittés : retenter n'y changerait rien.
- La clé ne figure jamais dans un message d'erreur ni dans un log. Lecture côté bot pour les tests : `ShamelessApiClient.put_spectateurs(game_id, discord_ids)` (`services/shameless_client.py`).

## Pronostics (`teams_formed` / `game_started` / `game_completed`, #16)

Avant chaque Game, les Spectateurs pronostiquent l'équipe gagnante et le DOFD ; après la Game, le bot annonce les bonnes réponses. **Aucun point, aucun classement, aucun titre Doyen** n'est attribué : les pronostics sont seulement listés.

Cog `cogs.shameless_pronostics`. Désactivé si la fonction est coupée ou sans salon (aucun appel à l'API). Le dispatcher webhook chaîne plusieurs handlers par type d'event (`services.shameless_events.ShamelessEventDispatcher`) : #16 observe `teams_formed`, `game_started` et `game_completed` **sans remplacer** ceux de #4/#5.

Cycle :

1. `teams_formed` (Série créée) ou `game_completed` (Game suivante) : le bot lit `GET /bot/series/{id}/pronostics`. Si `gameNumber` est présent, il publie le bulletin (embed + menus) dans `SHAMELESS_PRONOSTICS_CHANNEL_ID`, **au plus une fois par (Série, n° de Game)**. `gameNumber` null (Game lancée / Série terminée) : rien n'est proposé.
2. Le Spectateur choisit dans les menus : chaque choix met à jour son pronostic et le transmet aussitôt via `PUT /bot/series/{id}/pronostics` :

   ```json
   { "pronostiqueurDiscordId": "…", "pronostiqueurNom": "…", "gameNumber": 2,
     "equipeGagnante": "A", "dofdPlayerId": 21 }
   ```

   Tous les champs sont envoyés (`null` explicite). L'API **remplace** le pronostic entier ; les deux choix à `null` le retirent.
3. `game_started` : verrou en SQLite (en plus du refus `409` de l'API). Une soumission après le lancement est refusée et expliquée en éphémère.
4. `game_completed` : le bot lit `GET /bot/games/{id}/pronostics` et annonce **séparément** le vainqueur (dès `vainqueurConnu`), puis le DOFD (dès `votesClos`, 10 min après la clôture). Chaque titre n'est annoncé qu'une fois par Game ; les Games en attente de résultat sont re-vérifiées par une boucle interne (intervalle `SHAMELESS_PRONOSTICS_RECONCILE_SECONDS`) et après redémarrage.

Règles d'éligibilité et de validation (identiques au contrat, ADR 0013) :

- **Tout compte Discord non lié à un Joueur de la composition courante** peut pronostiquer. Les `discordId` des dix Joueurs de `teamA`+`teamB` de l'aperçu sont exclus ; un Joueur est refusé côté bot **et** par l'API (`400`).
- DOFD : uniquement un `playerId` de la composition courante. Vainqueur : `"A"` ou `"B"`. Un choix hors composition est refusé sans appel API.
- Les erreurs `400`/`409` de l'API (game verrouillée, mauvais `gameNumber`, Joueur…) sont affichées au Spectateur telles que fournies par l'API.
- Panne réseau / `5xx` / config manquante lors d'un handler : l'event n'est pas acquitté (`500`), Shameless retente. Payload non réparable (`404`, `series_id` non numérique) : logué puis acquitté.

Lecteur côté bot pour les tests : `ShamelessApiClient.get_series_pronostics` / `put_pronostic` / `get_game_pronostics` (`services/shameless_client.py`).

## Vote GROSSE MERDE (`dofd`, `PUT` et `GET /bot/games/{id}/votes`)

Cog `cogs.shameless_votes`. À `game_completed`, le bot lit le contexte de la Game (`GET /bot/games/{id}`) — source de vérité des dix Joueurs, du statut et de `completedAt` — puis propose le bulletin GROSSE MERDE dans `SHAMELESS_VOTE_CHANNEL_ID` (un menu : le vote part dès le choix). Votes coupés ou sans salon : rien n'est proposé, l'event est acquitté. Si le contexte ou Discord est momentanément indisponible, le handler échoue (`500`) et Shameless retente ; une Game inconnue (`404`) est acquittée.

- **Éligibilité** : c'est l'API qui décide. Les dix Joueurs de la Game (via leur compte Discord lié) et les Spectateurs transmis à la clôture par #14 peuvent voter ; les autres reçoivent le refus de l'API (`400`), affiché en éphémère au votant. Aucune liste d'éligibilité n'est recopiée côté bot.
- **Bulletin** : un seul choix, `GROSSE MERDE` (le `dofd` de l'API), facultatif. Le vote et le pronostic MVP n'existent plus (ADR 0023 de Shameless) : un menu MVP encore affiché sur un ancien message répond qu'il n'est plus pris en compte. Chaque choix envoie `PUT /bot/games/{id}/votes` avec `{"votantDiscordId", "dofdPlayerId"}` (`null` retire le bulletin). Un même votant remplace donc son bulletin autant de fois qu'il veut.
- **Auto-vote** : le bot refuse de désigner le Joueur auquel le votant est lié, avant tout appel ; l'API le refuserait de toute façon (`400`).
- **Erreurs API** : `400`/`409` (non éligible, Joueur hors de la Game, auto-vote, votes clos, fenêtre à venir…) sont affichés au votant avec le message de l'API. Panne réseau / `5xx` : le votant est invité à réessayer. La clé ne fuit jamais.
- **Clôture** : à `votesFermentLe` de `GET /bot/games/{id}`, ou, si Shameless ne le donne pas, dix minutes après `completedAt` (`SHAMELESS_VOTE_DURATION_SECONDS`), le bot relit `GET /bot/games/{id}/votes` et annonce les gagnants — **tous** les Joueurs à égalité sont reconnus. Avant la clôture, aucun décompte ni gagnant n'est lu ni affiché (l'API les masque de toute façon).
- **Redémarrage** : l'échéance et les Joueurs vivent dans SQLite (`shameless_vote_windows`). Au boot et à chaque `on_ready`, les fenêtres non annoncées sont relues : celles dont l'échéance est passée sont closes immédiatement, les autres reçoivent un nouveau rappel, et la vue persistante est réenregistrée. Le bulletin n'est jamais republié (publication gardée en SQLite). Le bot ne conserve **aucun** résultat : l'API reste la seule source ; le store ne porte qu'un drapeau « annonce faite ».
- Lecture côté bot pour les tests : `ShamelessApiClient.get_game`, `put_votes`, `get_votes` (`services/shameless_client.py`).

## Clips déposés sur l'API (`POST /bot/clips`)

Cog `cogs.shameless_clips`. Chaque vidéo publiée dans `SHAMELESS_CLIPS_CHANNEL_ID` est téléchargée puis transmise à l'API, qui la garde en stockage durable (ADR 0014) : les liens Discord finissent par expirer, le clip reste consultable sur le site.

- **Types acceptés** : `video/mp4`, `video/webm` et `video/quicktime` (`.mp4`, `.webm`, `.mov`) — les mêmes que l'API. Le `Content-Type` vu par Discord fait foi ; s'il est absent ou générique (`application/octet-stream`), l'extension du fichier tranche. Tout autre fichier est refusé et signalé à l'auteur.
- **Taille** : au-delà de la plus petite des deux limites, `SHAMELESS_CLIPS_MAX_BYTES` (défaut 500 Mo) et `tailleMaxClipOctets` de `GET /bot/sante` (lue à chaque vidéo, absente d'un ancien Shameless), la vidéo est refusée **sans être téléchargée**. Une vidéo vide est refusée de la même façon.
- **Transfert** : `multipart/form-data` sur `POST /bot/clips` (routes `/bot` uniquement, `Authorization: Bearer <SHAMELESS_BOT_TO_API_KEY>`), avec `fichier`, `messageId`, `attachmentId`, `auteurDiscordId`, `auteurNom` et `publieLe` (heure de publication du message, ISO 8601 UTC). Chaque pièce jointe d'un message part dès sa réception ; le bot ne stocke rien localement.
- **Rejeu** : sur une panne transitoire (réseau, `5xx`, `401`, `429`), le bot **rejoue lui-même** le dépôt avec le **même** `attachmentId` (les mêmes octets, borné à 3 tentatives) : l'API est idempotente sur `attachmentId` (201 au premier dépôt, 200 au rejeu, vidéo non réécrite), le rejeu ne crée donc **pas** de doublon. Republier le message Discord ne rejoue rien : cela crée un **nouvel** `attachmentId`, que l'API ne peut pas dédupliquer.
- **Erreurs**, toujours affichées à l'auteur du clip dans le salon :
  - type, taille ou vidéo vide : message local, sans appel à l'API ;
  - refus définitif de l'API (`400`, `413`, `409`…) : le détail de l'API est affiché tel quel, sans rejeu ;
  - panne (réseau, `5xx`, `401`, `429`) ou config (`SHAMELESS_API_URL`, `SHAMELESS_BOT_TO_API_KEY`) absente après épuisement des rejeux : l'auteur est invité à **réessayer plus tard** (pas à republier, ce qui créerait un nouvel `attachmentId`).
- **Rattachement** : le bot n'attache jamais un clip à une Game lui-même. Il lit la réponse de l'API (`clipId`, `gameId`, `rattachement`) : l'API n'attache automatiquement que si une **Game unique est plausible** (jour de publication, heure de la Game, ADR 0014) ; sinon le clip reste à rattacher à la main depuis le site.
- **Dépôt confirmé** : une réponse `2xx` (201, ou 200 au rejeu) vaut confirmation. Le succès est tracé dans les logs (`clipId`, `gameId`, `rattachement`) et le bot n'écrit rien dans Discord. La clé `SHAMELESS_BOT_TO_API_KEY` n'apparaît jamais dans Discord ni dans un log.
- Clips coupés ou salon non configuré (`SHAMELESS_CLIPS_CHANNEL_ID` vide) : le dépôt des clips est simplement désactivé, le bot démarre normalement.
- Les messages du bot lui-même et ceux publiés hors du salon configuré sont ignorés.

Lecture côté bot pour les tests : `ShamelessApiClient.post_clip(...)` (`services/shameless_client.py`) et `services.shameless_clips.video_of` (types et taille).

## Rôles de cost (`GET /bot/costs`)

Cog `cogs.shameless_roles`. Chaque minute, le bot relit le tier de cost de tous les comptes Discord liés et corrige les rôles du serveur `SHAMELESS_GUILD_ID` : `Cost D`, `Cost C`, `Cost B`, `Cost A`, `Cost S`, `Cost SS`.

- **Rôles** : le bot crée ceux qui manquent, sans aucune permission, aux couleurs du site, juste sous son propre rôle. Il les reconnaît à leur nom exact : un rôle renommé est recréé. Leurs membres sont affichés à part et tout le monde peut les mentionner : le bot remet ces deux options si on les coupe. Couleur, icône et place peuvent être changées à la main, le bot n'y revient pas.
- **Membres** : un compte lié reçoit le rôle de son tier et perd les autres rôles de cost ; un compte délié les perd tous. Aucun autre rôle n'est touché.
- **Erreurs** : si Shameless ne répond pas ou refuse, aucun rôle ne bouge. S'il manque un droit au bot, la santé le dit et le bot reprend dès que c'est réglé.
- Fonction coupée : les rôles déjà donnés restent.

## Docker

```sh
cp .env.example .env   # puis remplir, ne jamais commiter
docker compose up -d --build
```

- Le volume nommé `shameless-data` est monté sur `/data` et contient `shameless.sqlite3`.
  **Il doit persister entre redéploiements** : le perdre fait rejouer des événements déjà traités.
  Sauvegarde : `docker compose cp bot:/data/shameless.sqlite3 ./backup.sqlite3`.
- Le port 9000 n'est publié que sur `127.0.0.1` de l'hôte ; seul le reverse proxy HTTPS l'expose.
- `.env` est exclu de l'image (`.dockerignore`) et fourni au runtime via `env_file`.

## Discord Developer Portal

- Scopes d'installation : `bot` et `applications.commands`.
- Gateway intents privilégiés : `main.py` démarre avec `discord.Intents.all()`, qui demande **les trois** intents privilégiés. Activez-les tous dans *Bot > Privileged Gateway Intents*, sinon la connexion est refusée :
  - **Presence Intent** ;
  - **Server Members Intent** (membres présents en vocal) ;
  - **Message Content Intent** (commandes préfixées des autres cogs, messages du salon des clips).
  L'intent `voice_states` (non privilégié) est indispensable.
- Rôles de cost : **Manage Roles** sur le serveur, et le rôle du bot placé au-dessus des rôles `Cost …`. Pour que leur couleur se voie, il doit aussi être au-dessus des autres rôles colorés des membres, avant la création des rôles.
- Permissions serveur : **View Channel** sur **tous** les salons vocaux du serveur à observer (Picker et présences Spectateurs).
- Salon d'annonce (`SHAMELESS_ANNOUNCE_CHANNEL_ID`) : **Send Messages**, **Embed Links** et **Attach Files** (les affiches) ; pareil pour les votes et les pronostics.
- Salon des votes (`SHAMELESS_VOTE_CHANNEL_ID`) : **Send Messages** et **Embed Links** (bulletin, puis annonce des résultats).
- Salon des pronostics (`SHAMELESS_PRONOSTICS_CHANNEL_ID`) : **Send Messages** et **Embed Links** ; le bot y publie un bulletin cliquable (boutons et menu), il n'a besoin d'aucune permission spéciale pour recevoir les clics.
- Salon des clips (`SHAMELESS_CLIPS_CHANNEL_ID`) : **View Channel**, **Read Message History** et **Send Messages** (la réponse d'erreur à l'auteur) ; le bot doit aussi pouvoir **joindre des fichiers** (Attach Files) s'il doit répondre avec un fichier — ce n'est pas le cas ici.

## Tests

```sh
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```
