# Secret Santa et Secret Aid

Deux échanges de cadeaux identiques, chacun avec sa commande (`$$santa`, `$$aid`), ses affiches et sa page dans `/admin`. Le code est commun : `services/exchanges.py` et `cogs/exchanges.py`, un `Kind` par échange. Le Secret Aid est désactivé au départ : l'activer en haut de sa page, ou avec `$$aid on`.

## Page `/admin`

- **Tirage en cours** : qui a reçu son MP, relance des échecs, clôture, annulation.
- **Infos du cadeau** : nom, budget, livraison, date. Les changer ne les renvoie pas : passer par « Écrire aux participants ».
- **Écrire aux participants** : message personnalisé, à tous ou à une sélection, rappel, infos, ou la question « À qui as-tu offert ? ».
- **Nouveau tirage** : participants cochés à la main ou d'après les réactions d'un message, et anciens tirages dont aucun binôme ne doit revenir (un Secret Santa peut servir pour un Secret Aid). S'il n'existe aucun tirage possible, rien n'est enregistré ni envoyé.
- **Historique** : binômes des tirages clôturés, à compléter ou corriger. « Ajouter un ancien tirage » en saisit un entier ; seuls ceux-là se suppriment.

- **Tests** : chaque message envoyé pour de vrai à une personne ou dans un salon, avec de faux noms et la mention « TEST », et un tirage à blanc. Rien n'est enregistré ; ils marchent même échange désactivé.

## Commandes

`$$santa` depuis le serveur envoie en MP un panneau à boutons, valable 30 minutes. Chaque bouton existe aussi en sous-commande (`$$help santa`). Les réponses qui ne doivent pas être publiques partent en MP à celui qui lance la commande. `$$santa draw` évite les binômes du dernier tirage clôturé.

Seuls les IDs de `include/exchange_organizers.txt` peuvent s'en servir. `retry` est réservé à celui qui a lancé le tirage, ou à tous les organisateurs s'il vient du site.

## Confidentialité

- Les binômes restent en base (`exchange_participants`, fichier `SHAMELESS_DB_PATH` en `0600`) pour ne pas les refaire. Avant la clôture, ni la page, ni les commandes, ni les logs ne les montrent. Ouvrir le fichier de base les montrerait.
- Clôturer est définitif. Annuler efface les binômes et prévient ceux qui avaient reçu un nom.
- Un seul tirage en cours par échange et par serveur, garanti par la base.

## Reprise de l'ancien Secret Santa

Au premier démarrage, les tables `secret_santa_*` sont copiées, puis laissées telles quelles. L'ancien bot effaçait un binôme dès son MP envoyé : seuls reviennent ceux que les participants ont déclarés et ceux des MP en échec. Le tirage le plus récent arrive « en cours » : envoyer la question à ceux qui manquent, ou clôturer puis saisir.
