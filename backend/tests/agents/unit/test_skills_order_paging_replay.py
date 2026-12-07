"""Skill ordering, paging and replay on the Fabric registry.

* The list is in a stable order (by name, then id), not DynamoDB key order,
  which changes with the random ids of each install.
* Every page of the partition is read: a partition past one Query page still
  lists every skill.
* A retried create with the same Idempotency-Key returns the first skill and
  registers no second copy.
"""

from __future__ import annotations

EDITOR = "skills:create,skills:edit,skills:delete,skills:read"


def _post(invoke, claims, body, key):
    return invoke(
        "POST", "/agents/skills", claims=claims, body=body, headers={"Idempotency-Key": key}
    )


def test_the_list_is_ordered_by_name(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    for i, name in enumerate(["zeta", "alpha", "mid"]):
        assert (
            _post(invoke, editor, {"ownerScope": "tenant", "name": name}, f"key-0000000{i}")[
                "statusCode"
            ]
            == 201
        )
    listed = invoke("GET", "/agents/skills", claims=editor)
    names = [s["name"] for s in listed["body"]["data"]["items"] if s["ownerScope"] == "tenant"]
    assert names == ["alpha", "mid", "zeta"]


def test_every_page_of_the_partition_is_read(invoke, agents_backend, claims, monkeypatch):
    """Forces one item per Query page; all three skills still list."""
    from infra import fabric_repositories as fr

    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    for i in range(3):
        _post(invoke, editor, {"ownerScope": "tenant", "name": f"s{i}"}, f"key-1000000{i}")
    real = fr.SkillRegistryRepository._query_sk_prefix

    def one_per_page(self, pk, sk_prefix):
        original = self.table.query

        def query(**kw):
            return original(**{**kw, "Limit": 1})

        monkeypatch.setattr(self.table, "query", query, raising=False)
        try:
            return real(self, pk, sk_prefix)
        finally:
            monkeypatch.setattr(self.table, "query", original, raising=False)

    monkeypatch.setattr(fr.SkillRegistryRepository, "_query_sk_prefix", one_per_page)
    listed = invoke("GET", "/agents/skills", claims=editor)
    tenant = [s for s in listed["body"]["data"]["items"] if s["ownerScope"] == "tenant"]
    assert sorted(s["name"] for s in tenant) == ["s0", "s1", "s2"]


def test_a_retried_create_returns_the_first_skill(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    body = {"ownerScope": "tenant", "name": "once"}
    first = _post(invoke, editor, body, "key-20000001")
    again = _post(invoke, editor, body, "key-20000001")
    assert first["statusCode"] == 201
    assert again["body"]["data"]["id"] == first["body"]["data"]["id"]
    listed = invoke("GET", "/agents/skills", claims=editor)
    assert [s["name"] for s in listed["body"]["data"]["items"]].count("once") == 1
