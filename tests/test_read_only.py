"""kb never writes to storage. Enforced on the source, not promised in a doc.

Every HTTP call a connector makes is listed here by verb. A write verb
anywhere in `connectors/` fails the build.
"""

from __future__ import annotations

import pathlib
import re

CONNECTORS = pathlib.Path(__file__).resolve().parents[1] / "src" / "kb" / "connectors"

WRITE_VERBS = {"PUT", "POST", "DELETE", "PATCH", "MOVE", "COPY", "MKCOL", "PROPPATCH", "LOCK"}

# client.request("VERB", …) and client.put(…)/client.delete(…) style calls.
EXPLICIT = re.compile(r"""\.request\(\s*["']([A-Za-z]+)["']""")
SHORTHAND = re.compile(r"""\.(put|post|delete|patch)\(""")


def test_connectors_issue_no_write_verbs():
    offences: list[str] = []
    for path in sorted(CONNECTORS.rglob("*.py")):
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            for verb in EXPLICIT.findall(line):
                if verb.upper() in WRITE_VERBS:
                    offences.append(f"{path.name}:{lineno} {verb}")
            for verb in SHORTHAND.findall(line):
                offences.append(f"{path.name}:{lineno} .{verb}(")
    assert not offences, "kb is read-only toward storage:\n" + "\n".join(offences)
