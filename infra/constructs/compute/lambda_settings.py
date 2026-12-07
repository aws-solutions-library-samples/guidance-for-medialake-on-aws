"""Per-environment Lambda concurrency settings, reachable from any construct.

``LambdaFactory`` instances are created inside ~40 stacks and constructs, and none of
them is handed the merged config. Rather than thread the config through every one,
``app.py`` registers each environment's Lambda settings once, as a resource-less
construct at the root of the App, and the factory looks it up by resource prefix
and environment.

Two properties make this safe:

* It is scoped to the construct tree. Two Apps (e.g. two tests) never see each
  other's settings, and two environments in one App are kept apart by key.
* Absence is meaningful. A factory with no registered settings, as in most unit
  tests, behaves exactly as before.

Only the concurrency settings are read from here. The factory's other config-driven
defaults still require a ``MergedConfig`` to be passed to it explicitly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from constructs import Construct

if TYPE_CHECKING:
    from config.models.merged_models import LambdaConfig

__all__ = ["LambdaSettings"]


class LambdaSettings(Construct):
    """Holds one environment's ``LambdaConfig`` at the root of the App."""

    def __init__(
        self,
        app: Construct,
        *,
        resource_prefix: str,
        environment: str,
        lambda_config: LambdaConfig,
    ) -> None:
        super().__init__(app, self.construct_id(resource_prefix, environment))
        self.lambda_config = lambda_config

    @staticmethod
    def construct_id(resource_prefix: str, environment: str) -> str:
        return f"LambdaSettings-{resource_prefix}-{environment}"

    @classmethod
    def find(cls, scope: Construct, resource_prefix: str, environment: str) -> LambdaConfig | None:
        """The registered settings for an environment, or None if there are none."""
        child = scope.node.root.node.try_find_child(cls.construct_id(resource_prefix, environment))
        return child.lambda_config if isinstance(child, cls) else None
