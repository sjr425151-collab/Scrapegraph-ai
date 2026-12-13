"""Run the rendered website inspector (``inspect_site.js``) from Python."""

import json
import os
import shutil
import subprocess
import tempfile

_JS = os.path.join(os.path.dirname(__file__), "inspect_site.js")


def available() -> bool:
    """True when node and Playwright can be used for rendered inspection."""
    if not shutil.which("node"):
        return False
    probe = subprocess.run(
        ["node", "-e", "require('playwright')"], capture_output=True, timeout=60
    )
    return probe.returncode == 0


def render_sites(items: list[dict], concurrency: int = 6) -> dict[str, dict]:
    """Render ``[{id, url, name, phone}]`` at desktop and mobile widths.

    Returns ``{id: record}`` (see inspect_site.js for the record format).
    Items whose inspection crashed are absent from the result, which callers
    must treat as "inspection failed", never as a negative finding.
    """
    if not items:
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = os.path.join(tmp, "in.json"), os.path.join(tmp, "out.jsonl")
        with open(src, "w") as f:
            json.dump(items, f)
        timeout = 120 + 60 * len(items) // max(1, concurrency)
        subprocess.run(
            ["node", _JS, src, dst, str(concurrency)],
            capture_output=True,
            timeout=timeout,
        )
        out = {}
        if os.path.exists(dst):
            with open(dst) as f:
                for line in f:
                    rec = json.loads(line)
                    out[rec["id"]] = rec
        return out
