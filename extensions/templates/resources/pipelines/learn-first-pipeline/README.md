# Learn: First Pipeline

A small pipeline that shows the ideas the rest of the guide builds on, in one graph:
a trigger, a node it connects to, a template variable, and an execution you can read.

Run it on any asset. It finishes in seconds and costs almost nothing: no transcoding,
no models, no external services, and no setup.

## What it does

1. **Run on an asset** (`manual-trigger`) — you start it from an asset's actions, or from the canvas with Test Pipeline.
2. **Wait** (`delay`) — pauses for `${wait_seconds}` seconds. That value is a *template variable*: you fill it once, when you import.

Open the execution afterwards to see each step, its input and its output.

## When to use

As the first thing you import. It is deliberately not useful on its own, but everything in it is real.

## Gotchas

- `wait_seconds` has a default (2). Variables with a default are optional at import; a variable without one parks the import until you supply it — *Learn: Chain by Event* shows that.
