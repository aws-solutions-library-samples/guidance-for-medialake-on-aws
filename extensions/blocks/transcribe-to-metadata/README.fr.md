# Transcrire vers les métadonnées

Présigne la source, la transcrit dans une tâche en file d'attente et écrit la transcription dans les métadonnées de la ressource.

Composé de : `presign-url → transcribe-submit → wait-for-async-job → transcribe-collect → update-asset-metadata`.

Extrait de `aws-transcribe-pipeline`. Un bloc est un vocabulaire d'édition : le déposer place ces nœuds avec leurs liens et les valeurs qu'ils lisent les uns chez les autres ; la Step Function les compile exactement comme s'ils avaient été placés un par un.

**Pourquoi une file d'attente.** *Lancer la transcription* (`transcribe-submit`) demande au service Models une transcription asynchrone et renvoie une tâche ; *Attendre la transcription* met l'exécution en pause sur cette tâche jusqu'à sa fin ; *Lire la transcription* (`transcribe-collect`, le lecteur dont l'entrée est `completion`) transforme la tâche terminée en segments. Le service Models refuse un appel en ligne à Amazon Transcribe, qui est asynchrone : le nœud en ligne `transcribe-audio` ne peut donc pas remplacer ce bloc.

Les réglages de transcription (modèle, langue, diarisation) se trouvent sur *Lancer la transcription*, et chaque préréglage les y définit. Amazon Transcribe en mode lot exige que la langue soit nommée (`en-US`) ; il ne la détecte jamais. Le préréglage *Parole — détection automatique de la langue* utilise Wizper, qui la détecte.
