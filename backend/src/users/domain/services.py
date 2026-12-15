"""Users domain services — tenant and platform user administration.

Delegates to infra adapters (repository, cognito_client) for AWS operations and
publishes domain events via EventBridge. Self-service profile, settings and
favorites belong to the Me service.
"""

from typing import Any

from aws_lambda_powertools import Logger

from domain.events import (
    UserCreated,
    UserDeleted,
    UserDisabled,
    UserEnabled,
    UserPasswordReset,
    UserUpdated,
)
from shared_utilities.aws_errors import AwsClientError
from shared_utilities.events import publish_event
from shared_utilities.exceptions import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ValidationError,
)

logger = Logger(child=True)


class MultiTenantIdentityError(ConflictError):
    """409: the shared identity also belongs to tenants the caller does not administer."""

    def __init__(self) -> None:
        super().__init__(
            "This user also belongs to other tenants. Remove their membership "
            "from this tenant instead of changing the shared account."
        )
        self.error_code = "MULTI_TENANT_IDENTITY"


class SelfTargetError(ConflictError):
    """409: an admin may not delete or disable their own account."""

    def __init__(self, action: str) -> None:
        super().__init__(f"You cannot {action} your own account.")
        self.error_code = "SELF_TARGET"


def _publish_event(event: Any) -> None:
    """Publish a domain event, logging failures as warnings."""
    try:
        publish_event(event)
    except Exception as e:
        logger.warning("Failed to publish event", extra={"error": str(e)})


class UsersService:
    """Orchestrates user lifecycle operations across Cognito and DynamoDB."""

    def __init__(self, repository: Any, cognito_client: Any) -> None:
        self.repository = repository
        self.cognito = cognito_client

    # -----------------------------------------------------------------
    # Admin CRUD
    # -----------------------------------------------------------------

    def create_user(
        self,
        email: str,
        tenant_id: str,
        admin_user_id: str,
        given_name: str | None = None,
        family_name: str | None = None,
        role: str = "viewer",
    ) -> dict[str, Any]:
        """Create a user in Cognito with a membership of ``tenant_id``.

        ``role`` is the member's baseline access (``none`` means teams only).
        Teams are added afterwards through the Teams API, which owns them.

        Returns dict with userId, email, userStatus, enabled, createdAt, role.
        Raises AwsClientError on Cognito failures (caller handles UsernameExistsException).
        """
        user_info = self.cognito.create_user(
            email=email,
            tenant_id=tenant_id,
            given_name=given_name,
            family_name=family_name,
        )
        user_id = user_info["user_id"]

        # Establish the tenant membership at creation time ("creating or
        # inviting a user establishes a tenant membership at creation time —
        # there is no supported path that yields a user with zero memberships").
        # The pre-token-generation Lambda mints ``custom:tenant_id`` and
        # ``custom:permissions`` from this row (sole-membership auto-bind); the
        # static Cognito attribute alone never reaches the access token, so a
        # user without this row is locked out of every API call. NOT best-effort:
        # on failure, compensate by deleting the just-created Cognito principal
        # and fail the request — a tenant-less user must not exist (fail closed).
        try:
            self.repository.add_tenant_membership(
                user_id=user_id,
                tenant_id=tenant_id,
                invited_by=admin_user_id,
                role=role,
                email=email,
                given_name=given_name,
                family_name=family_name,
                enabled=True,
                user_status=user_info.get("user_status") or "FORCE_CHANGE_PASSWORD",
            )
        except Exception:
            logger.error(
                "Tenant membership write failed at user create — rolling back Cognito user",
                extra={"user_id": user_id, "tenant_id": tenant_id},
            )
            try:
                self.cognito.delete_user(email)
            except AwsClientError as rollback_err:
                # Compensation failed: surface loudly — this is the one path
                # that can leave a tenant-less principal behind.
                logger.critical(
                    "Cognito rollback failed after membership-write failure — "
                    "orphaned tenant-less user requires manual cleanup",
                    extra={"user_id": user_id, "email": email, "error": str(rollback_err)},
                )
            raise

        # Seed a PROFILE row at create time so the user has a real display name
        # immediately. Without this, no profile row exists and the
        # UI falls back to the email-prefix (``email.split("@")[0]``). Derive the
        # display name from given+family, else the email local-part. Best-effort:
        # a profile-write failure must not fail user creation (the Cognito user +
        # tenant membership are already the source of truth for access).
        full_name = " ".join(p for p in (given_name, family_name) if p).strip()
        display_name = full_name or (email.split("@")[0] if "@" in email else email)
        try:
            self.repository.save_profile(
                user_id=user_id,
                display_name=display_name,
                email=email,
                tenant_id=tenant_id,
            )
        except Exception as e:  # pragma: no cover - defensive; profile is non-critical
            logger.warning("Failed to seed user profile at create", extra={"error": str(e)})

        _publish_event(
            UserCreated(user_id=user_id, tenant_id=tenant_id, email=email, created_by=admin_user_id)
        )

        return {**user_info, "role": role}

    def get_user(self, user_id: str, tenant_id: str) -> dict[str, Any]:
        """Get a member of ``tenant_id``. Their teams come from the Teams API.

        Raises NotFoundError when the user is not a member of the tenant. Another
        tenant's user and an unknown id are indistinguishable on purpose: a 403
        for "exists elsewhere" lets a tenant admin probe which emails or subs
        exist anywhere on the platform.
        """
        user = self._require_identity(user_id, tenant_id)

        return {
            "userId": user["sub"],
            "email": user["email"],
            "givenName": user.get("given_name"),
            "familyName": user.get("family_name"),
            "userStatus": user["user_status"],
            "enabled": user["enabled"],
            "tenantId": tenant_id,
            "createdAt": user["created_at"],
            "lastModified": user["last_modified"],
        }

    def list_users(
        self,
        tenant_id: str,
        limit: int = 50,
        next_token: str | None = None,
        q: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """List a tenant's users from the DynamoDB membership read model.

        Reads ``GSI1PK=TENANT#{t}`` (see
        :meth:`UserRepository.list_tenant_users`) rather than paging Cognito
        pool-wide and discarding other tenants' users in Python, which is what
        made ``pageSize``/``hasMore`` meaningless before: the tenant scope is now
        a key condition, so the page size and the cursor describe the tenant's
        own set. That is also what lets ``q`` and ``status`` be real server-side
        filters — they run against attributes mirrored onto the indexed row.

        Cognito remains the source of truth for identity; this converges the
        mirror first (:meth:`_sync_tenant_read_model`) so a membership written
        before the read model existed is not invisible to the list.
        """
        self._refresh_tenant_read_model(tenant_id)

        result = self.repository.list_tenant_users(
            tenant_id,
            limit=limit,
            next_token=next_token,
            q=q,
            status=status,
        )

        users = [
            {
                "userId": row.get("user_id", ""),
                "email": row.get("email", ""),
                "givenName": row.get("given_name"),
                "familyName": row.get("family_name"),
                "userStatus": row.get("user_status", ""),
                "enabled": row.get("enabled", True),
                "createdAt": row.get("created_at") or row.get("joined_at", ""),
            }
            for row in result["users"]
        ]

        return {"users": users, "nextToken": result.get("nextToken")}

    # Bound on how many stale memberships one list request will repair, so a large
    # unconverged tenant repairs across a few requests rather than blowing the
    # Lambda timeout on the first one.
    _MAX_MIRROR_REFRESH_PER_CALL = 100

    def _refresh_tenant_read_model(self, tenant_id: str) -> int:
        """Repair membership rows whose identity mirror is missing or out of date.

        Read-repair, not a one-time migration. Two cases reach it, and only one of
        them is historical:

        * A membership with no mirror. Every membership writer now stores the
          complete list row, but rows written before that remain, and a writer
          whose identity read fails (the tenants members API when Cognito is
          unavailable) still stores the bare membership.
          :meth:`UserRepository.list_tenant_users` excludes rows without
          ``email`` to keep page sizes honest, so without this those users would
          never appear at all.
        * A mirror stamped with an older ``MIRROR_VERSION``. Bumping that constant
          is how the mirror's stored shape (or a value already written under a bug)
          gets corrected: the row is re-read from Cognito once and rewritten. That
          replaces teaching the read path to tolerate every old shape — which is
          what a per-field normaliser on ``created_at`` was doing on every read.

        Runs BEFORE the filtered query on purpose: repairing afterwards would mean
        a ``status`` filter silently missing rows whose mirror was not yet written,
        which is the class of quiet wrongness this read model exists to remove.

        Best-effort per user: a Cognito lookup that fails or returns nothing (an
        orphaned membership whose identity was deleted) is logged and left alone,
        which keeps it out of the list — matching the behaviour when Cognito was
        the source and a deleted user simply never appeared.

        Returns:
            Count of membership rows repaired.
        """
        try:
            stale_ids = self.repository.list_members_needing_mirror_refresh(
                tenant_id, limit=self._MAX_MIRROR_REFRESH_PER_CALL
            )
        except AwsClientError as e:
            logger.warning(
                "Could not scan for memberships needing a mirror refresh",
                extra={"tenant_id": tenant_id, "error": str(e)},
            )
            return 0

        if not stale_ids:
            return 0

        synced = 0
        for user_id in stale_ids:
            try:
                user = self.cognito.get_user(user_id)
            except DependencyUnavailableError:
                # Best-effort repair: a Cognito fault leaves this row for the
                # next list rather than failing the read the caller asked for.
                continue
            if not user:
                logger.warning(
                    "Membership has no Cognito identity — leaving it unmirrored",
                    extra={"user_id": user_id, "tenant_id": tenant_id},
                )
                continue
            try:
                if self.repository.update_user_read_model(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    email=user.get("email"),
                    given_name=user.get("given_name"),
                    family_name=user.get("family_name"),
                    enabled=user.get("enabled", True),
                    user_status=user.get("user_status", ""),
                    created_at=user.get("created_at"),
                ):
                    synced += 1
            except AwsClientError as e:
                logger.warning(
                    "Failed to sync identity onto membership row",
                    extra={"user_id": user_id, "tenant_id": tenant_id, "error": str(e)},
                )

        logger.info(
            "Refreshed tenant user read model",
            extra={"tenant_id": tenant_id, "synced": synced, "candidates": len(stale_ids)},
        )
        return synced

    def list_all_users(
        self,
        limit: int = 20,
        next_token: str | None = None,
        email_prefix: str | None = None,
    ) -> dict[str, Any]:
        """List users across ALL tenants (global admin).

        Unlike ``list_users`` (tenant-scoped), this returns the global
        identity view with each user's home tenant surfaced. Callers are gated by
        ``platform.users:*`` at the route + in-handler, so a tenant admin (even a
        tenant ``*:*``) can never reach it (platform carve-out).
        """
        all_users, new_token = self.cognito.list_users(
            limit=limit, pagination_token=next_token, email_prefix=email_prefix
        )

        users = [
            {
                "userId": u["user_id"],
                "email": u["email"],
                "givenName": u.get("given_name"),
                "familyName": u.get("family_name"),
                "userStatus": u["user_status"],
                "enabled": u["enabled"],
                "createdAt": u["created_at"],
                # The global view surfaces the user's home tenant so a platform
                # admin can see cross-tenant membership at a glance.
                "tenantId": u.get("tenant_id") or None,
            }
            for u in all_users
        ]

        return {"users": users, "nextToken": new_token}

    def update_user(
        self,
        user_id: str,
        tenant_id: str,
        given_name: str | None = None,
        family_name: str | None = None,
        updated_by: str = "",
    ) -> None:
        """Update a member's name attributes (global identity, single-tenant only)."""
        user = self._require_identity(user_id, tenant_id)
        self._require_sole_tenant(user_id, tenant_id)

        update_attrs = []
        updated_fields = []
        if given_name is not None:
            update_attrs.append({"Name": "given_name", "Value": given_name})
            updated_fields.append("given_name")
        if family_name is not None:
            update_attrs.append({"Name": "family_name", "Value": family_name})
            updated_fields.append("family_name")

        self.cognito.update_user_attributes(user["username"], update_attrs)
        # The whole mirror, not only the names: the list hides a row without
        # ``email``, and its read-repair writes the base table and then queries
        # GSI1, which is eventually consistent, so a repaired row can still be
        # missed. The identity is already in hand here.
        # ``enabled`` and ``user_status`` come from the identity read above,
        # before the Cognito update, so a disable or reset landing in between
        # would be overwritten with the stale value. Both are kept when the row
        # already has them; only a row that has none gets them from here.
        self.repository.update_user_read_model(
            user_id=user_id,
            tenant_id=tenant_id,
            email=user.get("email"),
            given_name=given_name if given_name is not None else user.get("given_name"),
            family_name=family_name if family_name is not None else user.get("family_name"),
            enabled=user.get("enabled", True),
            user_status=user.get("user_status", ""),
            created_at=user.get("created_at"),
            keep_existing=frozenset({"enabled", "user_status"}),
        )

        _publish_event(
            UserUpdated(
                user_id=user_id,
                tenant_id=tenant_id,
                updated_fields=updated_fields,
                updated_by=updated_by,
            )
        )

    def delete_user(self, user_id: str, tenant_id: str, deleted_by: str = "") -> int:
        """Delete a member's identity and its records.

        * Not a member of ``tenant_id`` → NotFoundError.
        * Member, but the Cognito identity is already gone (deleted out of band)
          → remove only THIS tenant's rows. Other tenants' memberships are not
          the caller's to delete.
        * Member of other tenants too → ConflictError. Deleting the global
          identity would erase memberships the caller does not administer;
          remove the membership through the tenants API instead.
        * Otherwise delete the Cognito identity, then every row for the user.

        Any Cognito failure other than "user does not exist" propagates
        (DependencyUnavailableError) before anything is deleted.

        Returns count of deleted DynamoDB records.
        """
        if deleted_by and user_id == deleted_by:
            # The caller would lose access mid-request, and a sole admin would
            # leave the tenant with nobody able to administer it.
            raise SelfTargetError("delete")
        self._require_member(user_id, tenant_id)
        user = self.cognito.get_user(user_id)
        if user is None:
            deleted = self.repository.delete_tenant_member_rows(tenant_id, user_id)
            logger.info(
                "Removed this tenant's rows for a user already absent from Cognito",
                extra={"user_id": user_id, "tenant_id": tenant_id, "deleted": deleted},
            )
            # Only this tenant's rows: the person may still belong to other tenants.
            _publish_event(
                UserDeleted(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    deleted_by=deleted_by,
                    identity_deleted=False,
                )
            )
            return deleted

        self._require_sole_tenant(user_id, tenant_id)
        # AdminDeleteUser removes group memberships itself; removing groups first
        # only spent UserUpdate quota.
        self.cognito.delete_user(user["username"])
        deleted_records = self.repository.cascade_delete_user(tenant_id, user_id)

        _publish_event(UserDeleted(user_id=user_id, tenant_id=tenant_id, deleted_by=deleted_by))
        return deleted_records

    # -----------------------------------------------------------------
    # Enable / Disable / Reset Password
    # -----------------------------------------------------------------

    def enable_user(self, user_id: str, tenant_id: str, actor: str = "") -> None:
        """Enable a disabled member (global identity, single-tenant only)."""
        user = self._require_identity(user_id, tenant_id)
        self._require_sole_tenant(user_id, tenant_id)
        self._apply_enabled(user_id, user, tenant_id, enabled=True, actor=actor)

    def disable_user(self, user_id: str, tenant_id: str, actor: str = "") -> None:
        """Disable a member (global identity, single-tenant only)."""
        if actor and user_id == actor:
            raise SelfTargetError("disable")
        user = self._require_identity(user_id, tenant_id)
        self._require_sole_tenant(user_id, tenant_id)
        self._apply_enabled(user_id, user, tenant_id, enabled=False, actor=actor)

    def _apply_enabled(
        self,
        user_id: str,
        user: dict[str, Any],
        tenant_id: str,
        *,
        enabled: bool,
        actor: str = "",
    ) -> None:
        """Flip enabled state in Cognito AND the list read model, then publish.

        The single place that knows an enable/disable is two writes and an
        event. The bulk paths come through here too, so they mirror and publish
        exactly like the single-user routes.

        This is the one writer that owns ``enabled`` on the list row: it writes
        the value it just set in Cognito, after the Cognito call. It writes the
        rest of the row too, so a membership that had no mirror becomes
        listable at once. ``user_status`` was read before the Cognito call, so
        it is kept when the row already has one.
        """
        username = user["username"]
        if enabled:
            self.cognito.enable_user(username)
        else:
            self.cognito.disable_user(username)
        self.repository.update_user_read_model(
            user_id=user_id,
            tenant_id=tenant_id,
            email=user.get("email"),
            given_name=user.get("given_name"),
            family_name=user.get("family_name"),
            enabled=enabled,
            user_status=user.get("user_status", ""),
            created_at=user.get("created_at"),
            keep_existing=frozenset({"user_status"}),
        )
        if enabled:
            _publish_event(UserEnabled(user_id=user_id, tenant_id=tenant_id, enabled_by=actor))
        else:
            _publish_event(UserDisabled(user_id=user_id, tenant_id=tenant_id, disabled_by=actor))

    def reset_password(self, user_id: str, tenant_id: str, actor: str = "") -> dict[str, Any]:
        """Trigger password reset (global identity, single-tenant only).

        Users still on their temporary password (FORCE_CHANGE_PASSWORD) cannot
        be reset — Cognito rejects AdminResetUserPassword with
        NotAuthorizedException for them. The sensible admin action there is to
        re-send the invitation (fresh temporary password), so this method does
        that instead and reports which path it took.

        Returns:
            {"invitationResent": bool} — True when the user was still pending
            and the invitation was re-sent instead of a reset.
        """
        user = self._require_identity(user_id, tenant_id)
        self._require_sole_tenant(user_id, tenant_id)
        if not user.get("enabled", True):
            raise ValidationError("Cannot reset password for a disabled user", field="enabled")
        if user.get("user_status") == "FORCE_CHANGE_PASSWORD":
            self.cognito.resend_invitation(user.get("email") or user["username"])
            _publish_event(
                UserPasswordReset(user_id=user_id, tenant_id=tenant_id, initiated_by=actor)
            )
            return {"invitationResent": True}
        # By email: the pool signs in by email, and this is the path the
        # existing reset flow and its tests pin.
        self.cognito.reset_user_password(user.get("email") or user["username"])
        # Cognito moves the user to RESET_REQUIRED; mirror it so the list's
        # status column and ``pending`` filter reflect the reset.
        # The whole row, so a membership that had no mirror becomes listable.
        # ``enabled`` was read before the reset, so a row's own value wins.
        self.repository.update_user_read_model(
            user_id=user_id,
            tenant_id=tenant_id,
            email=user.get("email"),
            given_name=user.get("given_name"),
            family_name=user.get("family_name"),
            enabled=user.get("enabled", True),
            user_status="RESET_REQUIRED",
            created_at=user.get("created_at"),
            keep_existing=frozenset({"enabled"}),
        )
        _publish_event(UserPasswordReset(user_id=user_id, tenant_id=tenant_id, initiated_by=actor))
        return {"invitationResent": False}

    # -----------------------------------------------------------------
    # Batch operations
    # -----------------------------------------------------------------

    def batch_enable(self, user_ids: list[str], tenant_id: str, actor: str = "") -> dict[str, Any]:
        """Batch enable members."""
        return self._bulk_operation(
            user_ids, lambda uid: self.enable_user(uid, tenant_id, actor=actor)
        )

    def batch_disable(self, user_ids: list[str], tenant_id: str, actor: str = "") -> dict[str, Any]:
        """Batch disable members."""
        return self._bulk_operation(
            user_ids, lambda uid: self.disable_user(uid, tenant_id, actor=actor)
        )

    def batch_delete(self, user_ids: list[str], tenant_id: str, actor: str = "") -> dict[str, Any]:
        """Batch delete members."""
        return self._bulk_operation(
            user_ids, lambda uid: self.delete_user(uid, tenant_id, deleted_by=actor)
        )

    # -----------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------

    def _require_member(self, user_id: str, tenant_id: str) -> dict[str, Any]:
        """The caller tenant's membership row for ``user_id``, or NotFoundError.

        Tenant isolation is decided by membership, not by the user's
        ``custom:tenant_id`` attribute: that attribute holds one value for a user
        who can belong to many tenants, and users can rewrite it themselves.
        Identifiers other than the canonical sub (an email, say) have no
        membership row, so they resolve to not-found here before any Cognito
        call is made with them.
        """
        membership = self.repository.get_tenant_membership(user_id, tenant_id)
        if not membership:
            raise NotFoundError(f"User '{user_id}' not found")
        return membership

    def _require_identity(self, user_id: str, tenant_id: str) -> dict[str, Any]:
        """Membership check, then the live Cognito identity (NotFoundError if gone)."""
        self._require_member(user_id, tenant_id)
        user = self.cognito.get_user(user_id)
        if not user:
            raise NotFoundError(f"User '{user_id}' not found")
        user.setdefault("username", user_id)
        return user

    def _require_sole_tenant(self, user_id: str, tenant_id: str) -> None:
        """Refuse a global-identity mutation for a user who belongs to other tenants.

        Disable, password reset, name changes and delete act on the one Cognito
        identity every tenant shares. A tenant admin may only do that to a user
        whose sole membership is the admin's tenant; otherwise the change lands
        in tenants the admin does not administer.
        """
        others = [t for t in self.repository.list_membership_tenant_ids(user_id) if t != tenant_id]
        if others:
            raise MultiTenantIdentityError()

    def _bulk_operation(self, user_ids: list[str], operation: Any) -> dict[str, Any]:
        """Run ``operation`` per user, recording a stable reason code per failure.

        Reasons are codes, never exception text: AWS error messages carry
        account ids, role names and resource ARNs.
        """
        results = []
        successful = 0

        for uid in user_ids:
            try:
                operation(uid)
                results.append({"userId": uid, "status": "success"})
                successful += 1
                continue
            except NotFoundError:
                reason = "USER_NOT_FOUND"
            except ConflictError as e:
                # MULTI_TENANT_IDENTITY or SELF_TARGET; same codes as the single routes.
                reason = e.error_code
            except ValidationError:
                reason = "INVALID_STATE"
            except DependencyUnavailableError:
                reason = "SERVICE_UNAVAILABLE"
            except AwsClientError as e:
                reason = e.response.get("Error", {}).get("Code") or "AWS_ERROR"
            except Exception:
                logger.exception("Unexpected batch item failure", extra={"user_id": uid})
                reason = "INTERNAL_ERROR"
            results.append({"userId": uid, "status": "error", "error": {"reason": reason}})

        return {
            "total": len(user_ids),
            "successful": successful,
            "failed": len(user_ids) - successful,
            "results": results,
        }
