"""Worker key filter — include / exclude lists; plain patterns are S3 key PREFIXES, globs keep fnmatch.

Regression: fnmatch alone is a FULL-match, so a user-entered allow prefix like ``media/``
matched nothing and every object under it was silently skipped at ingestion.
"""

from src.prefix_filter import matches_prefix_filter


class TestIncludeAndExclude:
    def test_an_include_prefix_matches_its_subtree(self):
        f = {"include": ["media/"], "exclude": []}
        assert matches_prefix_filter("media/e2e-red.png", f) is True
        assert matches_prefix_filter("media/sub/deep/clip.mp4", f) is True
        assert matches_prefix_filter("other/e2e-red.png", f) is False

    def test_an_exclude_prefix_denies_its_subtree(self):
        f = {"include": ["media/"], "exclude": ["media/tmp/"]}
        assert matches_prefix_filter("media/clip.mp4", f) is True
        assert matches_prefix_filter("media/tmp/scratch.mp4", f) is False

    def test_exclude_alone_ingests_everything_else(self):
        f = {"include": [], "exclude": ["secret/"]}
        assert matches_prefix_filter("secret/keys.txt", f) is False
        assert matches_prefix_filter("public/readme.txt", f) is True

    def test_blank_patterns_are_ignored_in_both_lists(self):
        """A blank row is a zero-length prefix that would match every key."""
        assert matches_prefix_filter("any/key.mp4", {"include": ["  "], "exclude": [""]}) is True
        assert matches_prefix_filter("any/key.mp4", {"include": ["", "media/"]}) is False

    def test_a_list_that_is_not_a_list_is_ignored(self):
        assert matches_prefix_filter("any/key.mp4", {"include": "media/"}) is True


class TestGlobSemanticsPreserved:
    def test_single_level_glob_is_full_match(self):
        f = {"include": ["raw/*"]}
        assert matches_prefix_filter("raw/clip.mp4", f) is True
        # Prefix semantics must NOT leak onto glob patterns.
        assert matches_prefix_filter("rawother/clip.mp4", f) is False

    def test_extension_glob_excludes(self):
        f = {"exclude": ["*.tmp"]}
        assert matches_prefix_filter("raw/scratch.tmp", f) is False
        assert matches_prefix_filter("raw/clip.mp4", f) is True

    def test_exclude_wins_on_overlap(self):
        f = {"include": ["raw/*"], "exclude": ["raw/tmp/*"]}
        assert matches_prefix_filter("raw/clip.mp4", f) is True
        assert matches_prefix_filter("raw/tmp/scratch.mp4", f) is False

    def test_matching_is_case_sensitive(self):
        assert matches_prefix_filter("a.jpg", {"include": ["*.JPG"]}) is False

    def test_no_filter_accepts_all(self):
        assert matches_prefix_filter("any/key.mp4", None) is True
        assert matches_prefix_filter("any/key.mp4", {}) is True
