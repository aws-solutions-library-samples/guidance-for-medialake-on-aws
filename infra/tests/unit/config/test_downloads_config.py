"""``downloads`` deploy-config block: defaults, cost validation, Lambda environment."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import MergedConfig
from config.models.yaml_models import DownloadsConfig


def test_defaults_match_the_plan() -> None:
    cfg = DownloadsConfig()
    assert cfg.zip_retention_days == 5
    assert cfg.presign_ttl_seconds == 3600
    assert cfg.restore_days == 7
    assert cfg.max_job_bytes is None and cfg.max_job_files == 10_000


def test_long_retention_can_tier_into_intelligent_tiering() -> None:
    cfg = DownloadsConfig(zip_retention_days=30, zip_storage_class="intelligent_tiering")
    assert cfg.zip_storage_class == "INTELLIGENT_TIERING"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"zip_storage_class": "STANDARD_IA"},  # 30-day minimum, 5-day zips
        {"zip_storage_class": "GLACIER_IR", "zip_retention_days": 60},  # 90-day minimum
        {
            "zip_retention_days": 40,
            "zip_transitions": [{"storage_class": "STANDARD_IA", "after_days": 20}],
        },
        {
            "zip_transitions": [{"storage_class": "INTELLIGENT_TIERING", "after_days": 5}]
        },  # never runs
        # Pays for itself (35 days left in IA) but S3 refuses an IA transition before day 30.
        {
            "zip_retention_days": 40,
            "zip_transitions": [{"storage_class": "STANDARD_IA", "after_days": 5}],
        },
        {
            "zip_retention_days": 60,
            "zip_transitions": [{"storage_class": "ONEZONE_IA", "after_days": 29}],
        },
    ],
)
def test_tiering_that_costs_more_than_it_saves_is_refused(kwargs) -> None:
    with pytest.raises(ValidationError):
        DownloadsConfig(**kwargs)


def test_a_transition_that_pays_for_itself_is_accepted() -> None:
    cfg = DownloadsConfig(
        zip_retention_days=120,
        zip_transitions=[{"storage_class": "STANDARD_IA", "after_days": 30}],
    )
    assert cfg.zip_transitions[0].storage_class == "STANDARD_IA"


def test_unknown_fields_and_tiers_are_refused() -> None:
    with pytest.raises(ValidationError):
        DownloadsConfig(zip_retention=5)
    with pytest.raises(ValidationError):
        DownloadsConfig(restore_default_tier="Fast")


def test_lambda_env_carries_every_setting_the_backend_reads() -> None:
    env = DownloadsConfig(max_job_bytes=10).lambda_env()
    assert env["DOWNLOADS_MAX_JOB_BYTES"] == "10"
    assert env["DOWNLOADS_ZIP_STORAGE_CLASS"] == "STANDARD"
    assert set(env) >= {
        "DOWNLOADS_PRESIGN_TTL_SECONDS",
        "DOWNLOADS_ZIP_RETENTION_DAYS",
        "DOWNLOADS_RESTORE_DAYS",
        "DOWNLOADS_RESTORE_DEFAULT_TIER",
        "DOWNLOADS_FAST_TIER_MAX_BYTES",
        "DOWNLOADS_FAST_TIER_MAX_FILES",
        "DOWNLOADS_MAX_JOB_FILES",
        "DOWNLOADS_MAX_ARCHIVE_BYTES",
    }


def test_merged_config_defaults_the_block() -> None:
    assert MergedConfig.model_fields["downloads"].default_factory().zip_retention_days == 5


def test_writing_zips_directly_in_ia_is_not_held_to_the_transition_rule() -> None:
    cfg = DownloadsConfig(zip_retention_days=30, zip_storage_class="STANDARD_IA")
    assert cfg.zip_storage_class == "STANDARD_IA"


@pytest.mark.parametrize(
    ("storage_class", "transitions"),
    [
        # Up the waterfall: Glacier IR cannot move back to an IA class.
        ("STANDARD", [("GLACIER_IR", 40), ("STANDARD_IA", 60)]),
        # Intelligent-Tiering cannot move to Standard-IA.
        ("INTELLIGENT_TIERING", [("STANDARD_IA", 30)]),
        # A transition into the class the zips are already in.
        ("STANDARD_IA", [("STANDARD_IA", 40)]),
        # Two transitions on the same day.
        ("STANDARD", [("STANDARD_IA", 30), ("ONEZONE_IA", 30)]),
    ],
)
def test_transitions_must_follow_the_s3_waterfall(storage_class, transitions) -> None:
    with pytest.raises(ValidationError):
        DownloadsConfig(
            zip_retention_days=400,
            zip_storage_class=storage_class,
            zip_transitions=[{"storage_class": c, "after_days": d} for c, d in transitions],
        )


def test_a_waterfall_sequence_is_accepted_in_any_listed_order() -> None:
    cfg = DownloadsConfig(
        zip_retention_days=400,
        zip_transitions=[
            {"storage_class": "GLACIER_IR", "after_days": 90},
            {"storage_class": "STANDARD_IA", "after_days": 30},
        ],
    )
    assert len(cfg.zip_transitions) == 2


def test_a_class_is_billed_until_the_next_transition_not_until_expiry() -> None:
    """10 days in Standard-IA before moving on: billed 30 and refused by S3."""
    with pytest.raises(ValidationError):
        DownloadsConfig(
            zip_retention_days=400,
            zip_transitions=[
                {"storage_class": "STANDARD_IA", "after_days": 30},
                {"storage_class": "GLACIER_IR", "after_days": 40},
            ],
        )
