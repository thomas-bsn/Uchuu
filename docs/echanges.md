# Secret Santa et Secret Aid

Deux échanges de cadeaux identiques, chacun avec sa commande (`$$santa`, `$$aid`), ses affiches et sa page dans `/admin`. Le code est commun : `services/exchanges.py` et `cogs/exchanges.py`, un `Kind` par échange. Le Secret Aid est désactivé au départ : l'activer en haut de sa page, ou avec `$$aid on`.

## Page `/admin`

- **Tirage en cours** : qui a reçu son MP, relance des échecs, clôture, annulation.
- **Infos du cadeau** : nom, budget, livraison, date, lieu. Réglables dès les inscriptions, puis reprises par le tirage. `$$santa infos` montre toujours la version à jour ; un MP déjà envoyé ne change pas : les renvoyer par « Écrire aux participants ».
- **Vote de la révélation** : pendant un tirage, jusqu'à 10 dates, et vocal ou IRL, plusieurs choix possibles. « Voter » ouvre un bulletin privé : on choisit au moins une date et un lieu, puis on valide. Le vote se change jusqu'à la fermeture. Seuls les participants votent. À la fermeture, la date et le lieu en tête vont dans les infos (à égalité, le premier proposé) ; il reste à les renvoyer. Clôturer ou annuler le tirage ferme le vote.
- **Écrire aux participants** : message personnalisé, à tous ou à une sélection, rappel, infos, ou la question « À qui as-tu offert ? ».
- **Inscriptions** : le bot poste un message dans le salon choisi, avec « Je participe » et « Je me retire ». Il se ferme tout seul (24 heures par défaut, 7 jours au plus, à 30 secondes près) ou à la main, et garde la liste des inscrits. Il ne notifie personne et ne lance pas le tirage. Si le bot était arrêté à l'heure prévue, il ferme à son retour.
- **Nouveau tirage** : possible une fois les inscriptions fermées. Les inscrits sont cochés d'avance ; on peut aussi cocher à la main ou lire les réactions de son propre message. Aucun binôme connu des anciens tirages cochés ne revient : le dernier Secret Santa et le dernier Secret Aid le sont d'avance. S'il n'existe aucun tirage possible, rien n'est enregistré ni envoyé.
- **Historique** : Secret Santa, Secret Aid ou les deux, de ce serveur ou de tous, depuis chaque page. Les tirages des autres serveurs peuvent aussi être évités : une personne y garde le même ID. Binômes des tirages clôturés, à compléter ou corriger. « Ajouter un ancien tirage » en saisit un entier ; seuls ceux-là se suppriment.
- **Tests** : chaque message envoyé pour de vrai à une personne ou dans un salon, avec de faux noms et la mention « TEST », et un tirage à blanc. Rien n'est enregistré ; ils marchent même échange désactivé.

## Commandes

`$$santa` depuis le serveur envoie en MP un panneau à boutons, valable 30 minutes. Chaque bouton existe aussi en sous-commande (`$$help santa`). Les réponses qui ne doivent pas être publiques partent en MP à celui qui lance la commande. `$$santa signup [heures]` poste les inscriptions dans le salon, `$$santa signup-close` les ferme, `$$santa vote <dates>` et `$$santa vote-close` font de même pour la révélation, `$$santa send-infos` envoie les infos à ceux qui n'ont pas la dernière version, `$$santa draw` tire parmi les inscrits (ou avec le lien et l'emoji de ton propre message). Les binômes connus du dernier Secret Santa et du dernier Secret Aid sont évités.

`$$santa infos` est ouvert à tous, sur le serveur comme en MP : participants, budget, livraison, date, lieu et étape en cours. Pour tout le reste, seuls les IDs de `include/exchange_organizers.txt` peuvent s'en servir. `retry` est réservé à celui qui a lancé le tirage, ou à tous les organisateurs s'il vient du site.

## Noms

La base identifie chacun par son ID Discord. La page et les organisateurs voient le nom d'utilisateur du moment ; les messages aux participants montrent le pseudo du serveur. Le nom gardé en base, remis à jour à chaque connexion du bot, ne sert que pour ceux que Discord ne trouve plus.

## Confidentialité

- Les binômes restent en base (`exchange_participants`, fichier `SHAMELESS_DB_PATH` en `0600`) pour ne pas les refaire. Avant la clôture, ni la page, ni les commandes, ni les logs ne les montrent. Ouvrir le fichier de base les montrerait.
- Clôturer est définitif. Annuler efface les binômes et prévient ceux qui avaient reçu un nom.
- Un seul tirage en cours par échange et par serveur, garanti par la base.

## Reprise de l'ancien Secret Santa

Au premier démarrage, les tables `secret_santa_*` sont copiées, puis laissées telles quelles. L'ancien bot effaçait un binôme dès son MP envoyé : seuls reviennent ceux que les participants ont déclarés et ceux des MP en échec. Le tirage le plus récent arrive « en cours » : envoyer la question à ceux qui manquent, ou clôturer puis saisir.
