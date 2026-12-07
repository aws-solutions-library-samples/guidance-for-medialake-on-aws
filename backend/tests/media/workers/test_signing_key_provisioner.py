"""Unit tests for the media signing-key provisioner custom-resource handler."""

from __future__ import annotations

from cryptography.hazmat.primitives import serialization

from media.workers.signing_key_provisioner import handler as h


class _FakeCF:
    def __init__(self):
        self.created_public_key = None
        self.created_key_group = None

    def create_public_key(self, PublicKeyConfig):  # noqa: N803
        self.created_public_key = PublicKeyConfig
        return {"PublicKey": {"Id": "K_PUB_123"}}

    def create_key_group(self, KeyGroupConfig):  # noqa: N803
        self.created_key_group = KeyGroupConfig
        return {"KeyGroup": {"Id": "KG_456"}}


class _FakeSM:
    def __init__(self):
        self.put_args = None

    def put_secret_value(self, **kwargs):
        self.put_args = kwargs
        return {}


def test_create_generates_keypair_registers_and_stores(monkeypatch):
    fake_cf, fake_sm = _FakeCF(), _FakeSM()
    monkeypatch.setattr(h, "_cloudfront", lambda: fake_cf)
    monkeypatch.setattr(h, "_secrets", lambda: fake_sm)

    event = {
        "RequestType": "Create",
        "ResourceProperties": {
            "SecretArn": "arn:aws:secretsmanager:us-east-1:111122223333:secret:ml2/dev/media/signing-private-key-abc",
            "PublicKeyName": "ml2-dev-media-signing",
            "KeyGroupName": "ml2-dev-media-keygroup",
        },
    }
    result = h.on_event(event, None)

    # Public key registered with a PEM the SM private key can pair with.
    assert fake_cf.created_public_key["EncodedKey"].startswith("-----BEGIN PUBLIC KEY-----")
    assert "K_PUB_123" in fake_cf.created_key_group["Items"]
    # Private key stored to the given secret.
    assert fake_sm.put_args["SecretId"].endswith("signing-private-key-abc")
    assert "-----BEGIN PRIVATE KEY-----" in fake_sm.put_args["SecretString"]
    # Response exposes the ids the stack wires into SSM / key group import.
    assert result["Data"]["KeyPairId"] == "K_PUB_123"
    assert result["Data"]["KeyGroupId"] == "KG_456"
    assert result["PhysicalResourceId"] == "K_PUB_123"

    # Core security premise: the stored private key must pair with the public
    # key registered to CloudFront. Derive the public key from the stored
    # private PEM and assert it matches the EncodedKey we handed CloudFront.
    private_key = serialization.load_pem_private_key(
        fake_sm.put_args["SecretString"].encode("ascii"), password=None
    )
    derived_public_pem = (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )
    assert derived_public_pem == fake_cf.created_public_key["EncodedKey"]


def test_update_is_noop_echoing_physical_id(monkeypatch):
    fake_cf, fake_sm = _FakeCF(), _FakeSM()
    monkeypatch.setattr(h, "_cloudfront", lambda: fake_cf)
    monkeypatch.setattr(h, "_secrets", lambda: fake_sm)
    event = {
        "RequestType": "Update",
        "PhysicalResourceId": "K_PUB_EXISTING",
        "ResourceProperties": {
            "SecretArn": "arn:...:secret:x",
            "PublicKeyName": "n",
            "KeyGroupName": "g",
        },
    }
    result = h.on_event(event, None)
    assert result["PhysicalResourceId"] == "K_PUB_EXISTING"
    assert fake_cf.created_public_key is None  # no new key on update
    assert fake_sm.put_args is None


def test_delete_removes_cloudfront_resources_tolerating_missing(monkeypatch):
    calls = {"kg_deleted": False, "pk_deleted": False}

    class _DelCF:
        def get_key_group(self, Id):  # noqa: N803
            return {"ETag": "etag-kg"}

        def delete_key_group(self, Id, IfMatch):  # noqa: N803
            calls["kg_deleted"] = True

        def list_key_groups(self, **kwargs):
            return {
                "KeyGroupList": {
                    "Items": [
                        {
                            "KeyGroup": {
                                "Id": "KG_456",
                                "KeyGroupConfig": {"Name": "ml2-dev-media-keygroup"},
                            }
                        }
                    ]
                }
            }

        def get_public_key(self, Id):  # noqa: N803
            return {"ETag": "etag-pk"}

        def delete_public_key(self, Id, IfMatch):  # noqa: N803
            calls["pk_deleted"] = True

    monkeypatch.setattr(h, "_cloudfront", lambda: _DelCF())
    monkeypatch.setattr(h, "_secrets", lambda: _FakeSM())
    event = {
        "RequestType": "Delete",
        "PhysicalResourceId": "K_PUB_EXISTING",
        "ResourceProperties": {
            "KeyGroupName": "ml2-dev-media-keygroup",
            "SecretArn": "arn:...:secret:x",
        },
    }
    result = h.on_event(event, None)
    assert result["PhysicalResourceId"] == "K_PUB_EXISTING"
    assert calls["kg_deleted"] is True
    assert calls["pk_deleted"] is True


def test_delete_tolerates_missing_key_group(monkeypatch):
    calls = {"kg_deleted": False, "pk_deleted": False}

    class _DelCF:
        def get_key_group(self, Id):  # noqa: N803
            raise AssertionError("get_key_group must not be called when name is not found")

        def delete_key_group(self, Id, IfMatch):  # noqa: N803
            calls["kg_deleted"] = True

        def list_key_groups(self, **kwargs):
            return {"KeyGroupList": {"Items": []}}

        def get_public_key(self, Id):  # noqa: N803
            return {"ETag": "etag-pk"}

        def delete_public_key(self, Id, IfMatch):  # noqa: N803
            calls["pk_deleted"] = True

    monkeypatch.setattr(h, "_cloudfront", lambda: _DelCF())
    monkeypatch.setattr(h, "_secrets", lambda: _FakeSM())
    event = {
        "RequestType": "Delete",
        "PhysicalResourceId": "K_PUB_EXISTING",
        "ResourceProperties": {
            "KeyGroupName": "ml2-dev-media-keygroup",
            "SecretArn": "arn:...:secret:x",
        },
    }
    result = h.on_event(event, None)
    assert result["PhysicalResourceId"] == "K_PUB_EXISTING"
    assert calls["kg_deleted"] is False
    assert calls["pk_deleted"] is True


def test_create_recovers_from_orphaned_name_collision(monkeypatch):
    from botocore.exceptions import ClientError

    calls = {"kg_deleted": False, "pk_deleted": False, "create_pk_attempts": 0}

    class _CollisionCF:
        def create_public_key(self, PublicKeyConfig):  # noqa: N803
            calls["create_pk_attempts"] += 1
            self.created_public_key = PublicKeyConfig
            if calls["create_pk_attempts"] == 1:
                raise ClientError({"Error": {"Code": "PublicKeyAlreadyExists"}}, "CreatePublicKey")
            return {"PublicKey": {"Id": "K_PUB_NEW"}}

        def create_key_group(self, KeyGroupConfig):  # noqa: N803
            self.created_key_group = KeyGroupConfig
            return {"KeyGroup": {"Id": "KG_NEW"}}

        # --- orphan discovery + cleanup for collision recovery ---
        def list_key_groups(self, **kwargs):
            return {
                "KeyGroupList": {
                    "Items": [
                        {
                            "KeyGroup": {
                                "Id": "KG_ORPHAN",
                                "KeyGroupConfig": {"Name": "ml2-dev-media-keygroup"},
                            }
                        }
                    ]
                }
            }

        def get_key_group(self, Id):  # noqa: N803
            return {"ETag": "etag-kg"}

        def delete_key_group(self, Id, IfMatch):  # noqa: N803
            calls["kg_deleted"] = True

        def list_public_keys(self, **kwargs):
            return {
                "PublicKeyList": {
                    "Items": [{"Id": "K_PUB_ORPHAN", "Name": "ml2-dev-media-signing"}]
                }
            }

        def get_public_key(self, Id):  # noqa: N803
            return {"ETag": "etag-pk"}

        def delete_public_key(self, Id, IfMatch):  # noqa: N803
            calls["pk_deleted"] = True

    fake_cf, fake_sm = _CollisionCF(), _FakeSM()
    monkeypatch.setattr(h, "_cloudfront", lambda: fake_cf)
    monkeypatch.setattr(h, "_secrets", lambda: fake_sm)

    event = {
        "RequestType": "Create",
        "ResourceProperties": {
            "SecretArn": "arn:aws:secretsmanager:us-east-1:111122223333:secret:x",
            "PublicKeyName": "ml2-dev-media-signing",
            "KeyGroupName": "ml2-dev-media-keygroup",
        },
    }
    result = h.on_event(event, None)

    # Orphaned resources were cleaned up (group before public key) and create retried.
    assert calls["kg_deleted"] is True
    assert calls["pk_deleted"] is True
    assert calls["create_pk_attempts"] == 2
    # Private key stored, and the response reflects the successful SECOND create.
    assert "-----BEGIN PRIVATE KEY-----" in fake_sm.put_args["SecretString"]
    assert result["Data"]["KeyPairId"] == "K_PUB_NEW"
    assert result["Data"]["KeyGroupId"] == "KG_NEW"
    assert result["PhysicalResourceId"] == "K_PUB_NEW"
