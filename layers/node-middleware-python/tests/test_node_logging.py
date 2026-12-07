"""A node's own ``log.info`` has to reach CloudWatch, and for 83 handlers it did not.

THE DEFECT, measured rather than assumed. The Lambda Python runtime installs its handler on
the ROOT logger and sets root's level to WARNING. 83 node handlers in this repo log through a
module-level ``logging.getLogger(__name__)``, so every ``log.info`` was dropped before it
reached a handler. Verified on a completed pipeline run: the ``align-words`` log group held
``INIT_START``, ``START``, one EMF metric line, ``END`` and ``REPORT`` — and neither of the
node's own two INFO lines. The MIDDLEWARE's logs were visible the whole time, which is exactly
why this went unnoticed: the log group is not empty, it just has nothing from the node in it.

The fix is central because the defect is: one call in the layer every node already imports,
rather than an edit to 83 handlers that the 84th would forget.
"""

from __future__ import annotations

import logging

import pytest
from node_middleware.decorator import NOISY_LIBRARY_LOGGERS, configure_node_logging


@pytest.fixture(autouse=True)
def _restore_logging():
    """Levels are process-global; put them back or the next test inherits them."""
    root = logging.getLogger()
    before = root.level
    noisy = {name: logging.getLogger(name).level for name in NOISY_LIBRARY_LOGGERS}
    yield
    root.setLevel(before)
    for name, level in noisy.items():
        logging.getLogger(name).setLevel(level)


class TestTheRootLevelIsWhatWasStoppingNodeLogs:
    def test_it_lowers_root_from_lambdas_warning_to_info(self):
        logging.getLogger().setLevel(logging.WARNING)

        configure_node_logging({})

        assert logging.getLogger().level == logging.INFO

    def test_a_module_logger_then_actually_emits_at_info(self, caplog):
        """The end-to-end shape of the bug: a node's own logger, at INFO, reaching a handler."""
        logging.getLogger().setLevel(logging.WARNING)
        node_log = logging.getLogger("extensions.nodes.align_words.handler")

        configure_node_logging({})
        with caplog.at_level(logging.INFO):
            node_log.info("ASR_WORD_PROBABILITIES_JOINED matched=%d", 4712)

        assert any("ASR_WORD_PROBABILITIES_JOINED" in r.message for r in caplog.records)

    def test_it_is_idempotent(self):
        first = configure_node_logging({})
        second = configure_node_logging({})
        assert first == second == "INFO"


class TestTheLevelIsConfigurable:
    def test_the_log_level_variable_is_honoured(self):
        assert configure_node_logging({"LOG_LEVEL": "DEBUG"}) == "DEBUG"
        assert logging.getLogger().level == logging.DEBUG

    def test_powertools_variable_is_honoured_as_a_fallback(self):
        """CDK sets ``POWERTOOLS_LOG_LEVEL`` on these functions too, and a node that reads one
        variable while the middleware reads the other is the kind of split that produces
        'logging is on but I see nothing'."""
        assert configure_node_logging({"POWERTOOLS_LOG_LEVEL": "WARNING"}) == "WARNING"

    def test_log_level_wins_when_both_are_set(self):
        assert configure_node_logging({"LOG_LEVEL": "ERROR", "POWERTOOLS_LOG_LEVEL": "DEBUG"}) == (
            "ERROR"
        )

    def test_nonsense_falls_back_to_info_rather_than_raising(self):
        """This runs at import of the layer. A typo in one function's environment must not stop
        every node in the pipeline from loading."""
        assert configure_node_logging({"LOG_LEVEL": "chatty"}) == "INFO"


class TestNoisyLibrariesStayQuiet:
    def test_botocore_is_not_dragged_up_to_info(self):
        """Raising ROOT to INFO un-silences botocore, which logs several lines per API call — on
        a node making hundreds of S3 calls that is ingestion cost for nothing."""
        configure_node_logging({})

        assert logging.getLogger("botocore").level == logging.WARNING
        assert logging.getLogger("boto3").level == logging.WARNING

    def test_a_stricter_configured_level_still_wins(self):
        """At ERROR the libraries must not be LOWERED to WARNING."""
        configure_node_logging({"LOG_LEVEL": "ERROR"})

        assert logging.getLogger("botocore").level == logging.ERROR

    def test_powertools_own_namespace_is_left_alone(self):
        """The middleware's structured logger is a Powertools ``Logger``; pinning that namespace
        would silence the one set of node logs that already worked."""
        assert "aws_lambda_powertools" not in NOISY_LIBRARY_LOGGERS


class TestTheHandlerIsNotDuplicated:
    def test_an_existing_handler_is_left_in_place(self):
        """Under Lambda the runtime's handler is already on root. Adding another would print
        every line twice and double the log bill."""
        root = logging.getLogger()
        sentinel = logging.NullHandler()
        root.addHandler(sentinel)
        try:
            before = list(root.handlers)

            configure_node_logging({})

            assert list(root.handlers) == before
        finally:
            root.removeHandler(sentinel)
