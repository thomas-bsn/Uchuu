# Secret Santa

`$$santa` (depuis le serveur) envoie en MP un panneau : l'état du tirage et les boutons utiles à ce moment-là. Il expire après 30 minutes ou au redémarrage du bot : relancer `$$santa`. Chaque bouton existe aussi en sous-commande (`$$santa draw`, `$$santa retry`... ; détail : `$$help santa`) ; l'ancien nom `$$secret-santa` marche toujours. En MP, `$$santa <numéro>` enregistre à qui un participant a offert.

Une commande à préfixe n'a pas de réponse éphémère : la liste des participants, le statut, la confirmation et les résultats sont envoyés **en MP à celui qui lance la commande** (il doit donc avoir ses MP ouverts) ; le salon ne reçoit qu'un accusé « Réponse envoyée en MP ». Seuls les résultats de `test` et les erreurs de saisie sont visibles dans le salon.

- **Autorisation** : seuls les IDs listés dans `include/secret_santa_organizers.txt` (un par ligne) peuvent utiliser les commandes ; pour en ajouter, modifier ce fichier et redéployer. `retry` : en plus, uniquement l'organisateur enregistré au tirage.
- **Permissions du bot** : voir le salon + lire l'historique du message d'inscription (vérifié avant le tirage). Les MP ne demandent aucune permission, mais chaque participant doit autoriser les MP des membres du serveur.
- **Un tirage par serveur et par année**, irréversible : un second `draw` est refusé (garde atomique en base). Aucune commande de reset.
- **Persistance** : tables `secret_santa_*` dans `SHAMELESS_DB_PATH` (fichier en `0600`). Une attribution est effacée de la base dès que son MP est accepté ; seules celles des MP en échec subsistent, pour `retry`. Les logs ne contiennent que des compteurs. Ne pas ouvrir ce fichier avant la fin des envois si l'on veut rester ignorant des attributions.
- **`info`** : second message à tous les participants (budget libre, livraison en main propre ou par la poste, révélation en vocal le dimanche 20 décembre — texte dans `info_text`, `services/secret_santa.py`). Aperçu en MP puis confirmation par bouton ; jamais envoyé deux fois à la même personne, relancer la commande ne recontacte que les échecs. Ne lit que les donneurs, jamais un destinataire.
- **`thanks`** : message @everyone dans le salon où la commande (ou le panneau) a été lancée, après confirmation.
- **`off` / `on`** : désactive / réactive `test`, `draw`, `status`, `retry`, `info` (état en base, survit aux redémarrages). Après `off`, `retry` est bloqué aussi : faire `on` d'abord.
