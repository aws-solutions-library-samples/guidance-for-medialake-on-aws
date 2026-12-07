"""``event_routing``: which consumers must stay on the classic bus."""

import pytest
from shared_utilities.event_routing import (
    CLASSIC_PRODUCERS,
    classic_reasons,
    may_match_classic_produced,
)


@pytest.mark.parametrize(
    ("pattern", "classic"),
    [
        # First-party services, node middleware and extensions publish on V2.
        ({"source": ["media-lake.assets"], "detail-type": ["AssetCreated"]}, False),
        ({"source": ["media-lake.tenants"], "detail-type": ["TenantCreated"]}, False),
        ({"source": ["media-lake.connectors"], "detail-type": ["ConnectorDeleted"]}, False),
        ({"source": ["media-lake.connectors"], "detail-type": ["AssetTagsSynced"]}, False),
        ({"source": ["media-lake.nodes"], "detail-type": ["SourceMediaInfoExtracted"]}, False),
        ({"source": ["media-lake.pipelines"], "detail-type": ["NodeRunCompleted"]}, False),
        ({"source": ["media-lake.pipelines"], "detail-type": ["StepFailureHandled"]}, False),
        ({"source": ["media-lake.fanout"], "detail-type": ["FanOutItem"]}, False),
        ({"source": ["media-lake.assets"]}, False),
        (
            {"source": [{"prefix": "media-lake."}], "detail-type": ["RealtimePublishRequested"]},
            False,
        ),
        # AWS service events on the app bus come only from satellites.
        ({"source": ["aws.states"]}, True),
        ({"source": [{"prefix": "aws."}]}, True),
        # Satellite-forwarded types.
        ({"source": ["media-lake.connectors"], "detail-type": ["ObjectIngested"]}, True),
        ({"source": ["media-lake.connectors"], "detail-type": ["AssetRestoreCompleted"]}, True),
        (
            {"source": ["media-lake.pipelines"], "detail-type": ["PipelineExecutionFailed"]},
            True,
        ),
        # A catch-all matches satellite producers too.
        ({"source": [{"prefix": "media-lake."}]}, True),
        ({}, True),
        # No source: AWS services could match.
        ({"detail-type": ["RealtimePublishRequested"]}, True),
    ],
)
def test_classification(pattern, classic):
    assert may_match_classic_produced(pattern) is classic


def test_an_unmodelled_operator_is_assumed_to_match():
    """Conservative: an operator the module does not understand keeps the consumer
    classic, where the bridge still delivers everything."""
    assert may_match_classic_produced({"source": [{"anything-but": "media-lake.assets"}]})
    assert may_match_classic_produced(
        {"source": ["media-lake.connectors"], "detail-type": [{"prefix": "Object"}]}
    )


def test_every_producer_says_why():
    assert all(p.why for p in CLASSIC_PRODUCERS)
    assert classic_reasons({"source": ["aws.states"]})
    assert classic_reasons({"source": ["media-lake.assets"], "detail-type": ["AssetCreated"]}) == []
