"""A customer template of kind ``file`` with Media Lake's values filled in.

``GET /connectors/{id}/setup/template`` serves the template a type publishes with its
package (an ARM template: a JSON document with a ``parameters`` object). Media Lake's
values (the declaration's ``setup.values``) become the ``defaultValue`` of the parameters
of the same name. Nothing else changes.

A secret never enters the document. A parameter whose type starts with ``secure``
(``securestring``, ``secureObject``) gets no default from this module, whatever the
values hold: a value aimed at one is refused, and a default the published file carries on
one is removed. The customer types the secret into the hidden field the portal shows.

Pure: no I/O.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable, Mapping
from typing import Any

__all__ = [
    "MAX_TEMPLATE_BYTES",
    "SETUP_TEMPLATE_INVALID",
    "SetupTemplateInvalid",
    "fill_arm_template",
    "parse_template",
]

#: The most bytes of a published template the platform reads.
MAX_TEMPLATE_BYTES = 256 * 1024

#: The stable error code of a template that cannot be filled in.
SETUP_TEMPLATE_INVALID = "SETUP_TEMPLATE_INVALID"

_SECURE_PREFIX = "secure"


class SetupTemplateInvalid(ValueError):
    """The published template cannot be filled in with this declaration's values."""


def parse_template(raw: bytes | str) -> dict[str, Any]:
    """The published template as a dict: JSON only, at most :data:`MAX_TEMPLATE_BYTES`."""
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    if len(data) > MAX_TEMPLATE_BYTES:
        raise SetupTemplateInvalid(f"the template is larger than {MAX_TEMPLATE_BYTES} bytes")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise SetupTemplateInvalid("the template is not a JSON document") from err
    if not isinstance(document, dict):
        raise SetupTemplateInvalid("the template is not a JSON object")
    return document


def _is_secure(parameter: Mapping[str, Any]) -> bool:
    return str(parameter.get("type", "")).strip().lower().startswith(_SECURE_PREFIX)


def fill_arm_template(
    template: dict[str, Any],
    values: Mapping[str, str],
    *,
    secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """A copy of ``template`` with ``parameters[name].defaultValue`` set for each of ``values``.

    ``secrets`` are the names the declaration shows once (``setup.secrets``): each must not
    be among ``values`` and must not carry a default in the answer.

    Raises :class:`SetupTemplateInvalid` for a template with no ``parameters`` object, a
    value name with no parameter, a value aimed at a ``secure*`` parameter or at a
    declared secret, a secret named by the declaration that is not a ``secure*``
    parameter, or a value that is not text. Parameters the declaration does not name are
    left as they are, except that a default on a ``secure*`` parameter is removed.
    """
    parameters = template.get("parameters")
    if not isinstance(parameters, dict):
        raise SetupTemplateInvalid("the template has no 'parameters' object")
    secret_names = set(secrets)
    clash = sorted(secret_names & set(values))
    if clash:
        raise SetupTemplateInvalid(f"a declared secret cannot also be a filled value: {clash}")
    result = copy.deepcopy(template)
    out_parameters: dict[str, Any] = result["parameters"]
    for name, value in values.items():
        parameter = out_parameters.get(name)
        if not isinstance(parameter, dict):
            raise SetupTemplateInvalid(f"the template has no parameter {name!r}")
        if _is_secure(parameter):
            raise SetupTemplateInvalid(f"parameter {name!r} is a secure type and takes no default")
        if not isinstance(value, str):
            raise SetupTemplateInvalid(f"the value for {name!r} is not text")
        parameter["defaultValue"] = value
    for name in secret_names:
        parameter = out_parameters.get(name)
        if isinstance(parameter, dict) and not _is_secure(parameter):
            raise SetupTemplateInvalid(f"the secret {name!r} is not a secure parameter")
    for parameter in out_parameters.values():
        if isinstance(parameter, dict) and _is_secure(parameter):
            parameter.pop("defaultValue", None)
    return result
