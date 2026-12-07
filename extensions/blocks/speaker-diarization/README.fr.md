# Diarisation des locuteurs

Encode les voix, les regroupe en locuteurs et construit la sortie de diarisation : qui parle quand, prête pour les métadonnées ou un bandeau.

Composé de : `voice-embed → cluster-speakers → build-diarization-output`.

Un bloc est un vocabulaire d'édition : le déposer place ces nœuds avec leurs liens et les valeurs qu'ils lisent les uns chez les autres ; la Step Function les compile exactement comme s'ils avaient été placés un par un.
