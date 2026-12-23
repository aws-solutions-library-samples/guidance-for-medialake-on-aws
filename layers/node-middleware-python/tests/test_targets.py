"""resolve_targets and to_items: every rule of wire contract C1."""

from __future__ import annotations

import pytest
from medialake_node_core.errors import NodePermanentError, classify_error
from medialake_node_core.targets import Target, TargetResolutionError, resolve_targets, to_items

TREE = {
    "a1": [
        {"representationId": "a1-src", "purposes": ["source/original"]},
        {"representationId": "a1-px", "purposes": ["proxy/viewing", "proxy/reframe"]},
        {"representationId": "a1-th", "purposes": ["thumbnail"]},
    ],
    "a2": [
        {"representationId": "a2-src", "purposes": ["source/original"]},
        {"representationId": "a2-px", "purposes": ["proxy/viewing"]},
    ],
    "empty": [],
}


class FakeAssets:
    def __init__(self) -> None:
        self.reads: list[str] = []

    def list_representations(self, asset_id):
        self.reads.append(asset_id)
        return TREE[asset_id]


def run(config, data=None, **kwargs):
    assets = FakeAssets()
    return resolve_targets(config, data or {}, assets, **kwargs), assets


# --- scope asset ----------------------------------------------------------


def test_a_bare_asset_id_is_the_whole_asset():
    targets, assets = run({"items": ["a1"]})
    assert targets == [Target("a1")]
    assert assets.reads == []


def test_scope_asset_ignores_the_items_representation_id_and_version():
    targets, _ = run(
        {"items": [{"asset_id": "a1", "representation_id": "a1-px", "version_id": "v2"}]}
    )
    assert targets == [Target("a1", (), None)]


def test_scope_asset_can_expand_to_every_representation():
    targets, _ = run({"items": ["a1"]}, expand=True)
    assert targets == [Target("a1", ("a1-src", "a1-px", "a1-th"))]


def test_expanding_an_asset_with_no_representations_fails():
    with pytest.raises(TargetResolutionError):
        run({"items": ["empty"]}, expand=True)


def test_camel_case_items_are_read():
    targets, _ = run({"items": [{"assetId": "a2"}]})
    assert targets == [Target("a2")]


def test_duplicate_items_collapse_to_one():
    targets, _ = run({"items": ["a1", {"asset_id": "a1"}, "a2", "a1"]})
    assert targets == [Target("a1"), Target("a2")]


# --- scope representations -----------------------------------------------


def test_config_representation_ids_beat_the_items_own_id():
    config = {
        "scope": "representations",
        "representation_ids": ["a1-th"],
        "items": [{"asset_id": "a1", "representation_id": "a1-px", "version_id": "v1"}],
    }
    targets, _ = run(config)
    assert targets == [Target("a1", ("a1-th",), None)]


def test_config_representation_ids_that_belong_to_another_asset_are_dropped():
    config = {
        "scope": "representations",
        "representation_ids": ["a1-th", "a2-px"],
        "items": ["a1", "a2"],
    }
    targets, _ = run(config)
    assert targets == [Target("a1", ("a1-th",)), Target("a2", ("a2-px",))]


def test_the_items_representation_id_is_used_with_its_version():
    config = {
        "scope": "representations",
        "items": [{"asset_id": "a1", "representation_id": "a1-px", "version_id": "v7"}],
    }
    targets, assets = run(config)
    assert targets == [Target("a1", ("a1-px",), "v7")]
    assert assets.reads == []


def test_the_config_purposes_beat_the_items_purposes():
    config = {
        "scope": "representations",
        "purposes": ["thumbnail"],
        "items": [{"asset_id": "a1", "purposes": ["proxy/viewing"]}],
    }
    targets, _ = run(config)
    assert targets == [Target("a1", ("a1-th",))]


def test_config_purposes_apply_to_a_bare_asset_and_carry_no_version():
    targets, _ = run({"scope": "representations", "purposes": ["source/original"], "items": ["a1"]})
    assert targets == [Target("a1", ("a1-src",), None)]


def test_several_purposes_pick_every_representation_that_has_one():
    targets, _ = run(
        {"scope": "representations", "purposes": ["source/original", "thumbnail"], "items": ["a1"]}
    )
    assert targets == [Target("a1", ("a1-src", "a1-th"))]


def test_default_scope_and_purposes_apply_when_the_config_names_none():
    targets, _ = run(
        {"items": ["a1", "a2"]},
        default_scope="representations",
        default_purposes=["source/original"],
    )
    assert targets == [Target("a1", ("a1-src",)), Target("a2", ("a2-src",))]


def test_purposes_that_match_nothing_fail_the_step():
    with pytest.raises(TargetResolutionError):
        run({"scope": "representations", "purposes": ["audio/stem"], "items": ["a1"]})


def test_item_purposes_that_match_nothing_fail_and_do_not_fall_through():
    config = {
        "scope": "representations",
        "items": [{"asset_id": "a1", "purposes": ["audio/stem"]}],
    }
    with pytest.raises(TargetResolutionError):
        run(config)


def test_nothing_picked_fails_and_is_never_read_as_all():
    with pytest.raises(TargetResolutionError) as excinfo:
        run({"scope": "representations", "items": ["a1"]})
    assert "never read as 'all'" in str(excinfo.value)


def test_config_ids_that_belong_to_no_asset_and_nothing_else_fail():
    with pytest.raises(TargetResolutionError):
        run({"scope": "representations", "representation_ids": ["zzz"], "items": ["a1"]})


def test_a_resolution_failure_is_not_retried():
    error = TargetResolutionError("x")
    assert isinstance(error, NodePermanentError)
    assert classify_error(error) == (NodePermanentError, True)


def test_duplicate_items_and_overlapping_ids_collapse_on_asset_and_representation():
    config = {
        "scope": "representations",
        "items": [
            {"asset_id": "a1", "representation_id": "a1-px"},
            {"asset_id": "a1", "representation_id": "a1-px"},
            {"asset_id": "a1", "purposes": ["proxy/viewing"]},
            {"asset_id": "a1", "representation_id": "a1-th"},
        ],
    }
    targets, _ = run(config)
    assert targets == [Target("a1", ("a1-px",)), Target("a1", ("a1-th",))]


def test_each_assets_tree_is_read_once():
    config = {
        "scope": "representations",
        "purposes": ["proxy/viewing"],
        "items": ["a1", "a2", "a1"],
    }
    _, assets = run(config)
    assert sorted(assets.reads) == ["a1", "a2"]


def test_an_unknown_scope_is_refused():
    with pytest.raises(TargetResolutionError):
        run({"scope": "everything", "items": ["a1"]})


# --- where items come from -----------------------------------------------


def test_items_may_be_a_json_string_or_a_wrapping_dict():
    assert run({"items": '[{"asset_id": "a1"}, "a2"]'})[0] == [Target("a1"), Target("a2")]
    assert run({"items": {"produced": ["a1"]}})[0] == [Target("a1")]
    assert run({"items": "a1"})[0] == [Target("a1")]


def test_items_not_given_read_the_batch_produced_list_first():
    data = {
        "params": {"batch": {"produced": [{"asset_id": "a1"}]}},
        "representations": [{"asset_id": "a2"}],
        "assetId": "a2",
    }
    assert run({}, data)[0] == [Target("a1")]


def test_then_the_representations_list():
    # A batch that produced nothing decides alone, even beside a representations list.
    data = {"params": {"batch": {"produced": []}}, "representations": [{"asset_id": "a2"}]}
    assert run({}, data)[0] == []
    assert run({}, {"representations": [{"asset_id": "a2"}]})[0] == [Target("a2")]
    assert run({}, {"representations": {"representations": ["a2"]}})[0] == [Target("a2")]


def test_then_the_runs_subject_asset():
    assert run({}, {"assetId": "a1"})[0] == [Target("a1")]
    assert run({}, {"subject": {"assetId": "a2"}})[0] == [Target("a2")]


def test_nothing_anywhere_is_an_empty_list():
    assert run({}, {})[0] == []


# --- given but empty never falls back to the upstream payload ---------------

SUBJECT = {"assetId": "a1"}


@pytest.mark.parametrize(
    "config",
    [{}, {"items": None}, {"items": ""}, {"items": "   "}],
    ids=["missing", "none", "blank", "whitespace"],
)
def test_items_not_given_fall_back_to_the_subject_asset(config):
    assert run(config, SUBJECT)[0] == [Target("a1")]


@pytest.mark.parametrize(
    "items",
    [[], (), "[]", {"produced": []}, {"representations": []}, {"items": []}, [42, {}]],
    ids=["list", "tuple", "json-text", "produced", "representations", "items", "unparseable"],
)
def test_items_given_but_empty_resolve_to_nothing(items):
    targets, assets = run(
        {"items": items, "scope": "asset", "representation_ids": ["a1-px"]}, SUBJECT
    )
    assert targets == []
    assert assets.reads == []


def test_a_given_items_list_is_unchanged_by_the_subject():
    assert run({"items": ["a2"]}, SUBJECT)[0] == [Target("a2")]


def test_upstream_entries_resolve_like_any_item():
    data = {"params": {"batch": {"produced": [{"asset_id": "a1", "representation_id": "a1-px"}]}}}
    targets, _ = run({"scope": "representations"}, data)
    assert targets == [Target("a1", ("a1-px",))]


# --- the items output form -----------------------------------------------


def test_to_items_emits_one_shape_for_targets():
    out = to_items([Target("a1"), Target("a2", ("a2-src", "a2-px")), Target("a3", ("r",), "v1")])
    assert out == [
        {"asset_id": "a1"},
        {"asset_id": "a2", "representation_id": "a2-src"},
        {"asset_id": "a2", "representation_id": "a2-px"},
        {"asset_id": "a3", "representation_id": "r", "version_id": "v1"},
    ]


def test_to_items_reads_results_ids_and_camel_case_and_drops_duplicates():
    out = to_items(
        [
            "a1",
            {"assetId": "a1"},
            {"assetId": "a2", "representationId": "r", "purposes": ["thumbnail"]},
            {"nothing": 1},
            42,
        ]
    )
    assert out == [
        {"asset_id": "a1"},
        {"asset_id": "a2", "representation_id": "r", "purposes": ["thumbnail"]},
    ]


class _NoTree:
    def list_representations(self, asset_id):  # pragma: no cover - must not be called
        raise AssertionError("no asset should be read")


@pytest.mark.parametrize(
    "data",
    [
        {"assetId": "SUBJ", "params": {"batch": {"produced": []}}},
        {"assetId": "SUBJ", "items": []},
        {"subject": {"assetId": "SUBJ"}, "items": []},
    ],
)
def test_an_empty_upstream_list_never_falls_back_to_the_subject(data):
    assert resolve_targets({}, data, _NoTree()) == []


def test_an_upstream_items_list_wins_over_the_subject():
    got = resolve_targets({}, {"assetId": "SUBJ", "items": [{"asset_id": "PICK"}]}, _NoTree())
    assert [t.asset_id for t in got] == ["PICK"]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ({"items": []}, []),
        ({"produced": ["A"]}, ["A"]),
        ("[]", []),
        ('["A"]', ["A"]),
        ("{not json", []),
        (7, []),
        (3.5, []),
    ],
)
def test_an_upstream_items_in_any_form_is_given_and_never_the_subject(items, expected):
    got = resolve_targets({}, {"assetId": "SUBJ", "items": items}, _NoTree())
    assert [t.asset_id for t in got] == expected


def test_an_upstream_items_of_none_is_not_given():
    got = resolve_targets({}, {"assetId": "SUBJ", "items": None}, _NoTree())
    assert [t.asset_id for t in got] == ["SUBJ"]


# --- the one order for scope representations (live finding N-1) -------------

_DEFAULT = {"default_scope": "representations", "default_purposes": ["source/original"]}


@pytest.mark.parametrize(
    ("config", "item", "kwargs", "expected"),
    [
        # setting and item both set: the setting wins
        (
            {"purposes": ["proxy/viewing"]},
            {"asset_id": "a1", "representation_id": "a1-src"},
            {},
            ("a1-px",),
        ),
        (
            {"representation_ids": ["a1-th"]},
            {"asset_id": "a1", "representation_id": "a1-src"},
            {},
            ("a1-th",),
        ),
        ({"representation_ids": ["a1-th"], "purposes": ["proxy/viewing"]}, "a1", {}, ("a1-th",)),
        # only the item: the item wins over a default
        ({}, {"asset_id": "a1", "representation_id": "a1-px"}, _DEFAULT, ("a1-px",)),
        ({}, {"asset_id": "a1", "purposes": ["thumbnail"]}, _DEFAULT, ("a1-th",)),
        # only the setting
        ({"purposes": ["thumbnail"]}, "a1", {}, ("a1-th",)),
        # neither, a node with a default: the default
        ({}, "a1", _DEFAULT, ("a1-src",)),
        ({}, {"asset_id": "a1", "purposes": []}, _DEFAULT, ("a1-src",)),
    ],
)
def test_the_author_beats_the_item_and_the_item_beats_the_default(config, item, kwargs, expected):
    targets, _ = run({"scope": "representations", **config, "items": [item]}, **kwargs)
    assert [t.representation_ids for t in targets] == [expected]


def test_neither_and_no_default_fails():
    with pytest.raises(TargetResolutionError):
        run({"scope": "representations", "items": ["a1"]})


def test_representation_ids_that_belong_to_none_fail_rather_than_fall_through():
    item = {"asset_id": "a1", "representation_id": "a1-px"}
    with pytest.raises(TargetResolutionError):
        run({"scope": "representations", "representation_ids": ["nope"], "items": [item]})


def test_scope_asset_ignores_every_pick():
    targets, _ = run(
        {
            "scope": "asset",
            "purposes": ["thumbnail"],
            "items": [{"asset_id": "a1", "representation_id": "a1-px"}],
        }
    )
    assert targets == [Target("a1")]


def test_find_then_get_the_proxy_picks_the_proxy_not_the_matched_source():
    found = {"asset_id": "a1", "representation_id": "a1-src"}  # find-assets by checksum
    targets, _ = run({"scope": "representations", "purposes": ["proxy/viewing"], "items": [found]})
    assert targets == [Target("a1", ("a1-px",))]


def test_two_produced_entries_of_one_asset_keep_their_files_and_versions():
    """The batch download: entries name their own files; a node purposes would beat them."""
    produced = [
        {"asset_id": "a1", "representation_id": "a1-px", "version_id": "v2"},
        {"asset_id": "a1", "representation_id": "a1-th", "version_id": "v1"},
    ]
    kwargs = {"default_scope": "representations", "default_purposes": ["source/original"]}
    targets, _ = run({"scope": "representations", "items": produced}, **kwargs)
    assert targets == [Target("a1", ("a1-px",), "v2"), Target("a1", ("a1-th",), "v1")]
    # With a node purposes the setting wins: its pick for each entry, versions dropped.
    targets, _ = run(
        {"scope": "representations", "purposes": ["proxy/viewing"], "items": produced}, **kwargs
    )
    assert targets == [Target("a1", ("a1-px",), "v2")]


@pytest.mark.parametrize(
    "params",
    [
        {"batch": {"produced": {}}},
        {"batch": {"produced": ""}},
        {"batch": {"produced": "[]"}},
        {"batch": {"produced": '["A"]'}},
        {"batch": {"produced": None}},
        {"batch": {"produced": 7}},
        {"batch": {"produced": []}, "x": 1},
        {"batch": ["A"]},
        {"batch": "A"},
    ],
)
def test_a_batch_of_the_wrong_shape_is_nothing_to_act_on(params):
    data = {"assetId": "TRIG", "params": params, "items": ["X"]}
    assert run({}, data)[0] == []


def test_an_empty_representations_list_still_falls_to_the_subject():
    assert run({}, {"assetId": "TRIG", "representations": []})[0] == [Target("TRIG")]
