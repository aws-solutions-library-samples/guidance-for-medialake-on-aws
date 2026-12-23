"""The runtime names its run on gateway requests.

The interceptor forwards X-ML-Run-Id to the medialake-api target, where
POST /agents/delegations binds it as the parent run. It rides on the transport,
never as a tool argument, so the model cannot set it.
"""

from __future__ import annotations

import tools


def test_both_transport_signatures_carry_the_run_id():
    seen = []

    def legacy(url, headers=None):
        seen.append(headers)
        return "t"

    tools._open_streamable_http(legacy, "https://gw", "jwt", run_id="run_abc12345")
    assert seen[0] == {"Authorization": "Bearer jwt", "X-ML-Run-Id": "run_abc12345"}

    seen.clear()
    tools._open_streamable_http(legacy, "https://gw", "jwt")
    assert seen[0] == {"Authorization": "Bearer jwt"}
