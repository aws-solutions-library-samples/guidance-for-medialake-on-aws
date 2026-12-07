# Générer des embeddings

Génère des embeddings vectoriels pour une ressource via le service Models, afin de les stocker dans un index vectoriel par modalité et de les servir à la recherche sémantique. C'est un pur producteur : il n'écrit dans aucun index, associez-le donc à Stocker les embeddings. Le fournisseur n'est jamais appelé ici : le service Models gère les identifiants, la politique par locataire, l'attribution des coûts et le format de la requête au fournisseur. Changer de modèle d'embedding est donc un changement de configuration, et aucune clé d'API n'est jamais à la portée de ce nœud.

## Ce qu'il lit

- **Modalité** décide de ce qui est envoyé. Texte envoie le champ **Texte**, qui peut référencer une sortie amont avec `{{...}}`, par exemple un résumé de transcription. Vidéo, image et audio envoient une référence `s3://` vers le média de la ressource ; le fournisseur lit l'objet lui-même, ce qui permet d'encoder une vidéo de plusieurs gigaoctets, et une URL HTTPS présignée est refusée plutôt que téléchargée.
- **Représentation** choisit la représentation de la ressource à encoder, résolue par le service Assets. Le proxy de visionnage convient presque toujours : il est bien plus léger que l'original, déjà normalisé et sémantiquement identique pour la recherche. **URI S3 du média (remplacement)** contourne cette recherche pour un média qu'une étape amont vient de produire et qui n'est pas encore enregistré.
- **ID de la ressource** nomme la ressource. Laissé vide, le nœud lit la ressource que nomme le déclencheur ou l'étape amont.
- Les options **Vecteurs** ne s'appliquent qu'à la vidéo et à l'audio, et chacune est limitée à ce que propose le modèle choisi : les familles d'embedding (visuel, audio, transcription), les portées (un vecteur par clip, un pour toute la ressource, ou les deux), la segmentation (coupes dynamiques aux changements de plan, coupes fixes à longueur constante) et l'ajout d'un vecteur intermodal fusionné par clip. Laissée vide, chacune utilise la valeur par défaut du modèle. **Dimension** doit correspondre à l'index vectoriel cible ; Stocker les embeddings refuse un lot qui ne correspond pas plutôt que d'écrire des vecteurs impossibles à rechercher.

## La sortie qu'il émet

Personne ne choisit le mode d'exécution ; il découle de la configuration, et le panneau l'indique sous Modalité :

- **Le texte sur un modèle fournisseur épinglé** est encodé en ligne. Le nœud émet **Embeddings** : les vecteurs, chacun avec sa clé, son intervalle de temps et sa famille, ainsi que la ressource, le modèle et l'utilisation. Reliez-la à Stocker les embeddings.
- **Tout le reste** s'exécute comme une tâche distincte : la vidéo et l'audio, qu'aucun modèle ne traite en ligne ; l'image, que la conception garde en tâche ; et toute modalité sur un alias de modèle ou une chaîne de référence, car un alias peut être redirigé après l'enregistrement du pipeline. Le nœud émet **Tâche asynchrone**. Reliez-la à Attendre une tâche asynchrone, et la fin de l'attente à Stocker les embeddings.

La vidéo et l'audio renvoient des vecteurs par clip, un par segment avec son propre intervalle de temps : c'est ce qui fait qu'un résultat sémantique tombe sur un timecode plutôt que sur toute la ressource.

## Avant de l'exécuter

- Le modèle doit avoir la capacité `embed`, et sa dimension doit correspondre à l'index vectoriel de destination.
- Pour Texte, le champ Texte doit se résoudre en quelque chose. Une expression qui ne se résout en rien arrête l'étape avec un message qui nomme le champ.
- Avec **Échouer si le média manque** activé (par défaut), une représentation introuvable fait échouer l'étape. Désactivé, l'étape indique `skipped` avec la raison et émet Embeddings sans vecteur, pour qu'une branche d'enrichissement facultative n'interrompe pas l'exécution.
- Si le service Models répond dans l'autre mode que celui pour lequel le pipeline a été enregistré (le modèle derrière un alias a changé), l'étape échoue et vous demande de réenregistrer le pipeline, ce qui déduit à nouveau le mode.
