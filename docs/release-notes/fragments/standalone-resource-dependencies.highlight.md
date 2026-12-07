### Import a template on its own, with what it needs

A template resource now brings the resources it depends on. Importing a pipeline that uses a
prompt or a schema, or an entity page that needs its entity type and relationships, plans those
resources too and links them up; a resource you already have is reused rather than created
again. Pipelines that used to import only as part of a package, such as the news interview,
content routing, sports review and lyrics pipelines, now import on their own.

Template authors declare each dependency once, on the resource, with the name its body uses
for it (`ref:`), so a package can simply list the resources it ships.
