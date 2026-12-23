"""Find Region leaks in a synthesized cloud assembly.

A deployment outside us-east-1 must not carry us-east-1 or a Bedrock inference
profile from another geography in its templates. Either one deploys, then fails at
runtime (a cross-Region ARN the role cannot use, a profile Bedrock refuses to
serve from the calling Region). :func:`scan` reports both:

(a) ``us-east-1`` in any ``*.template.json`` other than ``*-EdgeStack``, which is
    pinned to us-east-1 because CloudFront requires its WAF WebACL and certificate
    there. In ``*-UIStack`` the only occurrences allowed are its reads of the
    EdgeStack's SSM parameters (``ssm:us-east-1:``, ``"region":"us-east-1"`` in
    the custom-resource call, ``@us-east-1#`` in the cross-Region reference).
    Not applied when the deployment Region is us-east-1 itself.
(b) A Bedrock profile ID whose geographic prefix is not one
    ``BedrockModels.geo_preference(region)`` offers, in the templates and in the
    platform seed bundle (a top-level ``asset.*.json`` containing
    ``"modelProfiles"``). ``global.`` profiles are allowed everywhere.

Code assets (directories) are not scanned: runtime fallbacks and their tests
legitimately name other geographies.

Usage: ``python -m tests._regional_leaks <cloud-assembly-dir> <region>`` from
``infra/``; exits 1 when there is any violation.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from constants import BedrockModels

EDGE_REGION = "us-east-1"

#: UIStack's reads of the EdgeStack's us-east-1 SSM parameters, in every form the
#: template can spell them (plain, and inside a JSON string with escaped quotes).
_UI_STACK_ALLOWED = re.compile(
    r"ssm:us-east-1:"
    r"|\\*\"region\\*\"\s*:\s*\\*\"us-east-1\\*\""
    r"|@us-east-1#"
)

_PROFILE_ID = re.compile(
    r"\b(us-gov|us|eu|apac|jp|au|ca|in|global)\."
    r"(anthropic|amazon|twelvelabs|stability|cohere|meta|mistral|deepseek|writer)\."
    # ``amazon.com`` after a word ending in ``-in``/``-us`` is a hostname, not a model.
    r"(?!com\b)[A-Za-z0-9][A-Za-z0-9._:-]*"
)


#: The validation stack's residue sweep (and the deprovision stack's, which deletes dead
#: EdgeStacks at teardown start) reach the edge region to remove what an
#: earlier deployment left in us-east-1 (EdgeStack, CLOUDFRONT WAF, ACM, edge SSM,
#: WAF log groups). Allowed only in the forms the residue role and its EDGE_REGION
#: variable use: an ARN region segment and the variable's value.
_VALIDATION_STACK_ALLOWED = re.compile(r":us-east-1:|\"EDGE_REGION\"\s*:\s*\"us-east-1\"")


def _allowed_prefixes(region: str) -> set[str]:
    return {*BedrockModels.geo_preference(region), "global"}


def _templates(outdir: Path) -> list[Path]:
    return sorted(
        p
        for p in outdir.rglob("*.template.json")
        if not any(part.startswith("asset.") for part in p.relative_to(outdir).parts)
    )


def _seed_bundles(outdir: Path) -> list[Path]:
    return sorted(
        p
        for p in outdir.glob("asset.*.json")
        if p.is_file() and '"modelProfiles"' in p.read_text(encoding="utf-8")
    )


def _edge_region_violation(path: Path, text: str) -> str | None:
    stack = path.name.removesuffix(".template.json")
    if stack.endswith("-EdgeStack"):
        return None
    if stack.endswith("-UIStack"):
        text = _UI_STACK_ALLOWED.sub("", text)
    if stack.endswith(("-deployment-validation", "-DeprovisionStack")):
        text = _VALIDATION_STACK_ALLOWED.sub("", text)
    count = text.count(EDGE_REGION)
    if not count:
        return None
    return f"{path.name}: {EDGE_REGION} appears {count} time(s) outside the edge reads"


def _profile_violations(path: Path, text: str, allowed: set[str], region: str) -> list[str]:
    foreign = sorted({m.group(0) for m in _PROFILE_ID.finditer(text) if m.group(1) not in allowed})
    return [
        f"{path.name}: Bedrock profile {model_id} is outside the geography of {region}"
        for model_id in foreign
    ]


def scan(outdir: Path, region: str) -> list[str]:
    """Every Region leak in the cloud assembly at ``outdir`` for a ``region`` deployment."""
    allowed = _allowed_prefixes(region)
    violations: list[str] = []
    for path in _templates(outdir):
        text = path.read_text(encoding="utf-8")
        if region != EDGE_REGION:
            edge = _edge_region_violation(path, text)
            if edge:
                violations.append(edge)
        violations.extend(_profile_violations(path, text, allowed, region))
    for path in _seed_bundles(outdir):
        violations.extend(
            _profile_violations(path, path.read_text(encoding="utf-8"), allowed, region)
        )
    return violations


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: python -m tests._regional_leaks <cloud-assembly-dir> <region>\n")
        return 2
    outdir, region = Path(argv[0]), argv[1]
    violations = scan(outdir, region)
    for violation in violations:
        sys.stdout.write(f"{violation}\n")
    sys.stdout.write(f"{len(violations)} Region leak(s) in {outdir} for {region}\n")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
