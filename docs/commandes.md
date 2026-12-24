# Commandes

Préfixe par défaut : `$$` (`BOT_PREFIX`). `$$help` n'affiche que ce que la personne peut utiliser.

| Commande | Rôle | Qui |
| --- | --- | --- |
| `$$santa` | Panneau Secret Santa en MP (voir `docs/secret-santa.md`) | Organisateurs |
| `$$santa <numéro>` | En MP : dire à qui on a offert | Participants |
| `$$troll`, `$$troll on`, `off`, `list`, `add <membre> [nom]`, `remove <membre>` | Mode troll et targets | Propriétaire |
| `$$pp` | .zip des photos de profil | Propriétaire |
| `$$clean <nombre> [membre]` | Supprime des messages | Gérer les messages |
| `$$manyl`, `$$ping`, `$$help [commande]` | | Tous |

Propriétaire : celui de l'application dans le portail développeur Discord (ou son équipe).

Mode troll et targets sont stockés dans `SHAMELESS_DB_PATH` et survivent aux redémarrages. `include/target.txt` n'est lu qu'une fois, au premier démarrage, pour remplir la base.
