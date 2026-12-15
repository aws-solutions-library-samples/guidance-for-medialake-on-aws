"""What a model's licence is called, where its text lives and whether it limits commercial use.

The platform admits only the licences in ``manifest.ALLOWED_LICENSES``. This table gives each
one the facts the catalog, the install confirmation and the model list must state, so a
non-commercial model is never presented as an ordinary open one. A test pins its keys to
``ALLOWED_LICENSES``: a licence cannot be admitted without a name, a link and a commercial-use
statement.

``commercial_use``:

* ``allowed``: commercial use is allowed (attribution or notices may apply).
* ``restricted``: commercial use is allowed only under conditions (a revenue threshold or a
  territory), spelled out in ``note``.
* ``non-commercial``: the licence forbids commercial use of the weights.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CommercialUse = Literal["allowed", "restricted", "non-commercial"]


@dataclass(frozen=True)
class LicenseInfo:
    name: str
    url: str
    commercial_use: CommercialUse
    note: str | None = None


LICENSES: dict[str, LicenseInfo] = {
    "Apache-2.0": LicenseInfo(
        "Apache License 2.0", "https://www.apache.org/licenses/LICENSE-2.0", "allowed"
    ),
    "MIT": LicenseInfo("MIT License", "https://opensource.org/license/mit", "allowed"),
    "BSD-3-Clause": LicenseInfo(
        "BSD 3-Clause License", "https://opensource.org/license/bsd-3-clause", "allowed"
    ),
    "CC-BY-4.0": LicenseInfo(
        "Creative Commons Attribution 4.0",
        "https://creativecommons.org/licenses/by/4.0/",
        "allowed",
    ),
    "LicenseRef-SAM": LicenseInfo(
        "SAM License", "https://huggingface.co/facebook/sam3/blob/main/LICENSE", "allowed"
    ),
    "LicenseRef-FLUX-Non-Commercial": LicenseInfo(
        "FLUX Non-Commercial License",
        "https://huggingface.co/black-forest-labs/FLUX.2-dev/blob/main/LICENSE.md",
        "non-commercial",
        "The weights and their derivatives may not be used commercially without a licence "
        "from Black Forest Labs.",
    ),
    "LicenseRef-FLUX-1-dev-Non-Commercial": LicenseInfo(
        "FLUX.1 [dev] Non-Commercial License",
        "https://huggingface.co/black-forest-labs/FLUX.1-dev/blob/main/LICENSE.md",
        "non-commercial",
        "The weights and their derivatives may not be used commercially without a licence "
        "from Black Forest Labs.",
    ),
    "LicenseRef-LTX-2-Community": LicenseInfo(
        "LTX-2 Community License Agreement",
        "https://github.com/Lightricks/LTX-2/blob/main/LICENSE-2",
        "restricted",
        "Entities with annual revenue of USD 10 million or more need a paid commercial "
        "licence from Lightricks. LTX-2.5 is covered by the LTX-2.x text, "
        "https://github.com/Lightricks/LTX-2/blob/main/LICENSE-2_x.",
    ),
    "LicenseRef-MiniMax-H3-Community": LicenseInfo(
        "MiniMax H3 Community License Agreement",
        "https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE",
        "restricted",
        "The licence excludes the European Union, the United Kingdom, South Korea and the "
        "United States, and carries an acceptable-use policy.",
    ),
}


def license_info(license_id: str | None) -> LicenseInfo | None:
    return LICENSES.get(license_id) if license_id else None
