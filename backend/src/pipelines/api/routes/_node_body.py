"""The keys of a node body whose values are kept as saved when a read camelizes it.

``configuration`` holds parameter values keyed by manifest names, and
``face_overrides`` maps parameter names to pins, and a trigger's ``event_params`` is
keyed by param names. All are data: camelizing their keys
would turn ``fail_on_error`` into ``failOnError``, a parameter that does not exist
(reads keep parameter names). Membership is tested on the snake key, so
``face_overrides`` itself is renamed ``faceOverrides`` and its value left alone.
"""

NODE_BODY_PRESERVE_KEYS = frozenset({"configuration", "face_overrides", "event_params"})
