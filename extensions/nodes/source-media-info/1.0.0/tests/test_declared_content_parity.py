"""The node's TypeScript declared-content table equals the shared layer's.

``channels_detail[].content`` must read a declared label the same way whether it comes
from a probed file (this node) or a live rendition (``shared_utilities.tams.renditions``),
so the TypeScript copy in ``handler.ts`` is pinned to
``shared_utilities.media.declared_content.DECLARED_CONTENT``.
"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[4] / "layers" / "shared-utilities" / "python"))

from shared_utilities.media.declared_content import DECLARED_CONTENT  # noqa: E402

_TABLE = re.compile(r"export const DECLARED_CONTENT: Record<string, string> = \{(.*?)\};", re.S)
_ENTRY = re.compile(r'^\s*"?([a-z ]+?)"?\s*:\s*"([a-z]+)",\s*$', re.M)


def test_the_typescript_table_matches_the_shared_one():
    source = (HERE.parent / "src" / "handler.ts").read_text(encoding="utf-8")
    block = _TABLE.search(source)
    assert block, "DECLARED_CONTENT not found in handler.ts"
    table = dict(_ENTRY.findall(block.group(1)))
    assert table == dict(DECLARED_CONTENT)
