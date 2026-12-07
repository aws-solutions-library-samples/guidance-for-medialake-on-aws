"""Names in a GLOBAL namespace must carry the account and the region.

S3 bucket names and Cognito user-pool domain prefixes are unique across *every AWS
account*, not per account. So ``{prefix}-{env}-{name}`` is not a name — it is a claim on a
string that another customer of this platform, deploying with the same ``resource_prefix``
and ``environment``, has an equal right to. The loser of that race gets
``BucketAlreadyExists`` for a bucket it cannot see, inspect or delete. One account deploying
to two regions collides the same way.

**What shipped broken was not the naming helper — it was the helper's fallback.** Both
``ResourceNames.bucket_name`` and the auth stack's domain prefix degraded to an
account-less name whenever the account arrived as an unresolved CDK token, which is what
``Stack.account`` is when ``CDK_DEFAULT_ACCOUNT`` is unset. Two things were wrong with that:

1. It was reached *precisely* when the account was unknown, and it responded by removing the
   only two components that make the name unique — including a region it usually still had,
   since the region comes from config rather than from credentials.
2. It could not protect any deployment. You cannot deploy without credentials, and the CDK
   CLI sets ``CDK_DEFAULT_ACCOUNT`` whenever it can resolve them, so an account-less name
   could only ever be produced by a synth that could never deploy. Its only real effect was
   to let a synth-only gate pass on names that differ from the ones a deploy creates.

Both refuse now, and ``MEDIALAKE_SYNTH_ACCOUNT`` is what makes that affordable: it feeds
the naming layer only, so a credential-less synth gets fully-qualified names while its
stacks stay environment-agnostic. Giving them a real ``CDK_DEFAULT_ACCOUNT`` instead makes
every stack environment-SPECIFIC, and ``CoreStack``'s VPC then needs an availability-zone
lookup that no credential-less job can perform — which is how the first attempt at this
failed in the real pipeline.

These tests pin the refusal, the accepted shape, and the escape hatch, because a future
"make synth work without credentials" change would otherwise reintroduce the fallback and
look like a fix.

Validates: global-namespace uniqueness for S3 and Cognito.
"""

from __future__ import annotations

import re

import pytest

from constants import (
    SYNTH_ACCOUNT_ENV_VAR,
    ResourceNames,
    is_unresolved_cdk_token,
    naming_account,
)

#: What ``Stack.account`` actually renders as with no ``env`` on the Stack. Hardcoded from an
#: observed value rather than constructed, so this test does not depend on CDK internals to
#: describe the input it is about.
UNRESOLVED_ACCOUNT = "${Token[AWS.AccountId.5]}"
UNRESOLVED_REGION = "${Token[Stack.Region.42]}"

#: ``{prefix}-{env}-{name}-{account7}-{region}``. Anchored, so a name that merely *contains*
#: an account-looking run does not pass.
QUALIFIED = re.compile(r"^[a-z0-9][a-z0-9.-]*-\d{7}-[a-z]{2}-[a-z]+-\d$")


class TestTheAcceptedShape:
    def test_a_bucket_name_carries_account_and_region(self) -> None:
        name = ResourceNames.bucket_name(
            "logs", "dev", "ml2", account_id="123456789012", region="us-east-1"
        )
        assert name == "ml2-dev-logs-1234567-us-east-1"
        assert QUALIFIED.match(name)

    def test_two_accounts_get_different_names(self) -> None:
        """The property that matters. Same prefix, same environment, same bucket — and the
        two deployments must not claim one string."""
        first = ResourceNames.bucket_name(
            "media-assets", "dev", "ml2", account_id="123456789012", region="us-east-1"
        )
        second = ResourceNames.bucket_name(
            "media-assets", "dev", "ml2", account_id="999999999999", region="us-east-1"
        )
        assert first != second

    def test_two_regions_get_different_names(self) -> None:
        first = ResourceNames.bucket_name(
            "media-assets", "dev", "ml2", account_id="123456789012", region="us-east-1"
        )
        second = ResourceNames.bucket_name(
            "media-assets", "dev", "ml2", account_id="123456789012", region="eu-west-1"
        )
        assert first != second

    def test_the_account_is_truncated_not_embedded_whole(self) -> None:
        """Seven characters, because a bucket name is capped at 63 and the suffix has to
        leave room for the longest ``name`` this platform uses."""
        name = ResourceNames.bucket_name(
            "connector-artifacts", "dev", "ml2", account_id="123456789012", region="us-east-1"
        )
        assert "1234567" in name
        assert "123456789012" not in name
        assert len(name) <= 63


class TestTheRefusal:
    """A name that cannot be qualified is an error, never a shorter name."""

    @pytest.fixture(autouse=True)
    def _no_placeholder(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """These assert the refusal, so the synth escape hatch must be absent.

        Autouse rather than per-test: a developer with ``MEDIALAKE_SYNTH_ACCOUNT`` exported
        would otherwise see every one of these pass for the wrong reason.
        """
        monkeypatch.delenv(SYNTH_ACCOUNT_ENV_VAR, raising=False)

    @pytest.mark.parametrize(
        ("account_id", "region", "label"),
        [
            (UNRESOLVED_ACCOUNT, "us-east-1", "an unresolved account with a known region"),
            ("123456789012", UNRESOLVED_REGION, "a known account with an unresolved region"),
            (UNRESOLVED_ACCOUNT, UNRESOLVED_REGION, "both unresolved"),
            ("", "us-east-1", "no account at all"),
            ("123456789012", "", "no region at all"),
            ("", "", "neither supplied"),
        ],
    )
    def test_an_unqualifiable_name_raises(self, account_id: str, region: str, label: str) -> None:
        with pytest.raises(ValueError) as exc:
            ResourceNames.bucket_name("logs", "dev", "ml2", account_id=account_id, region=region)
        message = str(exc.value)
        # The remedy has to be in the message: the reader is looking at a synth failure and
        # the cause is an unset environment variable three layers away.
        assert SYNTH_ACCOUNT_ENV_VAR in message
        assert "GLOBAL" in message

    def test_it_does_not_fall_back_to_an_unqualified_name(self) -> None:
        """The specific regression. ``<prefix>-dev-s3-logs`` was the old fallback, and it is the
        shape two different AWS accounts would both claim."""
        with pytest.raises(ValueError):
            ResourceNames.bucket_name(
                "logs", "dev", "ml2", account_id=UNRESOLVED_ACCOUNT, region="us-east-1"
            )

    def test_the_unresolved_token_detector_still_recognises_a_real_account(self) -> None:
        """Guards the other direction: a detector that called a real account "unresolved"
        would refuse every legitimate deploy."""
        assert not is_unresolved_cdk_token("123456789012")
        assert is_unresolved_cdk_token(UNRESOLVED_ACCOUNT)


class TestTheSynthEscapeHatch:
    """``MEDIALAKE_SYNTH_ACCOUNT`` qualifies a name without making the stack env-specific.

    The obvious way to give a credential-less synth an account is ``CDK_DEFAULT_ACCOUNT``,
    and it does not work: a concrete account makes every stack environment-SPECIFIC, so
    CDK resolves context providers against it, ``CoreStack``'s VPC needs its availability
    zones, and that is an AWS call the job cannot make. Verified against the real pipeline —
    ``verify:synth`` failed with "Need to perform AWS calls for account 000000000000, but no
    credentials have been configured".

    So the naming account is separated from the stack's environment. This is what makes the
    refusal above affordable rather than a gate nobody can satisfy.
    """

    def test_the_placeholder_qualifies_the_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(SYNTH_ACCOUNT_ENV_VAR, "000000000000")
        name = ResourceNames.bucket_name(
            "logs", "dev", "ml2", account_id=UNRESOLVED_ACCOUNT, region="us-east-1"
        )
        assert name == "ml2-dev-logs-0000000-us-east-1"
        assert QUALIFIED.match(name)

    def test_a_real_account_always_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The placeholder must never be able to rename a real deployment's bucket."""
        monkeypatch.setenv(SYNTH_ACCOUNT_ENV_VAR, "000000000000")
        name = ResourceNames.bucket_name(
            "logs", "dev", "ml2", account_id="123456789012", region="us-east-1"
        )
        assert name == "ml2-dev-logs-1234567-us-east-1"

    def test_it_does_not_rescue_a_missing_region(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """It is an ACCOUNT placeholder. The region comes from config rather than from
        credentials, so an unresolved region is a different problem and stays refused."""
        monkeypatch.setenv(SYNTH_ACCOUNT_ENV_VAR, "000000000000")
        with pytest.raises(ValueError):
            ResourceNames.bucket_name(
                "logs", "dev", "ml2", account_id=UNRESOLVED_ACCOUNT, region=UNRESOLVED_REGION
            )

    def test_an_empty_or_token_placeholder_is_ignored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A blank or garbage value must not read as "an account was supplied"."""
        for value in ("", "   ", UNRESOLVED_ACCOUNT):
            monkeypatch.setenv(SYNTH_ACCOUNT_ENV_VAR, value)
            with pytest.raises(ValueError):
                ResourceNames.bucket_name(
                    "logs", "dev", "ml2", account_id=UNRESOLVED_ACCOUNT, region="us-east-1"
                )

    def test_naming_account_prefers_the_real_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(SYNTH_ACCOUNT_ENV_VAR, "000000000000")
        assert naming_account("123456789012") == "123456789012"
        assert naming_account(UNRESOLVED_ACCOUNT) == "000000000000"
        monkeypatch.delenv(SYNTH_ACCOUNT_ENV_VAR)
        assert naming_account(UNRESOLVED_ACCOUNT) == ""


class TestNoBucketBypassesTheQualifier:
    """A bucket that builds its own name inline must still carry account AND region.

    Four buckets in this app interpolate a name rather than calling the helper, and one of
    them — the connector sync-infrastructure bucket — was
    ``{prefix}-{env}-connector-sync-{account}`` with **no region**. S3 names are global, so
    that resolved to one name in every region and the same account deploying to a second
    region failed with ``BucketAlreadyOwnedByYou``. ``cold_tier_table.py`` had already been
    bitten by this and carries a note about it; this one was still live, which is what a
    per-call-site convention gets you.

    Asserted against the SOURCE rather than a synthesized template so it runs without CDK
    context, and paired with the identical check in ``verify:synth`` which reads the real
    templates. Source catches the pattern; the template check catches the result.
    """

    def test_every_inline_bucket_name_includes_the_region(self) -> None:
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[2]
        # An f-string assigned to `bucket_name=` that interpolates the account.
        inline = re.compile(r"bucket_name=\(?\s*\n?\s*f\"([^\"]*\{[^\"]*account[^\"]*\}[^\"]*)\"")
        offenders: list[str] = []
        for path in sorted(root.rglob("*.py")):
            if "tests" in path.parts:
                continue
            for match in inline.finditer(path.read_text(errors="ignore")):
                template = match.group(1)
                if "region" not in template:
                    offenders.append(f"{path.relative_to(root)}: {template}")
        assert not offenders, (
            "these bucket names interpolate the account but not the region, so one account "
            "deploying to two regions collides with itself "
            f"(BucketAlreadyOwnedByYou): {offenders}"
        )


class TestEveryCallerSuppliesBoth:
    """No call site may rely on the arguments being optional.

    They default to ``""`` for signature compatibility, and that default now raises — so a
    caller that omits them fails at synth. This asserts none currently do, which is what
    makes the refusal safe rather than a latent break waiting for an uncommon code path.
    """

    def test_no_call_site_omits_the_account_or_region(self) -> None:
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[2]
        offenders: list[str] = []
        pattern = re.compile(r"ResourceNames\.bucket_name\(\s*(.*?)\n\s*\)", re.S)
        for path in sorted(root.rglob("*.py")):
            if "tests" in path.parts or path.name == "_core.py":
                continue
            for match in pattern.finditer(path.read_text(errors="ignore")):
                block = match.group(1)
                if "account_id=" not in block or "region=" not in block:
                    offenders.append(f"{path.relative_to(root)}: {block.splitlines()[0].strip()}")
        assert not offenders, (
            "these bucket_name call sites do not pass account_id and region, so they will "
            f"raise at synth: {offenders}"
        )
