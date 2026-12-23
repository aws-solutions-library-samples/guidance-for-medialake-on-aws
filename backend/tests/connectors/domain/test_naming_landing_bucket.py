"""The landing bucket's name: unique, valid for S3, and outside the platform-bucket patterns."""

from __future__ import annotations

import hashlib
import importlib.util
import random
import re
import sys
import types
import uuid
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from connectors.domain.naming import (
    MAX_BUCKET_NAME_LENGTH,
    ConnectorResourceNames,
    is_media_lake_bucket,
)

_REPO = Path(__file__).resolve().parents[4]
_PLATFORM_BUCKETS = _REPO / "infra" / "constants" / "_services" / "platform_buckets.py"

NAMES = ConnectorResourceNames("ml2", "dev")
CONNECTOR_ID = "8c1e2f3a-4b5c-4d6e-8f70-123456789abc"


@pytest.fixture
def platform_buckets(monkeypatch):
    """The real ``PlatformBuckets`` of the infra package, loaded without its CDK imports."""
    core = types.ModuleType("constants._core")
    core.naming_account = lambda account_id: account_id  # type: ignore[attr-defined]
    package = types.ModuleType("constants")
    package.__path__ = []  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "constants", package)
    monkeypatch.setitem(sys.modules, "constants._core", core)
    spec = importlib.util.spec_from_file_location("_platform_buckets_under_test", _PLATFORM_BUCKETS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PlatformBuckets


def _landing(connector_id=CONNECTOR_ID, account="123456789012", region="us-east-1", names=NAMES):
    return names.landing_bucket(connector_id, account_id=account, region=region)


class TestShape:
    def test_it_is_the_connector_stem_a_short_id_and_a_hash(self):
        digest = hashlib.sha256(f"123456789012:us-east-1:{CONNECTOR_ID}".encode()).hexdigest()
        assert _landing() == f"ml2-dev-connector-8c1e2f3a-x{digest[:7]}"

    def test_it_is_lower_case_and_a_valid_bucket_name(self):
        name = ConnectorResourceNames("ML2", "Dev").landing_bucket(
            "ABCDEF12-0000", account_id="1", region="us-east-1"
        )
        assert name == name.lower()
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", name)

    def test_the_same_inputs_give_the_same_name(self):
        assert _landing() == _landing()

    @pytest.mark.parametrize(
        "change",
        [
            {"account": "111122223333"},
            {"region": "eu-west-1"},
            {"connector_id": "8c1e2f3a-4b5c-4d6e-8f70-123456789abd"},
        ],
    )
    def test_each_input_changes_the_name(self, change):
        assert _landing(**change) != _landing()

    def test_two_connectors_with_one_short_id_still_differ(self):
        a = _landing("8c1e2f3a-0000-4000-8000-000000000001")
        b = _landing("8c1e2f3a-0000-4000-8000-000000000002")
        assert a[:-8] == b[:-8] and a != b

    @pytest.mark.parametrize(
        ("connector_id", "account", "region"),
        [("", "1", "r"), ("c", "", "r"), ("c", "1", "")],
    )
    def test_a_missing_input_is_refused(self, connector_id, account, region):
        with pytest.raises(ValueError, match="required"):
            NAMES.landing_bucket(connector_id, account_id=account, region=region)

    def test_a_name_over_63_characters_is_refused(self):
        long_names = ConnectorResourceNames("p" * 30, "e" * 20)
        with pytest.raises(ValueError, match="63"):
            long_names.landing_bucket(CONNECTOR_ID, account_id="1", region="r")

    def test_a_name_at_the_limit_is_accepted(self):
        # stem + 8 + "-x" + 7 = len(stem) + 17 + len("-connector-") ... fill to 63
        fixed = len("-connector-") + 8 + len("-x") + 7 + len("-")
        env_length = MAX_BUCKET_NAME_LENGTH - fixed - 3
        names = ConnectorResourceNames("abc", "e" * env_length)
        assert len(names.landing_bucket(CONNECTOR_ID, account_id="1", region="r")) == 63

    def test_a_name_s3_does_not_allow_is_refused(self):
        with pytest.raises(ValueError, match="valid S3 bucket name"):
            ConnectorResourceNames("ml_2", "dev").landing_bucket(
                CONNECTOR_ID, account_id="1", region="r"
            )


class TestPlatformBucketPatterns:
    """Read grants for customer media are "any bucket except platform buckets"; a landing
    bucket that matched an exclusion pattern would be unreadable by pipelines."""

    @staticmethod
    def _matches(patterns, bucket):
        arns = (f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/any/key")
        return [p for p in patterns for arn in arns if fnmatchcase(arn, p)]

    def test_the_real_patterns_never_match_for_any_account(self, platform_buckets):
        rng = random.Random(20261219)
        ids = [str(uuid.UUID(int=rng.getrandbits(128), version=4)) for _ in range(40)]
        # Connector ids that start with digits, the worst case for a "-{7 digits}-" match.
        ids += [f"{rng.randrange(10**8):08d}-1111-4111-8111-111111111111" for _ in range(20)]
        accounts = ["123456789012", "000000000000", "999999999999"]
        accounts += [f"{rng.randrange(10**12):012d}" for _ in range(30)]
        # An account whose first seven digits equal a connector's first seven characters.
        pairs = [(i, a) for i in ids for a in accounts]
        pairs += [(i, i[:7] + "00000") for i in ids if i[:7].isdigit()]
        for connector_id, account in pairs:
            bucket = _landing(connector_id, account, "us-east-1")
            for patterns in (
                platform_buckets.arn_patterns("ml2", "dev", account),
                platform_buckets.compact_arn_patterns("ml2", "dev", account),
            ):
                assert self._matches(patterns, bucket) == [], (bucket, account)

    def test_the_check_can_fail(self, platform_buckets):
        """A platform bucket name does match, so a clean result above means something."""
        account = "123456789012"
        platform = f"ml2-dev-uploads-{account[:7]}-us-east-1"
        assert self._matches(platform_buckets.arn_patterns("ml2", "dev", account), platform)
        assert self._matches(platform_buckets.compact_arn_patterns("ml2", "dev", account), platform)

    def test_the_name_has_no_seven_digit_segment(self):
        rng = random.Random(7)
        for _ in range(200):
            connector_id = str(uuid.UUID(int=rng.getrandbits(128), version=4))
            name = _landing(connector_id, f"{rng.randrange(10**12):012d}")
            assert not re.search(r"-\d{7}-", name)
            assert re.search(r"-x[0-9a-f]{7}$", name)


class TestIsMediaLakeBucket:
    def test_the_landing_bucket_is_a_media_lake_bucket(self):
        assert is_media_lake_bucket(_landing(), resource_prefix="ml2", environment="dev") is True

    def test_another_deployments_landing_bucket_is_not(self):
        other = _landing(names=ConnectorResourceNames("ml3", "dev"))
        assert is_media_lake_bucket(other, resource_prefix="ml2", environment="dev") is False
