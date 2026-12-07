"""Tests for domain.resolver — ordered preference, then constraints, then version."""

import pytest
from domain.purposes import Purpose, PurposeType, UnknownPurposeError
from domain.resolver import rank_representations


def _rep(rep_id, purposes, version=1, status="active", technical=None):
    return {
        "representation_id": rep_id,
        "purposes": purposes,
        "version": version,
        "status": status,
        "technical": technical or {},
    }


def _won(candidates, accepts, **kwargs):
    match = rank_representations(candidates, accepts=accepts, **kwargs)
    return None if match is None else match.representation["representation_id"]


# ---------------------------------------------------------------------------
# Purpose membership
# ---------------------------------------------------------------------------


def test_matches_by_purpose_membership():
    cands = [_rep("rep-m", ["master/preservation"]), _rep("rep-p", ["proxy/viewing"])]
    assert _won(cands, ["proxy/viewing"]) == "rep-p"


def test_dual_purpose_matches_either_request():
    cands = [_rep("rep-dual", ["master/preservation", "proxy/viewing"])]
    assert _won(cands, ["master/preservation"]) == "rep-dual"
    assert _won(cands, ["proxy/viewing"]) == "rep-dual"


def test_no_match_returns_none():
    assert _won([_rep("rep-m", ["master/preservation"])], ["still/thumbnail"]) is None


def test_non_active_is_excluded():
    cands = [_rep("rep-x", ["master/preservation"], status="superseded")]
    assert _won(cands, ["master/preservation"]) is None


def test_reports_which_purpose_matched():
    cands = [_rep("rep-p", ["proxy/web"])]
    match = rank_representations(cands, accepts=["proxy/viewing", "proxy/web"])
    assert match.purpose == Purpose(PurposeType.PROXY, "web")


# ---------------------------------------------------------------------------
# Preference order dominates version
# ---------------------------------------------------------------------------


def test_freshest_version_wins_within_one_purpose():
    cands = [
        _rep("rep-old", ["proxy/viewing"], version=1),
        _rep("rep-new", ["proxy/viewing"], version=5),
    ]
    assert _won(cands, ["proxy/viewing"]) == "rep-new"


def test_an_earlier_accepts_entry_beats_a_newer_later_one():
    # The caller stated a preference; recency was never the question. A v1 viewing
    # proxy must beat a v9 mezzanine when viewing was asked for first.
    cands = [
        _rep("rep-proxy", ["proxy/viewing"], version=1),
        _rep("rep-mezz", ["master/mezzanine"], version=9),
    ]
    assert _won(cands, ["proxy/viewing", "master/mezzanine"]) == "rep-proxy"


def test_the_next_entry_is_used_when_the_first_has_nothing():
    cands = [_rep("rep-mezz", ["master/mezzanine"])]
    match = rank_representations(cands, accepts=["proxy/viewing", "master/mezzanine"])
    assert match.representation["representation_id"] == "rep-mezz"
    # ...and says so, so a caller can tell it got its second choice. That is the
    # difference between a declared order and a silent fallback.
    assert str(match.purpose) == "master/mezzanine"


def test_a_bare_type_accepts_any_of_its_subtypes():
    cands = [_rep("rep-web", ["proxy/web"])]
    assert _won(cands, ["proxy"]) == "rep-web"


def test_a_bare_type_prefers_the_registry_order():
    cands = [_rep("rep-web", ["proxy/web"]), _rep("rep-view", ["proxy/viewing"])]
    assert _won(cands, ["proxy"]) == "rep-view"


# ---------------------------------------------------------------------------
# The source invariant, now structural
# ---------------------------------------------------------------------------


def test_a_source_rep_does_not_satisfy_a_proxy_request():
    # No guard code does this — a proxy request cannot expand to a source purpose.
    assert _won([_rep("rep-src", ["source/original"])], ["proxy/viewing"]) is None


def test_a_source_rep_does_not_satisfy_a_master_request():
    assert _won([_rep("rep-src", ["source/original"])], ["master/preservation"]) is None


def test_a_source_rep_resolves_when_source_is_named():
    assert _won([_rep("rep-src", ["source/original"])], ["source/original"]) == "rep-src"


def test_source_does_not_leak_when_a_delivery_rep_exists():
    cands = [_rep("rep-src", ["source/original"]), _rep("rep-proxy", ["proxy/viewing"])]
    assert _won(cands, ["proxy/viewing"]) == "rep-proxy"


def test_source_is_reachable_as_the_last_resort_of_a_declared_order():
    # The pattern that replaces per-node fallback lists: state the whole order,
    # including the source, and the resolver honours it in one pass.
    cands = [_rep("rep-src", ["source/original"])]
    assert _won(cands, ["proxy/viewing", "master/mezzanine", "source/original"]) == "rep-src"


# ---------------------------------------------------------------------------
# Constraints
# ---------------------------------------------------------------------------


def test_max_height_constraint_filters():
    tall = [_rep("rep-hd", ["proxy/viewing"], technical={"height": 2160})]
    assert _won(tall, ["proxy/viewing"], constraints={"maxHeight": 1080}) is None
    short = [_rep("rep-sd", ["proxy/viewing"], technical={"height": 720})]
    assert _won(short, ["proxy/viewing"], constraints={"maxHeight": 1080}) == "rep-sd"


def test_container_constraint_filters():
    mxf = [_rep("rep-mxf", ["master/preservation"], technical={"format": "mxf"})]
    assert _won(mxf, ["master/preservation"], constraints={"container": "mp4"}) is None
    mp4 = [_rep("rep-mp4", ["master/preservation"], technical={"container": "mp4"})]
    assert _won(mp4, ["master/preservation"], constraints={"container": "mp4"}) == "rep-mp4"


def test_unknown_container_is_permissive():
    # Open-world: a rep registered before its technical block was populated is still
    # resolvable, because a missing field is far more common than a failed constraint
    # and the two must not share an outcome.
    cands = [_rep("rep-nometa", ["master/preservation"], technical={})]
    assert _won(cands, ["master/preservation"], constraints={"container": "mp4"}) == "rep-nometa"


def test_a_constraint_falls_through_to_the_next_accepts_entry():
    cands = [
        _rep("rep-proxy", ["proxy/viewing"], technical={"height": 2160}),
        _rep("rep-web", ["proxy/web"], technical={"height": 480}),
    ]
    assert _won(cands, ["proxy/viewing", "proxy/web"], constraints={"maxHeight": 720}) == "rep-web"


# ---------------------------------------------------------------------------
# Boundary refusals
# ---------------------------------------------------------------------------


def test_an_unregistered_purpose_is_refused_not_resolved_to_nothing():
    # "no representation matched" and "you named a purpose that does not exist" need
    # different fixes, so they must not share an outcome.
    with pytest.raises(UnknownPurposeError):
        rank_representations([_rep("rep-p", ["proxy/viewing"])], accepts=["viewing_proxy"])


def test_empty_accepts_is_refused():
    with pytest.raises(UnknownPurposeError):
        rank_representations([_rep("rep-p", ["proxy/viewing"])], accepts=[])


def test_no_candidates_returns_none():
    assert _won([], ["proxy/viewing"]) is None


def test_a_stored_purpose_outside_the_registry_simply_never_matches():
    # The registry is enforced where purposes are WRITTEN. On the read path a legacy
    # value matches nothing, which is the right answer and costs neither a crash nor a
    # silent skip of the rest of the candidates.
    cands = [_rep("rep-legacy", ["viewing_proxy"]), _rep("rep-new", ["proxy/viewing"])]
    assert _won(cands, ["proxy/viewing"]) == "rep-new"
