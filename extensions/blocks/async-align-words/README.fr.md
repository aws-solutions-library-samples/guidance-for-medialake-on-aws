# Aligner les mots (asynchrone)

Soumet une tâche d'alignement des mots, l'attend et récupère les mots alignés. Les trois nœuds dont toute tâche asynchrone a besoin, reliés pour que le collecteur lise la tâche lancée par le soumetteur.

Composé de : `align-words-submit → wait-for-async-job → align-words`.

Un bloc est un vocabulaire d'édition : le déposer place ces nœuds avec leurs liens et les valeurs qu'ils lisent les uns chez les autres ; la Step Function les compile exactement comme s'ils avaient été placés un par un.
