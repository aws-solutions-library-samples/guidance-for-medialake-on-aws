"""Unit tests for the S3 sidecar resolver (no numpy/trimesh needed).

Covers the two things that matter: sidecar names come from untrusted file
content, so they must never escape the source prefix; and every failure mode
must surface as FileNotFoundError, which trimesh's loaders treat as "no
sidecar" (degrading to geometry-only rather than failing the step).
"""

from __future__ import annotations

import io

import pytest
import s3_resolver
from s3_resolver import (
    S3SiblingResolver,
    normalize_sibling_name,
    resolve_sibling_key,
)

PREFIX = "tenants/t-1/assets/a-1"
SOURCE_KEY = f"{PREFIX}/model.obj"


class _FakeClient:
    """Minimal S3 client: serves a dict of key -> bytes, records every read."""

    def __init__(self, objects: dict[str, bytes], *, lie_about_size: bool = False):
        self.objects = objects
        self.gets: list[str] = []
        self.lie_about_size = lie_about_size

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        self.gets.append(Key)
        if Key not in self.objects:
            raise KeyError(f"NoSuchKey: {Key}")
        body = self.objects[Key]
        length = 0 if self.lie_about_size else len(body)
        return {"Body": io.BytesIO(body), "ContentLength": length}


def _resolver(objects: dict[str, bytes], **kwargs) -> S3SiblingResolver:
    return S3SiblingResolver(_FakeClient(objects), "src-bucket", SOURCE_KEY, **kwargs)


class TestNameNormalization:
    @pytest.mark.parametrize(
        "name",
        [
            "",
            "   ",
            "/etc/passwd",
            "https://evil.example/x.mtl",
            "s3://other-bucket/x.mtl",
            "C:\\textures\\wood.png",
            None,
            123,
        ],
    )
    def test_refused_names(self, name):
        assert normalize_sibling_name(name) is None

    def test_windows_separators_and_quotes_are_normalized(self):
        assert normalize_sibling_name(' "textures\\body.png" ') == "textures/body.png"


class TestKeyResolution:
    @pytest.mark.parametrize(
        "name",
        [
            "../../../other-tenant/assets/x/secret.mtl",
            "..\\..\\escape.mtl",
            "/absolute.mtl",
            "https://evil.example/x.mtl",
        ],
    )
    def test_names_cannot_escape_the_source_prefix(self, name):
        assert resolve_sibling_key(PREFIX, name) is None

    def test_relative_names_resolve_under_the_prefix(self):
        assert resolve_sibling_key(PREFIX, "cube.mtl") == f"{PREFIX}/cube.mtl"
        assert resolve_sibling_key(PREFIX, "textures/body.png") == f"{PREFIX}/textures/body.png"

    def test_traversal_that_stays_inside_is_allowed(self):
        assert resolve_sibling_key(PREFIX, "sub/../cube.mtl") == f"{PREFIX}/cube.mtl"

    def test_top_level_source_has_no_prefix_constraint(self):
        assert resolve_sibling_key("", "cube.mtl") == "cube.mtl"
        assert resolve_sibling_key("", "../cube.mtl") is None


class TestGet:
    def test_returns_sidecar_bytes(self):
        r = _resolver({f"{PREFIX}/cube.mtl": b"MTLDATA"})
        assert r.get("cube.mtl") == b"MTLDATA"
        assert r.loaded == ["cube.mtl"]

    def test_getitem_is_supported(self):
        r = _resolver({f"{PREFIX}/cube.mtl": b"MTLDATA"})
        assert r["cube.mtl"] == b"MTLDATA"

    def test_hits_are_cached(self):
        r = _resolver({f"{PREFIX}/cube.mtl": b"MTLDATA"})
        r.get("cube.mtl")
        r.get("cube.mtl")
        assert r._client.gets == [f"{PREFIX}/cube.mtl"]

    def test_missing_sidecar_raises_filenotfound(self):
        r = _resolver({})
        with pytest.raises(FileNotFoundError):
            r.get("cube.mtl")
        assert r.missed == ["cube.mtl"]

    def test_misses_are_cached_too(self):
        r = _resolver({})
        for _ in range(3):
            with pytest.raises(FileNotFoundError):
                r.get("cube.mtl")
        assert r._client.gets == [f"{PREFIX}/cube.mtl"]

    def test_escaping_names_only_ever_read_inside_the_prefix(self):
        """A traversal name is refused as-is; the basename retry may still look
        for the file inside the source prefix, but nothing outside it is read."""
        r = _resolver({})
        with pytest.raises(FileNotFoundError):
            r.get("../../../other-tenant/secret.mtl")
        assert all(key.startswith(f"{PREFIX}/") for key in r._client.gets)
        assert f"{PREFIX}/secret.mtl" in r._client.gets

    def test_url_and_absolute_names_never_touch_s3(self):
        r = _resolver({})
        for name in ("https://evil.example/x.mtl", "/etc/passwd", "C:\\x.png"):
            with pytest.raises(FileNotFoundError):
                r.get(name)
        assert r._client.gets == []

    def test_authored_path_falls_back_to_the_basename_in_prefix(self):
        """Exporters bake paths like ..\\textures\\body.png; the file itself is
        usually uploaded next to the model."""
        r = _resolver({f"{PREFIX}/body.png": b"PNG"})
        assert r.get("..\\textures\\body.png") == b"PNG"
        assert r._client.gets == [f"{PREFIX}/body.png"]

    def test_oversized_sidecar_is_refused_by_content_length(self):
        r = _resolver({f"{PREFIX}/big.png": b"x" * 500}, max_bytes=100)
        with pytest.raises(FileNotFoundError):
            r.get("big.png")

    def test_oversized_sidecar_is_refused_even_if_length_lies(self):
        client = _FakeClient({f"{PREFIX}/big.png": b"x" * 500}, lie_about_size=True)
        r = S3SiblingResolver(client, "src-bucket", SOURCE_KEY, max_bytes=100)
        with pytest.raises(FileNotFoundError):
            r.get("big.png")

    def test_fetch_budget_is_capped(self):
        objects = {f"{PREFIX}/t{i}.png": b"PNG" for i in range(5)}
        r = _resolver(objects, max_fetches=2)
        assert r.get("t0.png") == b"PNG"
        assert r.get("t1.png") == b"PNG"
        with pytest.raises(FileNotFoundError):
            r.get("t2.png")


class TestResolverProtocol:
    def test_write_is_rejected(self):
        r = _resolver({})
        with pytest.raises(NotImplementedError):
            r.write("x.png", b"data")

    def test_keys_lists_resolved_sidecars_only(self):
        r = _resolver({f"{PREFIX}/cube.mtl": b"MTLDATA"})
        assert r.keys() == []
        r.get("cube.mtl")
        assert r.keys() == ["cube.mtl"]

    def test_contains_reflects_resolvability(self):
        r = _resolver({f"{PREFIX}/cube.mtl": b"MTLDATA"})
        assert "cube.mtl" in r
        assert "missing.mtl" not in r

    def test_namespaced_stays_under_the_prefix(self):
        r = _resolver({f"{PREFIX}/textures/body.png": b"PNG"})
        nested = r.namespaced("textures")
        assert nested.get("body.png") == b"PNG"

    def test_namespaced_clones_do_not_collide_in_the_shared_cache(self):
        """The cache is shared so the fetch budget is shared, but the same
        sidecar NAME under two prefixes is two different objects — keying on the
        name alone served one prefix's bytes for the other's lookup."""
        r = _resolver(
            {
                f"{PREFIX}/body.png": b"ROOT",
                f"{PREFIX}/textures/body.png": b"NESTED",
            }
        )
        nested = r.namespaced("textures")

        assert r.get("body.png") == b"ROOT"
        assert nested.get("body.png") == b"NESTED"
        # And the cached reads still come back to the right resolver.
        assert r.get("body.png") == b"ROOT"
        assert nested.keys() == ["body.png"]

    def test_namespaced_refuses_to_escape(self):
        r = _resolver({})
        assert r.namespaced("../../..") is r


class TestFetchBudgets:
    """The two budgets exist for different reasons and must both hold."""

    def test_the_default_count_budget_fits_a_real_glTF_export(self):
        """glTF exporters emit one buffer per mesh/primitive. A corpus model
        (lighthouse-coast) references 126 gltf_buffer_N.bin files, so a cap of 64
        truncated it and the conversion failed for lack of a sidecar."""
        assert s3_resolver.MAX_SIBLING_FETCHES >= 128

    def test_aggregate_byte_budget_stops_a_pathological_model(self):
        """The per-object cap bounds one file; only the aggregate budget bounds
        the Lambda. Without it, count x per-object size was the real ceiling.

        The guard refuses a fetch once the budget is already spent, so the total
        can overshoot by at most one object (bounded by ``max_bytes``) — the same
        shape as the pre-existing count check.
        """
        objects = {f"{PREFIX}/t{i}.png": b"x" * 100 for i in range(10)}
        r = _resolver(objects, max_bytes=1000, max_total_bytes=250)

        assert r.get("t0.png")  # 100 spent
        assert r.get("t1.png")  # 200 spent
        assert r.get("t2.png")  # 300 spent — budget now exceeded
        # Refused even though this file is individually well under max_bytes.
        with pytest.raises(FileNotFoundError):
            r.get("t3.png")

    def test_aggregate_budget_is_shared_with_namespaced_clones(self):
        """A clone with its own counter would let every texture directory spend
        the whole budget again."""
        objects = {
            f"{PREFIX}/a.png": b"x" * 100,
            f"{PREFIX}/textures/b.png": b"x" * 100,
        }
        r = _resolver(objects, max_bytes=1000, max_total_bytes=50)
        nested = r.namespaced("textures")

        assert r.get("a.png")  # 100 spent against a 50-byte budget
        with pytest.raises(FileNotFoundError):
            nested.get("b.png")

    def test_the_aggregate_budget_is_smaller_than_count_times_per_object(self):
        """Regression on intent: raising the count must not raise the ceiling."""
        assert (
            s3_resolver.MAX_TOTAL_SIBLING_BYTES
            < s3_resolver.MAX_SIBLING_FETCHES * s3_resolver.MAX_SIBLING_BYTES
        )
