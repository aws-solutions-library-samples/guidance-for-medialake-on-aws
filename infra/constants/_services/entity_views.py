"""Entity-view drift plane constants.

The revalidation worker's cadence, its metric names and the platform seeds the
reconciliation sweep expects to find. Kept here rather than inline in the stack because
each one is read in **more than one place** and the two readers must agree:

* {@link EntityViewDrift.SWEEP_SCHEDULE_HOURS} sets the EventBridge rate AND both alarm
  evaluation periods — one of which treats missing data as breaching, so a period shorter
  than the cadence would alarm between sweeps on a healthy deployment;
* the metric names are published by the Lambda and consumed by the alarms, and a typo in
  either direction produces an alarm that can never fire;
* {@link EntityViewDrift.EXPECTED_PLATFORM_SEEDS} is what the sweep compares the SYSTEM
  partition against, and it has to be the same list the hydration seeder pins.

"""

from __future__ import annotations

from .templates import TemplatesService


class _ExpectedPlatformSeeds:
    """Derives EXPECTED_PLATFORM_SEEDS on access, not at class definition.

    Reading ``TemplatesService.HYDRATED_ENTITY_VIEWS`` parses the template manifests with
    `yaml`; doing it while this class is being defined made `import constants` need yaml,
    which a bare interpreter (the model-artifact buildspecs) does not have.
    """

    def __get__(self, instance: object, owner: type) -> tuple[str, ...]:
        return tuple(
            entry_id.removesuffix("-entity-view")
            for entry_id, _version in TemplatesService.HYDRATED_ENTITY_VIEWS
        )


class EntityViewDrift:
    """The drift plane's cadence, telemetry and expectations."""

    #: How often the reconciliation sweep re-validates every published view.
    #:
    #: Deliberately the SAME cadence as the hydration sweep, and it is the same argument:
    #: this is the backstop for events that went missing, so the interval is the longest a
    #: stale "clean" flag may survive. Six hours is what the platform already accepts for
    #: the equivalent hydration gap, and running the two on different clocks would give an
    #: operator two different windows to reason about for one class of failure.
    SWEEP_SCHEDULE_HOURS: int = TemplatesService.HYDRATION_SWEEP_SCHEDULE_HOURS

    #: The EMF namespace both drift-plane functions publish under.
    #:
    #: Set EXPLICITLY on each function's ``POWERTOOLS_METRICS_NAMESPACE`` rather than
    #: inherited. ``BaseLambda`` defaults the namespace to the platform-wide
    #: ``MediaLake`` from ``base-config.json``, and an alarm naming anything else would
    #: watch a namespace nothing writes to — an alarm that cannot fire, which is worse
    #: than no alarm because it reads as coverage. A dedicated namespace (the
    #: notifications stack's pattern) also keeps a drift metric from being averaged
    #: against unrelated platform metrics of the same name.
    METRIC_NAMESPACE: str = "MediaLake/EntityViews"

    #: The ``service`` dimension Powertools attaches from ``POWERTOOLS_SERVICE_NAME``.
    #:
    #: Both the event-driven worker and the sweep set this to the same value, which
    #: matters because they emit the SAME metric names from the same shared core. Left
    #: to the default each would publish under its own lowercased construct id
    #: (``revalidateviewsfn`` / ``revalidateviewssweepfn``), splitting one signal into
    #: two half-signals and leaving every alarm here dimensioned on neither.
    METRIC_SERVICE: str = "entity-view-drift"

    #: A platform-scope view failed revalidation. The ops plane's only signal for it: a
    #: tenant admin cannot edit a platform seed, so the finding is informational on their
    #: surface and has nowhere else to go.
    #:
    #: Counts DRIFT only. An `unchecked` view is deliberately excluded and has its own
    #: metric below — otherwise an unreachable schema resolver pages an operator claiming a
    #: platform view failed validation, when nothing was validated at all.
    PLATFORM_DRIFT_METRIC: str = "EntityViewsPlatformDrift"

    #: Views whose field set did not resolve, so their bindings were not judged. Neither
    #: health nor drift: the plane is running and concluding nothing, which is what a
    #: missing resolve grant or a Schema Service outage looks like from here.
    VIEWS_UNCHECKED_METRIC: str = "EntityViewsUnchecked"

    #: Every view the plane re-checked, at any scope. The plane's own throughput signal.
    VIEWS_CHECKED_METRIC: str = "EntityViewsChecked"

    #: TENANT-scope views checked — the denominator of the unchecked-rate alarm.
    #:
    #: Deliberately not {@link VIEWS_CHECKED_METRIC}. A platform seed's field set is
    #: unresolvable by construction (the resolve route is tenant-scoped and the authorizer
    #: rejects the SYSTEM partition as a tenant — filed), so it is always unchecked. Both
    #: halves of the rate therefore exclude platform scope: include it in the numerator and
    #: the alarm sits at 100% on every fresh deployment; include it only in the denominator
    #: and a deployment whose every tenant view is unresolvable reads as 33% and never
    #: fires.
    TENANT_VIEWS_CHECKED_METRIC: str = "EntityViewTenantChecked"

    #: Views the sweep walked, published on every run including an empty one — so an
    #: absence of datapoints means the backstop stopped, which is otherwise invisible.
    #: Alarmed on ``SampleCount`` (did it run) rather than ``Sum`` (did it find
    #: anything), because an empty deployment is healthy and must not page.
    SWEEP_CHECKED_METRIC: str = "EntityViewSweepChecked"

    #: A declared platform seed the SYSTEM partition does not carry (hydration gap).
    SEED_GAP_METRIC: str = "EntityViewSeedGaps"

    #: A job the sweep could not complete — partition discovery, one partition's
    #: listing, or the seed presence check. Every one of those fails OPEN (reports no
    #: findings rather than false ones), which is right for a plane that accuses people
    #: and wrong for an operator reading "no gaps". This metric is what makes "nothing
    #: is wrong" and "I could not look" different datapoints.
    SWEEP_FAILURES_METRIC: str = "EntityViewSweepFailures"

    #: Partitions the sweep discovered as holding at least one published view. Published
    #: because zero is the signature of a broken discovery scan and is otherwise
    #: indistinguishable from a brand-new deployment.
    SWEEP_PARTITIONS_METRIC: str = "EntityViewSweepPartitions"

    #: One view the event-driven worker could not re-check, isolated so the rest of the
    #: partition still got checked. Isolation without a signal reads as success.
    VIEW_FAILURES_METRIC: str = "EntityViewRevalidationFailures"

    #: The entity types a deployment ships a platform view for.
    #:
    #: Derived from the hydration entries rather than restated, so the two cannot drift:
    #: ``TemplatesService.HYDRATED_ENTITY_VIEWS`` pins ``("person-entity-view", "1.0.0")``
    #: and the entity type is that id less the ``-entity-view`` suffix. An infra test pins
    #: the derivation, because a hand-written list here would silently stop matching the
    #: seeds the deploy actually imports.
    EXPECTED_PLATFORM_SEEDS: tuple[str, ...] = _ExpectedPlatformSeeds()  # type: ignore[assignment]
