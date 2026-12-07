"""Tests for the desired-state subset comparison used by skip logic."""

from constructs.data.opensearch.provisioner.diffing import is_desired_subset


class TestScalars:
    def test_equal_scalars(self):
        assert is_desired_subset(1, 1)
        assert is_desired_subset("a", "a")

    def test_opensearch_string_normalization(self):
        """The settings API returns numbers/booleans as strings."""
        assert is_desired_subset(1, "1")
        assert is_desired_subset(True, "true")

    def test_unequal_scalars(self):
        assert not is_desired_subset(1, 2)
        assert not is_desired_subset("read", "write")


class TestDicts:
    def test_extra_existing_keys_are_ignored(self):
        """Server-added bookkeeping fields must not defeat the skip."""
        desired = {"cluster_permissions": ["cluster_composite_ops"]}
        existing = {
            "cluster_permissions": ["cluster_composite_ops"],
            "reserved": False,
            "hidden": False,
        }
        assert is_desired_subset(desired, existing)

    def test_missing_desired_key_fails(self):
        assert not is_desired_subset({"a": 1}, {"b": 1})

    def test_nested_subset(self):
        desired = {"policy": {"default_state": "hot"}}
        existing = {"policy": {"default_state": "hot", "last_updated_time": 123}}
        assert is_desired_subset(desired, existing)

    def test_type_mismatch_fails(self):
        assert not is_desired_subset({"a": 1}, "not-a-dict")


class TestLists:
    def test_scalar_lists_are_order_insensitive(self):
        """backend_roles order is not significant."""
        assert is_desired_subset(["arn:b", "arn:a"], ["arn:a", "arn:b"])

    def test_scalar_lists_require_exact_set(self):
        """A stale extra in the live object must trigger a rewrite."""
        assert not is_desired_subset(["arn:a"], ["arn:a", "arn:stale"])
        assert not is_desired_subset(["arn:a", "arn:new"], ["arn:a"])

    def test_object_lists_compare_elementwise(self):
        desired = [{"index_patterns": ["idx-*"], "allowed_actions": ["read"]}]
        existing = [{"index_patterns": ["idx-*"], "allowed_actions": ["read"], "fls": []}]
        assert is_desired_subset(desired, existing)

    def test_object_lists_length_mismatch_fails(self):
        assert not is_desired_subset([{"a": 1}], [{"a": 1}, {"a": 2}])
