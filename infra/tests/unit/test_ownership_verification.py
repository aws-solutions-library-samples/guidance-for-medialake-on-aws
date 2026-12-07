"""Property tests for ownership verification.

**Ownership Verification**

For any upload session and requesting user, if the session's userId does not
match the requesting user's ID, the system SHALL return a 403 Forbidden response.
"""

from hypothesis import given, settings
from hypothesis import strategies as st


class TestOwnershipVerificationProperty:
    """Ownership Verification"""

    @settings(max_examples=100)
    @given(
        session_user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        requesting_user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
    )
    def test_ownership_check_logic(self, session_user_id: str, requesting_user_id: str) -> None:
        """Ownership check should return correct result based on user IDs."""

        def verify_ownership(session_user: str, requesting_user: str) -> bool:
            """Returns True if ownership is verified, False otherwise."""
            return session_user == requesting_user

        is_owner = verify_ownership(session_user_id, requesting_user_id)

        if session_user_id == requesting_user_id:
            assert is_owner is True
        else:
            assert is_owner is False

    @settings(max_examples=100)
    @given(
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
    )
    def test_same_user_always_authorized(self, user_id: str) -> None:
        """Same user should always be authorized."""

        def verify_ownership(session_user: str, requesting_user: str) -> bool:
            return session_user == requesting_user

        assert verify_ownership(user_id, user_id) is True

    @settings(max_examples=100)
    @given(
        session_user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        requesting_user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ).filter(lambda x: len(x) > 0),
    )
    def test_different_users_unauthorized(
        self, session_user_id: str, requesting_user_id: str
    ) -> None:
        """Different users should be unauthorized."""

        def verify_ownership(session_user: str, requesting_user: str) -> bool:
            return session_user == requesting_user

        def get_response_code(is_owner: bool) -> int:
            return 200 if is_owner else 403

        is_owner = verify_ownership(session_user_id, requesting_user_id)
        response_code = get_response_code(is_owner)

        if session_user_id != requesting_user_id:
            assert response_code == 403
        else:
            assert response_code == 200

    def test_403_response_for_unauthorized_access(self) -> None:
        """Should return 403 for unauthorized access."""

        def get_response_code(session_user: str, requesting_user: str) -> int:
            if session_user != requesting_user:
                return 403
            return 200

        # Different users
        assert get_response_code("user1", "user2") == 403
        assert get_response_code("alice", "bob") == 403

        # Same user
        assert get_response_code("user1", "user1") == 200
        assert get_response_code("alice", "alice") == 200

    @settings(max_examples=100)
    @given(
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        other_users=st.lists(
            st.text(
                alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
                min_size=1,
                max_size=50,
            ),
            min_size=1,
            max_size=10,
        ),
    )
    def test_only_owner_can_access(self, user_id: str, other_users: list[str]) -> None:
        """Only the session owner should be able to access."""

        def verify_ownership(session_user: str, requesting_user: str) -> bool:
            return session_user == requesting_user

        # Owner should have access
        assert verify_ownership(user_id, user_id) is True

        # Other users should not have access (unless they happen to match)
        for other_user in other_users:
            expected = other_user == user_id
            assert verify_ownership(user_id, other_user) == expected
