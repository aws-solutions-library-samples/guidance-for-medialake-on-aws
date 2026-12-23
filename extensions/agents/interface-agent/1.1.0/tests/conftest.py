"""Test harness for the interface-agent container.

Adds the container's ``src/`` to ``sys.path`` (so ``import server`` resolves)
and installs lightweight stubs for the heavy runtime-only dependencies
(``bedrock_agentcore``, ``strands``) that are present in the deployed image but
not in the unit-test environment. The summarizer under test touches none of
these — the stubs exist only so ``import server`` succeeds at collection time.
"""

from __future__ import annotations

import os
import sys
import types

_VERSION_ROOT = os.path.dirname(os.path.dirname(__file__))
_SRC = os.path.join(_VERSION_ROOT, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


def _stub_module(name: str) -> types.ModuleType:
    module = types.ModuleType(name)
    sys.modules[name] = module
    return module


# --- bedrock_agentcore ------------------------------------------------------
if "bedrock_agentcore" not in sys.modules:
    bac = _stub_module("bedrock_agentcore")

    class _BedrockAgentCoreApp:  # noqa: D401 - test stub
        def entrypoint(self, fn):
            return fn

        def run(self):  # pragma: no cover - never invoked in tests
            raise RuntimeError("stub app cannot run")

    bac.BedrockAgentCoreApp = _BedrockAgentCoreApp

    memory = _stub_module("bedrock_agentcore.memory")
    integrations = _stub_module("bedrock_agentcore.memory.integrations")
    strands_int = _stub_module("bedrock_agentcore.memory.integrations.strands")

    config_mod = _stub_module("bedrock_agentcore.memory.integrations.strands.config")
    config_mod.AgentCoreMemoryConfig = type("AgentCoreMemoryConfig", (), {})

    session_mod = _stub_module("bedrock_agentcore.memory.integrations.strands.session_manager")
    session_mod.AgentCoreMemorySessionManager = type("AgentCoreMemorySessionManager", (), {})

    bac.memory = memory
    memory.integrations = integrations
    integrations.strands = strands_int

# --- strands ----------------------------------------------------------------
# Stubbed only where the real package is absent: the pinned run
# (make test-agent-runtime) imports the real one.
try:
    import strands as _real_strands  # noqa: F401
except ImportError:
    _real_strands = None
if "strands" not in sys.modules and _real_strands is None:
    strands = _stub_module("strands")
    strands.Agent = type("Agent", (), {})

    # Pass-through @tool decorator: production wraps the fn in a Strands tool
    # object; for unit tests we keep the callable and stash the original on
    # __wrapped__ so tests can invoke it directly.
    def _tool_decorator(fn):
        fn.__wrapped__ = fn
        return fn

    strands.tool = _tool_decorator

    # The skills plugin's two names (skills_runtime). The real behaviour is
    # checked against the pinned strands in test_skills_plugin_real.py.
    class _Skill:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class _AgentSkills:
        def __init__(self, skills, **kwargs):
            self.skills_list = list(skills)

    strands.Skill = _Skill
    strands.AgentSkills = _AgentSkills

    models = _stub_module("strands.models")
    bedrock = _stub_module("strands.models.bedrock")
    bedrock.BedrockModel = type("BedrockModel", (), {})

    class _CacheConfig:  # the fields server._cache_config sets
        def __init__(self, strategy="auto", **kwargs):
            self.strategy = strategy
            self.__dict__.update(kwargs)

    models.CacheConfig = _CacheConfig
    strands.models = models
    models.bedrock = bedrock

    # --- strands.hooks ------------------------------------------------------
    # usage_collector.register_hooks imports the three lifecycle event classes it
    # subscribes to. Only their IDENTITY matters to that method (they are the keys
    # a HookRegistry dispatches on), so a stub class per event is enough to assert
    # the subscription set — which is what the shipped bug needed and did not have:
    # the usage hook was never attached to the agent that actually ran.
    #
    # These names track strands.hooks. If the library renames one, the real import
    # in the container fails at runtime and this stub would keep the test green, so
    # the name-level contract is ALSO asserted out of harness by the pre-deploy
    # live turn — see tests/test_usage_collector.py's module docstring.
    hooks = _stub_module("strands.hooks")
    for _event_name in (
        "BeforeInvocationEvent",
        "AfterInvocationEvent",
        "AfterModelCallEvent",
        "AgentInitializedEvent",
        "BeforeToolCallEvent",
        "AfterToolCallEvent",
    ):
        setattr(hooks, _event_name, type(_event_name, (), {}))
    hooks.HookProvider = type("HookProvider", (), {})
    hooks.HookRegistry = type("HookRegistry", (), {})
    strands.hooks = hooks

# --- ag_ui / ag_ui_strands --------------------------------------------------
# server.py imports these at module scope (deliberately, so the container fails at
# boot rather than mid-turn if the dependency is missing). They are runtime-only, so
# they get the same lightweight stub treatment as strands.
#
# The stubs mean these tests cannot catch a real API break in the library — that is
# what the out-of-harness smoke test and the live turn are for. What they DO still
# protect is that `ag-ui-strands` stays declared in requirements.txt: see
# tests/test_declared_dependencies.py, which reads the file rather than the imports.
if "ag_ui" not in sys.modules:
    ag_ui = _stub_module("ag_ui")
    core = _stub_module("ag_ui.core")

    class _Event:
        """Minimal stand-in: accepts any kwargs and serializes them back."""

        def __init__(self, **kw):
            self.__dict__.update(kw)

        def model_dump(self, **_kw):
            return {k: v for k, v in self.__dict__.items() if v is not None}

        @classmethod
        def model_validate(cls, payload):
            return cls(**payload) if isinstance(payload, dict) else cls()

    core.CustomEvent = type("CustomEvent", (_Event,), {})
    core.RunErrorEvent = type("RunErrorEvent", (_Event,), {})
    core.RunAgentInput = type("RunAgentInput", (_Event,), {})
    core.EventType = type("EventType", (), {"CUSTOM": "CUSTOM", "RUN_ERROR": "RUN_ERROR"})
    ag_ui.core = core

if "ag_ui_strands" not in sys.modules:
    ag_ui_strands = _stub_module("ag_ui_strands")
    ag_ui_strands.StrandsAgent = type("StrandsAgent", (), {})
    ag_ui_strands.StrandsAgentConfig = type("StrandsAgentConfig", (), {})

    class _ToolBehavior:
        def __init__(self, **kw):
            self.interrupt_on_call = kw.get("interrupt_on_call", False)
            self.predict_state = kw.get("predict_state")
            self.custom_result_handler = kw.get("custom_result_handler")
            self.skip_messages_snapshot = kw.get("skip_messages_snapshot", False)

    class _PredictStateMapping:
        def __init__(self, **kw):
            self.state_key = kw.get("state_key")
            self.tool = kw.get("tool")
            self.tool_argument = kw.get("tool_argument")

    ag_ui_strands.ToolBehavior = _ToolBehavior
    ag_ui_strands.PredictStateMapping = _PredictStateMapping
