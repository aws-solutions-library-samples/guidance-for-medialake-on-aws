# Learn: Chain by Artifact

Two pipelines connected by *what one of them produces*. This one has no idea which
pipeline registered the representation — it only knows a `proxy/web` appeared.

## What it does

1. **When a proxy/web is registered** (`representation-registered-trigger`) — fires for every representation of the selected types, from any pipeline or any other producer.
2. **Echo** (`echo-rs`) — shows you the registration event.

## When to use

When the thing you care about is the *artifact*, not who made it. A pipeline that
indexes every new thumbnail, or reacts to every new transcript, belongs here. It
is the loosest kind of coupling: producers and consumers never name each other.

## Try it

Import this, then upload an image so the default image pipeline registers its
representations. Open **Executions**: this pipeline starts a few seconds after a
representation is registered, and the lineage view shows the two runs linked by the asset.

## Gotchas

- It fires for *every* matching registration, including ones you did not intend. Narrow `representation_types` in the trigger's settings if you only want some.
