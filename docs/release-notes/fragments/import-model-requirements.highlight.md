### Imports bring the models a pipeline needs

A pipeline now lists the self-hosted models its nodes call. Importing it on its own, or
importing something that depends on it, plans those models and installs any that are
missing, as importing a package already did. The import page shows each model and which
resource needs it. An import whose resources need one model at versions that cannot all
hold is refused before anything is created.
