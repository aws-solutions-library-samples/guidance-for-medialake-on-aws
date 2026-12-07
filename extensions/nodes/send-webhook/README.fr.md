# Envoyer un webhook

Publie (POST) un événement JSON vers une URL HTTPS externe, éventuellement signé avec une signature Standard Webhooks. Les nouvelles tentatives réutilisent le même webhook-id pour que le destinataire puisse dédoublonner.

## Ce qui est envoyé

```json
{"type": "<Event Type>", "timestamp": "<ISO 8601>", "data": <Payload or upstream data>}
```

avec les en-têtes `webhook-id`, `webhook-timestamp`, `Idempotency-Key` (identique à `webhook-id`)
et, quand un secret de signature est lié, `webhook-signature: v1,<base64>`, le schéma
[Standard Webhooks](https://www.standardwebhooks.com/) : n'importe quelle bibliothèque Standard
Webhooks la vérifie. Les webhooks entrants de Media Lake la vérifient aussi.

## Pièges

- Le secret de signature doit être un secret Standard Webhooks (`whsec_` + base64). Stockez-le
  comme intégration de type **valeur sécurisée** et liez-le dans Secret de signature.
- `webhook-id` est dérivé de l'exécution et du nœud : une étape réessayée envoie le même
  identifiant, dédoublonnez donc dessus chez le destinataire.
- Seules les adresses HTTPS publiques sont joignables ; les redirections sont revérifiées à
  chaque saut.
- Les réponses 429 et 5xx sont réessayées (nouvelles tentatives de l'étape) ; une réponse 4xx fait
  échouer l'étape, ou part vers Refusé quand Échouer en cas d'erreur est désactivé.
