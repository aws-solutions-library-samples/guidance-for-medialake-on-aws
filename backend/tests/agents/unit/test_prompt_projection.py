"""The PromptTemplateRef projection and the copy at publish (tests first).

SkillRegistry keeps one PromptTemplateRef per published prompt version,
fed by four prompts events, deduplicated on event_id. A version is selectable
while it is published, not deprecated, and its prompt is not archived.

Publishing an agent or skill version that references prompt versions
copies each one's content in with its digest. The reference must be
selectable, and the content read from the prompts domain must carry the
digest the projection recorded; otherwise the publish is 422. A copy the
caller sends is ignored, because only the service may make it.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))
_UNIT = Path(__file__).resolve().parent
if str(_UNIT) not in sys.path:
    sys.path.insert(0, str(_UNIT))

from domain import models as m  # noqa: E402
from domain import prompt_projection as pp  # noqa: E402
from test_agents_registry import _repo_with_refs, _version_input  # noqa: E402

DIGEST = "sha256:" + "a" * 64


class Projection:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, int], m.PromptTemplateRef] = {}
        self.seen: set[str] = set()

    def get(self, tenant_id, prompt_id, version):
        return self.rows.get((tenant_id, prompt_id, version))

    def put(self, ref):
        self.rows[(ref.tenant_id, ref.prompt_id, ref.version)] = ref

    def for_prompt(self, tenant_id, prompt_id):
        return [r for (t, p, _), r in self.rows.items() if (t, p) == (tenant_id, prompt_id)]

    def first_time(self, event_id):
        if event_id in self.seen:
            return False
        self.seen.add(event_id)
        return True


def _event(detail_type, event_id, **detail):
    return {
        "detail-type": detail_type,
        "source": "media-lake.prompts",
        "detail": {"tenant_id": "t-1", "event_id": event_id, "prompt_id": "pr-1", **detail},
    }


def _published(event_id="e1", version=1, digest=DIGEST, at="2026-10-30T00:00:00Z"):
    return _event(
        "PromptVersionPublished",
        event_id,
        version=version,
        name="Clip summary",
        content_digest=digest,
        category="chat",
        published_by="u",
        timestamp=at,
    )


def test_prompt_template_ref():
    proj = Projection()
    assert pp.apply_event(proj, _published()) is True
    ref = proj.get("t-1", "pr-1", 1)
    assert (ref.name, ref.content_digest, ref.status, ref.category) == (
        "Clip summary",
        DIGEST,
        "selectable",
        "chat",
    )
    # A repeat of the same event changes nothing (at-least-once delivery).
    assert pp.apply_event(proj, _published()) is False

    pp.apply_event(proj, _published("e2", version=2, digest="sha256:" + "b" * 64))
    pp.apply_event(proj, _event("PromptVersionDeprecated", "e3", version=1))
    assert proj.get("t-1", "pr-1", 1).status == "deprecated"
    assert proj.get("t-1", "pr-1", 2).status == "selectable"

    pp.apply_event(proj, _event("PromptArchived", "e4"))
    assert {r.status for r in proj.for_prompt("t-1", "pr-1")} == {"archived"}
    pp.apply_event(proj, _event("PromptRestored", "e5"))
    # Restore brings back what archive hid; a deprecated version stays deprecated.
    assert (proj.get("t-1", "pr-1", 1).status, proj.get("t-1", "pr-1", 2).status) == (
        "deprecated",
        "selectable",
    )


def test_unknown_and_foreign_events_are_ignored():
    proj = Projection()
    assert pp.apply_event(proj, _event("PromptAliasUpdated", "e9")) is False
    other = _published("e10")
    other["source"] = "media-lake.other"
    assert pp.apply_event(proj, other) is False
    # A detail without a tenant is dropped, never written to a shared partition.
    bad = _published("e11")
    del bad["detail"]["tenant_id"]
    assert pp.apply_event(proj, bad) is False
    assert proj.rows == {}


class Prompts:
    """The prompts domain's version read (GET /prompts/{id}/versions/{v})."""

    def __init__(self, digest=DIGEST):
        self.digest = digest
        self.calls = []

    def read_version(self, *, tenant_id, prompt_id, version):
        self.calls.append((tenant_id, prompt_id, version))
        return {
            "segments": [{"role": "system", "templateBody": "Summarise."}],
            "contentDigest": self.digest,
        }


def _resolver(proj, prompts):
    return pp.PromptResolver(projection=proj, prompts=prompts, tenant_id="t-1")


def test_copy_at_publish_BR4_4():
    proj, prompts = Projection(), Prompts()
    pp.apply_event(proj, _published())
    snapshots = _resolver(proj, prompts).snapshots([{"prompt_id": "pr-1", "version": 1}])
    assert snapshots == [
        {
            "prompt_id": "pr-1",
            "version": 1,
            "name": "Clip summary",
            "content_digest": DIGEST,
            "content": {"segments": [{"role": "system", "templateBody": "Summarise."}]},
        }
    ]
    assert prompts.calls == [("t-1", "pr-1", 1)]


def test_digest_check():
    proj = Projection()
    pp.apply_event(proj, _published())
    with pytest.raises(pp.PromptRefRefused) as exc:
        _resolver(proj, Prompts(digest="sha256:" + "f" * 64)).snapshots(
            [{"prompt_id": "pr-1", "version": 1}]
        )
    assert exc.value.http_status == 422


@pytest.mark.parametrize(
    "event", [("PromptVersionDeprecated", {"version": 1}), ("PromptArchived", {})]
)
def test_only_selectable_versions_are_referenced(event):
    proj = Projection()
    pp.apply_event(proj, _published())
    pp.apply_event(proj, _event(event[0], "e2", **event[1]))
    with pytest.raises(pp.PromptRefRefused):
        _resolver(proj, Prompts()).snapshots([{"prompt_id": "pr-1", "version": 1}])
    with pytest.raises(pp.PromptRefRefused):  # never published
        _resolver(proj, Prompts()).snapshots([{"prompt_id": "pr-9", "version": 1}])


def test_agent_publish_copies_and_ignores_a_sent_copy():
    from domain import agents_registry as ar

    repo = _repo_with_refs()
    repo.put_agent(
        m.FabricAgent(
            agent_id="agent-1",
            owner_scope=m.AgentOwnerScope.TENANT,
            owner_tenant_id="t-1",
            display_name="A",
        )
    )
    proj, prompts = Projection(), Prompts()
    pp.apply_event(proj, _published())
    svc = ar.AgentRegistryService(
        repo,
        clock=lambda: "2026-10-30T00:00:00Z",
        deployment_region="us-east-1",
        prompts=_resolver(proj, prompts),
    )
    body = _version_input(
        prompt_refs=[{"prompt_id": "pr-1", "version": 1}],
        prompt_snapshots=[{"prompt_id": "pr-1", "version": 1, "content": {"segments": "injected"}}],
    )
    version = svc.publish_version("agent-1", body, published_by="u", permissions={"agents:manage"})
    assert version.prompt_snapshots[0]["content"] == {
        "segments": [{"role": "system", "templateBody": "Summarise."}]
    }
    # No prompt refs, no copy and no read.
    plain = svc.publish_version(
        "agent-1",
        _version_input(prompt_snapshots=[{"x": 1}]),
        published_by="u",
        permissions={"agents:manage"},
    )
    assert plain.prompt_snapshots == [] and len(prompts.calls) == 1
