"""source-media-info's declared output_schema holds against what it really emits.

This is a Node.js node whose handler needs real S3 range reads and the MediaInfo
WASM build, so its JS suite tests the pieces rather than a whole run. The contract is
checked here against a RECORDED output instead: ``recorded_output.json`` is the
``output.json`` data of a real the test-deployment run on an MP4 (account ids and the source bucket
name replaced), reshaped to the current output (``video`` one object, the entry fields,
``components_probed``); ``handler.test.mjs`` checks the shaping itself against recorded
MediaInfo output. Both directions, like every other node's check.

Every run emits ``partial_object``; the recording is of a COMPLETE object
(``partial_object: false``), which carries no ``technical.upload_id`` /
``technical.available_bytes``: those exist only on a probe of an upload still in progress.
"""

import json
from pathlib import Path

from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest

HERE = Path(__file__).resolve().parent
MANIFEST = load_manifest(HERE.parent / "node-manifest.json")


def test_the_declaration_matches_a_real_run():
    data = json.loads((HERE / "recorded_output.json").read_text(encoding="utf-8"))
    assert_output_matches_manifest(
        data,
        MANIFEST,
        label="dev1 mp4 run",
        absent_ok=["technical.upload_id", "technical.available_bytes"],
    )
