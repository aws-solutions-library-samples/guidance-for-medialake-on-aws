"""Save-time rules for reframe crop lanes: a saved plan must be one that renders."""

from __future__ import annotations

from domain.crop_lane_rules import is_crop_lane, validate_crop_lane

NS = "reframe.crop.9x16"


def _item(start: float, duration: float, *, x: int = 656, w: int = 608, h: int = 1080, **extra):
    payload = {
        "cropX": x,
        "cropY": 0,
        "cropWidth": w,
        "cropHeight": h,
        "sourceWidth": 1920,
        "sourceHeight": 1080,
        "cropSource": "manual",
        **extra,
    }
    return {
        "id": f"s{start:g}",
        "timeRange": {
            "start_time": {"value": start, "rate": 1.0},
            "duration": {"value": duration, "rate": 1.0},
        },
        "payload": payload,
    }


def _rules(failures):
    return sorted(f["rule"] for f in failures)


def test_other_lanes_are_untouched():
    assert not is_crop_lane("video.shots")
    assert validate_crop_lane("video.shots", [{"payload": {}}], whole_lane=True) == []


def test_a_contiguous_plan_passes():
    items = [_item(0, 2), _item(2, 3, x=100), _item(5, 1, x=1312)]
    assert validate_crop_lane(NS, items, whole_lane=True) == []


def test_a_gap_and_an_overlap_are_named():
    gap = [_item(0, 2), _item(2.5, 1)]
    overlap = [_item(0, 2), _item(1.5, 1)]
    assert _rules(validate_crop_lane(NS, gap, whole_lane=True)) == ["crop_span_gap"]
    assert _rules(validate_crop_lane(NS, overlap, whole_lane=True)) == ["crop_span_overlap"]


def test_timing_is_not_judged_for_part_of_an_assembly():
    gap = [_item(0, 2), _item(2.5, 1)]
    assert validate_crop_lane(NS, gap, whole_lane=False) == []


def test_order_of_items_does_not_matter():
    items = [_item(2, 3), _item(0, 2)]
    assert validate_crop_lane(NS, items, whole_lane=True) == []


def test_a_box_outside_the_source_is_refused():
    failures = validate_crop_lane(NS, [_item(0, 1, x=1400)], whole_lane=True)
    assert _rules(failures) == ["crop_box_in_source"]
    assert "1920x1080" in failures[0]["message"]


def test_a_box_of_the_wrong_shape_is_refused():
    failures = validate_crop_lane(NS, [_item(0, 1, w=1080)], whole_lane=True)
    assert _rules(failures) == ["crop_box_shape"]


def test_even_rounding_is_tolerated():
    assert validate_crop_lane(NS, [_item(0, 1, w=606)], whole_lane=True) == []


def test_custom_and_decimal_lane_keys_set_the_shape():
    ok = _item(0, 1, x=0, w=770, h=1078)
    assert validate_crop_lane("reframe.crop.5x7", [ok], whole_lane=True) == []
    wide = _item(0, 1, x=0, w=1920, h=1004)
    assert validate_crop_lane("reframe.crop.1_91x1", [wide], whole_lane=True) == []


def test_a_named_plan_takes_its_ratio_from_the_first_segment():
    assert validate_crop_lane("reframe.crop.9x16.tiktok-hero", [_item(0, 1)], whole_lane=True) == []
    wrong = validate_crop_lane("reframe.crop.9x16.tiktok", [_item(0, 1, w=1080)], whole_lane=True)
    assert _rules(wrong) == ["crop_box_shape"]
    assert "9x16 shape" in wrong[0]["message"]
    wide = _item(0, 1, x=0, w=1920, h=1004)
    assert validate_crop_lane("reframe.crop.1_91x1.banner", [wide], whole_lane=True) == []


def test_missing_box_fields_are_refused():
    item = _item(0, 1)
    del item["payload"]["cropX"]
    assert _rules(validate_crop_lane(NS, [item], whole_lane=True)) == ["crop_box_required"]


def test_one_source_size_per_plan():
    a = _item(0, 1)
    b = _item(1, 1)
    b["payload"].update(sourceWidth=3840, sourceHeight=2160)
    assert "crop_source_size" in _rules(validate_crop_lane(NS, [a, b], whole_lane=True))


def test_a_span_needs_a_positive_time_range():
    item = _item(0, 0)
    assert _rules(validate_crop_lane(NS, [item], whole_lane=True)) == ["crop_span_time"]


def test_rational_rates_compare_exactly():
    # 29.97 fps spans expressed at rate 30000/1001 tile exactly.
    a = _item(0, 1)
    a["timeRange"] = {
        "start_time": {"value": 0, "rate": 30000 / 1001},
        "duration": {"value": 300, "rate": 30000 / 1001},
    }
    b = _item(0, 1, x=100)
    b["timeRange"] = {
        "start_time": {"value": 300, "rate": 30000 / 1001},
        "duration": {"value": 300, "rate": 30000 / 1001},
    }
    assert validate_crop_lane(NS, [a, b], whole_lane=True) == []
