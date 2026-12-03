"""Record golden/v167_feed.json from the dls_presence 1.6.7 code at commit 7acf086 (RT-12).

Run from the repo root or tools/dls-brain:
    python tools/dls-brain/tests/judge_rt/record_golden.py

Reads the old file with `git show` (read only), loads it as a module with the
DLS2/people/Life360 environment cleared, runs old_feed_script against it and
writes the normalised trace. Re-run only if old_feed_script.py changes.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
COMMIT = "7acf086"
OLD = "tools/dls-presence/dls_presence.py"
CLEAR = ("PEOPLE", "LIFE360_TOKEN", "EVENT_LOG", "ROBOT_URL", "ARRIVAL_TOKEN", "DLS2_ENABLE")


def main() -> None:
    sys.path.insert(0, str(HERE))
    import old_feed_script as S

    for k in CLEAR:
        os.environ.pop(k, None)
    repo = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=HERE, capture_output=True, text=True,
                          check=True).stdout.strip()
    src = subprocess.run(["git", "show", f"{COMMIT}:{OLD}"], cwd=repo, capture_output=True, text=True,
                         check=True, encoding="utf-8").stdout
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "dls_presence_v167.py"
        p.write_text(src, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("dls_presence_v167", p)
        dp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dp)
        assert dp.VERSION == "1.6.7", dp.VERSION
        out = {
            "source": f"{COMMIT}:{OLD} (VERSION {dp.VERSION})",
            "day": S.scripted_day(dp),
            "http_away": S.http_probe(dp, last_state=None),
            "http_home": S.http_probe(dp, last_state="HOME"),
        }
    dst = HERE / "golden" / "v167_feed.json"
    dst.parent.mkdir(exist_ok=True)
    dst.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {dst.name}: {len(out['day']['lines'])} lines, {len(out['day']['notes'])} notes")


if __name__ == "__main__":
    main()
