# Import Screenplay

Run on a Fountain or Final Draft screenplay asset to write its narrative graph with
**Parse Screenplay**: a narrative scene per scene, a character per speaking role, a
narrative location per story place, and the links between them. Give the feature or
episode's entity id in the run form to link the scenes to it; every draft of that
production then lands on the same scenes.

The `import_mode` variable can make the pipeline a report (`dry_run`) or a parse only
(`off`). Ships in the OMC Narrative Package, whose scene types it writes.
