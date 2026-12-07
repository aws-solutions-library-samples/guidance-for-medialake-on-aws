"""Tests for the ``sfn_targets`` node field-options source.

The picker behind ``external-sfn-step``'s "State Machine" field keeps target
SELECTION unprivileged: the author holds only ``nodes:read`` and the nodes
service performs the reads on their behalf (SigV4, ``X-Source-Service: nodes-api``).

It performs **two** reads and merges them. ``/candidates`` supplies every state
machine in this account, offered by name — the implicit-registry posture, where
selecting is free and the registration is materialised on save. The registry listing
is merged in because a target registered explicitly may not correspond to any
machine name by slug (cross-account ones cannot appear in a listing of *this*
account at all), and those keep working, so they must keep being offerable.

Covers: the author never needs ``integrations:*``, never
handles an ARN, and a revoked target disappears from the list.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from nodes.api import sfn_targets_client
from nodes.api.sfn_targets_client import list_sfn_target_options
from tests._support.signing import RecordingSigner

TENANT = "tenant-1"


def _response(payload: dict) -> MagicMock:
    """A stand-in for the urlopen context manager."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode()
    ctx = MagicMock()
    ctx.__enter__.return_value = resp
    ctx.__exit__.return_value = False
    return ctx


def _call(payload: dict, url: str = "https://api.example.test/v1"):
    with (
        patch.object(sfn_targets_client, "base_url_configured", return_value=True),
        patch.object(
            sfn_targets_client,
            "service_url",
            lambda sp, sub="", _b=url: f"{_b}{sp}" + (f"/{sub.lstrip(chr(47))}" if sub else ""),
        ),
        patch("botocore.session.Session"),
        patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
        patch("urllib.request.urlopen", return_value=_response(payload)),
    ):
        return list_sfn_target_options(TENANT)


class TestGracefulDegradation:
    def test_unset_api_url_returns_empty(self):
        """An unconfigured URL must yield an empty picker, not an exception.

        A node settings panel that throws is worse than one offering nothing:
        the author cannot even reach the other fields.
        """
        with patch.object(sfn_targets_client, "base_url_configured", return_value=False):
            assert list_sfn_target_options(TENANT) == []

    def test_transport_failure_returns_empty(self):
        with (
            patch.object(sfn_targets_client, "base_url_configured", return_value=True),
            patch.object(
                sfn_targets_client,
                "service_url",
                lambda sp, sub="", _b="https://x.test/v1": (
                    f"{_b}{sp}" + (f"/{sub.lstrip(chr(47))}" if sub else "")
                ),
            ),
            patch("botocore.session.Session"),
            patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
            patch("urllib.request.urlopen", side_effect=TimeoutError("slow")),
        ):
            assert list_sfn_target_options(TENANT) == []

    def test_unexpected_shape_returns_empty(self):
        assert _call({"data": {"unexpected": 1}}) == []


class TestOptionMapping:
    def test_camel_case_target_id_is_read(self):
        """Responses cross the API boundary, where keys become camelCase."""
        options = _call(
            {
                "data": {
                    "targets": [
                        {"targetId": "speech-diarization", "name": "Speech", "status": "active"}
                    ]
                }
            }
        )
        assert options == [{"id": "speech-diarization", "name": "Speech"}]

    def test_snake_case_target_id_is_also_read(self):
        options = _call(
            {"data": {"targets": [{"target_id": "diarize", "name": "D", "status": "active"}]}}
        )
        assert options == [{"id": "diarize", "name": "D"}]

    def test_name_falls_back_to_the_id(self):
        options = _call({"data": {"targets": [{"targetId": "abc", "status": "active"}]}})
        assert options == [{"id": "abc", "name": "abc"}]

    def test_entry_without_an_id_is_skipped(self):
        options = _call({"data": {"targets": [{"name": "nameless", "status": "active"}]}})
        assert options == []

    def test_no_arn_is_ever_surfaced(self):
        """Even if the registry returned ARNs, the option must not carry them.

        The list route redacts them for non-admin readers, but the picker must not
        depend on that being true to stay safe.
        """
        options = _call(
            {
                "data": {
                    "targets": [
                        {
                            "targetId": "t1",
                            "name": "T1",
                            "status": "active",
                            "stateMachineArn": "arn:aws:states:us-east-1:1:stateMachine:m",
                            "roleArn": "arn:aws:iam::1:role/r",
                        }
                    ]
                }
            }
        )
        assert options == [{"id": "t1", "name": "T1"}]
        assert "arn" not in json.dumps(options).lower()


class TestInactiveTargetsAreNotOffered:
    def test_inactive_is_filtered(self):
        """A deactivated target is refused at deploy and fatal at run time.

        Offering it would invite a failure the author cannot diagnose from the
        canvas, so it is filtered here rather than surfaced and then rejected.
        """
        options = _call(
            {
                "data": {
                    "targets": [
                        {"targetId": "live", "name": "Live", "status": "active"},
                        {"targetId": "dead", "name": "Dead", "status": "inactive"},
                    ]
                }
            }
        )
        assert options == [{"id": "live", "name": "Live"}]

    def test_missing_status_is_treated_as_not_active(self):
        """Fail closed: an entry with no status is not evidence of an active one."""
        assert _call({"data": {"targets": [{"targetId": "x", "name": "X"}]}}) == []


class TestManifestAndRegistryAgree:
    """The descriptor and the resolver must name the same source.

    This is the seam that silently breaks: a manifest declaring
    ``options_source=api:/nodes/field-options?source=X`` where ``X`` is not in
    ``_SOURCES`` yields NODE_006_INVALID_OPTIONS_SOURCE at render time — an empty
    dropdown with the reason buried in a network response.

    Checked statically rather than by import: ``list_field_options`` reaches its
    siblings through bare module names that resolve only inside the Lambda bundle,
    and ``app`` pulls in the shared_utilities layer, so importing it here is not
    possible without stubbing most of the module out — at which point the
    assertion would no longer be about real code.
    """

    @staticmethod
    def _repo_root() -> Path:
        return Path(__file__).resolve().parents[3]

    def _registered_sources(self) -> set[str]:
        source = (
            self._repo_root() / "backend/src/nodes/api/routes/list_field_options.py"
        ).read_text()
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Assign)
                and any(getattr(t, "id", "") == "_SOURCES" for t in node.targets)
                and isinstance(node.value, ast.Dict)
            ):
                return {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
        raise AssertionError("_SOURCES dict literal not found in list_field_options.py")

    def _manifest_sources(self) -> set[str]:
        manifest = json.loads(
            (
                self._repo_root() / "extensions/nodes/external-sfn-step/1.0.0/node-manifest.json"
            ).read_text()
        )
        found = set()
        for field in manifest.get("parameters", []):
            declared = field.get("options_source") or field.get("optionsSource") or ""
            if "source=" in declared:
                found.add(declared.split("source=", 1)[1].split("&", 1)[0])
        return found

    def test_sfn_targets_is_registered(self):
        assert "sfn_targets" in self._registered_sources()

    def test_the_node_declares_the_picker(self):
        assert self._manifest_sources() == {"sfn_targets"}

    def test_every_source_the_node_declares_is_resolvable(self):
        assert self._manifest_sources() <= self._registered_sources()

    def test_every_node_manifest_names_a_registered_source(self):
        """Every shipped node, not only this one: the review nodes' Queue picker
        (``source=queues``) and the user/team pickers rest on the same registry."""
        registered = self._registered_sources()
        declared: dict[str, set[str]] = {}
        for path in sorted((self._repo_root() / "extensions/nodes").glob("*/*/node-manifest.json")):
            for field in json.loads(path.read_text()).get("parameters", []):
                source = field.get("options_source") or field.get("optionsSource") or ""
                if "/nodes/field-options?" in source and "source=" in source:
                    name = source.split("source=", 1)[1].split("&", 1)[0]
                    declared.setdefault(name, set()).add(
                        str(path.parent.relative_to(self._repo_root()))
                    )
        assert "queues" in declared, "the review nodes declare the queue picker"
        unknown = {k: sorted(v) for k, v in declared.items() if k not in registered}
        assert not unknown, f"manifests name unregistered field-option sources: {unknown}"


def _call_both(candidates_payload: dict, registry_payload: dict):
    """Drive the client with a distinct payload per read, in call order.

    ``/candidates`` first, then the registry listing — mirroring
    ``list_sfn_target_options``. Two different payloads are the only way to observe
    the merge; a single ``return_value`` cannot distinguish the reads.
    """
    with (
        patch.object(sfn_targets_client, "base_url_configured", return_value=True),
        patch.object(
            sfn_targets_client,
            "service_url",
            lambda sp, sub="", _b="https://api.example.test/v1": (
                f"{_b}{sp}" + (f"/{sub.lstrip(chr(47))}" if sub else "")
            ),
        ),
        patch("botocore.session.Session"),
        patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
        patch(
            "urllib.request.urlopen",
            side_effect=[_response(candidates_payload), _response(registry_payload)],
        ),
    ):
        return list_sfn_target_options(TENANT)


def _candidates(*entries: dict) -> dict:
    return {"data": {"candidates": list(entries)}}


def _registry(*entries: dict) -> dict:
    return {"data": {"targets": list(entries)}}


class TestAccountMachinesAreOffered:
    def test_an_unregistered_machine_is_offered(self):
        """The point of the implicit registry: the picker is not empty on day one.

        Under pre-approval this machine would be invisible until an administrator
        acted, which is the friction this posture removes.
        """
        options = _call_both(
            _candidates({"targetId": "speech-diarization", "name": "speech-diarization"}),
            _registry(),
        )
        assert options == [{"id": "speech-diarization", "name": "speech-diarization"}]

    def test_the_machine_name_is_the_label_and_the_slug_is_the_value(self):
        options = _call_both(
            _candidates({"targetId": "speech-diarization", "name": "Speech Diarization"}),
            _registry(),
        )
        assert options == [{"id": "speech-diarization", "name": "Speech Diarization"}]

    def test_a_candidate_without_an_id_is_skipped(self):
        """``/candidates`` blanks the id for an ambiguous name.

        ``/ensure`` would refuse it, so offering it would move the failure to deploy
        time — a dropdown entry that cannot work is worse than one that is absent.
        """
        options = _call_both(
            _candidates(
                {"targetId": "", "name": "Speech_Diarization", "ambiguousName": True},
                {"targetId": "ok-one", "name": "ok-one"},
            ),
            _registry(),
        )
        assert options == [{"id": "ok-one", "name": "ok-one"}]

    def test_no_arn_from_candidates_ever_reaches_the_option(self):
        """``/candidates`` DOES return ARNs; this client must not forward them."""
        options = _call_both(
            _candidates(
                {
                    "targetId": "t1",
                    "name": "T1",
                    "stateMachineArn": "arn:aws:states:us-east-1:1:stateMachine:m",
                }
            ),
            _registry(),
        )
        assert options == [{"id": "t1", "name": "T1"}]
        assert "arn" not in json.dumps(options).lower()


class TestTheMergePrefersTheRegistry:
    def test_an_explicit_registration_absent_from_the_account_is_still_offered(self):
        """``acme-speech-diarization`` names a machine called
        ``acmedemo-speech-diarization`` — the id does not slug from the name, so it
        appears in the registry and never in ``/candidates``. Dropping it would
        remove a working target from the picker."""
        options = _call_both(
            _candidates({"targetId": "other", "name": "other"}),
            _registry(
                {
                    "targetId": "acme-speech-diarization",
                    "name": "acmedemo-speech-diarization",
                    "status": "active",
                }
            ),
        )
        assert {o["id"] for o in options} == {"other", "acme-speech-diarization"}

    def test_a_machine_already_registered_under_another_id_is_offered_once(self):
        """The reference installation's actual shape, and why this matters.

        Its three targets are registered as ``acme-*`` while the machines are named
        ``acmedemo-*``, so slugging the name yields a DIFFERENT id for a machine that
        is already registered. Offering both would show two entries per machine, and
        choosing the candidate would mint a second registration for the same ARN — a
        duplicated IAM statement and a split audit trail behind what looks to the
        author like one choice.
        """
        options = _call_both(
            _candidates(
                {
                    "targetId": "acmedemo-face-recognition",
                    "name": "acmedemo-face-recognition",
                    "registeredAs": "acme-face-recognition",
                }
            ),
            _registry(
                {
                    "targetId": "acme-face-recognition",
                    "name": "ACME Face Recognition",
                    "status": "active",
                }
            ),
        )
        assert options == [{"id": "acme-face-recognition", "name": "ACME Face Recognition"}]

    def test_a_revoked_registration_does_not_resurrect_its_machine_as_a_candidate(self):
        """Skipping registered ARNs must not become a revocation bypass.

        The machine is still in the account and ``/candidates`` still reports it, but
        ``registeredAs`` is set, so it is skipped there — and the registry's
        ``inactive`` row removes it. If the skip keyed off status instead of presence,
        a revoked target would come back as a fresh candidate under a new id.
        """
        options = _call_both(
            _candidates(
                {
                    "targetId": "acmedemo-face-recognition",
                    "name": "acmedemo-face-recognition",
                    "registeredAs": "acme-face-recognition",
                }
            ),
            _registry(
                {
                    "targetId": "acme-face-recognition",
                    "name": "ACME Face Recognition",
                    "status": "inactive",
                }
            ),
        )
        assert options == []

    def test_the_registered_name_wins_on_an_id_collision(self):
        """The registry row is what the node resolves at run time, so its name is
        the honest label."""
        options = _call_both(
            _candidates({"targetId": "diarize", "name": "candidate-name"}),
            _registry({"targetId": "diarize", "name": "registered-name", "status": "active"}),
        )
        assert options == [{"id": "diarize", "name": "registered-name"}]

    def test_a_revoked_target_is_removed_even_though_the_machine_still_exists(self):
        """The regression lock for revocation.

        The machine is still in the account, so ``/candidates`` keeps offering it.
        If the registry's ``inactive`` row did not win, an administrator's revocation
        would be undone by the next pipeline save — and the option would look fine
        while the node failed at run time.
        """
        options = _call_both(
            _candidates({"targetId": "revoked", "name": "revoked"}),
            _registry({"targetId": "revoked", "name": "revoked", "status": "inactive"}),
        )
        assert options == []

    def test_results_are_sorted_by_label(self):
        options = _call_both(
            _candidates(
                {"targetId": "zeta", "name": "Zeta"},
                {"targetId": "alpha", "name": "alpha"},
                {"targetId": "mid", "name": "Mid"},
            ),
            _registry(),
        )
        assert [o["name"] for o in options] == ["alpha", "Mid", "Zeta"]

    def test_a_failed_candidates_read_still_yields_the_registry(self):
        """Degrade partially rather than to nothing: existing targets keep working."""
        with (
            patch.object(sfn_targets_client, "base_url_configured", return_value=True),
            patch.object(
                sfn_targets_client,
                "service_url",
                lambda sp, sub="", _b="https://x.test/v1": (
                    f"{_b}{sp}" + (f"/{sub.lstrip(chr(47))}" if sub else "")
                ),
            ),
            patch("botocore.session.Session"),
            patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
            patch(
                "urllib.request.urlopen",
                side_effect=[
                    TimeoutError("slow"),
                    _response(_registry({"targetId": "t", "name": "T", "status": "active"})),
                ],
            ),
        ):
            assert list_sfn_target_options(TENANT) == [{"id": "t", "name": "T"}]

    def test_a_failed_registry_read_still_yields_the_candidates(self):
        with (
            patch.object(sfn_targets_client, "base_url_configured", return_value=True),
            patch.object(
                sfn_targets_client,
                "service_url",
                lambda sp, sub="", _b="https://x.test/v1": (
                    f"{_b}{sp}" + (f"/{sub.lstrip(chr(47))}" if sub else "")
                ),
            ),
            patch("botocore.session.Session"),
            patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
            patch(
                "urllib.request.urlopen",
                side_effect=[
                    _response(_candidates({"targetId": "c", "name": "C"})),
                    TimeoutError("slow"),
                ],
            ),
        ):
            assert list_sfn_target_options(TENANT) == [{"id": "c", "name": "C"}]
