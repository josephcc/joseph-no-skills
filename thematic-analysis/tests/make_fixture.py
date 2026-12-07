#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6"]
# ///
"""Build the small analysis folder the tests run on, anywhere you point it.

    uv run tests/make_fixture.py /tmp/somewhere
    uv run tests/make_fixture.py /tmp/somewhere --rich

writes /tmp/somewhere/p1, /tmp/somewhere/p2 (the two fixture interviews) and
/tmp/somewhere/analysis (a rostered analysis folder: three accepted codes, and one extract
per participant turn unless --bare). `--rich` adds four facet codes and twenty trimmed extracts
whose codes co-occur in exact ties, which is what it takes for an unordered set to show in the
output. It prints the analysis folder's path on stdout.

The pytest fixture `study` and the daemon's tests (app/test/*.itest.mjs, app/soak.mjs) both
start from here, so a test never touches a real study. Nothing in it is participant data.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ta  # noqa: E402

FIX = Path(__file__).parent / "fixtures"

ROSTER = [
    {"id": "INT", "role": "interviewer", "speakers": ["Joseph Chang"]},
    {"id": "P1", "role": "participant", "speakers": ["Alice Example"]},
    {"id": "P2", "role": "participant", "speakers": ["Bob Sample"]},
]
CODES = [
    {"id": "control", "name": "Sense of control over the agent", "status": "accepted",
     "definition": "Participant describes steering, fixing, or redirecting the agent's work.", "parent": None},
    {"id": "control.rerun", "name": "Rerunning or editing a step", "status": "accepted",
     "definition": "Specifically editing/rerunning a plan step.", "parent": "control"},
    {"id": "trust", "name": "Trust in generated summaries", "status": "accepted",
     "definition": "Whether and how the participant verifies AI summaries.", "parent": None},
]
TURN = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]\s+([^:]+):")
FACETS = ["facet-a", "facet-b", "facet-c", "facet-d"]
# (transcript, line, --from): twenty distinct trims of the seven participant turns. None takes the
# whole turn. Each trim starts at a phrase that occurs once in its turn, so no two are the same text.
RICH_TRIMS = [
    ("T-01", 9, None), ("T-01", 9, "Honestly the"), ("T-01", 9, "being able"), ("T-01", 9, "With the chat"),
    ("T-01", 13, None), ("T-01", 13, "The second time"), ("T-01", 13, "because it kept"),
    ("T-01", 15, None), ("T-01", 15, "grant writing"),
    ("T-01", 19, None), ("T-01", 19, "I never trust"), ("T-01", 19, "I always open"),
    ("T-02", 7, None), ("T-02", 7, "When it does"), ("T-02", 7, "instead of digging"),
    ("T-02", 9, None), ("T-02", 9, "for quick questions"), ("T-02", 9, "Making a plan"),
    ("T-02", 13, None), ("T-02", 13, "I only opened"),
]


def rich_jobs() -> list[dict]:
    """The rich fixture's extracts. The first twelve carry `control` and two facets in rotation,
    so each facet co-occurs with `control` exactly six times; the last eight carry `trust` and two
    facets, four times each. Every tie in `cooccur` is a tie on purpose."""
    jobs = []
    for i, (tid, line, frm) in enumerate(RICH_TRIMS):
        codes = (["control", FACETS[i % 4], FACETS[(i + 1) % 4]] if i < 12
                 else ["trust", FACETS[i % 4], FACETS[(i + 2) % 4]])
        job = {"transcript": tid, "lines": str(line), "codes": ",".join(codes)}
        if frm:
            job["from"] = frm
        jobs.append(job)
    return jobs


def build(dest: Path, extracts: bool = False, rich: bool = False) -> Path:
    """Create `dest/analysis` (and the two interviews beside it); return the analysis folder.
    `rich` replaces the one-extract-per-turn set, whose whole turns it would otherwise merge into."""
    if extracts and rich:
        raise ValueError("extracts and rich are two different fixtures; ask for one")
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest / "analysis"
    root.mkdir()
    for p in ("p1", "p2"):
        shutil.copytree(FIX / p, dest / p)
    rc = ta.main(["-d", str(root), "init", "--study", "fixture", "--transcripts",
                  str(dest / "p1/transcript.md"), str(dest / "p2/transcript.md")])
    assert rc == 0, "init failed"
    an = ta.Analysis(root)
    an.study["participants"] = [dict(p) for p in ROSTER]
    an.study["transcripts"][0]["participants"] = ["P1"]
    an.study["transcripts"][1]["participants"] = ["P2"]
    an.save_study()
    an.codebook["codes"] = [dict(c) for c in CODES]
    an.save_codebook()
    if extracts:
        participants = {"Alice Example", "Bob Sample"}
        cycle = ["control", "trust", "control.rerun"]
        k = 0
        for tid, folder in (("T-01", "p1"), ("T-02", "p2")):
            lines = (dest / folder / "transcript.md").read_text(encoding="utf-8").splitlines()
            for i, line in enumerate(lines, start=1):
                m = TURN.match(line)
                if not m or m.group(1).strip() not in participants:
                    continue
                rc = ta.main(["-d", str(root), "extract", tid, str(i), "--codes", cycle[k % len(cycle)]])
                assert rc == 0, f"extract {tid}:{i} failed"
                k += 1
    if rich:
        an = ta.Analysis(root)
        for f in FACETS:
            an.codebook["codes"].append({"id": f, "name": f.replace("-", " ").capitalize(), "status": "candidate",
                                         "definition": f"Fixture facet {f[-1]}.", "parent": None})
        an.save_codebook()
        batch = root / ".rich-batch.jsonl"
        batch.write_text("".join(json.dumps(j) + "\n" for j in rich_jobs()), encoding="utf-8")
        try:
            rc = ta.main(["-d", str(root), "extract", "--batch", str(batch)])
        finally:
            batch.unlink()
        assert rc == 0, "rich extracts failed"
    return root


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    # ta.py talks as it works; only the folder's path belongs on stdout here.
    with contextlib.redirect_stdout(io.StringIO()):
        root = build(Path(args[0]), extracts="--bare" not in argv and "--rich" not in argv, rich="--rich" in argv)
    print(root.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
