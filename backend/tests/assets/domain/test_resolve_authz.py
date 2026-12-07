from domain.resolve_authz import authorize_resolution


class _Ctx:
    tenant_id = "t1"
    user_id = "u1"
    is_admin = False


def test_v1_seam_is_permissive_but_invocable():
    rep = {"representation_id": "rep-1", "purposes": ["master"], "sensitivity": "restricted"}
    assert authorize_resolution(_Ctx(), rep, action="asset:resolve") is True
