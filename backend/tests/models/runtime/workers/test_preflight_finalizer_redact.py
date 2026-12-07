"""The finalizer's redaction keeps a tei-async embedding width and nothing it does not know."""

from models.runtime.workers.preflight_finalizer.handler import _redact


def test_an_embedding_width_survives_redaction_only_as_a_positive_integer() -> None:
    assert _redact({"passed": True, "embeddingDim": 384})["embeddingDim"] == 384
    for bad in (True, "384", 0, -1, 10**9, None):
        assert "embeddingDim" not in _redact({"passed": True, "embeddingDim": bad})
    assert "secret" not in _redact({"passed": True, "secret": "x"})


def test_a_vision_result_survives_only_in_its_known_shape() -> None:
    ok = _redact({"vision": {"task": "object-detection", "numLabels": 80, "x": 1}})
    assert ok["vision"] == {"task": "object-detection", "numLabels": 80}
    for bad in ({"task": "segmentation", "numLabels": 2}, {"task": "object-detection"}, "x"):
        assert "vision" not in _redact({"vision": bad})


def test_a_context_length_survives_only_as_a_positive_integer() -> None:
    ok = _redact({"text": {"contextLength": 32768, "x": 1}})
    assert ok["text"] == {"contextLength": 32768}
    for bad in ({"contextLength": True}, {"contextLength": 0}, {"contextLength": "1"}, "x"):
        assert "text" not in _redact({"text": bad})
