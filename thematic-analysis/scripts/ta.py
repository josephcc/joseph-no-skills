#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6"]
# ///
"""ta.py - bookkeeping and audit for a Braun & Clarke thematic analysis.

The analysis folder holds four data files (see references/data-model.md):

  study.yaml      roster of participants + transcripts, analytic stance
  codebook.yaml   codes (at most two levels), definitions, status, changelog
  extracts.jsonl  one coded data extract per line, verbatim, with a locator
  themes.yaml     candidate/accepted themes, the codes they gather, chosen quotes

Every quote that enters the analysis goes through `extract`, which copies the
text out of the transcript file itself, so a quote can never be typed from
memory. `verify` re-checks every stored extract against its transcript, and
`verify-quotes` checks the quotes in any markdown document (a review plan, a
paper draft) against the transcripts. Run with `uv run ta.py ...` (pyyaml is
declared above) or with a python3 that has pyyaml installed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit(
        "pyyaml is not installed. Run this script as `uv run ta.py ...` "
        "(its dependencies are declared in the header) or `pip install pyyaml`."
    )

TURN_RE = re.compile(r"^\[(\d{1,2}:\d{2}:\d{2})\]\s+(.+?):\s+(.*)$")
PLAIN_TURN_RE = re.compile(r"^([A-Z][\w .'\-()]{0,40}?):\s+(.*)$")
CODE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*(\.[a-z0-9][a-z0-9\-]*)?$")
EXTRACT_ID_RE = re.compile(r"^E-\d{4,}$")
PARTICIPANT_REF_RE = re.compile(r"\(?\b([A-Z]{1,3}\d{1,3})\b\)?")

CODE_STATUSES = {"candidate", "accepted", "merged", "retired"}
THEME_STATUSES = {"candidate", "accepted", "merged", "dropped"}
IN_PAPER = {"undecided", "headline", "secondary", "no"}
# What a researcher can ask the agent for from a theme's inspector (a `theme-request` op).
THEME_REQUEST_KINDS = {"codes", "claims", "both"}

EXTRACT_KINDS = {"said", "did", "intent"}
ROLES = {"participant", "interviewer", "researcher", "other", "unknown"}

STOPWORDS = {
    "a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "with",
    "as", "at", "by", "is", "are", "be", "that", "this", "it", "its", "vs",
    "versus", "about", "from", "their", "they", "user", "users", "participant",
    "participants", "system", "agent",
}


# ------------------------------------------------------------------- versions
# The codebook version is the count of *applications*: it moves when the codebook is applied to
# transcripts (`bump`, or the first `mark-coded` after edits), never on an edit. Edits between
# applications accumulate as `pending` and are stamped with the version they will become, so
# `stale` tells the truth in between. A separate `revision` ticks on every change, because the
# delta review ("new since you reviewed it") has to tell two edits in one editing session apart,
# and versions cannot.
def codebook_revision(an: "Analysis") -> int:
    return int(an.codebook.get("revision") or an.codebook.get("version") or 1)


def codebook_pending(an: "Analysis") -> list[dict]:
    return list(an.codebook.get("pending") or [])


def next_version(an: "Analysis") -> int:
    """The version the codebook will carry at its next application: the current one, or one
    more if anything has changed since."""
    return int(an.codebook.get("version", 1)) + (1 if an.codebook.get("pending") else 0)


def mark_application(an: "Analysis", change: str | None = None) -> int | None:
    """Mark that the codebook is being applied to the transcripts: the pending changes become
    one changelog entry and the version moves. Returns the new version, or None when nothing
    had changed (re-applying the same codebook is not a new version)."""
    pending = codebook_pending(an)
    if not pending:
        return None
    an.codebook["version"] = int(an.codebook.get("version", 1)) + 1
    body = "; ".join(str(p.get("change") or "") for p in pending if p.get("change"))
    an.codebook.setdefault("changelog", []).append({
        "version": an.codebook["version"], "date": today(),
        "change": (f"{change}: {body}" if change and body else (change or body or "codebook applied")),
        "applied": today(),
    })
    an.codebook["pending"] = []
    return an.codebook["version"]


# --------------------------------------------------------------------------- io
class Analysis:
    """The four data files of one analysis folder, loaded lazily and saved on demand."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.study_path = self.root / "study.yaml"
        self.codebook_path = self.root / "codebook.yaml"
        self.extracts_path = self.root / "extracts.jsonl"
        self.themes_path = self.root / "themes.yaml"
        self._study = None
        self._codebook = None
        self._extracts = None
        self._themes = None
        self._transcript_cache: dict[str, list[str]] = {}
        # `code()` is called hundreds of thousands of times per bundle (through `resolve_code`), so
        # it answers from an index of the code list. The index remembers which list object it was
        # built from and how long that list was, so a replaced or appended list is re-indexed.
        self._code_index: dict[str, dict] | None = None
        self._code_index_for: list | None = None
        self._code_index_len = -1

    # ---- loading
    @property
    def study(self) -> dict:
        if self._study is None:
            self._study = load_yaml(self.study_path) or {}
            self._study.setdefault("participants", [])
            self._study.setdefault("transcripts", [])
        return self._study

    @property
    def codebook(self) -> dict:
        if self._codebook is None:
            self._codebook = load_yaml(self.codebook_path) or {}
            self._codebook.setdefault("version", 1)
            self._codebook.setdefault("frozen", False)
            self._codebook.setdefault("codes", [])
            self._codebook.setdefault("changelog", [])
        return self._codebook

    @property
    def extracts(self) -> list[dict]:
        if self._extracts is None:
            self._extracts = []
            if self.extracts_path.exists():
                for n, line in enumerate(self.extracts_path.read_text(encoding="utf-8").splitlines(), 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        self._extracts.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        raise SystemExit(f"extracts.jsonl line {n}: invalid JSON ({exc})")
        return self._extracts

    @property
    def themes(self) -> dict:
        if self._themes is None:
            self._themes = load_yaml(self.themes_path) or {}
            self._themes.setdefault("themes", [])
        return self._themes

    def reload(self) -> None:
        """Drop every cached file, so state read before a lock was held is not written back."""
        self._study = None
        self._codebook = None
        self._extracts = None
        self._themes = None
        self._transcript_cache.clear()
        self.forget_code_index()

    # ---- saving
    def save_study(self):
        dump_yaml(self.study_path, self.study)

    def save_codebook(self):
        dump_yaml(self.codebook_path, self.codebook)

    def save_extracts(self):
        with self.extracts_path.open("w", encoding="utf-8") as fh:
            for ex in self.extracts:
                fh.write(json.dumps(ex, ensure_ascii=False, default=json_safe) + "\n")

    def save_themes(self):
        dump_yaml(self.themes_path, self.themes)

    # ---- lookups
    def participants(self, role: str | None = "participant") -> list[dict]:
        ps = self.study.get("participants", [])
        if role is None:
            return ps
        return [p for p in ps if p.get("role") == role]

    def participant(self, pid: str) -> dict | None:
        return next((p for p in self.study.get("participants", []) if p.get("id") == pid), None)

    def participant_for_speaker(self, speaker: str) -> dict | None:
        key = norm(speaker).lower()
        for p in self.study.get("participants", []):
            labels = [norm(str(s)).lower() for s in (p.get("speakers") or [])]
            if key in labels or key == norm(str(p.get("id", ""))).lower():
                return p
        return None

    def transcript(self, tid: str) -> dict | None:
        return next((t for t in self.study.get("transcripts", []) if t.get("id") == tid), None)

    def transcript_path(self, t: dict) -> Path:
        p = Path(t["path"])
        return p if p.is_absolute() else (self.root / p).resolve()

    def transcript_lines(self, t: dict) -> list[str]:
        tid = t["id"]
        if tid not in self._transcript_cache:
            path = self.transcript_path(t)
            if not path.exists():
                raise SystemExit(f"transcript {tid}: file not found at {path}")
            self._transcript_cache[tid] = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return self._transcript_cache[tid]

    def code(self, cid: str) -> dict | None:
        codes = self.codebook["codes"]
        if self._code_index is None or self._code_index_for is not codes or self._code_index_len != len(codes):
            self._index_codes(codes)
        try:
            c = self._code_index.get(cid)
        except TypeError:        # asked for a list or a mapping: only the scan can compare those
            c = None
        if c is not None and c.get("id") == cid:
            return c
        # A miss, or an entry whose id was changed in place (rename-code): answer as the linear scan
        # always did, and re-index if the scan found what the index did not.
        c = next((x for x in codes if x.get("id") == cid), None)
        if c is not None:
            self._index_codes(codes)
        return c

    def _index_codes(self, codes: list) -> None:
        index: dict[str, dict] = {}
        for c in codes:
            cid = c.get("id") if isinstance(c, dict) else None
            # a hand-edited id that is a list or a mapping cannot be a key; the scan still finds it
            if isinstance(cid, (str, int, float, bool)) and cid not in index:   # the first code with an id wins, as the scan's did
                index[cid] = c
        self._code_index, self._code_index_for, self._code_index_len = index, codes, len(codes)

    def forget_code_index(self) -> None:
        """Drop the index. Called where a code's id is changed in place, so that even a codebook
        holding one id twice answers exactly as the linear scan would."""
        self._code_index, self._code_index_for, self._code_index_len = None, None, -1

    def live_codes(self) -> list[dict]:
        return [c for c in self.codebook["codes"] if c.get("status") in ("candidate", "accepted")]

    def resolve_code(self, cid: str) -> str:
        """Follow merged_into chains so old ids still land on a live code."""
        seen = set()
        while True:
            c = self.code(cid)
            if c is None or c.get("status") != "merged" or not c.get("merged_into") or cid in seen:
                return cid
            seen.add(cid)
            cid = c["merged_into"]

    def theme(self, tid: str) -> dict | None:
        return next((t for t in self.themes["themes"] if t.get("id") == tid), None)

    def extract(self, eid: str) -> dict | None:
        return next((e for e in self.extracts if e.get("id") == eid), None)

    def next_extract_id(self) -> str:
        top = 0
        for e in self.extracts:
            m = re.match(r"^E-(\d+)$", str(e.get("id", "")))
            if m:
                top = max(top, int(m.group(1)))
        return f"E-{top + 1:04d}"


def load_yaml(path: Path):
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as fh:
        try:
            return yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise SystemExit(f"{path.name}: not valid YAML ({str(exc).splitlines()[0]}). Fix the file; nothing was changed.")


def dump_yaml(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True, width=100)


def today() -> str:
    return dt.date.today().isoformat()


def json_safe(o):
    """Serialise what YAML hands back but JSON does not know.

    An unquoted `date: 2026-09-01` in a hand-edited codebook loads as a `datetime.date`, and
    every payload the workbench reads is JSON — so without this, hand-editing the file the
    skill tells you to hand-edit takes the whole page down.
    """
    if isinstance(o, (dt.date, dt.datetime, dt.time)):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    return str(o)


# ------------------------------------------------------------------ text utils
def norm(s: str) -> str:
    """Whitespace-collapsed, straight-quoted text. Case is preserved."""
    s = (
        str(s)
        .replace("’", "'").replace("‘", "'")
        .replace("“", '"').replace("”", '"')
        .replace("…", "...").replace(" ", " ")
    )
    return re.sub(r"\s+", " ", s).strip()


def fold(s: str) -> str:
    return norm(s).lower()


def quote_segments(q: str) -> list[str]:
    """Split a presented quote into the verbatim runs it claims.

    Bracketed insertions (`[with Cocoa]`, `[...]`) and ellipses are editorial,
    so they split the quote; each remaining run of 3+ words must exist in a
    transcript for the quote to count as verbatim.
    """
    q = norm(q)
    parts = re.split(r"\[[^\]]*\]|\.\.\.", q)
    segs = []
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip(" ,;:.!?\"'-")
        if len(p.split()) >= 3:
            segs.append(p)
    return segs


def parse_turns(lines: list[str]) -> list[dict]:
    """Return one dict per speaker turn: line (1-indexed), timestamp, speaker, text.

    Prefers the watch-recording format `[HH:MM:SS] Speaker: text`; falls back to
    `Speaker: text` when a file has no timestamped turns at all. Continuation
    lines (no header) are appended to the preceding turn.
    """
    timestamped = any(TURN_RE.match(l) for l in lines)
    turns: list[dict] = []
    for n, raw in enumerate(lines, 1):
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        m = TURN_RE.match(line) if timestamped else None
        if m:
            turns.append({"line": n, "end_line": n, "timestamp": m.group(1), "speaker": m.group(2).strip(), "text": m.group(3)})
            continue
        if not timestamped:
            pm = PLAIN_TURN_RE.match(line)
            if pm:
                turns.append({"line": n, "end_line": n, "timestamp": None, "speaker": pm.group(1).strip(), "text": pm.group(2)})
                continue
        if turns and not line.startswith("#"):
            turns[-1]["text"] += " " + line.strip()
            turns[-1]["end_line"] = n
    return turns


def turn_at(turns: list[dict], line: int) -> dict | None:
    """The turn that contains a given 1-indexed line (header or continuation)."""
    best = None
    for t in turns:
        if t["line"] <= line:
            best = t
        else:
            break
    if best and line <= best["end_line"]:
        return best
    return best if best and best["line"] == line else None


def token_set(name: str) -> set[str]:
    toks = re.findall(r"[a-z0-9]+", name.lower())
    out = set()
    for t in toks:
        if t in STOPWORDS:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if len(t) > 4 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        out.add(t)
    return out


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)


# ---------------------------------------------------------------------- init
def cmd_init(an: Analysis, args) -> int:
    an.root.mkdir(parents=True, exist_ok=True)
    if an.study_path.exists() and not args.force:
        print(f"{an.study_path} already exists (use --force to overwrite the roster). Nothing done.")
        return 1
    transcripts = []
    participants: "OrderedDict[str, dict]" = OrderedDict()
    for i, p in enumerate(args.transcripts or [], 1):
        path = Path(p).resolve()
        if not path.exists():
            print(f"warning: {path} does not exist; recorded anyway")
            lines = []
        else:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        try:
            rel = str(path.relative_to(an.root.resolve()))
        except ValueError:
            try:
                rel = str(Path("..") / path.relative_to(an.root.resolve().parent))
            except ValueError:
                rel = str(path)
        tid = f"T-{i:02d}"
        speakers = OrderedDict()
        for t in parse_turns(lines):
            speakers[t["speaker"]] = speakers.get(t["speaker"], 0) + 1
        for spk in speakers:
            key = spk.lower()
            if key not in participants:
                participants[key] = {
                    "id": f"TODO-{re.sub(r'[^a-z0-9]+', '-', key).strip('-')}",
                    "role": "unknown",
                    "speakers": [spk],
                    "notes": "set id (P1, P2, ...) and role (participant | interviewer | researcher | other)",
                }
        transcripts.append({
            "id": tid,
            "path": rel,
            "participants": [],
            "kind": "interview",
            "speakers_seen": {k: v for k, v in speakers.items()},
            "coded_with_version": None,
        })
    study = {
        "study": args.study or an.root.resolve().parent.name,
        "approach": {
            "orientation": "hybrid",
            "level": "semantic",
            "epistemology": "realist",
            "prevalence_unit": "participant",
            "notes": "The skill's default stance for an HCI user study: the research questions and design "
                     "goals shape what is attended to, the codes come from the transcripts, and prevalence is "
                     "reported per participant as n/N. Replace this with wording the method section can reuse, "
                     "and change the fields above only if this study is really deductive, latent, or "
                     "constructionist.",
        },
        "research_questions": [{"id": "RQ1", "text": "TODO"}],
        "participants": list(participants.values()),
        "transcripts": transcripts,
    }
    an._study = study
    an.save_study()
    if not an.codebook_path.exists():
        an._codebook = {"version": 1, "frozen": False, "codes": [], "changelog": [{"version": 1, "date": today(), "change": "codebook created"}]}
        an.save_codebook()
    if not an.extracts_path.exists():
        an.extracts_path.write_text("", encoding="utf-8")
    if not an.themes_path.exists():
        an._themes = {"themes": []}
        an.save_themes()
    (an.root / "reviews").mkdir(exist_ok=True)
    (an.root / "reports").mkdir(exist_ok=True)
    memos = an.root / "memos.md"
    if not memos.exists():
        memos.write_text(
            "# Analytic memos\n\nDated notes written *during* analysis: hunches, why a code exists, tensions "
            "between accounts, alternative readings considered. Braun & Clarke: writing starts in phase 1.\n\n"
            f"## {today()}\n\n- analysis folder created\n",
            encoding="utf-8",
        )
    print(f"initialised {an.root}")
    print(f"  {len(transcripts)} transcript(s), {len(participants)} distinct speaker label(s)")
    print("  next: edit study.yaml -> give every speaker an id and a role, list each transcript's participants")
    return 0


# ------------------------------------------------------------------ validate
def validate(an: Analysis) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    # roster
    ids = [p.get("id") for p in an.study.get("participants", [])]
    for pid in ids:
        if ids.count(pid) > 1:
            errors.append(f"study.yaml: duplicate participant id {pid}")
    for p in an.study.get("participants", []):
        if p.get("role") not in ROLES or p.get("role") == "unknown":
            errors.append(f"study.yaml: participant {p.get('id')} has role {p.get('role')!r}; set participant | interviewer | researcher | other")
        if str(p.get("id", "")).startswith("TODO"):
            errors.append(f"study.yaml: participant id {p.get('id')} is still a placeholder")
    if not an.participants():
        errors.append("study.yaml: no participants with role 'participant'")

    # transcripts
    tids = [t.get("id") for t in an.study.get("transcripts", [])]
    for t in an.study.get("transcripts", []):
        if tids.count(t.get("id")) > 1:
            errors.append(f"study.yaml: duplicate transcript id {t.get('id')}")
        if not an.transcript_path(t).exists():
            errors.append(f"study.yaml: transcript {t.get('id')} path not found: {an.transcript_path(t)}")
        if not t.get("participants"):
            warnings.append(f"study.yaml: transcript {t.get('id')} lists no participants")
        for pid in t.get("participants") or []:
            if an.participant(pid) is None:
                errors.append(f"study.yaml: transcript {t.get('id')} names unknown participant {pid}")

    # codebook
    cids = [c.get("id") for c in an.codebook["codes"]]
    for c in an.codebook["codes"]:
        cid = c.get("id", "")
        if cids.count(cid) > 1:
            errors.append(f"codebook: duplicate code id {cid}")
        if not CODE_ID_RE.match(str(cid)):
            errors.append(f"codebook: code id {cid!r} must be kebab-case, optionally `parent.child`")
        if c.get("status") not in CODE_STATUSES:
            errors.append(f"codebook: code {cid} has status {c.get('status')!r}")
        parent = c.get("parent")
        if parent:
            pc = an.code(parent)
            if pc is None:
                errors.append(f"codebook: code {cid} names missing parent {parent}")
            elif pc.get("parent"):
                errors.append(f"codebook: code {cid} -> {parent} -> {pc.get('parent')}: codes may have at most two levels")
            if "." in cid and not cid.startswith(parent + "."):
                warnings.append(f"codebook: code {cid} has parent {parent} but its id does not start with `{parent}.`")
        elif "." in str(cid):
            errors.append(f"codebook: code {cid} looks like a child id but has no parent")
        if c.get("status") in ("candidate", "accepted"):
            if not (c.get("definition") or "").strip():
                errors.append(f"codebook: code {cid} has no definition")
        if c.get("status") == "merged" and not c.get("merged_into"):
            errors.append(f"codebook: code {cid} is merged but merged_into is empty")
        for eid in c.get("examples") or []:
            ex = an.extract(eid)
            if ex is None:
                errors.append(f"codebook: code {cid} example {eid} does not exist")
            elif cid not in [an.resolve_code(x) for x in ex.get("codes", [])]:
                warnings.append(f"codebook: code {cid} example {eid} is not coded with {cid}")

    # extracts
    eids = [e.get("id") for e in an.extracts]
    for e in an.extracts:
        eid = e.get("id")
        if eids.count(eid) > 1:
            errors.append(f"extracts: duplicate id {eid}")
        if not EXTRACT_ID_RE.match(str(eid)):
            errors.append(f"extracts: id {eid!r} must look like E-0001")
        if an.transcript(e.get("transcript", "")) is None:
            errors.append(f"extracts: {eid} names unknown transcript {e.get('transcript')}")
        p = an.participant(e.get("participant", ""))
        if p is None:
            errors.append(f"extracts: {eid} names unknown participant {e.get('participant')}")
        elif p.get("role") != "participant":
            warnings.append(f"extracts: {eid} is attributed to {p['id']} whose role is {p.get('role')} (coded non-participant speech?)")
        if e.get("kind") not in EXTRACT_KINDS:
            errors.append(f"extracts: {eid} kind {e.get('kind')!r} must be said | did | intent")
        if not e.get("codes"):
            warnings.append(f"extracts: {eid} carries no codes")
        for cid in e.get("codes") or []:
            c = an.code(cid)
            if c is None:
                errors.append(f"extracts: {eid} uses unknown code {cid}")
            elif c.get("status") == "merged":
                warnings.append(f"extracts: {eid} uses merged code {cid} (run `merge-code` again or `recode`)")
            elif c.get("status") == "retired":
                errors.append(f"extracts: {eid} uses retired code {cid}")
        if not (e.get("text") or "").strip():
            errors.append(f"extracts: {eid} has empty text")

    # themes
    thids = [t.get("id") for t in an.themes["themes"]]
    for th in an.themes["themes"]:
        tid = th.get("id")
        if thids.count(tid) > 1:
            errors.append(f"themes: duplicate id {tid}")
        if th.get("status") not in THEME_STATUSES:
            errors.append(f"themes: {tid} status {th.get('status')!r}")
        if th.get("in_paper", "undecided") not in IN_PAPER:
            errors.append(f"themes: {tid} in_paper {th.get('in_paper')!r} must be undecided | headline | secondary | no")
        parent = th.get("parent")
        if parent:
            pt = an.theme(parent)
            if pt is None:
                errors.append(f"themes: {tid} names missing parent {parent}")
            elif pt.get("parent"):
                errors.append(f"themes: {tid} -> {parent} -> {pt.get('parent')}: themes may have at most two levels")
        if th.get("status") in ("candidate", "accepted"):
            # A theme is created from the board with a name and nothing else; its essence is
            # phase-5 work. So a candidate without one is a reminder, and only an *accepted*
            # theme without one is an error — otherwise `+ theme` puts the analysis in an error
            # state that refuses to open the workbench until the researcher has written a sentence.
            if not (th.get("essence") or "").strip():
                (errors if th.get("status") == "accepted" else warnings).append(
                    f"themes: {tid} has no essence (the two-sentence scope statement)")
            if not th.get("codes") and not parent:
                warnings.append(f"themes: {tid} gathers no codes")
            ess = norm(th.get("essence") or "")
            if len(re.findall(r"[.!?](\s|$)", ess)) > 3:
                warnings.append(f"themes: {tid} essence runs past ~2 sentences; Braun & Clarke's test is that scope fits in a couple")
        theme_codes = set()
        for cid in th.get("codes") or []:
            c = an.code(cid)
            if c is None:
                errors.append(f"themes: {tid} gathers unknown code {cid}")
            else:
                # A theme that gathers a parent gathers its children too, so a quote coded
                # only to a child still belongs to the theme.
                theme_codes |= code_family(an, an.resolve_code(cid))
        for eid in (th.get("selected_extracts") or []) + (th.get("tensions") or []):
            ex = an.extract(eid)
            if ex is None:
                errors.append(f"themes: {tid} references missing extract {eid}")
            elif theme_codes and not (theme_codes & {an.resolve_code(x) for x in ex.get("codes", [])}):
                warnings.append(f"themes: {tid} selects {eid}, which carries none of the theme's codes")
        # The agent's claims are derived from the evidence, so they can go stale (the data moved
        # under them) and they must name the exception they survive. Both are facts about the
        # data, not readings of the sentence; nothing here judges the prose.
        claims = th.get("claims") or []
        if claims and th.get("status") in ("candidate", "accepted"):
            if not (th.get("tensions") or []):
                warnings.append(f"themes: {tid} has {len(claims)} claim(s) but no tensions; a claim should name the account that complicates it")
            for why in claims_stale(an, th):
                warnings.append(f"themes: {tid} claims — {why}")
            for i, cl in enumerate(claims, 1):
                for eid in sorted(set(re.findall(r"\bE-\d{4,}\b", str(cl.get("text") or "")))):
                    if an.extract(eid) is None:
                        warnings.append(f"themes: {tid} claim {i} cites {eid}, which does not exist")
                t_eid = cl.get("tension")
                if t_eid and an.extract(str(t_eid)) is None:
                    errors.append(f"themes: {tid} claim {i} names tension {t_eid}, which does not exist")
    # A code may sit in two themes (the researcher's call), but then its extracts count toward
    # both, and two themes that each claim P4 on the strength of the same sentence are less
    # independent than their n/N suggests. Say so wherever the numbers are.
    for cid, tids in codes_in_several_themes(an).items():
        warnings.append(f"themes: `{cid}` counts toward {shared_code_note(an, cid, tids)}; its extracts count toward each (coverage prints the overlap)")

    if an.codebook.get("frozen") and an.codebook.get("pending"):
        warnings.append(f"codebook: frozen, but carrying {len(an.codebook['pending'])} unapplied change(s); re-code and `bump --freeze`, or unfreeze")

    # the paper draft, when one is registered
    for p in registered_papers(an):
        if not p["exists"]:
            warnings.append(f"study.yaml: paper draft not found at {p['abs']}")
    if registered_papers(an) and not str(an.study.get("framing") or "").strip():
        warnings.append("study.yaml: a paper draft is registered but `framing` is empty; read the draft in full and write `paper --framing`")

    # spans the workbench (and `annotate`) cannot place on the transcript itself
    for e in an.extracts:
        t = an.transcript(e.get("transcript", ""))
        if t is None:
            continue
        try:
            lines = an.transcript_lines(t)
        except SystemExit:
            continue
        turns = parse_turns(lines)
        a, b = int(e.get("line_start") or 0), int(e.get("line_end") or 0)
        covered = [tr for tr in turns if tr["line"] <= b and tr["end_line"] >= a] if a and b else []
        if covered and locate_span(" ".join(tr["text"] for tr in covered), e.get("text", "")) is None:
            warnings.append(f"extracts: {e.get('id')} text cannot be located inside its turn at "
                            f"{e.get('transcript')}:{a}-{b}; re-trim it so the span can be highlighted")

    # the inbox is hand-editable too, so lint it here rather than only in `apply`
    for o in read_inbox(an):
        if o.get("status") == "malformed":
            errors.append(f"inbox: {o.get('id')} is not valid JSON ({o.get('error')})")
        elif o.get("status") in (None, "pending"):
            warnings += [f"inbox: {p}" for p in validate_op(an, o)]
    return errors, warnings


def cmd_validate(an: Analysis, args) -> int:
    errors, warnings = validate(an)
    if getattr(args, "json", False):
        print(json.dumps({"errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2, default=json_safe))
        return 1 if errors else 0
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"ERROR: {e}")
    print(f"validate: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


# -------------------------------------------------------------------- extract
def build_extract(an: Analysis, transcript_id: str, line_start: int, line_end: int, codes: list[str],
                  kind: str = "said", frm: str | None = None, to: str | None = None,
                  participant: str | None = None, context: str | None = None, note: str | None = None,
                  allow_non_participant: bool = False, offsets: tuple[int, int] | None = None) -> dict:
    t = an.transcript(transcript_id)
    if t is None:
        raise SystemExit(f"unknown transcript {transcript_id}")
    lines = an.transcript_lines(t)
    if not (1 <= line_start <= line_end <= len(lines)):
        raise SystemExit(f"{transcript_id}: line range {line_start}-{line_end} outside 1-{len(lines)}")
    turns = parse_turns(lines)
    covered = [tr for tr in turns if tr["line"] <= line_end and tr["end_line"] >= line_start]
    if not covered:
        raise SystemExit(f"{transcript_id}: no speaker turn covers lines {line_start}-{line_end}")
    speakers = {tr["speaker"] for tr in covered}
    if len(speakers) > 1:
        raise SystemExit(
            f"{transcript_id}: lines {line_start}-{line_end} span speakers {sorted(speakers)}; "
            "code one speaker's turn at a time so attribution stays exact"
        )
    speaker = covered[0]["speaker"]
    text = norm(" ".join(tr["text"] for tr in covered))
    if offsets is not None:
        # The workbench selects inside the normalised turn text it was given, so the
        # boundary arrives as offsets and the words are still cut from the transcript here.
        a, b = offsets
        if not (0 <= a < b <= len(text)):
            raise SystemExit(f"offsets {a}-{b} fall outside the turn ({len(text)} characters) at {transcript_id}:{line_start}-{line_end}")
        text = text[a:b].strip()
    elif frm or to:
        low = text.lower()
        i = low.find(fold(frm)) if frm else 0
        if i < 0:
            raise SystemExit(f"--from text not found in lines {line_start}-{line_end}: {frm!r}")
        if to:
            j = low.find(fold(to), i)
            if j < 0:
                raise SystemExit(f"--to text not found after --from in lines {line_start}-{line_end}: {to!r}")
            text = text[i: j + len(to)]
        else:
            text = text[i:]
        text = text.strip()
    p = an.participant(participant) if participant else an.participant_for_speaker(speaker)
    if p is None:
        raise SystemExit(
            f"speaker {speaker!r} is not in the roster (study.yaml participants[].speakers); "
            "add the label, or pass --participant to name the id explicitly"
        )
    if p.get("role") != "participant" and not allow_non_participant:
        raise SystemExit(
            f"speaker {speaker!r} is {p['id']} with role {p.get('role')}; interviewer/researcher speech is "
            "context, not data. Pass --allow-non-participant only if you really mean to code it."
        )
    resolved = []
    for cid in codes:
        c = an.code(cid)
        if c is None:
            raise SystemExit(f"unknown code {cid}; add it to codebook.yaml first (status: candidate)")
        if c.get("status") == "retired":
            raise SystemExit(f"code {cid} is retired")
        resolved.append(an.resolve_code(cid))
    if kind not in EXTRACT_KINDS:
        raise SystemExit("kind must be said | did | intent")
    ex = {
        "id": an.next_extract_id(),
        "transcript": transcript_id,
        "participant": p["id"],
        "speaker": speaker,
        "timestamp": covered[0]["timestamp"],
        "line_start": line_start,
        "line_end": line_end,
        "text": text,
        "codes": resolved,
        "kind": kind,
        "context": context,
        "note": note,
        "codebook_version": an.codebook.get("version", 1),
        "added": today(),
    }
    return ex


def parse_lines_arg(s: str) -> tuple[int, int]:
    m = re.match(r"^(\d+)(?:-(\d+))?$", s.strip())
    if not m:
        raise SystemExit(f"lines must look like 42 or 42-44, got {s!r}")
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) else a
    return a, b


def cmd_extract(an: Analysis, args) -> int:
    jobs = []
    if args.batch:
        for n, line in enumerate(Path(args.batch).read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                jobs.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{args.batch} line {n}: {exc}")
    else:
        if not (args.transcript and args.lines and args.codes):
            raise SystemExit("extract needs TRANSCRIPT LINES --codes a,b  (or --batch file.jsonl)")
        jobs.append({
            "transcript": args.transcript, "lines": args.lines, "codes": args.codes, "kind": args.kind,
            "from": args.frm, "to": args.to, "participant": args.participant, "context": args.context,
            "note": args.note, "allow_non_participant": args.allow_non_participant,
        })
    added = []
    for job in jobs:
        codes = job["codes"]
        if isinstance(codes, str):
            codes = [c.strip() for c in codes.split(",") if c.strip()]
        a, b = parse_lines_arg(str(job["lines"]))
        ex = build_extract(
            an, job["transcript"], a, b, codes, kind=job.get("kind") or "said", frm=job.get("from"),
            to=job.get("to"), participant=job.get("participant"), context=job.get("context"),
            note=job.get("note"), allow_non_participant=bool(job.get("allow_non_participant")),
        )
        # duplicate guard: same participant, same text already stored
        dup = next((e for e in an.extracts if e["participant"] == ex["participant"] and fold(e["text"]) == fold(ex["text"])), None)
        if dup:
            merged = sorted(set(dup["codes"]) | set(ex["codes"]))
            if merged != sorted(dup["codes"]):
                dup["codes"] = merged
                print(f"{dup['id']}: same extract already stored; added codes -> {', '.join(merged)}")
            else:
                print(f"{dup['id']}: identical extract already stored; nothing added")
            continue
        an.extracts.append(ex)
        added.append(ex)
        print(f"{ex['id']}  {ex['participant']}  [{ex['timestamp'] or '-'}]  {', '.join(ex['codes'])}  ({ex['kind']})")
        print(f"    {ex['text'][:160]}{'...' if len(ex['text']) > 160 else ''}")
    an.save_extracts()
    print(f"extract: {len(added)} added; {len(an.extracts)} total")
    return 0


def stage_instead_of_editing(an: Analysis, ex: dict, op: dict) -> bool:
    """A reviewed extract is the researcher's verified word, and the agent's own hand does not
    change it. When the CLI would edit one, the change is staged as a `by: agent` proposal for
    the researcher to accept or reject in the workbench instead. `--force` is the override,
    for when the researcher asked for the edit in so many words; it drops the stamp so the
    change comes back as new in their next pass rather than wearing their verification."""
    if not ex.get("reviewed"):
        return False
    staged = append_inbox(an, {
        "op": op["op"], "target": ex["id"], "args": op.get("args") or {},
        "note": op.get("note") or f"{ex['id']} is stamped reviewed; staged instead of edited",
        "by": "agent", "view": (OP_SPECS.get(str(op["op"])) or {}).get("view", "transcript"), "status": "pending"})
    print(f"{ex['id']} is stamped reviewed by the researcher; staged {staged['id']} ({op_one_line(an, staged)}) "
          f"instead of editing it. --force edits directly and drops the stamp.")
    return True


def cmd_recode(an: Analysis, args) -> int:
    ex = an.extract(args.extract_id)
    if ex is None:
        raise SystemExit(f"no extract {args.extract_id}")
    if ex.get("reviewed") and not getattr(args, "force", False):
        def lst(v):
            return [c.strip() for c in v.split(",") if c.strip()]
        ops = []
        rec = {k: lst(v) for k, v in (("set", args.set), ("add", args.add), ("remove", args.remove)) if v}
        if rec:
            ops.append({"op": "recode", "args": rec})
        if args.kind:
            ops.append({"op": "set-kind", "args": {"kind": args.kind}})
        if args.note is not None:
            ops.append({"op": "set-note", "args": {"note": args.note}})
        if args.highlight is not None:
            clear = args.highlight.strip().lower() in ("", "no", "none", "false", "off")
            ops.append({"op": "highlight", "args": {} if clear else {"reason": args.highlight}})
        for op in ops:
            stage_instead_of_editing(an, ex, op)
        return 0
    codes = set(ex.get("codes", []))
    def check(cs):
        for c in cs:
            if an.code(c) is None:
                raise SystemExit(f"unknown code {c}")
        return [an.resolve_code(c) for c in cs]
    if args.set:
        codes = set(check([c.strip() for c in args.set.split(",") if c.strip()]))
    if args.add:
        codes |= set(check([c.strip() for c in args.add.split(",") if c.strip()]))
    if args.remove:
        codes -= set(c.strip() for c in args.remove.split(","))
    ex["codes"] = sorted(codes)
    if args.kind:
        if args.kind not in EXTRACT_KINDS:
            raise SystemExit("kind must be said | did | intent")
        ex["kind"] = args.kind
    if args.note is not None:
        ex["note"] = args.note
    if args.highlight is not None:
        if args.highlight.strip().lower() in ("", "no", "none", "false", "off"):
            ex.pop("highlight", None)
        else:
            ex["highlight"] = args.highlight
    if ex.pop("reviewed", None) is not None:
        ex["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    an.save_extracts()
    hl = f"  highlight: {ex['highlight']}" if ex.get("highlight") else ""
    print(f"{ex['id']}: codes -> {', '.join(ex['codes']) or '(none)'}  kind={ex['kind']}{hl}")
    return 0


def cmd_drop(an: Analysis, args) -> int:
    ids = list(args.extract_ids)
    if not getattr(args, "force", False):
        kept = []
        for eid in ids:
            ex = an.extract(eid)
            if ex is not None and stage_instead_of_editing(an, ex, {"op": "drop", "args": {}}):
                continue
            kept.append(eid)
        ids = kept
        if not ids:
            return 0
    before = len(an.extracts)
    an._extracts = [e for e in an.extracts if e.get("id") not in set(ids)]
    gone = before - len(an.extracts)
    an.save_extracts()
    for th in an.themes["themes"]:
        for key in ("selected_extracts", "tensions"):
            if th.get(key):
                th[key] = [x for x in th[key] if x not in set(ids)]
    an.save_themes()
    for c in an.codebook["codes"]:
        if c.get("examples"):
            c["examples"] = [x for x in c["examples"] if x not in set(ids)]
    an.save_codebook()
    print(f"drop: removed {gone} extract(s). Note why in memos.md.")
    return 0


# --------------------------------------------------------------------- verify
def verify(an: Analysis) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    for e in an.extracts:
        eid = e.get("id")
        t = an.transcript(e.get("transcript", ""))
        if t is None:
            errors.append(f"{eid}: unknown transcript {e.get('transcript')}")
            continue
        try:
            lines = an.transcript_lines(t)
        except SystemExit as exc:
            errors.append(f"{eid}: {exc}")
            continue
        target = fold(e.get("text", ""))
        if not target:
            errors.append(f"{eid}: empty text")
            continue
        a, b = int(e.get("line_start", 0) or 0), int(e.get("line_end", 0) or 0)
        turns = parse_turns(lines)
        covered = [tr for tr in turns if tr["line"] <= b and tr["end_line"] >= a] if a and b else []
        in_range = " ".join(fold(tr["text"]) for tr in covered)
        whole = fold(" ".join(l for l in lines))
        if target in in_range:
            pass
        elif target in whole:
            # locate for the message
            where = next((tr["line"] for tr in turns if target in fold(tr["text"])), "?")
            errors.append(f"{eid}: text is verbatim in {t['id']} but NOT at lines {a}-{b} (found at line {where}); fix the locator")
        else:
            errors.append(f"{eid}: text NOT found verbatim in {t['id']} lines {a}-{b} or anywhere in the file: {e.get('text','')[:90]!r}")
            continue
        # speaker/participant check
        if covered:
            spk = covered[0]["speaker"]
            p = an.participant_for_speaker(spk)
            if p is None:
                warnings.append(f"{eid}: speaker {spk!r} at line {covered[0]['line']} is not in the roster")
            elif p["id"] != e.get("participant"):
                errors.append(f"{eid}: attributed to {e.get('participant')} but the turn at line {covered[0]['line']} is {spk!r} = {p['id']}")
            elif p.get("role") != "participant":
                warnings.append(f"{eid}: {p['id']} has role {p.get('role')}; is this participant data?")
            if e.get("timestamp") and covered[0].get("timestamp") and e["timestamp"] != covered[0]["timestamp"]:
                warnings.append(f"{eid}: stored timestamp {e['timestamp']} differs from the turn's {covered[0]['timestamp']}")
    return errors, warnings


def cmd_verify(an: Analysis, args) -> int:
    errors, warnings = verify(an)
    if getattr(args, "json", False):
        print(json.dumps({"checked": len(an.extracts), "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2, default=json_safe))
        return 1 if errors else 0
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"ERROR: {e}")
    print(f"verify: {len(an.extracts)} extract(s) checked, {len(errors)} not verbatim/misattributed, {len(warnings)} warning(s)")
    return 1 if errors else 0


# ------------------------------------------------------------- verify-quotes
def find_quotes_in_markdown(md: str) -> list[dict]:
    """Quotes a document presents: blockquotes and inline "..." runs of 5+ words, with any nearby (P3) attribution."""
    out = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        if lines[i].lstrip().startswith(">"):
            # one blockquote run may stack several quotes; a line opening with **E-0042** starts a new one
            groups: list[tuple[int, list[str]]] = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                body = lines[i].lstrip()[1:].strip()
                if not groups or re.match(r"^\*\*E-\d+\*\*", body) or not body:
                    if body:
                        groups.append((i + 1, [body]))
                else:
                    groups[-1][1].append(body)
                i += 1
            for start, buf in groups:
                text = " ".join(buf)
                attr = None
                pm = re.match(r"^\*\*(E-\d+)\*\*\s+([A-Z]{1,3}\d{1,3})\b(?:\s*\[[^\]]*\])*\s*(?:[*_]\([^)]*\)[*_])?\s*:\s*", text)  # **E-0042** P7 [00:14:22] [did]:
                if pm:
                    attr = pm.group(2)
                    text = text[pm.end():]
                text = re.sub(r"^\*\*\[?\d{2}:\d{2}:\d{2}\]?[^*]*\*\*\s*", "", text)  # **[00:07:17] Dana:** prefix
                m = re.search(r"[-–—]\s*(?:Participant\s+)?([A-Z]{1,3}\d{1,3})\s*$|\(([A-Z]{1,3}\d{1,3})\)\s*$", text)
                if m:
                    attr = m.group(1) or m.group(2)
                    text = text[: m.start()].strip()
                text = strip_presentation(text)
                if len(text.split()) >= 5:
                    out.append({"line": start, "text": text, "attributed": attr, "form": "block"})
            continue
        scan = re.sub(r"<[^<>]*>", lambda m: " " * len(m.group(0)), lines[i])  # blank out tags so attribute quotes are not read as quotations
        for m in re.finditer(r"[\"“]([^\"“”]{20,}?)[\"”]", scan):
            q = strip_presentation(m.group(1))
            if len(q.split()) < 5:
                continue
            tail = lines[i][m.end(): m.end() + 40]
            head = lines[i][max(0, m.start() - 60): m.start()]
            attr = None
            am = re.search(r"\(([A-Z]{1,3}\d{1,3})\)", tail) or re.search(r"\b([A-Z]{1,3}\d{1,3})\b", tail)
            if am:
                attr = am.group(1)
            else:
                hm = list(re.finditer(r"\b([A-Z]{1,3}\d{1,3})\b", head))
                if hm:
                    attr = hm[-1].group(1)
            out.append({"line": i + 1, "text": q, "attributed": attr, "form": "inline"})
        i += 1
    return out


def strip_presentation(text: str) -> str:
    """Remove markers a review document adds around a quote: *(did)*, _(intent)_, trailing italics notes."""
    text = re.sub(r"[*_]\((said|did|intent)[^)]*\)[*_]:?", " ", text)
    text = re.sub(r"\s+\*\([^)]*\)\*\s*$", "", text)  # trailing *(borderline: ...)* note
    return text.strip().strip('"“”').strip()


def locate_segment(an: Analysis, seg: str) -> list[tuple[str, str | None, int]]:
    """Every (transcript id, participant id, line) whose turn contains the segment."""
    hits = []
    key = fold(seg)
    for t in an.study.get("transcripts", []):
        try:
            lines = an.transcript_lines(t)
        except SystemExit:
            continue
        for tr in parse_turns(lines):
            if key in fold(tr["text"]):
                p = an.participant_for_speaker(tr["speaker"])
                hits.append((t["id"], p["id"] if p else None, tr["line"]))
        if not hits:
            whole = fold(" ".join(lines))
            if key in whole:
                hits.append((t["id"], None, 0))
    return hits


def verify_quotes_file(an: Analysis, path: Path, quiet: bool = False) -> tuple[int, int]:
    """Check every quote one document presents. Returns (quotes checked, problems)."""
    md = path.read_text(encoding="utf-8")
    quotes = find_quotes_in_markdown(md)
    bad = 0
    for q in quotes:
        segs = quote_segments(q["text"])
        if not segs:
            continue
        seg_hits = [locate_segment(an, s) for s in segs]
        missing = [s for s, h in zip(segs, seg_hits) if not h]
        who = set()
        for h in seg_hits:
            for _, pid, _ in h:
                if pid:
                    who.add(pid)
        label = f"line {q['line']:>4} ({q['form']})"
        if missing:
            bad += 1
            print(f"UNMATCHED {label}: {q['text'][:100]!r}")
            for s in missing:
                print(f"    not in any transcript: {s!r}")
            continue
        if q["attributed"] and who and q["attributed"] not in who:
            bad += 1
            print(f"MISATTRIBUTED {label}: presented as {q['attributed']}, transcript says {sorted(who)}: {q['text'][:80]!r}")
            continue
        if len(who) > 1:
            print(f"ambiguous  {label}: segments match several participants {sorted(who)}; check the join: {q['text'][:80]!r}")
            continue
        if not quiet:
            src = ", ".join(f"{t}:{ln}" for t, _, ln in seg_hits[0][:2])
            print(f"ok        {label}: {sorted(who) or ['?']} {src}")
    return len(quotes), bad


def cmd_verify_quotes(an: Analysis, args) -> int:
    if args.file:
        files = [Path(args.file)]
    else:
        # No file named: the registered paper drafts are what this exists to check.
        files = [Path(p["abs"]) for p in registered_papers(an) if p["exists"]]
        if not files:
            raise SystemExit("verify-quotes needs a FILE, or a paper draft registered in study.yaml (`paper --add <path>`)")
    total = problems = 0
    for path in files:
        if len(files) > 1:
            print(f"## {path}")
        n, bad = verify_quotes_file(an, path, quiet=args.quiet)
        total += n
        problems += bad
    print(f"verify-quotes: {total} quote(s) checked, {problems} problem(s)"
          + (f" across {len(files)} file(s)" if len(files) > 1 else ""))
    return 1 if problems else 0


# ------------------------------------------------------------------ coverage
def participants_for_codes(an: Analysis, code_ids: set[str]) -> dict[str, list[str]]:
    """participant id -> extract ids, for extracts carrying any of the codes (resolved)."""
    out: dict[str, list[str]] = defaultdict(list)
    for e in an.extracts:
        ecodes = {an.resolve_code(c) for c in e.get("codes", [])}
        if ecodes & code_ids:
            out[e["participant"]].append(e["id"])
    return out


def code_family(an: Analysis, cid: str) -> set[str]:
    """A code plus its children."""
    fam = {cid}
    for c in an.codebook["codes"]:
        if c.get("parent") == cid and c.get("status") in ("candidate", "accepted"):
            fam.add(c["id"])
    return fam


def coverage_report(an: Analysis) -> str:
    parts = an.participants()
    pids = [p["id"] for p in parts]
    N = len(pids)
    codes = an.live_codes()
    out = [f"# Coverage ({today()})", ""]
    pend = codebook_pending(an)
    out.append(f"Participants (role=participant): {N}. Extracts: {len(an.extracts)}. Codebook v{an.codebook.get('version')} ({'frozen' if an.codebook.get('frozen') else 'open'}"
               + (f", {len(pend)} unapplied change(s) → v{next_version(an)} at the next coding pass" if pend else "") + f"), {len(codes)} live code(s).")
    out.append("")
    # per code
    out += ["## Codes: prevalence at the participant level", "", "| code | status | participants | n/N | extracts | said/did/intent |", "|---|---|---|---|---|---|"]
    zero = []
    for c in sorted(codes, key=lambda c: (c.get("parent") or c["id"], c["id"])):
        fam = code_family(an, c["id"]) if not c.get("parent") else {c["id"]}
        pmap = participants_for_codes(an, fam)
        ps = [p for p in pids if p in pmap]
        n_ex = sum(len(v) for k, v in pmap.items() if k in pids)
        kinds = defaultdict(int)
        for e in an.extracts:
            if {an.resolve_code(x) for x in e.get("codes", [])} & fam and e["participant"] in pids:
                kinds[e.get("kind", "said")] += 1
        indent = "└ " if c.get("parent") else ""
        out.append(f"| {indent}`{c['id']}` {c.get('name','')} | {c.get('status')} | {', '.join(ps) or '-'} | {len(ps)}/{N} | {n_ex} | {kinds['said']}/{kinds['did']}/{kinds['intent']} |")
        if not ps:
            zero.append(c["id"])
    out.append("")
    if zero:
        out.append(f"Codes with **no extracts**: {', '.join(zero)}. A code nobody said is a candidate to retire or a sign a transcript was under-coded.")
        out.append("")
    # per participant
    out += ["## Participants", "", "| participant | transcripts | extracts | distinct codes | codes never applied to them |", "|---|---|---|---|---|"]
    all_top = sorted({an.resolve_code(c["id"]) for c in codes if not c.get("parent")})
    for p in parts:
        pid = p["id"]
        exs = [e for e in an.extracts if e["participant"] == pid]
        pcodes = set()
        for e in exs:
            for c in e.get("codes", []):
                r = an.resolve_code(c)
                cc = an.code(r)
                pcodes.add(cc.get("parent") or r if cc else r)
        missing = [c for c in all_top if c not in pcodes]
        ts = [t["id"] for t in an.study.get("transcripts", []) if pid in (t.get("participants") or [])]
        out.append(f"| {pid} | {', '.join(ts) or '-'} | {len(exs)} | {len(pcodes)} | {', '.join(missing) or '-'} |")
    out.append("")
    silent = [p["id"] for p in parts if not any(e["participant"] == p["id"] for e in an.extracts)]
    if silent:
        out.append(f"Participants with **no extracts**: {', '.join(silent)}.")
        out.append("")
    # transcripts
    out += ["## Transcripts", "", "| transcript | participants | extracts | coded with codebook version | state |", "|---|---|---|---|---|"]
    v = an.codebook.get("version", 1)
    for t in an.study.get("transcripts", []):
        n = sum(1 for e in an.extracts if e.get("transcript") == t["id"])
        cv = t.get("coded_with_version")
        state = "uncoded" if cv is None else ("stale (codebook changed since)" if int(cv) < int(v) else "current")
        out.append(f"| {t['id']} | {', '.join(t.get('participants') or [])} | {n} | {cv if cv is not None else '-'} | {state} |")
    out.append("")
    # themes
    if an.themes["themes"]:
        out += ["## Themes", "", "| theme | status | in paper | codes | participants | n/N | extracts | tensions | selected quotes |", "|---|---|---|---|---|---|---|---|---|"]
        for th in an.themes["themes"]:
            fam = set()
            for c in th.get("codes") or []:
                fam |= code_family(an, an.resolve_code(c))
            for sub in an.themes["themes"]:
                if sub.get("parent") == th.get("id"):
                    for c in sub.get("codes") or []:
                        fam |= code_family(an, an.resolve_code(c))
            pmap = participants_for_codes(an, fam)
            ps = [p for p in pids if p in pmap]
            n_ex = sum(len(v) for k, v in pmap.items() if k in pids)
            indent = "└ " if th.get("parent") else ""
            out.append(f"| {indent}{th.get('id')} {th.get('name','')} | {th.get('status')} | {th.get('in_paper','undecided')} | {', '.join(th.get('codes') or []) or '-'} | {', '.join(ps) or '-'} | {len(ps)}/{N} | {n_ex} | {len(th.get('tensions') or [])} | {len(th.get('selected_extracts') or [])} |")
        out.append("")
        shared = codes_in_several_themes(an)
        if shared:
            out.append("Codes in more than one theme, whose extracts therefore count toward each: "
                       + "; ".join(f"`{cid}` in {shared_code_note(an, cid, tids)} ({len(participants_for_codes(an, code_family(an, cid)))} participant(s))"
                                   for cid, tids in shared.items()) + ".")
            out.append("")
    out.append("Prevalence is counted per participant (Braun & Clarke: pick one unit and keep it). Frequency does not determine value; a 3/12 theme can carry the paper if it answers the research question.")
    return "\n".join(out) + "\n"


def cmd_coverage(an: Analysis, args) -> int:
    if getattr(args, "json", False):
        print(json.dumps(coverage_json(an), ensure_ascii=False, indent=2, default=json_safe))
        return 0
    print(coverage_report(an))
    return 0


# --------------------------------------------------------------------- dupes
def find_dupes(an: Analysis, name_threshold: float = 0.5, overlap_threshold: float = 0.5) -> list[str]:
    codes = an.live_codes()
    ex_by_code: dict[str, set[str]] = defaultdict(set)
    for e in an.extracts:
        for c in e.get("codes", []):
            ex_by_code[an.resolve_code(c)].add(e["id"])
    notes = []
    for i, a in enumerate(codes):
        for b in codes[i + 1:]:
            if a.get("parent") == b["id"] or b.get("parent") == a["id"]:
                continue
            ta_, tb_ = token_set(f"{a['id']} {a.get('name','')}"), token_set(f"{b['id']} {b.get('name','')}")
            js = jaccard(ta_, tb_)
            if js >= name_threshold and (ta_ & tb_):
                notes.append(f"names overlap ({js:.2f}): `{a['id']}` \"{a.get('name','')}\" vs `{b['id']}` \"{b.get('name','')}\" -> same idea, or sharpen the definitions?")
            ea, eb = ex_by_code.get(a["id"], set()), ex_by_code.get(b["id"], set())
            if ea and eb:
                jo = jaccard(ea, eb)
                if jo >= overlap_threshold:
                    notes.append(f"extracts overlap ({jo:.2f}, {len(ea & eb)} shared): `{a['id']}` vs `{b['id']}` -> co-occurring by design, or one code wearing two names?")
                elif len(ea) >= 3 and ea <= eb:
                    notes.append(f"`{a['id']}` ({len(ea)}) is a strict subset of `{b['id']}` ({len(eb)}) -> child code, or redundant?")
                elif len(eb) >= 3 and eb <= ea:
                    notes.append(f"`{b['id']}` ({len(eb)}) is a strict subset of `{a['id']}` ({len(ea)}) -> child code, or redundant?")
            da, db = fold(a.get("definition") or ""), fold(b.get("definition") or "")
            if da and da == db:
                notes.append(f"identical definitions: `{a['id']}` and `{b['id']}`")
    return notes


def cooccur_json(an: Analysis, split_min: int = 8, facet_min: int = 3) -> dict:
    """Which codes land on the same extract, and what the pattern suggests doing about it.

    Two cleanup questions, one computation. A pair applied to nearly the same extracts is
    either one code wearing two names (merge) or one code that is a special case of the other
    (make it a child) — and it is the *asymmetry* that tells them apart, not the raw overlap:
    twins overlap both ways, a special case only one way. Separately, a big code whose extracts
    split cleanly by *what else* those extracts carry has a fault line running through it, which
    is the case for giving it children.

    Codes are counted as tagged, not rolled up into families: the question is which labels a
    human put on the same passage.
    """
    codes = an.live_codes()
    by_id = {c["id"]: c for c in codes}
    ex_by_code: dict[str, set[str]] = defaultdict(set)
    co_of_extract: dict[str, set[str]] = {}
    for e in an.extracts:
        ids = {an.resolve_code(c) for c in e.get("codes", [])}
        ids = {c for c in ids if c in by_id}
        co_of_extract[e["id"]] = ids
        for c in ids:
            ex_by_code[c].add(e["id"])

    parts_by_code: dict[str, set[str]] = defaultdict(set)
    for e in an.extracts:
        for c in {an.resolve_code(x) for x in e.get("codes", [])}:
            if c in by_id:
                parts_by_code[c].add(e.get("participant", ""))

    def related(a: dict, b: dict) -> str | None:
        if a.get("parent") == b["id"] or b.get("parent") == a["id"]:
            return "parent-child"
        if a.get("parent") and a.get("parent") == b.get("parent"):
            return "siblings"
        return None

    pairs, merges = [], []
    for i, a in enumerate(codes):
        for b in codes[i + 1:]:
            ea, eb = ex_by_code.get(a["id"], set()), ex_by_code.get(b["id"], set())
            both = ea & eb
            if not both:
                continue
            rel = related(a, b)
            union = len(ea | eb)
            row = {
                "a": a["id"], "b": b["id"], "both": len(both),
                "a_total": len(ea), "b_total": len(eb),
                "jaccard": round(len(both) / union, 3) if union else 0.0,
                # read as: when `a` is applied, how often `b` is too
                "b_given_a": round(len(both) / len(ea), 3) if ea else 0.0,
                "a_given_b": round(len(both) / len(eb), 3) if eb else 0.0,
                "related": rel,
            }
            pairs.append(row)
            # A parent and its child sharing extracts is the convention working, not a finding.
            if rel == "parent-child" or min(len(ea), len(eb)) < facet_min:
                continue
            hi, lo = max(row["b_given_a"], row["a_given_b"]), min(row["b_given_a"], row["a_given_b"])
            inner = a["id"] if row["b_given_a"] >= row["a_given_b"] else b["id"]
            outer = b["id"] if inner == a["id"] else a["id"]
            if row["jaccard"] >= 0.5:
                merges.append({**row, "kind": "twins", "suggest": "merge",
                               "why": f"applied to nearly the same extracts ({row['jaccard']:.0%} of their union) — one code under two names?"})
            elif hi >= 0.75 and lo <= 0.5:
                merges.append({**row, "kind": "nested", "suggest": "child", "inner": inner, "outer": outer,
                               "why": f"{hi:.0%} of `{inner}` also carries `{outer}`, but only {lo:.0%} the other way — a special case rather than a twin?"})
            elif row["jaccard"] >= 0.3:
                merges.append({**row, "kind": "overlap", "suggest": "look",
                               "why": f"{len(both)} shared extracts ({row['jaccard']:.0%} of their union) — co-occurring by design, or blurred criteria?"})
    pairs.sort(key=lambda r: (-r["both"], -r["jaccard"]))
    merges.sort(key=lambda r: -r["jaccard"])

    splits = []
    for c in codes:
        mine = ex_by_code.get(c["id"], set())
        if len(mine) < split_min:
            continue
        kids = [k for k in codes if k.get("parent") == c["id"]]
        facet_n: Counter = Counter()
        for eid in mine:
            for other in co_of_extract[eid] - {c["id"]}:
                if by_id[other].get("parent") == c["id"]:
                    continue  # its own child is the split already made
                facet_n[other] += 1
        # Ties broken by code id: the counter fills in set order, which Python randomises per
        # process, so `most_common()` alone would reshuffle tied facets between two runs.
        facets = [{"with": k, "n": v, "share": round(v / len(mine), 3)}
                  for k, v in sorted(facet_n.items(), key=lambda kv: (-kv[1], kv[0])) if v >= facet_min]
        # How cleanly do the facets carve it up? An extract that lands in exactly one facet is a
        # clean cut; one in several is a blur; one in none is residue the split would not explain.
        top = {f["with"] for f in facets[:4]}
        uniq = sum(1 for eid in mine if len((co_of_extract[eid] - {c["id"]}) & top) == 1)
        multi = sum(1 for eid in mine if len((co_of_extract[eid] - {c["id"]}) & top) > 1)
        alone = sum(1 for eid in mine if not (co_of_extract[eid] - {c["id"]}))
        kinds = Counter((an.extract(eid) or {}).get("kind", "said") for eid in mine)
        splits.append({
            "code": c["id"], "name": c.get("name", ""), "parent": c.get("parent"),
            "extracts": len(mine), "participants": len(parts_by_code.get(c["id"], set())),
            "children": len(kids),
            "facets": facets[:6],
            "clean": round(uniq / len(mine), 3), "blurred": multi,
            "residue": len(mine) - uniq - multi,
            # Extracts carrying no other code at all: the co-code signal is blind to these, and a
            # lump made of them is exactly the lump most in need of reading. Say so rather than
            # ranking it last for having no evidence.
            "alone": alone,
            "kinds": {"said": kinds.get("said", 0), "did": kinds.get("did", 0), "intent": kinds.get("intent", 0)},
            # Codes go at most two levels deep, so a child cannot take children of its own.
            "needs_promotion": bool(c.get("parent")),
        })
    # Size is the question ("is this code doing too much?"); the facets are evidence when they
    # exist. Ranking by evidence buries the biggest undifferentiated codes, which is backwards.
    splits.sort(key=lambda r: (-(r["extracts"] * (0.6 if r["children"] else 1.0)), -r["clean"]))

    return {
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "codes": [{"id": c["id"], "name": c.get("name", ""), "parent": c.get("parent"),
                   "extracts": len(ex_by_code.get(c["id"], set())),
                   "participants": len(parts_by_code.get(c["id"], set()))} for c in codes],
        "pairs": pairs,
        "merges": merges,
        "splits": splits,
    }


def cmd_cooccur(an: Analysis, args) -> int:
    data = cooccur_json(an, split_min=args.split_min)
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2, default=json_safe))
        return 0
    print(f"# Code overlap ({data['generated'][:10]})\n")
    print(f"{len(data['codes'])} live code(s), {len(data['pairs'])} pair(s) sharing at least one extract.\n")
    print("## Pairs worth a decision\n")
    if not data["merges"]:
        print("- none: no two codes overlap enough to question.\n")
    for m in data["merges"][:20]:
        verb = {"merge": "MERGE?", "child": "CHILD?", "look": "look"}[m["suggest"]]
        print(f"- [{verb}] `{m['a']}` ({m['a_total']}) x `{m['b']}` ({m['b_total']}): {m['both']} shared. {m['why']}")
    print("\n## Codes with a fault line in them\n")
    if not data["splits"]:
        print(f"- none: no code carries {args.split_min}+ extracts.\n")
    for s in data["splits"][:12]:
        note = " (a child already; splitting means siblings or promotion)" if s["needs_promotion"] else ""
        kids = f", {s['children']} child(ren) already" if s["children"] else ""
        k = s["kinds"]
        print(f"- `{s['code']}` {s['extracts']} extracts / {s['participants']} participants{kids}{note}")
        print(f"  said {k['said']} · did {k['did']} · intent {k['intent']}")
        if s["facets"]:
            print(f"  {s['clean']:.0%} of them sit in exactly one of its top facets; {s['blurred']} in several, {s['residue']} in none.")
            for f in s["facets"][:4]:
                print(f"    - {f['n']:2d} also carry `{f['with']}` ({f['share']:.0%})")
        if s["alone"]:
            print(f"  {s['alone']} of its extracts carry no other code, so overlap says nothing about them: read them.")
    print("\nThese are prompts for judgement, not verdicts: two codes may co-occur because the study\nasked about both, and a big code may be big because the thing is big.")
    return 0


def cmd_dupes(an: Analysis, args) -> int:
    if getattr(args, "json", False):
        print(json.dumps(dupes_json(an), ensure_ascii=False, indent=2, default=json_safe))
        return 0
    notes = find_dupes(an)
    for n in notes:
        print(f"- {n}")
    print(f"dupes: {len(notes)} suspicion(s) across {len(an.live_codes())} live code(s). These are prompts for judgement, not verdicts.")
    return 0


# ---------------------------------------------------------------- code admin
def do_merge_code(an: Analysis, src: str, dst: str, why: str | None = None) -> int:
    """Fold SOURCE into TARGET everywhere. Mutates; does not save. The change is recorded by
    the caller's `save_ctx` as pending; the version moves at the next application."""
    a, b = an.code(src), an.code(dst)
    if a is None or b is None:
        raise SystemExit(f"both codes must exist: {src} -> {dst}")
    if b.get("status") not in ("candidate", "accepted"):
        raise SystemExit(f"target {dst} is {b.get('status')}")
    for child in an.codebook["codes"]:
        if child.get("parent") == src:
            if b.get("parent"):
                raise SystemExit(f"{src} has child {child['id']} and {dst} is itself a child; merging would make three levels")
            child["parent"] = dst
            if "." in child["id"]:
                new_id = dst + "." + child["id"].split(".", 1)[1]
                rename_everywhere(an, child["id"], new_id)
                child["id"] = new_id
                an.forget_code_index()
    n = 0
    for e in an.extracts:
        if src in e.get("codes", []):
            e["codes"] = sorted((set(e["codes"]) - {src}) | {dst})
            n += 1
    for th in an.themes["themes"]:
        if src in (th.get("codes") or []):
            th["codes"] = sorted((set(th["codes"]) - {src}) | {dst})
    b["examples"] = sorted(set(b.get("examples") or []) | set(a.get("examples") or []))
    a["status"] = "merged"
    a["merged_into"] = dst
    return n


def cmd_merge_code(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "merge-code", "target": args.source, "args": {"into": args.target, "why": args.why}})


def rename_everywhere(an: Analysis, old: str, new: str) -> int:
    n = 0
    for e in an.extracts:
        if old in e.get("codes", []):
            e["codes"] = sorted((set(e["codes"]) - {old}) | {new})
            n += 1
    for th in an.themes["themes"]:
        if old in (th.get("codes") or []):
            th["codes"] = sorted((set(th["codes"]) - {old}) | {new})
    for c in an.codebook["codes"]:
        if c.get("parent") == old:
            c["parent"] = new
        if c.get("merged_into") == old:
            c["merged_into"] = new
    return n


def do_rename_code(an: Analysis, old: str, new: str) -> int:
    """Rename a code id everywhere, carrying its children's ids with it. Mutates; does not save."""
    c = an.code(old)
    if c is None:
        raise SystemExit(f"no code {old}")
    if an.code(new) is not None:
        raise SystemExit(f"{new} already exists; use merge-code")
    if not CODE_ID_RE.match(new):
        raise SystemExit("new id must be kebab-case, optionally parent.child")
    n = rename_everywhere(an, old, new)
    c["id"] = new
    an.forget_code_index()
    for child in an.codebook["codes"]:
        if child.get("parent") == new and "." in child["id"] and not child["id"].startswith(new + "."):
            new_child = new + "." + child["id"].split(".", 1)[1]
            rename_everywhere(an, child["id"], new_child)
            child["id"] = new_child
            an.forget_code_index()
    return n


def cmd_rename_code(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "rename-code", "target": args.old, "args": {"new_id": args.new}})


def cmd_bump(an: Analysis, args) -> int:
    """Mark an application of the codebook. This is the only thing that moves the version:
    editing a code records a pending change, applying the codebook to the transcripts turns
    the pending changes into a version. Nothing pending, nothing to mark."""
    new = mark_application(an, args.change)
    if args.freeze:
        an.codebook["frozen"] = True
    if new is None and not args.freeze:
        print(f"codebook unchanged since v{an.codebook.get('version', 1)}; nothing to mark. Edits are versioned when the codebook is next applied.")
        return 0
    an.save_codebook()
    if new is None:
        print(f"codebook v{an.codebook.get('version', 1)} frozen; no changes were pending")
    else:
        print(f"codebook v{new}{' (frozen)' if an.codebook.get('frozen') else ''}: {an.codebook['changelog'][-1]['change']}")
    return 0


def cmd_mark_coded(an: Analysis, args) -> int:
    t = an.transcript(args.transcript)
    if t is None:
        raise SystemExit(f"no transcript {args.transcript}")
    # Coding a transcript *is* applying the codebook: if edits are pending, this is where they
    # become a version — the first transcript of the pass marks it, the rest share it.
    new = mark_application(an)
    if new is not None:
        print(f"codebook v{new}: {an.codebook['changelog'][-1]['change']}")
    t["coded_with_version"] = int(an.codebook.get("version", 1))
    an.save_codebook()
    an.save_study()
    print(f"{t['id']} marked coded with codebook v{t['coded_with_version']}")
    return 0


def cmd_stale(an: Analysis, args) -> int:
    if getattr(args, "json", False):
        print(json.dumps(stale_json(an), ensure_ascii=False, indent=2, default=json_safe))
        return 0
    rows = stale_rows(an)
    for r in rows:
        print(f"- {r['transcript']}: {r['reason']}" + (f" (codes: {', '.join(r['codes_since'])})" if r["codes_since"] else ""))
    pend = codebook_pending(an)
    if pend:
        print(f"codebook: {len(pend)} unapplied change(s) → v{next_version(an)} at the next coding pass: "
              + "; ".join(str(p.get("change") or "") for p in pend))
    print(f"stale: {len(rows)} of {len(an.study.get('transcripts', []))} transcript(s) need a (re)coding pass")
    return 1 if rows else 0


# ------------------------------------------------------------------- collate
def collate(an: Analysis, target: str) -> str:
    th = an.theme(target)
    if th:
        fam = set()
        for c in th.get("codes") or []:
            fam |= code_family(an, an.resolve_code(c))
        for sub in an.themes["themes"]:
            if sub.get("parent") == th["id"]:
                for c in sub.get("codes") or []:
                    fam |= code_family(an, an.resolve_code(c))
        title = f"theme {th['id']} {th.get('name','')}  (codes: {', '.join(sorted(fam))})"
    else:
        if an.code(target) is None:
            raise SystemExit(f"{target} is neither a code nor a theme id")
        fam = code_family(an, an.resolve_code(target))
        title = f"code {target}  (with children: {', '.join(sorted(fam))})"
    by_p: dict[str, list[dict]] = defaultdict(list)
    for e in an.extracts:
        if {an.resolve_code(c) for c in e.get("codes", [])} & fam:
            by_p[e["participant"]].append(e)
    out = [f"# Collated extracts for {title}", ""]
    N = len(an.participants())
    out.append(f"{len(by_p)}/{N} participants, {sum(len(v) for v in by_p.values())} extracts. Read all of them before judging whether the pattern holds (phase 4, level 1).")
    out.append("")
    for pid in [p["id"] for p in an.participants(None)]:
        if pid not in by_p:
            continue
        out.append(f"## {pid}")
        for e in sorted(by_p[pid], key=lambda e: (e.get("transcript"), e.get("line_start", 0))):
            tag = "" if e.get("kind") == "said" else f" ({e.get('kind')})"
            ctx = f" — {e['context']}" if e.get("context") else ""
            out.append(f"- **{e['id']}** [{e.get('timestamp') or '-'}] {e['transcript']}:{e.get('line_start')}{tag}{ctx} · codes: {', '.join(e.get('codes', []))}")
            out.append(f"  > {e['text']}")
            if e.get("note"):
                out.append(f"  _note: {e['note']}_")
        out.append("")
    return "\n".join(out) + "\n"


def cmd_collate(an: Analysis, args) -> int:
    if getattr(args, "json", False):
        print(json.dumps(collate_json(an, args.target), ensure_ascii=False, indent=2, default=json_safe))
        return 0
    print(collate(an, args.target))
    return 0


def cmd_bundle(an: Analysis, args) -> int:
    """Everything a workbench tab needs, in one process (the daemon calls this)."""
    print(json.dumps(bundle_json(an), ensure_ascii=False, default=json_safe))
    return 0


def cmd_transcript(an: Analysis, args) -> int:
    """One transcript as the review surface: turns, resolved speakers, coded spans."""
    if getattr(args, "json", False):
        print(json.dumps(transcript_json(an, args.transcript), ensure_ascii=False, default=json_safe))
        return 0
    d = transcript_json(an, args.transcript)
    t = d["transcript"]
    print(f"{t['id']} · {', '.join(t['participants'])} · {t['turns']} turns · {d['stats']['extracts']} extracts "
          f"({d['stats']['new']} new) · codebook v{t['coded_with_version']} ({t['state']})")
    for turn in d["turns"]:
        who = turn["participant"] or turn["speaker"]
        mark = "" if turn["role"] == "participant" else f"  ({turn['role']})"
        print(f"[{turn['timestamp'] or '-'}] {who}{mark}: {turn['text'][:120]}{'...' if len(turn['text']) > 120 else ''}")
        for sp in turn["spans"]:
            e = next((x for x in d["extracts"] if x["id"] == sp["extract"]), {})
            loc = f"{sp['start']}-{sp['end']}" if sp["start"] is not None else "unlocated"
            print(f"    {sp['extract']} [{e.get('kind')}] {', '.join(e.get('codes') or [])} · {loc}"
                  + ("  ← new" if e.get("new") else ""))
    return 0


# ------------------------------------------------------------------ annotate
def annotate(an: Analysis, transcript_id: str, plan: bool = True) -> str:
    """The transcript with every coded span marked.

    In plan mode each extract's text is wrapped in an interactive-plan highlight whose comment lists
    the codes, kind, context, and note, so the reviewer can reply on the exact span in the viewer.
    Overlapping spans on one turn cannot nest, so the later one gets an empty anchor after the turn.
    """
    t = an.transcript(transcript_id)
    if t is None:
        raise SystemExit(f"unknown transcript {transcript_id}")
    lines = an.transcript_lines(t)
    turns = parse_turns(lines)
    by_line: dict[int, list[dict]] = defaultdict(list)
    for e in an.extracts:
        if e.get("transcript") == transcript_id:
            by_line[int(e.get("line_start", 0))].append(e)
    pids = t.get("participants") or []
    N = len(an.participants())
    codes_used = Counter()
    for es in by_line.values():
        for e in es:
            for c in e.get("codes", []):
                codes_used[an.resolve_code(c)] += 1
    n_ex = sum(len(v) for v in by_line.values())
    out = []
    if plan:
        out += [f"**Status:** coding review · {transcript_id} ({', '.join(pids)}) · codebook v{an.codebook.get('version')} · {n_ex} extracts",
                f"**Date:** {today()}",
                f"**Scope:** every coded span highlighted; reply on a highlight to dispute a code, a boundary, a kind, or a missed passage",
                "", f"# {transcript_id} · {', '.join(pids)} · coded transcript", "",
                "Highlighted spans are the extracts; the comment on each lists its codes (with the code's one-line name), kind (said / did / intent), and any context or note. "
                "Uncoded participant speech is uncoded on purpose or by omission: comment on it if it should carry a code. Interviewer turns are context, never data.", ""]
        out += ["## Codes applied in this transcript", "", "| code | name | extracts here | participants overall |", "|---|---|---|---|"]
        for cid, n in sorted(codes_used.items()):
            c = an.code(cid) or {}
            fam = code_family(an, cid) if not c.get("parent") else {cid}
            pm = participants_for_codes(an, fam)
            out.append(f"| `{cid}` | {c.get('name','')} | {n} | {len([p for p in an.participants() if p['id'] in pm])}/{N} |")
        out += ["", "## Transcript", ""]
    else:
        out += [f"# {transcript_id} · {', '.join(pids)} · coded transcript (codebook v{an.codebook.get('version')}, {n_ex} extracts)", ""]
    comments = []
    for tr in turns:
        raw = lines[tr["line"] - 1]
        es = sorted(by_line.get(tr["line"], []), key=lambda e: e["id"])
        if not es or not plan:
            out.append(raw)
            if es and not plan:
                for e in es:
                    out.append(f"    ↳ {e['id']} [{e['kind']}] {', '.join(e['codes'])}" + (f" · {e['context']}" if e.get("context") else ""))
            out.append("")
            continue
        # locate each extract's span in the raw line
        spans = []
        for e in es:
            pat = re.escape(norm(e["text"]))
            pat = pat.replace(r"\ ", r"\s+").replace("'", "['’‘]").replace(r"\"", "[\"“”]")
            m = re.search(pat, raw, flags=re.I)
            spans.append((m.start(), m.end(), e) if m else (None, None, e))
        spans.sort(key=lambda x: (x[0] is None, x[0] if x[0] is not None else 0))
        rendered = ""
        cursor = 0
        deferred = []
        for start, end, e in spans:
            hid = f"x-{e['id']}"
            if start is None or start < cursor:
                deferred.append(e)
                continue
            rendered += raw[cursor:start] + f'<user-highlight comment="{hid}">' + raw[start:end] + "</user-highlight>"
            cursor = end
        rendered += raw[cursor:]
        for e in deferred:
            rendered += f' <user-highlight comment="x-{e["id"]}"></user-highlight>'
        out.append(rendered)
        out.append("")
        for e in es:
            names = []
            for c in e.get("codes", []):
                cc = an.code(an.resolve_code(c)) or {}
                names.append(f"`{c}` ({cc.get('name','?')})")
            body = f"**{e['id']}** · kind: {e['kind']} · codes: {'; '.join(names) or '(none)'}"
            if e.get("context"):
                body += f" · context: {e['context']}"
            if e.get("note"):
                body += f" · note: {e['note']}"
            if e.get("highlight"):
                body += f" · ★ highlight: {e['highlight']}"
            comments.append(f'<comment id="x-{e["id"]}" status="open" kind="question">\n  <note by="agent" at="{today()}T12:00">{body}</note>\n</comment>')
    if plan:
        out += ["", "## Extract notes", "", "One thread per extract, anchored to its span above. Reply to dispute; leave alone to accept.", ""]
        out += comments
    return "\n".join(out) + "\n"


def cmd_annotate(an: Analysis, args) -> int:
    md = annotate(an, args.transcript, plan=not args.plain)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(md)
    return 0


# ------------------------------------------------------------------- reports
def codebook_table(an: Analysis) -> str:
    pids = [p["id"] for p in an.participants()]
    N = len(pids)
    out = [f"# Codebook v{an.codebook.get('version')} ({today()})", "", "| code | sub-code | status | definition | include / exclude | participants | example |", "|---|---|---|---|---|---|---|"]
    for c in sorted(an.live_codes(), key=lambda c: (c.get("parent") or c["id"], 0 if not c.get("parent") else 1, c["id"])):
        fam = code_family(an, c["id"]) if not c.get("parent") else {c["id"]}
        pmap = participants_for_codes(an, fam)
        n = len([p for p in pids if p in pmap])
        ex_id = (c.get("examples") or [None])[0]
        ex = an.extract(ex_id) if ex_id else None
        if ex is None:
            cand = [e for e in an.extracts if c["id"] in [an.resolve_code(x) for x in e.get("codes", [])]]
            # prefer something a participant said or did over a hypothetical, then the shortest
            ex = min(cand, key=lambda e: (e.get("kind") == "intent", len(e["text"]))) if cand else None
        example = f"\"{ex['text'][:140]}{'...' if len(ex['text']) > 140 else ''}\" ({ex['participant']}, {ex['id']})" if ex else "-"
        inc = (c.get("include") or "").strip()
        exc = (c.get("exclude") or "").strip()
        ie = " / ".join(x for x in (inc, exc) if x) or "-"
        top = "" if c.get("parent") else f"**{c.get('name') or c['id']}** (`{c['id']}`)"
        sub = f"{c.get('name') or c['id']} (`{c['id']}`)" if c.get("parent") else ""
        out.append(f"| {top} | {sub} | {c.get('status')} | {(c.get('definition') or '').strip()} | {ie} | {n}/{N} | {example} |")
    out.append("")
    if an.codebook.get("changelog"):
        out += ["## Changelog", ""]
        for ch in an.codebook["changelog"]:
            out.append(f"- v{ch.get('version')} {ch.get('date')}: {ch.get('change')}")
    return "\n".join(out) + "\n"


def themes_report(an: Analysis) -> str:
    pids = [p["id"] for p in an.participants()]
    N = len(pids)
    out = [f"# Themes ({today()})", ""]
    live = [t for t in an.themes["themes"] if t.get("status") not in ("merged", "dropped")]
    for th in [t for t in live if not t.get("parent")]:
        out += theme_block(an, th, pids, N, level=2)
        for sub in [t for t in live if t.get("parent") == th.get("id")]:
            out += theme_block(an, sub, pids, N, level=3)
    return "\n".join(out) + "\n"


def theme_block(an: Analysis, th: dict, pids: list[str], N: int, level: int) -> list[str]:
    fam = set()
    for c in th.get("codes") or []:
        fam |= code_family(an, an.resolve_code(c))
    pmap = participants_for_codes(an, fam)
    ps = [p for p in pids if p in pmap]
    h = "#" * level
    out = [f"{h} {th.get('id')} · {th.get('name','')}  [{th.get('status')}, in paper: {th.get('in_paper','undecided')}]", ""]
    if th.get("rq"):
        out.append(f"*Answers:* {th['rq']}")
    out.append(f"*Essence:* {th.get('essence','')}")
    out.append(f"*Codes:* {', '.join(th.get('codes') or []) or '-'}")
    out.append(f"*Participants:* {len(ps)}/{N} ({', '.join(ps) or '-'}); {sum(len(v) for k, v in pmap.items() if k in pids)} extracts")
    if (th.get("brief") or "").strip():
        out += ["", "*Brief (the researcher's rule, boundary, and intent):*", "", th["brief"].strip()]
    if th.get("story"):
        out += ["", th["story"].strip()]
    if th.get("claims"):
        stale = claims_stale(an, th)
        out += ["", "*Candidate claims (the agent's summary of what the evidence supports; the write-up decides which is warranted):*"]
        if stale:
            out.append(f"  _stale: {'; '.join(stale)}_")
        for i, cl in enumerate(th["claims"], 1):
            ev = cl.get("evidence") or {}
            out.append(f"{i}. {str(cl.get('text') or '').strip()}")
            out.append(f"   - evidence: {ev.get('n', '?')}/{ev.get('N', '?')} participants · said {ev.get('said', '?')} / did {ev.get('did', '?')} / intent {ev.get('intent', '?')}"
                       + (f" · codes: {', '.join(ev.get('codes') or [])}" if ev.get("codes") else ""))
            t_e = an.extract(str(cl.get("tension") or ""))
            if t_e:
                out.append(f"   - tension: {t_e['id']} ({t_e['participant']}): \"{t_e['text']}\"")
    if th.get("selected_extracts"):
        out += ["", "*Selected quotes:*"]
        for eid in th["selected_extracts"]:
            e = an.extract(eid)
            if e:
                span = (th.get("quote_spans") or {}).get(eid) or None
                shown = span["text"] if span else e["text"]
                trim = f" _(trimmed from {len(norm(e['text']).split())} words)_" if span else ""
                out.append(f"- {e['id']} ({e['participant']}, [{e.get('timestamp') or '-'}]): \"{shown}\"{trim}")
    if th.get("tensions"):
        out += ["", "*Tensions / accounts that complicate the theme:*"]
        for eid in th["tensions"]:
            e = an.extract(eid)
            if e:
                out.append(f"- {e['id']} ({e['participant']}): \"{e['text']}\"")
    out.append("")
    return out


def quote_bank(an: Analysis) -> str:
    out = [f"# Quote bank ({today()})", "", "Every quote below is verbatim from a transcript (see `verify`). Cite by participant id; the extract id and locator are for our own audit trail and stay out of the paper.", ""]
    flagged = [e for e in an.extracts if e.get("highlight")]
    if flagged:
        out += ["## Highlights flagged during coding", "", "Marked with `recode --highlight` as candidate paper quotes before theme selection; the theme round decides which survive.", ""]
        for e in flagged:
            kind = "" if e.get("kind") == "said" else f" _[{e['kind']}]_"
            out.append(f"- **{e['participant']}**{kind} · {', '.join(e.get('codes', []))} · *{e['highlight']}*")
            out.append(f"  > \"{e['text']}\"")
            out.append(f"  `{e['id']}` {e['transcript']}:{e.get('line_start')} [{e.get('timestamp') or '-'}]")
        out.append("")
    for th in an.themes["themes"]:
        if th.get("in_paper") == "no" or th.get("status") in ("dropped", "merged"):
            continue
        out.append(f"## {th.get('id')} · {th.get('name','')}")
        out.append("")
        for eid in th.get("selected_extracts") or []:
            e = an.extract(eid)
            if not e:
                continue
            kind = "" if e.get("kind") == "said" else f" _[{e['kind']}]_"
            span = (th.get("quote_spans") or {}).get(eid) or None
            shown = span["text"] if span else e["text"]
            out.append(f"- **{e['participant']}**{kind}: \"{shown}\"")
            trail = f"  `{e['id']}` {e['transcript']}:{e.get('line_start')} [{e.get('timestamp') or '-'}]{(' · ' + e['context']) if e.get('context') else ''}"
            if span:
                trail += f" · trimmed to {span['words']} of {len(norm(e['text']).split())} words for inline use"
            out.append(trail)
        if not th.get("selected_extracts"):
            out.append("- (no quotes selected yet)")
        out.append("")
    return "\n".join(out) + "\n"


def cmd_codebook_table(an: Analysis, args) -> int:
    print(codebook_table(an))
    return 0


def cmd_report(an: Analysis, args) -> int:
    rep = an.root / "reports"
    rep.mkdir(exist_ok=True)
    # A reviewer may have left interactive-plan comments on a generated file; never overwrite those silently.
    for f in rep.glob("*.md"):
        if "<comment " in f.read_text(encoding="utf-8"):
            keep = an.root / "reviews" / f"{today()}-{f.stem}-with-comments.md"
            n = 1
            while keep.exists() and keep.read_text(encoding="utf-8") != f.read_text(encoding="utf-8"):
                n += 1
                keep = an.root / "reviews" / f"{today()}-{f.stem}-with-comments-{n}.md"
            keep.parent.mkdir(exist_ok=True)
            keep.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"note: {f.name} carried comments; archived to {keep.relative_to(an.root)} before regenerating. Apply them to the YAML, they are not in the data files.")
    (rep / "coverage.md").write_text(coverage_report(an), encoding="utf-8")
    (rep / "codebook.md").write_text(codebook_table(an), encoding="utf-8")
    (rep / "themes.md").write_text(themes_report(an), encoding="utf-8")
    (rep / "quote-bank.md").write_text(quote_bank(an), encoding="utf-8")
    errors, warnings = validate(an)
    verrors, vwarnings = verify(an)
    audit = [f"# Audit ({today()})", "", f"- validate: {len(errors)} error(s), {len(warnings)} warning(s)", f"- verify: {len(an.extracts)} extracts, {len(verrors)} not verbatim / misattributed, {len(vwarnings)} warning(s)", ""]
    for e in errors + verrors:
        audit.append(f"- ERROR: {e}")
    for w in warnings + vwarnings:
        audit.append(f"- warning: {w}")
    spread = spread_json(an)
    if spread["warnings"]:
        audit += ["", "## Quote selection and attribution spread", ""] + [f"- {w['text']}" for w in spread["warnings"]]
    dupes = find_dupes(an)
    if dupes:
        audit += ["", "## Possible duplicate codes", ""] + [f"- {d}" for d in dupes]
    (rep / "audit.md").write_text("\n".join(audit) + "\n", encoding="utf-8")
    print(f"wrote {rep}/coverage.md codebook.md themes.md quote-bank.md audit.md")
    print(f"audit: validate {len(errors)} error(s); verify {len(verrors)} problem(s); {len(dupes)} duplicate suspicion(s)")
    return 1 if (errors or verrors) else 0



# ==================================================================== payloads
# One computation, two renderings: every table the terminal prints has a --json
# twin the workbench reads, so a number never gets derived twice (principle 6).
def code_change_version(an: Analysis, cid: str) -> int:
    """The codebook version at which this code last changed meaning — the version it will
    carry at the next application, while the change is still pending."""
    c = an.code(an.resolve_code(cid)) or {}
    added = int((c.get("added") or {}).get("version") or 0)
    redefined = int(c.get("redefined_version") or 0)
    return max(added, redefined)


def code_change_revision(an: Analysis, cid: str) -> int:
    """The codebook revision at which this code last changed meaning. Revisions count every
    change; versions count applications. A record from before revisions existed carries only a
    version, which is read as its revision — revisions start where the versions were."""
    c = an.code(an.resolve_code(cid)) or {}
    added = c.get("added") or {}
    a = int(added.get("revision") or added.get("version") or 0)
    r = int(c.get("redefined_revision") or c.get("redefined_version") or 0)
    return max(a, r)


def extract_state(an: Analysis, e: dict) -> dict:
    """Whether an extract is new since the researcher last reviewed it, and why.

    Delta reviewing (principle 2) rests on three facts: it was never reviewed, the agent
    changed it since (which clears the stamp), or one of its codes was added or redefined
    after the review — the same reason `stale` sends you back to a transcript. The comparison
    is on codebook *revisions*, which tick on every change: nothing here compares two clock
    strings, and two edits in one editing session cannot hide behind one version number.
    """
    rev = e.get("reviewed") or None
    if not rev:
        return {"new": True, "reason": "changed since you reviewed it" if e.get("updated") else "not reviewed yet"}
    rrev = int(rev.get("revision") or rev.get("version") or 0)
    late = sorted({c for c in e.get("codes", []) if code_change_revision(an, c) > rrev})
    if late:
        return {"new": True, "reason": "code(s) added or redefined since: " + ", ".join(late)}
    return {"new": False, "reason": None}


def code_public(an: Analysis, c: dict, pids: list[str]) -> dict:
    """One code, with the numbers the views need beside it."""
    cid = c["id"]
    fam = sorted(code_family(an, cid)) if not c.get("parent") else [cid]
    pmap = participants_for_codes(an, set(fam))
    direct = participants_for_codes(an, {cid})
    kinds = Counter()
    n_ex = 0
    for e in an.extracts:
        if {an.resolve_code(x) for x in e.get("codes", [])} & set(fam) and e["participant"] in pids:
            kinds[e.get("kind", "said")] += 1
            n_ex += 1
    child_only = 0
    for e in an.extracts:
        ecodes = {an.resolve_code(x) for x in e.get("codes", [])}
        if ecodes & set(fam) and cid not in ecodes and e["participant"] in pids:
            child_only += 1
    return {
        "id": cid,
        "name": c.get("name") or "",
        "parent": c.get("parent"),
        "status": c.get("status"),
        "definition": c.get("definition") or "",
        "include": c.get("include") or "",
        "exclude": c.get("exclude") or "",
        "tags": c.get("tags") or [],
        "examples": c.get("examples") or [],
        "merged_into": c.get("merged_into"),
        "added": c.get("added") or {},
        "proposal": c.get("proposal") or None,
        "reviewed": c.get("reviewed") or None,
        "redefined_version": c.get("redefined_version"),
        "family": fam,
        "participants": [p for p in pids if p in pmap],
        "n": len([p for p in pids if p in pmap]),
        "extracts": n_ex,
        "direct_extracts": sum(len(v) for k, v in direct.items() if k in pids),
        # `extracts` counts distinct extracts in the family; these two partition it, so a
        # parent carrying more than its children is a comparison of like with like.
        "child_extracts": child_only,
        "kinds": {"said": kinds["said"], "did": kinds["did"], "intent": kinds["intent"]},
    }


def extract_public(an: Analysis, e: dict) -> dict:
    out = dict(e)
    out.update(extract_state(an, e))
    out["words"] = len(norm(e.get("text", "")).split())
    return out


def transcript_state(an: Analysis, t: dict) -> str:
    v = next_version(an)
    cv = t.get("coded_with_version")
    if cv is None:
        return "uncoded"
    return "stale" if int(cv) < v else "current"


def coverage_json(an: Analysis) -> dict:
    parts = an.participants()
    pids = [p["id"] for p in parts]
    N = len(pids)
    codes = [code_public(an, c, pids) for c in sorted(an.live_codes(), key=lambda c: (c.get("parent") or c["id"], 0 if not c.get("parent") else 1, c["id"]))]
    # heatmap cells: code -> participant -> {extracts, kinds}
    cells: dict[str, dict[str, dict]] = {}
    for c in codes:
        fam = set(c["family"])
        row: dict[str, dict] = {}
        for e in an.extracts:
            if e["participant"] not in pids:
                continue
            if {an.resolve_code(x) for x in e.get("codes", [])} & fam:
                cell = row.setdefault(e["participant"], {"extracts": [], "kinds": {"said": 0, "did": 0, "intent": 0}})
                cell["extracts"].append(e["id"])
                cell["kinds"][e.get("kind", "said")] = cell["kinds"].get(e.get("kind", "said"), 0) + 1
        cells[c["id"]] = row
    all_top = sorted({an.resolve_code(c["id"]) for c in an.live_codes() if not c.get("parent")})
    participants = []
    for p in parts:
        exs = [e for e in an.extracts if e["participant"] == p["id"]]
        pcodes = set()
        for e in exs:
            for cid in e.get("codes", []):
                r = an.resolve_code(cid)
                cc = an.code(r)
                pcodes.add((cc.get("parent") or r) if cc else r)
        participants.append({
            "id": p["id"], "role": p.get("role"), "group": p.get("group"), "notes": p.get("notes"),
            "speakers": p.get("speakers") or [],
            "transcripts": [t["id"] for t in an.study.get("transcripts", []) if p["id"] in (t.get("participants") or [])],
            "extracts": len(exs), "distinct_codes": len(pcodes),
            "missing_top": [c for c in all_top if c not in pcodes],
        })
    transcripts = []
    for t in an.study.get("transcripts", []):
        exs = [e for e in an.extracts if e.get("transcript") == t["id"]]
        transcripts.append({
            "id": t["id"], "path": str(t.get("path") or ""), "participants": t.get("participants") or [],
            "kind": t.get("kind"), "extracts": len(exs),
            "new_extracts": sum(1 for e in exs if extract_state(an, e)["new"]),
            "coded_with_version": t.get("coded_with_version"), "state": transcript_state(an, t),
        })
    themes = []
    for th in an.themes["themes"]:
        fam = theme_family(an, th)
        pmap = participants_for_codes(an, fam)
        ps = [p for p in pids if p in pmap]
        themes.append({
            "id": th.get("id"), "name": th.get("name") or "", "parent": th.get("parent"),
            "status": th.get("status"), "in_paper": th.get("in_paper", "undecided"),
            "rq": th.get("rq"), "essence": th.get("essence") or "", "story": th.get("story") or "",
            "brief": th.get("brief") or "",
            "codes": th.get("codes") or [], "family": sorted(fam),
            "tensions": th.get("tensions") or [], "selected_extracts": th.get("selected_extracts") or [],
            "quote_spans": th.get("quote_spans") or {}, "reviewed": th.get("reviewed") or None,
            "participants": ps, "n": len(ps), "N": N,
            "extracts": sum(len(v) for k, v in pmap.items() if k in pids),
            # the agent's side of the theme: its claims (derived, so they can go stale), its case
            # for the codes it did not propose, and the errands the researcher has asked of it
            "claims": th.get("claims") or [],
            "claims_written": th.get("claims_written") or None,
            "claims_stale": claims_stale(an, th),
            "proposal": th.get("proposal") or None,
            "requests": [r for r in (th.get("requests") or []) if r.get("status") != "done"],
        })
    return {
        "study": an.study.get("study") or "",
        "approach": an.study.get("approach") or {},
        "paper": registered_papers(an),
        "framing": str(an.study.get("framing") or ""),
        "research_questions": an.study.get("research_questions") or [],
        "codebook_version": int(an.codebook.get("version", 1)),
        "codebook_revision": codebook_revision(an),
        "codebook_pending": codebook_pending(an),
        "codebook_next_version": next_version(an),
        "frozen": bool(an.codebook.get("frozen")),
        "N": N,
        "total_extracts": len(an.extracts),
        "codes": codes,
        "cells": cells,
        "participants": participants,
        "roster": an.study.get("participants", []),
        "transcripts": transcripts,
        "themes": themes,
        "zero_codes": [c["id"] for c in codes if c["n"] == 0],
        "silent_participants": [p["id"] for p in participants if p["extracts"] == 0],
    }


def theme_family(an: Analysis, th: dict) -> set[str]:
    """Every code a theme gathers, including its sub-themes' codes and children."""
    fam: set[str] = set()
    for c in th.get("codes") or []:
        fam |= code_family(an, an.resolve_code(c))
    for sub in an.themes["themes"]:
        if sub.get("parent") == th.get("id"):
            for c in sub.get("codes") or []:
                fam |= code_family(an, an.resolve_code(c))
    return fam


def codes_in_several_themes(an: Analysis) -> dict[str, list[str]]:
    """code id -> the live themes whose gathered codes include it, for every code more than one counts.

    A theme that gathers a parent gathers its children with it, so a child placed directly in one
    theme and reached through its parent in another counts toward both — `theme_family` counts it
    that way, and so must this. A child whose parent is already shared by the same themes is
    implied and left out. Only a theme's own `codes` are read, not its sub-themes': a sub-theme
    sharing with its parent theme is the structure, not a double placement."""
    where: dict[str, list[str]] = defaultdict(list)
    for th in an.themes["themes"]:
        if th.get("status") in ("merged", "dropped"):
            continue
        fam: set[str] = set()
        for cid in th.get("codes") or []:
            fam |= code_family(an, an.resolve_code(cid))
        for cid in sorted(fam):
            where[cid].append(str(th.get("id")))
    shared = {cid: tids for cid, tids in where.items() if len(tids) > 1}
    for cid in list(shared):
        parent = (an.code(cid) or {}).get("parent")
        if parent and shared.get(parent) == shared[cid]:
            del shared[cid]
    return shared


def shared_code_note(an: Analysis, cid: str, tids: list[str]) -> str:
    """How each theme comes to count a shared code: directly, or through a parent it gathers."""
    parts = []
    for tid in tids:
        th = an.theme(tid) or {}
        if cid in (th.get("codes") or []):
            parts.append(tid)
        else:
            parts.append(f"{tid} (via `{(an.code(cid) or {}).get('parent')}`)")
    return ", ".join(parts)


def claim_evidence(an: Analysis, th: dict) -> dict:
    """The numbers a claim rests on, computed from the theme's extracts — never typed."""
    pids = [p["id"] for p in an.participants()]
    fam = theme_family(an, th)
    pmap = participants_for_codes(an, fam)
    kinds: Counter = Counter()
    for e in an.extracts:
        if e.get("participant") in pids and {an.resolve_code(c) for c in e.get("codes", [])} & fam:
            kinds[e.get("kind", "said")] += 1
    return {"n": len([p for p in pids if p in pmap]), "N": len(pids),
            "said": kinds["said"], "did": kinds["did"], "intent": kinds["intent"],
            "extracts": sum(kinds.values()), "codes": sorted(fam), "computed": today()}


def claims_stale(an: Analysis, th: dict) -> list[str]:
    """Why a theme's claims no longer describe its evidence, if they do not.

    Claims are the agent's, derived from the extracts at the time of writing. When the codes
    or the extracts move, the claims are *stale* rather than wrong — and the difference is
    worth one line each, in the place the numbers are read."""
    claims = th.get("claims") or []
    if not claims:
        return []
    now = claim_evidence(an, th)
    reasons: list[str] = []
    for i, cl in enumerate(claims, 1):
        ev = cl.get("evidence") or {}
        if not ev:
            reasons.append(f"claim {i} carries no evidence line; rewrite it with `theme claim`")
            continue
        if (ev.get("n"), ev.get("N")) != (now["n"], now["N"]):
            reasons.append(f"claim {i} was written against {ev.get('n')}/{ev.get('N')} participants; the theme now has {now['n']}/{now['N']}")
        for k in ("said", "did", "intent"):
            if ev.get(k) is not None and int(ev.get(k) or 0) != now[k]:
                reasons.append(f"claim {i} was written when the theme had {ev.get(k)} `{k}` extract(s); it now has {now[k]}")
                break
        if ev.get("codes") is not None and sorted(ev.get("codes") or []) != now["codes"]:
            reasons.append(f"claim {i} was written when the theme gathered {', '.join(ev.get('codes') or []) or 'no codes'}; it now gathers {', '.join(now['codes']) or 'none'}")
    return reasons


def registered_papers(an: Analysis) -> list[dict]:
    """The paper drafts `study.yaml` names, resolved. Each entry is a path or `{path: ...}`."""
    out = []
    for raw in an.study.get("paper") or []:
        p = raw.get("path") if isinstance(raw, dict) else raw
        if not p:
            continue
        path = Path(str(p))
        abs_path = path if path.is_absolute() else (an.root / path).resolve()
        words = None
        if abs_path.exists() and abs_path.is_file():
            try:
                words = len(abs_path.read_text(encoding="utf-8", errors="replace").split())
            except OSError:
                words = None
        out.append({"path": str(p), "abs": str(abs_path), "exists": abs_path.is_file(), "words": words})
    return out


def dupes_json(an: Analysis) -> dict:
    """The same suspicions `dupes` prints, as structured pairs the tree can badge."""
    codes = an.live_codes()
    ex_by_code: dict[str, set[str]] = defaultdict(set)
    for e in an.extracts:
        for c in e.get("codes", []):
            ex_by_code[an.resolve_code(c)].add(e["id"])
    out = []
    for i, a in enumerate(codes):
        for b in codes[i + 1:]:
            if a.get("parent") == b["id"] or b.get("parent") == a["id"]:
                continue
            ta_, tb_ = token_set(f"{a['id']} {a.get('name','')}"), token_set(f"{b['id']} {b.get('name','')}")
            js = jaccard(ta_, tb_)
            if js >= 0.5 and (ta_ & tb_):
                out.append({"kind": "names", "a": a["id"], "b": b["id"], "score": round(js, 2), "shared": 0,
                            "text": f"names overlap ({js:.2f})"})
            ea, eb = ex_by_code.get(a["id"], set()), ex_by_code.get(b["id"], set())
            if ea and eb:
                jo = jaccard(ea, eb)
                if jo >= 0.5:
                    out.append({"kind": "extracts", "a": a["id"], "b": b["id"], "score": round(jo, 2),
                                "shared": len(ea & eb), "text": f"{len(ea & eb)} of {len(ea | eb)} extracts shared"})
                elif len(ea) >= 3 and ea <= eb:
                    out.append({"kind": "subset", "a": a["id"], "b": b["id"], "score": 1.0, "shared": len(ea),
                                "text": f"`{a['id']}` ({len(ea)}) is a strict subset of `{b['id']}` ({len(eb)})"})
                elif len(eb) >= 3 and eb <= ea:
                    out.append({"kind": "subset", "a": b["id"], "b": a["id"], "score": 1.0, "shared": len(eb),
                                "text": f"`{b['id']}` ({len(eb)}) is a strict subset of `{a['id']}` ({len(ea)})"})
            da, db = fold(a.get("definition") or ""), fold(b.get("definition") or "")
            if da and da == db:
                out.append({"kind": "identical-definition", "a": a["id"], "b": b["id"], "score": 1.0, "shared": 0,
                            "text": "identical definitions"})
    return {"suspicions": out, "live_codes": len(codes)}


def stale_rows(an: Analysis) -> list[dict]:
    # A transcript is stale against the codebook as it *stands* — pending edits included — not
    # against the last version mark, which is only made when the codebook is next applied.
    v = next_version(an)
    pending = bool(an.codebook.get("pending"))
    rows = []
    for t in an.study.get("transcripts", []):
        cv = t.get("coded_with_version")
        if cv is None:
            rows.append({"transcript": t["id"], "coded_with_version": None, "reason": "never coded",
                         "codes_since": [], "severity": "recode"})
        elif int(cv) < v:
            since = sorted({c["id"] for c in an.live_codes() if code_change_version(an, c["id"]) > int(cv)})
            reason = (f"coded with v{cv}; the codebook has unapplied changes that will make v{v}" if pending and int(cv) == v - 1
                      else f"coded with v{cv}, codebook is v{v}")
            rows.append({"transcript": t["id"], "coded_with_version": int(cv),
                         "reason": reason, "codes_since": since,
                         "severity": "recode" if since else "version-only"})
    return rows


def open_theme_requests(an: Analysis) -> list[dict]:
    """Every errand a researcher has asked of the agent from a theme, not yet closed."""
    out = []
    for th in an.themes["themes"]:
        for r in th.get("requests") or []:
            if r.get("status") != "done":
                out.append({"theme": th.get("id"), "name": th.get("name") or "", **r})
    return out


def stale_json(an: Analysis) -> dict:
    return {"codebook_version": int(an.codebook.get("version", 1)),
            "next_version": next_version(an),
            "pending": codebook_pending(an),
            "transcripts": len(an.study.get("transcripts", [])),
            "stale": stale_rows(an),
            "reread_requests": [r for r in (an.study.get("reread_requests") or []) if r.get("status") != "done"],
            "theme_requests": open_theme_requests(an)}


def collate_json(an: Analysis, target: str) -> dict:
    th = an.theme(target)
    if th:
        fam = theme_family(an, th)
        kind, title = "theme", f"{th['id']} {th.get('name','')}"
    else:
        if an.code(target) is None:
            raise SystemExit(f"{target} is neither a code nor a theme id")
        fam = code_family(an, an.resolve_code(target))
        kind, title = "code", target
    by_p: dict[str, list[dict]] = defaultdict(list)
    for e in an.extracts:
        if {an.resolve_code(c) for c in e.get("codes", [])} & fam:
            by_p[e["participant"]].append(e)
    groups = []
    for p in an.participants(None):
        pid = p["id"]
        if pid not in by_p:
            continue
        rows = sorted(by_p[pid], key=lambda e: (e.get("transcript") or "", int(e.get("line_start") or 0)))
        groups.append({"participant": pid, "role": p.get("role"), "extracts": [extract_public(an, e) for e in rows]})
    return {"target": target, "kind": kind, "title": title, "family": sorted(fam),
            "N": len(an.participants()), "participants": len([g for g in groups if g["role"] == "participant"]),
            "total": sum(len(g["extracts"]) for g in groups), "groups": groups}


def locate_span(turn_text: str, extract_text: str) -> tuple[int, int] | None:
    """Character offsets of an extract inside its turn, in normalised coordinates.

    The workbench highlights spans by offset rather than by re-searching in the
    browser, so this is the one place the match is computed — the same
    normalisation `annotate` uses, minus its regex escaping.
    """
    hay, needle = norm(turn_text), norm(extract_text)
    if not needle:
        return None
    i = hay.lower().find(needle.lower())
    if i < 0:
        return None
    return i, i + len(needle)


def transcript_json(an: Analysis, tid: str) -> dict:
    """One transcript as the review surface: turns, resolved speakers, coded spans."""
    t = an.transcript(tid)
    if t is None:
        raise SystemExit(f"unknown transcript {tid}")
    lines = an.transcript_lines(t)
    turns = parse_turns(lines)
    mine = [e for e in an.extracts if e.get("transcript") == tid]
    by_first_line: dict[int, list[dict]] = defaultdict(list)
    for e in mine:
        by_first_line[int(e.get("line_start") or 0)].append(e)
    dupe_codes = set()
    for s in dupes_json(an)["suspicions"]:
        dupe_codes.add(s["a"])
        dupe_codes.add(s["b"])
    out_turns = []
    unlocated: list[str] = []
    for idx, tr in enumerate(turns):
        text = norm(" ".join([tr["text"]]))
        p = an.participant_for_speaker(tr["speaker"])
        spans = []
        for e in sorted(by_first_line.get(tr["line"], []), key=lambda e: e["id"]):
            loc = locate_span(tr["text"], e.get("text", ""))
            if loc is None:
                unlocated.append(e["id"])
                spans.append({"extract": e["id"], "start": None, "end": None})
            else:
                spans.append({"extract": e["id"], "start": loc[0], "end": loc[1]})
        out_turns.append({
            "index": idx, "line": tr["line"], "end_line": tr["end_line"], "timestamp": tr["timestamp"],
            "speaker": tr["speaker"], "participant": (p or {}).get("id"), "role": (p or {}).get("role") or "unknown",
            "text": text, "spans": spans,
        })
    # consistency hints, so the eye lands where the coding was least certain
    line_of = {e["id"]: int(e.get("line_start") or 0) for e in mine}
    fam_of: dict[str, set[str]] = {}
    for e in mine:
        tops = set()
        for cid in e.get("codes", []):
            c = an.code(an.resolve_code(cid)) or {}
            tops.add(c.get("parent") or an.resolve_code(cid))
        fam_of[e["id"]] = tops
    turn_index = {tr["line"]: i for i, tr in enumerate(turns)}
    extracts = []
    for e in mine:
        hints = []
        for cid in e.get("codes", []):
            c = an.code(cid)
            if c is None:
                hints.append({"kind": "unknown-code", "text": f"`{cid}` is not in the codebook"})
            elif c.get("status") == "candidate":
                hints.append({"kind": "candidate-code", "text": f"`{cid}` is still a candidate"})
            elif c.get("status") == "merged":
                hints.append({"kind": "merged-code", "text": f"`{cid}` was merged into `{c.get('merged_into')}`"})
            elif c.get("status") == "retired":
                hints.append({"kind": "retired-code", "text": f"`{cid}` is retired"})
            if cid in dupe_codes:
                hints.append({"kind": "dupe", "text": f"`{cid}` is in a duplicate suspicion"})
        if e["id"] in unlocated:
            hints.append({"kind": "unlocated", "text": "text not found in its turn; fix the locator or re-trim"})
        mi = turn_index.get(line_of.get(e["id"], -1))
        if mi is not None:
            for other in mine:
                if other["id"] == e["id"]:
                    continue
                oi = turn_index.get(line_of.get(other["id"], -1))
                if oi is None or abs(oi - mi) != 1:
                    continue
                if fam_of[e["id"]] & fam_of[other["id"]] and set(e.get("codes", [])) != set(other.get("codes", [])):
                    hints.append({"kind": "family-adjacent",
                                  "text": f"{other['id']} on the neighbouring turn shares a family with different codes"})
                    break
        pub = extract_public(an, e)
        pub["hints"] = hints
        extracts.append(pub)
    pids = [p["id"] for p in an.participants()]
    codes = {c["id"]: code_public(an, c, pids) for c in an.codebook["codes"]}
    frames = frame_index(an, t)
    return {
        "transcript": {
            "id": t["id"], "path": str(t.get("path") or ""), "abs_path": str(an.transcript_path(t)),
            "participants": t.get("participants") or [], "kind": t.get("kind"),
            "coded_with_version": t.get("coded_with_version"), "state": transcript_state(an, t),
            "lines": len(lines), "turns": len(turns),
        },
        "turns": out_turns,
        "extracts": extracts,
        "codes": codes,
        "frames": frames,
        "stats": {
            "extracts": len(mine),
            "new": sum(1 for e in extracts if e["new"]),
            "kinds": {k: sum(1 for e in mine if e.get("kind") == k) for k in ("said", "did", "intent")},
            "unlocated": sorted(set(unlocated)),
        },
    }


def frame_index(an: Analysis, t: dict) -> dict:
    """The `watch-recording` frame grid beside a transcript, if there is one.

    Frames are named HH-MM-SS.jpg one folder up from the transcript; the workbench
    hovers a timestamp and asks for the nearest frame at or before it.
    """
    d = an.transcript_path(t).parent / "video-snapshots"
    if not d.is_dir():
        return {"dir": None, "frames": []}
    rows = []
    for f in sorted(d.iterdir()):
        m = re.match(r"^(?:exact-)?(\d{2})-(\d{2})-(\d{2})\.(jpg|jpeg|png|webp)$", f.name, flags=re.I)
        if not m:
            continue
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        rows.append({"file": f.name, "timestamp": f"{m.group(1)}:{m.group(2)}:{m.group(3)}", "seconds": secs,
                     "exact": f.name.lower().startswith("exact-")})
    rows.sort(key=lambda r: (r["seconds"], r["exact"]))
    return {"dir": str(d), "frames": rows}


def transcript_files(an: Analysis, t: dict) -> dict:
    """Where a transcript and its frame grid live, for the daemon to serve them from."""
    try:
        path = an.transcript_path(t)
    except Exception:  # a bad path is validate's problem, not the viewer's
        return {"abs_path": None, "frames_dir": None}
    frames = path.parent / "video-snapshots"
    return {"abs_path": str(path), "frames_dir": str(frames) if frames.is_dir() else None}


def spread_json(an: Analysis) -> dict:
    """Attribution spread over the quotes chosen for the paper, with the skill's warnings."""
    pids = [p["id"] for p in an.participants()]
    per_participant: dict[str, list[dict]] = {p: [] for p in pids}
    rows = []
    warnings = []
    for th in an.themes["themes"]:
        if th.get("in_paper") == "no" or th.get("status") in ("dropped", "merged"):
            continue
        sel = th.get("selected_extracts") or []
        kinds = Counter()
        for eid in sel:
            e = an.extract(eid)
            if not e:
                warnings.append({"kind": "missing-extract", "text": f"{th.get('id')} selects {eid}, which no longer exists"})
                continue
            kinds[e.get("kind", "said")] += 1
            per_participant.setdefault(e["participant"], []).append({"theme": th.get("id"), "extract": eid})
        fam = theme_family(an, th)
        available = Counter()
        for e in an.extracts:
            if {an.resolve_code(c) for c in e.get("codes", [])} & fam:
                available[e.get("kind", "said")] += 1
        rows.append({"theme": th.get("id"), "name": th.get("name") or "", "in_paper": th.get("in_paper", "undecided"),
                     "selected": len(sel), "kinds": dict(kinds), "available_kinds": dict(available),
                     "tensions": len(th.get("tensions") or [])})
        if available["did"] and not kinds["did"]:
            warnings.append({"kind": "no-did-quote", "theme": th.get("id"),
                             "text": f"{th.get('id')} has {available['did']} `did` extract(s) but no `did` quote selected"})
        if sel and not (th.get("tensions") or []):
            warnings.append({"kind": "no-tension", "theme": th.get("id"),
                             "text": f"{th.get('id')} has quotes but no tension recorded"})
    for pid, qs in per_participant.items():
        if len(qs) > 3:
            warnings.append({"kind": "over-quoted", "participant": pid,
                             "text": f"{pid} is quoted {len(qs)} times across the paper"})
    unquoted = [p for p in pids if not per_participant.get(p)]
    if unquoted:
        warnings.append({"kind": "unquoted", "text": "quoted nowhere: " + ", ".join(unquoted)})
    return {"themes": rows, "per_participant": {k: v for k, v in per_participant.items()},
            "unquoted": unquoted, "warnings": warnings}


def theme_previews_json(an: Analysis, inbox: list[dict]) -> dict[str, dict]:
    """What each staged `new-theme` would be, counted the way a theme row is: the codes it
    names (unknown ones listed, not counted), their family, the participants it would cover,
    its extracts. The numbers for a theme that does not exist yet come from here, so the
    workbench can draw the proposal on the board without counting anything itself."""
    pids = [p["id"] for p in an.participants()]
    N = len(pids)
    out: dict[str, dict] = {}
    for o in inbox:
        if o.get("op") != "new-theme" or not o.get("id"):
            continue
        wanted = _as_list((o.get("args") or {}).get("codes"))
        # a code merged since the proposal was staged counts as its target, and is reported so
        known: list[str] = []
        renamed: list[dict] = []
        for c in wanted:
            if an.code(c) is None:
                continue
            live = an.resolve_code(c)
            if live != c:
                renamed.append({"from": c, "to": live})
            if live not in known:
                known.append(live)
        fam: set[str] = set()
        for c in known:
            fam |= code_family(an, c)
        pmap = participants_for_codes(an, fam)
        ps = [p for p in pids if p in pmap]
        out[str(o["id"])] = {
            "codes": known, "unknown": [c for c in wanted if an.code(c) is None], "renamed": renamed, "family": sorted(fam),
            "participants": ps, "n": len(ps), "N": N,
            "extracts": sum(len(v) for k, v in pmap.items() if k in pids),
        }
    return out


RECENT_APPLIED = 30


def recent_applied(an: Analysis, limit: int = RECENT_APPLIED) -> list[dict]:
    """The last applied operations across every applied log, oldest first, in the order they were
    applied: the logs are dated and append-only, so that is the order of their lines. Not id
    order: an accepted proposal keeps the id it was staged under, which can be far older than the
    moment it took effect. What the History view's "Recent changes" and the notice of someone
    else's change read. Archived threads are not changes."""
    rows = []
    for path in applied_log_paths(an):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(o, dict) and o.get("status") == "applied":
                rows.append(o)
    out = []
    for o in rows[-limit:] if limit > 0 else []:
        result = o.get("result")
        out.append({"id": o.get("id"), "at": o.get("applied_at") or o.get("at"), "by": o.get("by"),
                    "who": o.get("who"), "op": o.get("op"), "target": o.get("target"),
                    "result": str(result)[:200] if result is not None else None,
                    "proposed_by": o.get("proposed_by")})
    return out


def bundle_json(an: Analysis) -> dict:
    """Everything a workbench tab needs on load, in one process."""
    cov = coverage_json(an)
    memos = (an.root / "memos.md")
    applied = sorted((an.root / "reviews").glob("*-applied.jsonl")) if (an.root / "reviews").is_dir() else []
    inbox = annotate_claims(read_inbox(an))
    return {
        **cov,
        "root": str(an.root.resolve()),
        "dupes": dupes_json(an)["suspicions"],
        "cooccur": cooccur_json(an),
        "stale": stale_json(an),
        "extracts_all": [extract_public(an, e) for e in an.extracts],
        "changelog": an.codebook.get("changelog") or [],
        "inbox": inbox,
        "theme_previews": theme_previews_json(an, inbox),
        "spread": spread_json(an),
        "memos": memos.read_text(encoding="utf-8") if memos.exists() else "",
        "transcript_files": {t["id"]: transcript_files(an, t) for t in an.study.get("transcripts", [])},
        "applied_logs": [p.name for p in applied],
        "recent_applied": recent_applied(an),
        "frozen": bool(an.codebook.get("frozen")),
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
    }


# ======================================================================= inbox
# The workbench never writes a data file. Every gesture it makes lands here as one
# typed operation, and `apply` is the only thing that touches the analysis: the
# script stays the single writer, the cascades run in one place, and the applied
# log is the audit trail of the review itself.
INBOX_NAME = "inbox.jsonl"
LOCK_NAME = ".inbox.lock"
APPLY_LOCK_NAME = ".apply.lock"
LOCK_STALE_SECONDS = 10.0
# A claim (or an apply lock) left behind by a killed run is released after this, so a crash
# cannot strand the researcher's feedback in a state nothing will pick up again.
CLAIM_STALE_MINUTES = 15


class OpError(Exception):
    """A staged operation that cannot be applied as written."""


WHO_MAX = 40


def clean_who(v) -> str | None:
    """The display name of the person behind a row (`who`), or None.

    `by` says researchers or agent and the logic branches on it; `who` says which researcher
    and must never change how an operation is treated, so anything doubtful is dropped rather
    than repaired: not a string, empty, or longer than 40 characters once control and format
    characters are removed and whitespace is collapsed. The shaping is the daemon's (NFKC
    first), so a name reads the same whichever of the two cleaned it."""
    if not isinstance(v, str):
        return None
    import unicodedata

    # A lone surrogate (JSON can carry one) cannot be written as UTF-8: the applied log's write
    # would fail after the data files were saved. Doubtful, so dropped.
    if any(unicodedata.category(ch) == "Cs" for ch in v):
        return None
    s = unicodedata.normalize("NFKC", v)
    s = "".join(ch for ch in s if unicodedata.category(ch) not in ("Cc", "Cf") or ch.isspace())
    s = re.sub(r"\s+", " ", s).strip()
    return s if 1 <= len(s) <= WHO_MAX else None


def inbox_path(an: Analysis) -> Path:
    return an.root / INBOX_NAME


def _lock_path(an: Analysis, name: str = LOCK_NAME) -> Path:
    return an.root / name


def _lock_holder(path: Path) -> dict:
    """Who holds this lock, tolerating a file written by an older version of the script.

    The current format is `{"pid": N, "token": "...", "at": "..."}`. A file holding just a
    pid (the first version) still identifies its owner, which is what the liveness check
    needs; anything unreadable leaves the pid unknown and falls back to the age rule.
    """
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError):
        return {}
    try:
        parsed = json.loads(text or "{}")
    except json.JSONDecodeError:
        return {"pid": int(text)} if text.isdigit() else {}
    if isinstance(parsed, int):
        return {"pid": parsed}
    return parsed if isinstance(parsed, dict) else {}


def _alive(pid: int) -> bool:
    """Is that process still running? (Signal 0 asks without sending anything.)"""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # someone else's process, but it exists


_HELD: dict[str, str] = {}   # lock name -> the token this process wrote


def take_lock(an: Analysis, name: str = LOCK_NAME, stale_seconds: float = LOCK_STALE_SECONDS,
              timeout: float = 5.0, whose: str = "another process") -> Path:
    """A cross-process advisory lock, so the daemon and the script never interleave.

    A create-exclusive file holding the owner's pid and a token. Two rules keep it honest:
    a lock is only stolen when it is older than `stale_seconds` **and** its owning process
    is gone (so a writer that is merely slow, paused, or resuming from sleep keeps its
    lock), and it is only released by the process whose token is in the file (so a writer
    whose lock *was* stolen cannot delete its successor's).
    """
    import secrets
    import time

    path = _lock_path(an, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.write(fd, json.dumps({"pid": os.getpid(), "token": token,
                                     "at": dt.datetime.now().isoformat(timespec="seconds")}).encode())
            os.close(fd)
            _HELD[name] = token
            return path
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                continue
            holder = _lock_holder(path)
            pid = int(holder.get("pid") or 0)
            if age > stale_seconds and not _alive(pid):
                # Take the stale file out of the way by *renaming* it, which is atomic: if
                # two contenders both saw it, only one rename succeeds, and the loser loops
                # round to find either no lock or the winner's live one. Unlinking here
                # instead would let the loser delete the winner's fresh lock.
                gone = path.with_name(f"{path.name}.stale-{token}")
                try:
                    path.replace(gone)
                    gone.unlink()
                except (FileNotFoundError, OSError):
                    pass
                continue
            if time.time() > deadline:
                who = f"{whose} (pid {pid})" if pid else whose
                raise SystemExit(
                    f"{path.name} is held by {who}. Wait for it to finish"
                    + (f"; if that process is gone, delete {path}." if stale_seconds > 60 else ", then try again.")
                )
            time.sleep(0.05)


def release_lock(an: Analysis, name: str = LOCK_NAME) -> None:
    """Release only our own lock: if it was stolen, the file now belongs to someone else."""
    path = _lock_path(an, name)
    mine = _HELD.pop(name, None)
    if not path.exists():
        return
    if mine is not None and _lock_holder(path).get("token") != mine:
        return   # ours was stolen; this file belongs to whoever took it
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def inbox_lock(an: Analysis, timeout: float = 5.0):
    return take_lock(an, LOCK_NAME, LOCK_STALE_SECONDS, timeout)


def inbox_unlock(an: Analysis) -> None:
    release_lock(an, LOCK_NAME)


def apply_lock(an: Analysis, timeout: float = 1.0):
    """Held for a whole pass: two passes must not load, mutate and rewrite the same
    analysis files from different snapshots, or the later save silently wins."""
    return take_lock(an, APPLY_LOCK_NAME, CLAIM_STALE_MINUTES * 60.0, timeout=timeout,
                     whose="another `apply` on this folder")


def apply_unlock(an: Analysis) -> None:
    release_lock(an, APPLY_LOCK_NAME)


def stale_claim(o: dict) -> bool:
    """An `applying` row whose claiming run is long gone."""
    if o.get("status") != "applying":
        return False
    try:
        claimed = dt.datetime.fromisoformat(str(o.get("claimed_at")))
    except (TypeError, ValueError):
        return True
    return claimed < dt.datetime.now() - dt.timedelta(minutes=CLAIM_STALE_MINUTES)


def annotate_claims(rows: list[dict]) -> list[dict]:
    """For *display*: report a dead claim as stalled without writing anything.

    `apply` is what persists this (`flag_stale_claims`), but `inbox` is the command the
    agent runs first, and the workbench reads the same rows — neither should call a claim
    from a run that died fifteen minutes ago "in flight".
    """
    out = []
    for o in rows:
        if stale_claim(o):
            o = {**o, "status": "stalled",
                 "error": o.get("error") or ("an earlier `apply` died holding this claim; it may or may not have "
                                             "taken effect. Check the data, then apply it again by id, or drop it.")}
        out.append(o)
    return out


def read_inbox(an: Analysis) -> list[dict]:
    """Every line in the inbox. A line that will not parse comes back as `malformed`, so it
    is reported rather than silently skipped, and is never selected for applying."""
    path = inbox_path(an)
    if not path.exists():
        return []
    ops = []
    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            ops.append(json.loads(line))
        except json.JSONDecodeError as exc:
            # Keep the line whole: `write_inbox` re-emits it verbatim and the id counter
            # scans it, so a truncated `{"id":"op-0042"...` neither vanishes on the next
            # rewrite nor gets handed out again. Only the display truncates.
            ops.append({"id": f"op-bad-{n}", "op": "?", "status": "malformed", "error": str(exc), "raw": line})
    return ops


def applied_log_paths(an: Analysis) -> list[Path]:
    d = an.root / "reviews"
    return sorted(d.glob("*-applied.jsonl")) if d.is_dir() else []


def rejected_log_paths(an: Analysis) -> list[Path]:
    d = an.root / "reviews"
    return sorted(d.glob("*-rejected.jsonl")) if d.is_dir() else []


OP_ID_RE = re.compile(r"op-(\d+)")


def next_op_id(an: Analysis, existing: list[dict] | None = None) -> str:
    """The next free operation id. Ids are never reused, so this looks at the inbox, every
    applied log and every rejected log — and at the raw text of a line that would not parse,
    since a truncated `{"id":"op-0042"...` still spent that number."""
    top = 0
    raw_texts: list[str] = []
    rows = list(existing if existing is not None else read_inbox(an))
    for path in applied_log_paths(an) + rejected_log_paths(an):
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    raw_texts.append(line)   # only an unparseable line needs a raw scan
        except OSError:
            continue
    for o in rows:
        m = re.fullmatch(r"op-(\d+)", str(o.get("id", "")))
        if m:
            top = max(top, int(m.group(1)))
        if o.get("raw"):
            raw_texts.append(str(o["raw"]))
    for text in raw_texts:
        for m in OP_ID_RE.finditer(text):
            top = max(top, int(m.group(1)))
    return f"op-{top + 1:04d}"


def append_inbox(an: Analysis, op: dict) -> dict:
    """Append one operation under the lock, assigning its id."""
    inbox_lock(an)
    try:
        existing = read_inbox(an)
        op = dict(op)
        op.setdefault("at", dt.datetime.now().isoformat(timespec="minutes"))
        op.setdefault("by", "agent")
        op.setdefault("status", "pending")
        op["id"] = op.get("id") or next_op_id(an, existing)
        with inbox_path(an).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(op, ensure_ascii=False, default=json_safe) + "\n")
        return op
    finally:
        inbox_unlock(an)


def _inbox_line(o: dict) -> str:
    """A row as one line: a line that never parsed goes back exactly as it came."""
    if o.get("status") == "malformed" and o.get("raw"):
        return str(o["raw"])
    return json.dumps(o, ensure_ascii=False, default=json_safe)


def write_inbox(an: Analysis, rows: list[dict]) -> None:
    """Replace the inbox with these rows, atomically.

    Call it under the lock, having read the file inside the same lock: every writer (this
    script and the daemon) does a full read-modify-write, so no writer has to reason about
    byte offsets in a file another one may have rewritten underneath it.
    """
    path = inbox_path(an)
    body = "".join(_inbox_line(o) + "\n" for o in rows)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def applied_ids(an: Analysis) -> set[str]:
    """Every operation id that reached an applied log."""
    out: set[str] = set()
    for path in applied_log_paths(an):
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    out.add(str(json.loads(line).get("id")))
                except json.JSONDecodeError:
                    continue
        except OSError:
            continue
    return out


def flag_stale_claims(an: Analysis, rows: list[dict]) -> tuple[list[str], list[str]]:
    """Deal with claims an earlier `apply` never finished — without guessing.

    A claim whose id is already in an applied log completed; the run died before it could
    tidy the inbox, so the row is dropped. Any other stale claim is marked `stalled` rather
    than handed back as pending: whether it took effect is exactly the sort of question this
    skill refuses to answer on the researcher's behalf, and re-running `new-theme` or
    `new-extract` blind would duplicate it. `apply <id>` re-runs one deliberately.
    """
    cutoff = dt.datetime.now() - dt.timedelta(minutes=CLAIM_STALE_MINUTES)
    done = applied_ids(an)
    stalled, completed = [], []
    for o in list(rows):
        if o.get("status") != "applying":
            continue
        try:
            claimed = dt.datetime.fromisoformat(str(o.get("claimed_at")))
        except (TypeError, ValueError):
            claimed = None
        if claimed is not None and claimed >= cutoff:
            continue  # another apply is running right now
        oid = str(o.get("id"))
        if oid in done:
            rows.remove(o)
            completed.append(oid)
        else:
            o["status"] = "stalled"
            o["error"] = ("an earlier `apply` died holding this claim; it may or may not have taken effect. "
                          f"Check the data, then `apply {oid}` to run it again or drop it in the workbench.")
            stalled.append(oid)
    return stalled, completed


def archive_ops(an: Analysis, ops: list[dict]) -> Path:
    d = an.root / "reviews"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{today()}-applied.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        for o in ops:
            fh.write(json.dumps(o, ensure_ascii=False, default=json_safe) + "\n")
    return path


# ---------------------------------------------------------------- op schema
# view -> what the gesture was; op -> what it does; every op names the ta.py path
# that executes it, so the workbench cannot invent an operation the script has no
# way to perform.
OP_SPECS: dict[str, dict] = {
    # transcript view
    "recode":        {"view": "transcript", "target": "extract", "required": [], "optional": ["add", "remove", "set"]},
    "set-kind":      {"view": "transcript", "target": "extract", "required": ["kind"], "optional": []},
    "set-context":   {"view": "transcript", "target": "extract", "required": [], "optional": ["context"]},
    "set-note":      {"view": "transcript", "target": "extract", "required": [], "optional": ["note"]},
    "retrim":        {"view": "transcript", "target": "extract", "required": [], "optional": ["from", "to", "start", "end", "turn_line"]},
    "drop":          {"view": "transcript", "target": "extract", "required": [], "optional": []},
    "new-extract":   {"view": "transcript", "target": "none", "required": ["transcript", "codes"],
                      "optional": ["line_start", "line_end", "lines", "from", "to", "start", "end", "kind", "context", "note"]},
    "highlight":     {"view": "transcript", "target": "extract", "required": [], "optional": ["reason"]},
    "mark-reviewed": {"view": "transcript", "target": "none", "required": [], "optional": ["transcript", "extracts", "codes", "themes"]},
    # codebook view
    "code-status":   {"view": "codebook", "target": "code", "required": ["status"], "optional": []},
    "set-field":     {"view": "codebook", "target": "code", "required": ["field", "value"], "optional": ["old", "force"]},
    "reparent":      {"view": "codebook", "target": "code", "required": [], "optional": ["parent"]},
    "rename-code":   {"view": "codebook", "target": "code", "required": ["new_id"], "optional": []},
    "merge-code":    {"view": "codebook", "target": "code", "required": ["into"], "optional": ["why"]},
    "split-code":    {"view": "codebook", "target": "code", "required": ["new_id", "extracts"], "optional": ["name", "definition", "include", "exclude"]},
    "new-code":      {"view": "codebook", "target": "none", "required": ["id", "definition"], "optional": ["name", "parent", "include", "exclude", "tags"]},
    # coverage view
    "reread-request": {"view": "coverage", "target": "none", "required": ["transcript"], "optional": ["code", "note"]},
    # themes view
    # a proposal carries its case — the codes it would gather, the story, two extracts that show
    # it (`examples`) and the one that complicates it (`tensions`) — so it can be judged in the
    # drawer and on the board before the theme exists
    "new-theme":      {"view": "themes", "target": "none", "required": ["name"],
                       "optional": ["parent", "rq", "essence", "brief", "story", "id", "codes", "examples", "tensions"]},
    "assign-theme":   {"view": "themes", "target": "code", "required": [], "optional": ["theme", "why", "add", "from"]},
    "set-theme-field": {"view": "themes", "target": "theme", "required": ["field", "value"], "optional": ["old", "force"]},
    "merge-theme":    {"view": "themes", "target": "theme", "required": ["into"], "optional": []},
    # status -> dropped, codes back to unplaced, the record kept; `theme set TH1 status candidate` restores it
    "drop-theme":     {"view": "themes", "target": "theme", "required": [], "optional": ["why"]},
    "set-tension":    {"view": "themes", "target": "theme", "required": [], "optional": ["add", "remove"]},
    # the errand from the board: "propose the codes that belong here" / "draft the claims"
    "theme-request":  {"view": "themes", "target": "theme", "required": ["kind"], "optional": ["note"]},
    # the agent's one-paragraph reading of the paper draft, shown above the board; the
    # researcher corrects it here, the agent writes it with `paper --framing`
    "set-framing":    {"view": "themes", "target": "none", "required": ["value"], "optional": ["old", "force"]},
    # quotes view
    "select-quote":   {"view": "quotes", "target": "theme", "required": ["extract"], "optional": ["at"]},
    "deselect-quote": {"view": "quotes", "target": "theme", "required": ["extract"], "optional": []},
    "quote-span":     {"view": "quotes", "target": "theme", "required": ["extract"], "optional": ["from", "to", "start", "end", "clear"]},
    # study view
    "set-participant": {"view": "study", "target": "participant", "required": [], "optional": ["id", "role", "group", "notes", "speakers"]},
    "set-transcript":  {"view": "study", "target": "transcript", "required": [], "optional": ["participants", "kind"]},
    "set-stance":      {"view": "study", "target": "none", "required": ["field", "value"], "optional": []},
    "set-rq":          {"view": "study", "target": "none", "required": ["id", "text"], "optional": []},
    # threads: a conversation, never "applied"
    "comment":        {"view": "any", "target": "any", "required": ["text"], "optional": []},
    # `about` is set by `apply` when a thread's target is re-pointed from an operation id to
    # the id of the thing that operation created; it records what it used to point at.
    "reply":          {"view": "any", "target": "thread", "required": ["text"], "optional": []},
}
THREAD_OPS = {"comment", "reply"}
CODEBOOK_OPS = {"code-status", "set-field", "reparent", "rename-code", "merge-code", "split-code", "new-code"}
# Arguments that are prose or an id wherever they appear: a number or an object there is saved as
# it is by a handler that expected text, and breaks the next `validate`.
TEXT_ARGS = {"definition", "include", "exclude", "name", "why", "note", "text", "essence", "brief", "story",
             "new_id", "into", "context", "group", "notes"}


def writable_text(value) -> bool:
    """Whether this value can be written to the data files, which are UTF-8: JSON can carry a lone
    surrogate (half of an emoji cut in two), and Python holds one happily until the write."""
    try:
        json.dumps(value, ensure_ascii=False, default=json_safe).encode("utf-8")
    except (UnicodeEncodeError, TypeError, ValueError):
        return False
    return True


def validate_op(an: Analysis, op: dict) -> list[str]:
    """Structural check of one staged operation: the workbench's lint."""
    problems = []
    name = op.get("op")
    spec = OP_SPECS.get(str(name))
    if spec is None:
        return [f"unknown op {name!r}"]
    args = op.get("args") or {}
    if not isinstance(args, dict):
        return [f"{op.get('id')}: args must be an object"]
    if not writable_text(op):      # the whole row is what the applied log will hold, `by` and `id` included
        return [f"{op.get('id')!r} ({name}): holds text that is not valid Unicode (half of a character); retype it"]
    for key in sorted(TEXT_ARGS & set(args)):
        if args[key] is not None and not isinstance(args[key], str):
            problems.append(f"{op.get('id')} ({name}): {key} must be text")
    for key in spec["required"]:
        if args.get(key) in (None, "", []):
            problems.append(f"{op.get('id')} ({name}): missing arg {key}")
    unknown = [k for k in args if k not in spec["required"] and k not in spec["optional"]]
    if unknown:
        problems.append(f"{op.get('id')} ({name}): unknown arg(s) {', '.join(sorted(unknown))}")
    if name == "new-theme":
        for cid in _as_list(args.get("codes")):
            if an.code(cid) is None:
                problems.append(f"{op.get('id')} ({name}): no code {cid}")
        for key in ("examples", "tensions"):
            for eid in _as_list(args.get(key)):
                if an.extract(eid) is None:
                    problems.append(f"{op.get('id')} ({name}): no extract {eid}")
    tgt, kind = op.get("target"), spec["target"]
    if kind == "none":
        pass
    elif not tgt:
        problems.append(f"{op.get('id')} ({name}): needs a target")
    elif kind == "extract" and an.extract(tgt) is None:
        problems.append(f"{op.get('id')} ({name}): no extract {tgt}")
    elif kind == "code" and an.code(tgt) is None:
        problems.append(f"{op.get('id')} ({name}): no code {tgt}")
    elif kind == "theme" and an.theme(tgt) is None:
        problems.append(f"{op.get('id')} ({name}): no theme {tgt}")
    elif kind == "participant" and an.participant(tgt) is None:
        problems.append(f"{op.get('id')} ({name}): no participant {tgt}")
    elif kind == "transcript" and an.transcript(tgt) is None:
        problems.append(f"{op.get('id')} ({name}): no transcript {tgt}")
    return problems


# ------------------------------------------------------------- op handlers
def _need_extract(an: Analysis, op: dict) -> dict:
    e = an.extract(op.get("target"))
    if e is None:
        raise OpError(f"no extract {op.get('target')}")
    return e


def _need_code(an: Analysis, cid: str) -> dict:
    c = an.code(cid)
    if c is None:
        raise OpError(f"no code {cid}")
    return c


def _need_theme(an: Analysis, tid: str) -> dict:
    th = an.theme(tid)
    if th is None:
        raise OpError(f"no theme {tid}")
    return th


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return [str(x) for x in v]


def _touch(an: Analysis, e: dict, op: dict, ctx: dict) -> None:
    """Stamp an extract as changed, and as reviewed when the researcher changed it.

    A correction the researcher made is a review of that extract. A change the agent made
    is not, so it drops the stamp and the extract comes back as new in the next pass.
    """
    e["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    if op.get("by", "user") == "user":
        e["reviewed"] = stamped(ctx, {"at": e["updated"], "version": ctx_version(an, ctx)})
    else:
        e.pop("reviewed", None)
    ctx["extracts"] = True


def _check_codes(an: Analysis, cids: list[str]) -> list[str]:
    out = []
    for cid in cids:
        c = an.code(cid)
        if c is None:
            raise OpError(f"unknown code {cid}")
        if c.get("status") == "retired":
            raise OpError(f"code {cid} is retired")
        out.append(an.resolve_code(cid))
    return out


def op_recode(an, op, ctx):
    e = _need_extract(an, op)
    a = op.get("args") or {}
    codes = set(e.get("codes", []))
    if a.get("set"):
        codes = set(_check_codes(an, _as_list(a["set"])))
    if a.get("add"):
        codes |= set(_check_codes(an, _as_list(a["add"])))
    if a.get("remove"):
        codes -= set(_as_list(a["remove"]))
    if not codes:
        raise OpError("that would leave the extract with no codes; drop it instead, or say which code replaces them")
    before = sorted(e.get("codes", []))
    e["codes"] = sorted(codes)
    _touch(an, e, op, ctx)
    return f"{e['id']}: codes {', '.join(before) or '(none)'} -> {', '.join(e['codes'])}"


def op_set_kind(an, op, ctx):
    e = _need_extract(an, op)
    kind = (op.get("args") or {}).get("kind")
    if kind not in EXTRACT_KINDS:
        raise OpError("kind must be said | did | intent")
    before = e.get("kind")
    e["kind"] = kind
    _touch(an, e, op, ctx)
    return f"{e['id']}: kind {before} -> {kind}"


def op_set_context(an, op, ctx):
    e = _need_extract(an, op)
    e["context"] = (op.get("args") or {}).get("context") or None
    _touch(an, e, op, ctx)
    return f"{e['id']}: context set"


def op_set_note(an, op, ctx):
    e = _need_extract(an, op)
    e["note"] = (op.get("args") or {}).get("note") or None
    _touch(an, e, op, ctx)
    return f"{e['id']}: note set"


def op_retrim(an, op, ctx):
    """Re-cut an extract's boundary inside its own turn, keeping its id.

    The new text is sliced out of the transcript by this function, never sent in:
    the workbench passes offsets into the same normalised turn text it was given.
    """
    e = _need_extract(an, op)
    a = op.get("args") or {}
    offsets = None
    if a.get("start") is not None and a.get("end") is not None:
        offsets = (int(a["start"]), int(a["end"]))
    if offsets is None and not (a.get("from") or a.get("to")):
        raise OpError("retrim needs either start/end offsets or from/to text")
    # Offsets only mean something inside the turn they were measured in. The workbench
    # sends the turn it took the selection from; if that is not this extract's own turn,
    # the offsets would cut an unrelated (but perfectly verbatim) slice.
    if a.get("turn_line") is not None:
        tl = int(a["turn_line"])
        if not (int(e["line_start"]) <= tl <= int(e["line_end"]) or tl == int(e["line_start"])):
            raise OpError(
                f"the selection came from line {tl}, but {e['id']} sits at "
                f"{e['transcript']}:{e['line_start']}-{e['line_end']}; select inside the extract's own turn"
            )
    fresh = build_extract(
        an, e["transcript"], int(e["line_start"]), int(e["line_end"]), list(e.get("codes") or []),
        kind=e.get("kind") or "said", frm=a.get("from"), to=a.get("to"), participant=e.get("participant"),
        allow_non_participant=True, offsets=offsets,
    )
    before = e["text"]
    if fold(before) == fold(fresh["text"]):
        return f"{e['id']}: boundary unchanged"
    e["text"] = fresh["text"]
    e["timestamp"] = fresh["timestamp"]
    _touch(an, e, op, ctx)
    return f"{e['id']}: re-trimmed to {len(e['text'].split())} words"


def op_drop(an, op, ctx):
    e = _need_extract(an, op)
    eid = e["id"]
    an._extracts = [x for x in an.extracts if x.get("id") != eid]
    for th in an.themes["themes"]:
        for key in ("selected_extracts", "tensions"):
            if th.get(key):
                th[key] = [x for x in th[key] if x != eid]
        if (th.get("quote_spans") or {}).pop(eid, None) is not None:
            ctx["themes"] = True
    for c in an.codebook["codes"]:
        if c.get("examples"):
            c["examples"] = [x for x in c["examples"] if x != eid]
    ctx["extracts"] = ctx["themes"] = ctx["codebook_meta"] = True
    return f"{eid}: dropped ({op.get('note') or 'no reason given'})"


def op_new_extract(an, op, ctx):
    a = op.get("args") or {}
    if a.get("lines"):
        ls, le = parse_lines_arg(str(a["lines"]))
    else:
        ls = int(a.get("line_start") or 0)
        le = int(a.get("line_end") or ls)
    offsets = None
    if a.get("start") is not None and a.get("end") is not None:
        offsets = (int(a["start"]), int(a["end"]))
    ex = build_extract(
        an, str(a["transcript"]), ls, le, _as_list(a["codes"]), kind=a.get("kind") or "said",
        frm=a.get("from"), to=a.get("to"), context=a.get("context"), note=a.get("note"), offsets=offsets,
    )
    dup = next((e for e in an.extracts if e["participant"] == ex["participant"] and fold(e["text"]) == fold(ex["text"])), None)
    if dup:
        merged = sorted(set(dup["codes"]) | set(ex["codes"]))
        dup["codes"] = merged
        _touch(an, dup, op, ctx)
        return f"{dup['id']}: identical extract already stored; codes now {', '.join(merged)}"
    ex["reviewed"] = stamped(ctx, {"at": dt.datetime.now().isoformat(timespec="seconds"), "version": ctx_version(an, ctx)}) if op.get("by", "user") == "user" else None
    if ex["reviewed"] is None:
        ex.pop("reviewed", None)
    an.extracts.append(ex)
    ctx["extracts"] = True
    op["created"] = ex["id"]
    return f"{ex['id']}: new extract, {a['transcript']}:{ls} {', '.join(ex['codes'])} ({ex['kind']})"


def op_highlight(an, op, ctx):
    e = _need_extract(an, op)
    reason = (op.get("args") or {}).get("reason")
    if reason in (None, "", False) or str(reason).strip().lower() in ("no", "none", "off", "false"):
        e.pop("highlight", None)
        _touch(an, e, op, ctx)
        return f"{e['id']}: highlight cleared"
    e["highlight"] = str(reason)
    _touch(an, e, op, ctx)
    return f"{e['id']}: flagged paper-worthy ({e['highlight']})"


def op_mark_reviewed(an, op, ctx):
    a = op.get("args") or {}
    stamp = {"at": op.get("at") or dt.datetime.now().isoformat(timespec="seconds"), "version": ctx_version(an, ctx)}
    # every copy of it is registered below, so they all move together if the version does
    n = 0
    if a.get("transcript"):
        for e in an.extracts:
            if e.get("transcript") == a["transcript"]:
                e["reviewed"] = stamped(ctx, dict(stamp))
                n += 1
        ctx["extracts"] = True
    for eid in _as_list(a.get("extracts")):
        e = an.extract(eid)
        if e is not None:
            e["reviewed"] = stamped(ctx, dict(stamp))
            n += 1
            ctx["extracts"] = True
    for cid in _as_list(a.get("codes")):
        c = an.code(cid)
        if c is not None:
            c["reviewed"] = stamped(ctx, dict(stamp))
            n += 1
            ctx["codebook_meta"] = True
    for tid in _as_list(a.get("themes")):
        th = an.theme(tid)
        if th is not None:
            th["reviewed"] = stamped(ctx, dict(stamp))
            n += 1
            ctx["themes"] = True
    return f"marked {n} item(s) reviewed at codebook v{stamp['version']}"


def op_code_status(an, op, ctx):
    c = _need_code(an, op.get("target"))
    status = (op.get("args") or {}).get("status")
    if status not in ("candidate", "accepted", "retired"):
        raise OpError("status must be candidate | accepted | retired")
    if status == "retired":
        users = [e["id"] for e in an.extracts if an.resolve_code(op["target"]) in {an.resolve_code(x) for x in e.get("codes", [])}]
        if users:
            raise OpError(f"{c['id']} still codes {len(users)} extract(s) ({', '.join(users[:4])}{'...' if len(users) > 4 else ''}); merge it or recode them first")
        kids = [k["id"] for k in an.codebook["codes"] if k.get("parent") == c["id"] and k.get("status") in ("candidate", "accepted")]
        if kids:
            raise OpError(f"{c['id']} still has live child code(s) {', '.join(kids)}")
    before = c.get("status")
    if before == status:
        return f"{c['id']} is already {status}; nothing changed"
    c["status"] = status
    if status == "accepted":
        c["reviewed"] = stamped(ctx, {"at": dt.datetime.now().isoformat(timespec="seconds"), "version": ctx_version(an, ctx)})
    ctx["codebook"] = True
    ctx["changes"].append(f"{c['id']} {before} -> {status}")
    return f"{c['id']}: {before} -> {status}"


FIELD_NAMES = {"definition", "include", "exclude", "name"}


def op_set_field(an, op, ctx):
    c = _need_code(an, op.get("target"))
    a = op.get("args") or {}
    field = a.get("field")
    if field not in FIELD_NAMES:
        raise OpError(f"field must be one of {', '.join(sorted(FIELD_NAMES))}")
    old, new = a.get("old"), str(a.get("value") or "")
    current = str(c.get(field) or "")
    if old is not None and not a.get("force") and fold(old) != fold(current):
        raise OpError(
            f"{c['id']}.{field} changed since you edited it. On disk now: {current[:120]!r}; "
            f"your edit was against: {str(old)[:120]!r}. Re-read it in the workbench and edit again."
        )
    if fold(new) == fold(current):
        return f"{c['id']}.{field} is already that wording; nothing changed"
    c[field] = new
    if field in ("definition", "include", "exclude"):
        ctx["redefined"].add(c["id"])
    ctx["codebook"] = True
    ctx["changes"].append(f"{c['id']}.{field} reworded")
    return f"{c['id']}: {field} updated ({len(new.split())} words)"


def op_reparent(an, op, ctx):
    c = _need_code(an, op.get("target"))
    parent = (op.get("args") or {}).get("parent") or None
    old_id = c["id"]
    if parent:
        p = _need_code(an, parent)
        if p.get("parent"):
            raise OpError(f"{parent} is itself a child; codes may have at most two levels")
        if p["id"] == c["id"]:
            raise OpError("a code cannot be its own parent")
        kids = [k["id"] for k in an.codebook["codes"] if k.get("parent") == c["id"]]
        if kids:
            raise OpError(f"{c['id']} has child code(s) {', '.join(kids)}; moving it under {parent} would make three levels")
        base = old_id.split(".", 1)[1] if "." in old_id else old_id
        new_id = f"{parent}.{base}"
    else:
        new_id = old_id.split(".", 1)[1] if "." in old_id else old_id
    if new_id != old_id and an.code(new_id) is not None:
        raise OpError(f"{new_id} already exists; rename it first or merge instead")
    c["parent"] = parent
    if new_id != old_id:
        rename_everywhere(an, old_id, new_id)
        c["id"] = new_id
        an.forget_code_index()
        ctx["extracts"] = ctx["themes"] = True
    ctx["codebook"] = True
    ctx["changes"].append(f"{old_id} -> {'child of ' + parent if parent else 'top level'}{' as ' + new_id if new_id != old_id else ''}")
    return f"{old_id}: now {'a child of ' + parent if parent else 'top level'}" + (f", renamed {new_id}" if new_id != old_id else "")


def op_rename_code(an, op, ctx):
    c = _need_code(an, op.get("target"))
    new = str((op.get("args") or {}).get("new_id") or "")
    if not CODE_ID_RE.match(new):
        raise OpError("new id must be kebab-case, optionally parent.child")
    if an.code(new) is not None:
        raise OpError(f"{new} already exists; merge instead")
    old = c["id"]
    n = do_rename_code(an, old, new)
    ctx["codebook"] = ctx["extracts"] = ctx["themes"] = True
    ctx["changes"].append(f"renamed {old} -> {new}")
    return f"renamed {old} -> {new} ({n} extract(s) updated)"


def op_merge_code(an, op, ctx):
    src = op.get("target")
    dst = (op.get("args") or {}).get("into")
    _need_code(an, src), _need_code(an, dst)
    why = (op.get("args") or {}).get("why")
    n = do_merge_code(an, src, dst, why)
    ctx["codebook"] = ctx["extracts"] = ctx["themes"] = True
    ctx["changes"].append(f"merged {src} into {dst}" + (f" ({why})" if why else ""))
    return f"merged {src} -> {dst} ({n} extract(s) recoded)"


def op_split_code(an, op, ctx):
    """Carve a child out of a code, moving the extracts that belong to it."""
    parent = _need_code(an, op.get("target"))
    a = op.get("args") or {}
    if parent.get("parent"):
        raise OpError(f"{parent['id']} is already a child; splitting it would make three levels")
    raw = str(a.get("new_id") or "")
    new_id = raw if raw.startswith(parent["id"] + ".") else f"{parent['id']}.{raw.split('.')[-1]}"
    if not CODE_ID_RE.match(new_id):
        raise OpError(f"{new_id!r} is not a valid code id")
    if an.code(new_id) is not None:
        raise OpError(f"{new_id} already exists")
    moving = _as_list(a.get("extracts"))
    missing = [eid for eid in moving if an.extract(eid) is None]
    if missing:
        raise OpError(f"unknown extract(s) {', '.join(missing)}")
    child = {
        "id": new_id, "name": a.get("name") or new_id.split(".")[-1].replace("-", " ").capitalize(),
        "parent": parent["id"], "definition": a.get("definition") or "", "include": a.get("include") or "",
        "exclude": a.get("exclude") or "", "status": "candidate", "merged_into": None, "tags": parent.get("tags") or [],
        "examples": [], "added": stamped(ctx, {"version": ctx_version(an, ctx), "date": today(), "source": f"split from {parent['id']}"}),
    }
    an.codebook["codes"].append(child)
    n = 0
    for eid in moving:
        e = an.extract(eid)
        codes = set(e.get("codes", []))
        if parent["id"] in codes:
            codes.discard(parent["id"])
        codes.add(new_id)
        e["codes"] = sorted(codes)
        _touch(an, e, op, ctx)
        n += 1
    ctx["codebook"] = ctx["extracts"] = True
    ctx["changes"].append(f"split {new_id} out of {parent['id']} ({n} extracts)")
    op["created"] = new_id
    return f"{new_id}: new candidate child of {parent['id']} with {n} extract(s) moved"


def op_new_code(an, op, ctx):
    a = op.get("args") or {}
    cid = str(a.get("id") or "")
    if not CODE_ID_RE.match(cid):
        raise OpError(f"{cid!r} must be kebab-case, optionally parent.child")
    if an.code(cid) is not None:
        raise OpError(f"{cid} already exists")
    parent = a.get("parent") or (cid.split(".", 1)[0] if "." in cid else None)
    if parent:
        p = _need_code(an, parent)
        if p.get("parent"):
            raise OpError(f"{parent} is itself a child; codes may have at most two levels")
    an.codebook["codes"].append({
        "id": cid, "name": a.get("name") or cid.replace("-", " ").capitalize(), "parent": parent,
        "definition": str(a.get("definition") or ""), "include": a.get("include") or "", "exclude": a.get("exclude") or "",
        "status": "candidate", "merged_into": None, "tags": _as_list(a.get("tags")), "examples": [],
        "added": stamped(ctx, {"version": ctx_version(an, ctx), "date": today(), "source": f"added by {op.get('by', 'user')} in the workbench"}),
    })
    ctx["codebook"] = True
    ctx["changes"].append(f"added {cid}")
    op["created"] = cid
    return f"{cid}: added as a candidate code"


def op_reread_request(an, op, ctx):
    a = op.get("args") or {}
    tid = str(a["transcript"])
    if an.transcript(tid) is None:
        raise OpError(f"no transcript {tid}")
    if a.get("code") and an.code(a["code"]) is None:
        raise OpError(f"no code {a['code']}")
    reqs = an.study.setdefault("reread_requests", [])
    reqs.append({"transcript": tid, "code": a.get("code"), "note": a.get("note"),
                 "asked": op.get("at") or today(), "status": "open"})
    ctx["study"] = True
    ctx["memos"].append(f"re-read requested: {tid}" + (f" for `{a['code']}`" if a.get("code") else "") + (f" — {a['note']}" if a.get("note") else ""))
    return f"re-read requested for {tid}" + (f" / {a['code']}" if a.get("code") else "")


def op_new_theme(an, op, ctx):
    a = op.get("args") or {}
    tid = str(a.get("id") or next_theme_id(an))
    if an.theme(tid) is not None:
        raise OpError(f"{tid} already exists")
    parent = a.get("parent") or None
    if parent:
        pt = _need_theme(an, parent)
        if pt.get("parent"):
            raise OpError(f"{parent} is itself a sub-theme; themes may have at most two levels")
    # A proposal names the codes it would gather, and accepting the theme places them. A code
    # already gathered by another theme stays there too (an addition, as `assign-theme` with
    # `add`), so accepting a theme never silently un-places a code from another one.
    codes: list[str] = []
    for cid in _as_list(a.get("codes")):
        _need_code(an, cid)
        live = an.resolve_code(cid)   # a code merged since the proposal was staged lands on its target
        if live not in codes:
            codes.append(live)
    tensions: list[str] = []
    for eid in _as_list(a.get("tensions")):
        if an.extract(eid) is None:
            raise OpError(f"no extract {eid}")
        if eid not in tensions:
            tensions.append(eid)
    # `examples` are the two extracts the case was argued on; they are shown while the proposal
    # waits and kept in the applied log, never written to the theme (quotes are the researcher's).
    for eid in _as_list(a.get("examples")):
        if an.extract(eid) is None:
            raise OpError(f"no extract {eid}")
    an.themes["themes"].append({
        "id": tid, "name": str(a["name"]), "parent": parent, "rq": a.get("rq"),
        "essence": a.get("essence") or "", "brief": a.get("brief") or "", "story": a.get("story") or "", "codes": codes,
        "status": "candidate", "merged_into": None, "in_paper": "undecided", "tensions": tensions, "selected_extracts": [],
    })
    ctx["themes"] = True
    op["created"] = tid
    return f"{tid}: new theme \"{a['name']}\"" + (f" gathering {len(codes)} code(s)" if codes else "")


def next_theme_id(an: Analysis) -> str:
    top = 0
    for th in an.themes["themes"]:
        m = re.match(r"^TH(\d+)$", str(th.get("id", "")))
        if m:
            top = max(top, int(m.group(1)))
    return f"TH{top + 1}"


MISC_THEME = "MISC"


def op_assign_theme(an, op, ctx):
    cid = op.get("target")
    _need_code(an, cid)
    dest = (op.get("args") or {}).get("theme") or None
    if dest == MISC_THEME and an.theme(MISC_THEME) is None:
        an.themes["themes"].append({
            "id": MISC_THEME, "name": "miscellaneous", "parent": None, "rq": None,
            "essence": "Temporary home for codes not yet placed in a theme (Braun & Clarke allow a miscellaneous pile in phase 3).",
            "story": "", "codes": [], "status": "candidate", "merged_into": None, "in_paper": "no",
            "tensions": [], "selected_extracts": [],
        })
    if dest:
        _need_theme(an, dest)
    # A drag on the board is a move: the card leaves the column it was in. `add` is the other
    # meaning — a code may sit in two themes — and is what a proposal for a code already gathered
    # elsewhere carries, so accepting it adds rather than silently un-places.
    add = bool((op.get("args") or {}).get("add")) and bool(dest)
    # A code may sit in several themes, so a drag names the column it left (`from`) and only
    # that membership moves; without `from` (the CLI, an older client) the code is un-placed
    # everywhere first, as it always was.
    src = (op.get("args") or {}).get("from") or None
    if src and an.theme(src) is None:
        raise OpError(f"no theme {src}")
    was = []
    for th in an.themes["themes"]:
        if cid in (th.get("codes") or []) and th.get("id") != dest:
            if src and th.get("id") != src:
                continue
            was.append(th["id"])
            if not add:
                th["codes"] = [c for c in th["codes"] if c != cid]
    if dest:
        th = an.theme(dest)
        th["codes"] = sorted(set(th.get("codes") or []) | {cid})
    ctx["themes"] = True
    # The agent's one-line case for a placement is reasoning, and reasoning lives in memos.md
    # between rounds; the applied log keeps the operation itself.
    why = (op.get("args") or {}).get("why")
    if why:
        ctx["memos"].append(f"`{cid}` {'+' if add else '->'} {dest or 'unplaced'} ({op.get('by', 'user')}): {why}")
    if add:
        return f"{cid}: added to {dest}" + (f", still in {', '.join(was)}" if was else "") + (f" — {why}" if why else "")
    return f"{cid}: {' , '.join(was) or 'unplaced'} -> {dest or 'unplaced'}" + (f" — {why}" if why else "")


# `claims` is deliberately not here: it is the agent's field, written by `theme claim` and never
# staged for acceptance (the researcher judges it when writing the paper, not by a click).
THEME_FIELDS = {"name", "essence", "brief", "story", "rq", "in_paper", "status"}


def op_set_theme_field(an, op, ctx):
    th = _need_theme(an, op.get("target"))
    a = op.get("args") or {}
    field = a.get("field")
    if field not in THEME_FIELDS:
        raise OpError(f"field must be one of {', '.join(sorted(THEME_FIELDS))}")
    value = str(a.get("value") or "")
    if field == "in_paper" and value not in IN_PAPER:
        raise OpError(f"in_paper must be one of {', '.join(sorted(IN_PAPER))}")
    if field == "status" and value not in THEME_STATUSES:
        raise OpError(f"status must be one of {', '.join(sorted(THEME_STATUSES))}")
    old = a.get("old")
    current = str(th.get(field) or "")
    if old is not None and not a.get("force") and fold(old) != fold(current):
        raise OpError(f"{th['id']}.{field} changed since you edited it; on disk now: {current[:120]!r}")
    if value == current:
        return f"{th['id']}.{field} is already that; nothing changed"
    th[field] = value
    ctx["themes"] = True
    return f"{th['id']}: {field} updated"


def op_merge_theme(an, op, ctx):
    src = _need_theme(an, op.get("target"))
    dst = _need_theme(an, (op.get("args") or {}).get("into"))
    if src["id"] == dst["id"]:
        raise OpError("a theme cannot be merged into itself")
    for sub in an.themes["themes"]:
        if sub.get("parent") == src["id"]:
            sub["parent"] = dst["id"]
    dst["codes"] = sorted(set(dst.get("codes") or []) | set(src.get("codes") or []))
    dst["tensions"] = list(dict.fromkeys((dst.get("tensions") or []) + (src.get("tensions") or [])))
    dst["selected_extracts"] = list(dict.fromkeys((dst.get("selected_extracts") or []) + (src.get("selected_extracts") or [])))
    # The quotes moved, so their inline trims move with them; a trim the destination
    # already had for the same extract wins, since that is the more recent decision.
    moved_spans = {eid: span for eid, span in (src.get("quote_spans") or {}).items()
                   if eid in dst["selected_extracts"]}
    if moved_spans:
        dst["quote_spans"] = {**moved_spans, **(dst.get("quote_spans") or {})}
    src["codes"] = []
    src["status"] = "merged"
    src["merged_into"] = dst["id"]
    ctx["themes"] = True
    return f"merged {src['id']} into {dst['id']}"


def op_theme_request(an, op, ctx):
    """The errand from the board: the researcher asks the agent, from a theme's inspector, to
    propose the codes that belong in it and/or to draft its claims. Recorded on the theme, listed
    by `stale` and `theme request` until the agent closes it."""
    th = _need_theme(an, op.get("target"))
    a = op.get("args") or {}
    kind = str(a.get("kind") or "both").strip().lower()
    if kind == "claim":
        kind = "claims"
    if kind not in THEME_REQUEST_KINDS:
        raise OpError(f"kind must be one of {', '.join(sorted(THEME_REQUEST_KINDS))}")
    reqs = th.setdefault("requests", [])
    reqs.append({"kind": kind, "note": a.get("note") or None, "asked": op.get("at") or today(),
                 "by": op.get("by", "user"), "status": "open"})
    ctx["themes"] = True
    ctx["memos"].append(f"{th['id']}: asked for {kind}" + (f" — {a['note']}" if a.get("note") else ""))
    return f"{th['id']}: asked the agent for {kind}"


def op_set_framing(an, op, ctx):
    a = op.get("args") or {}
    value = str(a.get("value") or "")
    old = a.get("old")
    current = str(an.study.get("framing") or "")
    if old is not None and not a.get("force") and fold(old) != fold(current):
        raise OpError(f"the framing changed since you edited it; on disk now: {current[:120]!r}")
    if fold(value) == fold(current):
        return "framing is already that wording; nothing changed"
    an.study["framing"] = value
    ctx["study"] = True
    return f"framing updated ({len(value.split())} words)"


def op_drop_theme(an, op, ctx):
    """Drop a theme. The record stays — its brief, claims and tensions are analytic work, and ids
    are never reused — with status `dropped`, which every count, report and board filter already
    skips; its codes are therefore unplaced again. A sub-theme it had is promoted to top level
    rather than left pointing at a dropped parent. `theme set TH1 status candidate` restores it."""
    th = _need_theme(an, op.get("target"))
    if th.get("status") == "dropped":
        return f"{th['id']} is already dropped; nothing changed"
    if th.get("status") == "merged":
        raise OpError(f"{th['id']} was merged into {th.get('merged_into')}; there is nothing left to drop")
    promoted = []
    for sub in an.themes["themes"]:
        if sub.get("parent") == th["id"]:
            sub["parent"] = None
            promoted.append(str(sub.get("id")))
    th["status"] = "dropped"
    why = (op.get("args") or {}).get("why")
    ctx["themes"] = True
    ctx["memos"].append(f"{th['id']} \"{th.get('name', '')}\" dropped ({op.get('by', 'user')})"
                        + (f": {why}" if why else "") + (f"; {', '.join(promoted)} promoted to top level" if promoted else "")
                        + f". Its {len(th.get('codes') or [])} code(s) are unplaced again; `theme set {th['id']} status candidate` restores it.")
    return (f"{th['id']} dropped; {len(th.get('codes') or [])} code(s) back to unplaced"
            + (f"; {', '.join(promoted)} promoted to top level" if promoted else "") + (f" — {why}" if why else ""))


def op_set_tension(an, op, ctx):
    th = _need_theme(an, op.get("target"))
    a = op.get("args") or {}
    tens = list(th.get("tensions") or [])
    for eid in _as_list(a.get("add")):
        if an.extract(eid) is None:
            raise OpError(f"no extract {eid}")
        if eid not in tens:
            tens.append(eid)
    for eid in _as_list(a.get("remove")):
        tens = [x for x in tens if x != eid]
    th["tensions"] = tens
    ctx["themes"] = True
    return f"{th['id']}: {len(tens)} tension(s)"


def op_select_quote(an, op, ctx):
    th = _need_theme(an, op.get("target"))
    a = op.get("args") or {}
    eid = str(a["extract"])
    if an.extract(eid) is None:
        raise OpError(f"no extract {eid}")
    sel = [x for x in (th.get("selected_extracts") or []) if x != eid]
    at = a.get("at")
    if at is None or int(at) >= len(sel):
        sel.append(eid)
    else:
        sel.insert(max(0, int(at)), eid)
    th["selected_extracts"] = sel
    ctx["themes"] = True
    return f"{th['id']}: selected {eid} ({len(sel)} quote(s))"


def op_deselect_quote(an, op, ctx):
    th = _need_theme(an, op.get("target"))
    eid = str((op.get("args") or {})["extract"])
    th["selected_extracts"] = [x for x in (th.get("selected_extracts") or []) if x != eid]
    (th.get("quote_spans") or {}).pop(eid, None)  # the trim belonged to the selection
    ctx["themes"] = True
    return f"{th['id']}: deselected {eid}"


def op_quote_span(an, op, ctx):
    """Record the inline trim of a selected quote, sliced out of the stored extract.

    The paper's shorter quote is derived here from the extract's own text, so it is
    still transcript text and `verify-quotes` still passes on the draft.
    """
    th = _need_theme(an, op.get("target"))
    a = op.get("args") or {}
    eid = str(a["extract"])
    e = an.extract(eid)
    if e is None:
        raise OpError(f"no extract {eid}")
    spans = th.setdefault("quote_spans", {})
    if a.get("clear"):
        spans.pop(eid, None)
        ctx["themes"] = True
        return f"{th['id']}: trim cleared for {eid}"
    text = norm(e.get("text", ""))
    if a.get("start") is not None and a.get("end") is not None:
        s, t = int(a["start"]), int(a["end"])
        if not (0 <= s < t <= len(text)):
            raise OpError(f"offsets {s}-{t} fall outside the extract ({len(text)} characters)")
        cut = text[s:t].strip()
    else:
        low = text.lower()
        i = low.find(fold(a.get("from") or "")) if a.get("from") else 0
        if i < 0:
            raise OpError(f"--from text is not in {eid}")
        if a.get("to"):
            j = low.find(fold(a["to"]), i)
            if j < 0:
                raise OpError(f"--to text is not in {eid} after the start of the trim; nothing was changed")
            cut = text[i: j + len(a["to"])].strip()
        else:
            cut = text[i:].strip()
    if len(cut.split()) < 3:
        raise OpError("a trimmed quote needs at least three words")
    spans[eid] = {"text": cut, "words": len(cut.split()),
                  "from": cut.split()[0], "to": cut.split()[-1]}
    if eid not in (th.get("selected_extracts") or []):
        th["selected_extracts"] = (th.get("selected_extracts") or []) + [eid]
    ctx["themes"] = True
    return f"{th['id']}: {eid} trimmed to {len(cut.split())} words"


def op_set_participant(an, op, ctx):
    p = an.participant(op.get("target"))
    if p is None:
        raise OpError(f"no participant {op.get('target')}")
    a = op.get("args") or {}
    old_id = p["id"]
    if a.get("role"):
        if a["role"] not in ROLES or a["role"] == "unknown":
            raise OpError("role must be participant | interviewer | researcher | other")
        p["role"] = a["role"]
    for key in ("group", "notes"):
        if key in a:
            p[key] = a[key] or None
    if a.get("speakers") is not None:
        p["speakers"] = _as_list(a["speakers"])
    if a.get("id") and a["id"] != old_id:
        new_id = str(a["id"])
        if an.participant(new_id) is not None:
            raise OpError(f"participant {new_id} already exists")
        p["id"] = new_id
        for e in an.extracts:
            if e.get("participant") == old_id:
                e["participant"] = new_id
        for t in an.study.get("transcripts", []):
            t["participants"] = [new_id if x == old_id else x for x in (t.get("participants") or [])]
        ctx["extracts"] = True
    ctx["study"] = True
    return f"{old_id}: roster updated" + (f" (now {p['id']})" if p["id"] != old_id else "")


def op_set_transcript(an, op, ctx):
    t = an.transcript(op.get("target"))
    if t is None:
        raise OpError(f"no transcript {op.get('target')}")
    a = op.get("args") or {}
    if a.get("participants") is not None:
        pids = _as_list(a["participants"])
        for pid in pids:
            if an.participant(pid) is None:
                raise OpError(f"no participant {pid}")
        t["participants"] = pids
    if a.get("kind"):
        t["kind"] = a["kind"]
    ctx["study"] = True
    return f"{t['id']}: {', '.join(t.get('participants') or []) or 'no participants'}"


STANCE_FIELDS = {"orientation", "level", "epistemology", "prevalence_unit", "notes"}


def op_set_stance(an, op, ctx):
    a = op.get("args") or {}
    field = a.get("field")
    if field not in STANCE_FIELDS:
        raise OpError(f"field must be one of {', '.join(sorted(STANCE_FIELDS))}")
    an.study.setdefault("approach", {})[field] = str(a.get("value") or "")
    ctx["study"] = True
    return f"approach.{field} = {a.get('value')}"


def op_set_rq(an, op, ctx):
    a = op.get("args") or {}
    rqs = an.study.setdefault("research_questions", [])
    rid = str(a["id"])
    for rq in rqs:
        if rq.get("id") == rid:
            rq["text"] = str(a["text"])
            ctx["study"] = True
            return f"{rid} updated"
    rqs.append({"id": rid, "text": str(a["text"])})
    ctx["study"] = True
    return f"{rid} added"


HANDLERS = {
    "recode": op_recode, "set-kind": op_set_kind, "set-context": op_set_context, "set-note": op_set_note,
    "retrim": op_retrim, "drop": op_drop, "new-extract": op_new_extract, "highlight": op_highlight,
    "mark-reviewed": op_mark_reviewed, "code-status": op_code_status, "set-field": op_set_field,
    "reparent": op_reparent, "rename-code": op_rename_code, "merge-code": op_merge_code,
    "split-code": op_split_code, "new-code": op_new_code, "reread-request": op_reread_request,
    "new-theme": op_new_theme, "assign-theme": op_assign_theme, "set-theme-field": op_set_theme_field,
    "merge-theme": op_merge_theme, "set-tension": op_set_tension, "select-quote": op_select_quote,
    "deselect-quote": op_deselect_quote, "quote-span": op_quote_span, "set-participant": op_set_participant,
    "set-transcript": op_set_transcript, "set-stance": op_set_stance, "set-rq": op_set_rq,
    "theme-request": op_theme_request, "set-framing": op_set_framing, "drop-theme": op_drop_theme,
}


# ------------------------------------------------------------- inbox commands
def signed(o: dict, default: str = "?") -> str:
    """Who a row is from, as printed: the person's name when the row carries one, else `by`
    exactly as it always printed (a row from before names existed reads as it did)."""
    return clean_who(o.get("who")) or f"{o.get('by', default)}"


def op_one_line(an: Analysis, o: dict, sign: bool = True) -> str:
    a = o.get("args") or {}
    bits = [f"{o.get('id')}"] + ([f"[{signed(o)}]"] if sign else []) + [str(o.get("op"))]
    if o.get("target"):
        bits.append(str(o["target"]))
    detail = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v}" for k, v in a.items() if k != "text")
    if detail:
        bits.append(f"({detail})")
    if a.get("text"):
        bits.append(f"“{str(a['text'])[:80]}”")
    if o.get("note"):
        bits.append(f"— {o['note']}")
    return " ".join(bits)


def cmd_inbox(an: Analysis, args) -> int:
    ops = annotate_claims(read_inbox(an))
    pending = [o for o in ops if o.get("status") in (None, "pending")]
    failed = [o for o in ops if o.get("status") == "failed"]
    malformed = [o for o in ops if o.get("status") == "malformed"]
    applying = [o for o in ops if o.get("status") == "applying"]
    stalled = [o for o in ops if o.get("status") == "stalled"]
    threads = [o for o in ops if o.get("op") in THREAD_OPS]
    if getattr(args, "json", False):
        print(json.dumps({"pending": pending, "failed": failed, "malformed": malformed,
                          "applying": applying, "stalled": stalled,
                          "problems": [p for o in pending for p in validate_op(an, o)],
                          "theme_requests": open_theme_requests(an),
                          "direct_changes": len(direct_changes(an))},
                         ensure_ascii=False, indent=2, default=json_safe))
        return 0
    actionable = [o for o in pending if o.get("op") not in THREAD_OPS]
    by_view: dict[str, list[dict]] = defaultdict(list)
    for o in actionable:
        by_view[str((OP_SPECS.get(str(o.get("op"))) or {}).get("view", "?"))].append(o)
    for view in ("transcript", "codebook", "coverage", "themes", "quotes", "study", "any", "?"):
        rows = by_view.get(view)
        if not rows:
            continue
        print(f"## {view} ({len(rows)})")
        for o in rows:
            print("  " + op_one_line(an, o))
        print()
    open_threads = [o for o in threads if o.get("status") in (None, "pending") and o.get("op") == "comment"]
    if open_threads:
        print(f"## threads ({len(open_threads)} open — reply, do not apply)")
        for o in open_threads:
            print("  " + op_one_line(an, o))
            for r in [x for x in ops if x.get("op") == "reply" and x.get("target") == o.get("id")]:
                print(f"      ↳ [{signed(r, None)}] {str((r.get('args') or {}).get('text'))[:100]}")
        print()
    if failed or malformed:
        print(f"## needs attention ({len(failed) + len(malformed)})")
        for o in failed + malformed:
            print(f"  {o.get('id')} {o.get('op')}: {str(o.get('error'))[:200]}")
        print("  fix the cause and apply again; these keep their place in the inbox until they succeed.")
        print()
    if stalled:
        print(f"## stalled — needs your decision ({len(stalled)})")
        for o in stalled:
            print("  " + op_one_line(an, o))
            print(f"      {o.get('error')}")
        print()
    if applying:
        print(f"## in flight ({len(applying)})")
        for o in applying:
            print(f"  {o.get('id')} {o.get('op')} claimed at {o.get('claimed_at')}")
        print(f"  another `apply` is running, or one died; a claim older than {CLAIM_STALE_MINUTES} minutes is released automatically.")
        print()
    problems = [p for o in actionable for p in validate_op(an, o)]
    for p in problems:
        print(f"warning: {p}")
    direct = direct_changes(an)
    if direct:
        print(f"## the researcher's own changes since you last looked ({len(direct)}) — `changes` lists them; `changes --ack` when read")
        print()
    errands = open_theme_requests(an)
    if errands:
        print(f"## theme errands ({len(errands)} open — service with `theme fit`, `theme propose`, `theme claim`; close with `theme request <TH> --done`)")
        for r in errands:
            print(f"  {r['theme']} {r['name']}: {r['kind']}" + (f" — {r['note']}" if r.get("note") else "") + f"  (asked {r.get('asked')})")
        print()
    print(f"inbox: {len(actionable)} operation(s) to apply, {len(open_threads)} open thread(s), "
          f"{len(failed) + len(malformed) + len(stalled)} needing attention"
          + (f", {len(applying)} in flight" if applying else "")
          + (f", {len(errands)} theme errand(s) open" if errands else ""))
    if actionable:
        print("apply with: apply --all   (or `apply op-0031 op-0032`)")
    return 0


def thread_rows(rows: list[dict], root_id: str) -> list[dict]:
    """A comment and the replies that hang off it."""
    return [o for o in rows if o.get("id") == root_id or (o.get("op") == "reply" and o.get("target") == root_id)]


def cmd_apply(an: Analysis, args) -> int:
    """Execute what the researcher staged, in the order they staged it.

    Three steps, and the first and last hold the inbox lock: claim the operations this pass
    will run (so a second `apply` cannot take them and the daemon cannot rewrite them out
    from under us), then apply them, then settle the file against a fresh read. `main` holds
    `.apply.lock` around the whole thing, so no other writer can interleave. The pass is
    deliberately not atomic across operations — one that cannot be applied keeps its reason
    and the rest still run, because a partial pass is recoverable and the applied log says
    exactly what happened.
    """
    # ---- 1. claim, under the inbox lock
    inbox_lock(an)
    try:
        rows = read_inbox(an)
        stalled, completed = flag_stale_claims(an, rows)
        wanted = set(args.op_ids or [])
        # `--all` never picks up a stalled claim; naming its id is the deliberate act.
        pending = [o for o in rows if o.get("status") in (None, "pending", "failed")
                   or (o.get("status") == "stalled" and str(o.get("id")) in wanted)]
        selectable = [o for o in pending if o.get("op") not in THREAD_OPS]
        if wanted:
            chosen = [o for o in selectable if o.get("id") in wanted]
            unknown = wanted - {o.get("id") for o in chosen}
            if unknown:
                raise SystemExit(f"no pending operation(s) {', '.join(sorted(unknown))}")
        elif args.all:
            chosen = selectable
        else:
            print("nothing selected. `inbox` lists what is waiting; `apply --all` applies it, or name op ids.")
            return 1
        # A resolved thread is history: archive it with its replies. An open one stays. This
        # is only a first look — step 3 recomputes it from a fresh read, because the
        # researcher may reopen a thread or add a reply while the pass is working.
        threads_done = [x for root in rows if root.get("op") == "comment" and root.get("status") == "resolved"
                        for x in thread_rows(rows, str(root.get("id")))]
        # A malformed operation fails on its own rather than blocking the researcher's
        # other feedback; it keeps its reason in the inbox, like a handler failure.
        invalid: dict[str, str] = {}
        for o in chosen:
            problems = validate_op(an, o)
            if problems:
                invalid[str(o.get("id"))] = "; ".join(problems)
        chosen = [o for o in chosen if str(o.get("id")) not in invalid]
        claimed_at = dt.datetime.now().isoformat(timespec="seconds")
        claimed = {str(o.get("id")) for o in chosen}
        if not args.dry_run:
            for o in rows:
                oid = str(o.get("id"))
                if oid in invalid:
                    o["status"], o["error"] = "failed", invalid[oid]
                    o.pop("claimed_at", None)
                elif oid in claimed:
                    o["status"], o["claimed_at"] = "applying", claimed_at
            if invalid or claimed or stalled or completed:
                write_inbox(an, rows)
        if not chosen and not threads_done:
            for oid, why in invalid.items():
                print(f"FAILED {oid}: {why}")
            open_threads = [o for o in rows if o.get("op") == "comment" and o.get("status") in (None, "pending")]
            print("apply: nothing to apply"
                  + (f"; {len(open_threads)} open thread(s) are a conversation, not an edit — reply to them" if open_threads else ""))
            return 1 if invalid else 0
    finally:
        inbox_unlock(an)
    if completed:
        print(f"cleared {len(completed)} claim(s) an earlier run had already applied: {', '.join(completed)}")
    if stalled:
        print(f"WARNING: {len(stalled)} claim(s) from a run that died: {', '.join(stalled)}. "
              "They are marked `stalled`, not retried — check whether they took effect first.")
    for oid, why in invalid.items():
        print(f"FAILED {oid}: {why}")

    # ---- 2. apply, outside the lock
    # mark-reviewed last: it stamps whatever the other operations leave behind.
    chosen.sort(key=lambda o: (1 if o.get("op") == "mark-reviewed" else 0, str(o.get("id"))))
    ctx = fresh_ctx()
    applied, failed = [], []
    for o in chosen:
        name = str(o.get("op"))
        handler = HANDLERS.get(name)
        if handler is None:
            o["status"], o["error"] = "failed", f"no handler for {name}"
            failed.append(o)
            continue
        try:
            summary = handler(an, o, ctx)
        except (OpError, SystemExit) as exc:
            o["status"], o["error"] = "failed", str(exc)
            failed.append(o)
            print(f"FAILED {o.get('id')} {name}: {exc}")
            continue
        o["status"], o["error"] = "applied", None
        o["applied_at"] = dt.datetime.now().isoformat(timespec="seconds")
        o["result"] = summary
        applied.append(o)
        print(f"applied {o.get('id')} {name}: {summary}")
    if args.dry_run:
        # The handlers have mutated this process's in-memory copy; nothing was claimed and
        # nothing is saved, and the process exits here, so the files on disk are untouched.
        print(f"apply --dry-run: {len(applied)} would apply, {len(failed)} would fail. Nothing written.")
        return 1 if (failed or invalid) else 0
    change = "; ".join(ctx["changes"][:6]) + ("; ..." if len(ctx["changes"]) > 6 else "")
    save_ctx(an, ctx, note=f"applied {len(applied)} reviewed operation(s): {change}")

    # ---- 3. settle the inbox against a fresh read, under the lock
    applied_by_id = {str(o.get("id")): o for o in applied}
    failed_by_id = {str(o.get("id")): o.get("error") for o in failed}
    # A comment on something that did not exist yet (a staged extract, a proposed theme)
    # targets the *operation*. Once the operation has run, the thing has an id, so the
    # thread follows it — otherwise the researcher's question is left pointing at nothing.
    retarget = {oid: str(o["created"]) for oid, o in applied_by_id.items() if o.get("created")}
    repointed = []
    inbox_lock(an)
    try:
        rows = read_inbox(an)
        # Threads are re-read here, not taken from the snapshot: one the researcher reopened
        # while this pass was working stays open, and a reply added meanwhile travels with it.
        threads_done = [x for root in rows if root.get("op") == "comment" and root.get("status") == "resolved"
                        for x in thread_rows(rows, str(root.get("id")))]
        thread_ids = {str(o.get("id")) for o in threads_done}
        keep, archive = [], []
        for o in rows:
            oid = str(o.get("id"))
            if oid in applied_by_id:
                archive.append(applied_by_id[oid])   # the row with its result and applied_at
                continue
            if oid in thread_ids:
                archive.append(o)
                continue
            if oid in failed_by_id:
                o["status"], o["error"] = "failed", failed_by_id[oid]
                o.pop("claimed_at", None)
            elif oid in claimed and o.get("status") == "applying":
                o["status"] = "pending"  # claimed but never reached; hand it back
                o.pop("claimed_at", None)
            if o.get("op") == "comment" and str(o.get("target")) in retarget:
                was = str(o["target"])
                o["target"] = retarget[was]
                o.setdefault("about", was)
                repointed.append(f"{oid}: {was} -> {o['target']}")
            keep.append(o)
        # Archive before the inbox loses the ids, and while still holding the lock, so an
        # operation id is always visible in one file or the other and can never be reused.
        if archive:
            log = archive_ops(an, archive)
            print(f"archived {len(archive)} line(s) to {log.relative_to(an.root)}")
        write_inbox(an, keep)
        for line in repointed:
            print(f"thread re-pointed {line}")
    finally:
        inbox_unlock(an)

    print()
    pend = codebook_pending(an)
    print(f"apply: {len(applied)} applied, {len(failed) + len(invalid)} failed; codebook v{an.codebook.get('version')}"
          f"{' (frozen)' if an.codebook.get('frozen') else ''}"
          + (f", {len(pend)} unapplied change(s) → v{next_version(an)} at the next coding pass" if pend else ""))
    if ctx["codebook"]:
        rows_stale = stale_rows(an)
        for r in rows_stale:
            print(f"  stale: {r['transcript']} — {r['reason']}"
                  + (f"; codes since: {', '.join(r['codes_since'][:6])}" if r["codes_since"] else " (no code changed; nothing to re-read)"))
        if any(r["severity"] == "recode" for r in rows_stale):
            print("  a code added or redefined after a transcript was coded means that transcript needs a pass for it.")
    errors, warnings = validate(an)
    verrors, vwarnings = verify(an)
    for e in errors + verrors:
        print(f"  ERROR: {e}")
    print(f"  validate: {len(errors)} error(s), {len(warnings)} warning(s) · "
          f"verify: {len(an.extracts)} extract(s), {len(verrors)} not verbatim/misattributed, {len(vwarnings)} warning(s)")
    errands = open_theme_requests(an)
    if errands:
        print(f"  {len(errands)} theme errand(s) open: "
              + "; ".join(f"{r['theme']} wants {r['kind']}" for r in errands)
              + " — `theme fit`, `theme propose`, `theme claim`, then `theme request <TH> --done`")
    return 1 if (failed or invalid or errors or verrors) else 0


def cmd_stage(an: Analysis, args) -> int:
    """Stage an operation from the command line — how the agent proposes a change.

    A structural proposal belongs where its evidence is, so the agent stages it as a
    `by: agent` op the researcher accepts or rejects in the workbench.
    """
    try:
        payload = json.loads(args.op)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"--op must be JSON: {exc}")
    if isinstance(payload, dict):
        payload = [payload]
    out = []
    for raw in payload:
        op = {"op": raw.get("op"), "target": raw.get("target"), "args": raw.get("args") or {},
              "note": raw.get("note"), "by": raw.get("by") or "agent",
              "view": (OP_SPECS.get(str(raw.get("op"))) or {}).get("view", "any"),
              "status": "pending"}
        problems = validate_op(an, op)
        if problems:
            raise SystemExit("; ".join(problems))
        out.append(append_inbox(an, op))
    for o in out:
        print(f"staged {o['id']}: {op_one_line(an, o)}")
    return 0


def cmd_reply(an: Analysis, args) -> int:
    ops = read_inbox(an)
    thread = next((o for o in ops if o.get("id") == args.thread), None)
    if thread is None:
        raise SystemExit(f"no thread {args.thread} in the inbox")
    if thread.get("op") != "comment":
        raise SystemExit(f"{args.thread} is a {thread.get('op')} operation, not a comment thread")
    o = append_inbox(an, {"op": "reply", "target": args.thread, "args": {"text": args.text},
                          "by": "agent", "view": thread.get("view") or "any"})
    print(f"replied on {args.thread} as {o['id']}")
    return 0


# ------------------------------------------------- one path for every operation
# The CLI and the workbench must not be able to diverge: a command run here goes
# through the same handler `apply` would use, so a fix typed in the terminal and a
# fix clicked in the browser leave identical records.
def fresh_ctx() -> dict:
    return {"extracts": False, "codebook": False, "codebook_meta": False, "themes": False,
            "study": False, "redefined": set(), "changes": [], "memos": [], "stamps": []}


def stamped(ctx: dict | None, stamp: dict) -> dict:
    """Register a `{at, version}` (or `added`) stamp so `save_ctx` can correct its version."""
    if ctx is not None:
        ctx.setdefault("stamps", []).append(stamp)
    return stamp


def ctx_version(an: Analysis, ctx: dict | None) -> int:
    """The version the codebook will carry at its next application. Handlers stamp with it as
    they go; `save_ctx` corrects every stamp once it knows whether this pass changed anything."""
    return next_version(an)


def save_ctx(an: Analysis, ctx: dict, note: str | None = None) -> None:
    """Persist a pass. A codebook change is recorded as *pending* and ticks the revision; the
    version does not move here — it moves when the codebook is next applied to transcripts."""
    if ctx["codebook"] or ctx["redefined"]:
        an.codebook["revision"] = codebook_revision(an) + 1
        an.codebook.setdefault("pending", []).append(
            {"date": today(), "revision": an.codebook["revision"],
             "change": note or ("; ".join(ctx["changes"]) or "codebook edited")})
    # Every stamp made during the pass is corrected here, once it is known whether the pass
    # changed the codebook: `version` is the one the codebook will carry at its next
    # application, `revision` the one it has now.
    ver, rev = next_version(an), codebook_revision(an)
    for stamp in ctx.get("stamps") or []:
        stamp["version"] = ver
        stamp["revision"] = rev
    for cid in ctx["redefined"]:
        c = an.code(cid)
        if c is not None:
            c["redefined_version"] = ver
            c["redefined_revision"] = rev
    if ctx["extracts"]:
        an.save_extracts()
    if ctx["codebook"] or ctx["codebook_meta"] or ctx["redefined"]:
        an.save_codebook()
    if ctx["themes"]:
        an.save_themes()
    if ctx["study"]:
        an.save_study()
    if ctx["memos"]:
        memo = an.root / "memos.md"
        body = memo.read_text(encoding="utf-8") if memo.exists() else "# Analytic memos\n"
        memo.write_text(body.rstrip("\n") + f"\n\n## {today()}\n\n" + "".join(f"- {m}\n" for m in ctx["memos"]),
                        encoding="utf-8")


def run_op(an: Analysis, op: dict) -> dict:
    """Execute one operation immediately — the researcher's own hand from the workbench
    (`exec`), or the agent's from the CLI — through the same handler `apply` would use.
    The row is archived to the applied log with its result, so the log is the history of
    everything that changed the analysis, whoever did it."""
    now = dt.datetime.now().isoformat(timespec="seconds")
    # The id is spent and the row archived under `.inbox.lock` — the lock every inbox writer
    # (the daemon, `stage`, `apply`) takes to hand out ids — so a comment staged while this
    # gesture is in flight cannot be given the same number. Handlers never take this lock.
    inbox_lock(an)
    try:
        # `who` names the person (the daemon stamps it from their session); `by` stays the
        # researchers-or-agent switch the handlers read, so a name can never change what an op does.
        names = {k: clean_who(op.get(k)) for k in ("who", "proposed_who")}
        row = {"id": op.get("id") or next_op_id(an), "at": op.get("at") or now, "by": op.get("by") or "agent",
               **({"who": names["who"]} if names["who"] else {}),
               "view": (OP_SPECS.get(str(op.get("op"))) or {}).get("view", "any"), "op": op.get("op"),
               "target": op.get("target"), "args": op.get("args") or {}, "note": op.get("note"), "status": "pending",
               # an accepted proposal keeps who proposed it and when it was accepted
               **{k: op[k] for k in ("proposed_by", "accepted_at") if op.get(k)},
               **({"proposed_who": names["proposed_who"]} if names["proposed_who"] else {})}
        problems = validate_op(an, row)
        if problems:
            raise SystemExit("; ".join(problems))
        ctx = fresh_ctx()
        try:
            summary = HANDLERS[str(row["op"])](an, row, ctx)
        except OpError as exc:
            raise SystemExit(str(exc))
        save_ctx(an, ctx)
        row["status"], row["applied_at"], row["result"] = "applied", now, summary
        row["codebook_changed"] = bool(ctx["codebook"] or ctx["redefined"])
        archive_ops(an, [row])
    finally:
        inbox_unlock(an)
    return row


def run_op_now(an: Analysis, op: dict, quiet: bool = False) -> int:
    """Execute one operation immediately, as the agent's own hand on the data."""
    row = run_op(an, {**op, "by": op.get("by") or "agent"})
    if not quiet:
        print(row["result"])
        if row.get("codebook_changed"):
            print(f"codebook: {len(codebook_pending(an))} unapplied change(s) → v{next_version(an)} at the next coding pass; "
                  "run `stale` to see which transcripts need it")
    return 0


def cmd_exec(an: Analysis, args) -> int:
    """Carry out the researcher's gestures at once — the daemon's path for everything that is
    not a thread. Same handlers as `apply`, same lock, same applied log."""
    try:
        payload = json.loads(args.op)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"--op must be JSON: {exc}")
    if isinstance(payload, dict):
        payload = [payload]
    rows = []
    for raw in payload:
        op = {"op": raw.get("op"), "target": raw.get("target"), "args": raw.get("args") or {},
              "note": raw.get("note"), "by": raw.get("by") or "user"}
        who = clean_who(raw.get("who"))
        if who:
            op["who"] = who
        rows.append(run_op(an, op))
    if getattr(args, "json", False):
        print(json.dumps({"applied": rows}, ensure_ascii=False, default=json_safe))
        return 0
    for r in rows:
        print(f"applied {r['id']} {r['op']}: {r['result']}")
    return 0


def op_number(oid: object) -> int:
    m = re.fullmatch(r"op-(\d+)", str(oid or ""))
    return int(m.group(1)) if m else 0


def cmd_accept(an: Analysis, args) -> int:
    """Accept staged proposal(s): each is carried out now as the researcher's decision — `by:
    user`, with `proposed_by` naming who proposed it and `accepted_at` when — and leaves the
    inbox. The daemon's path for the accept button. The row keeps its id, so the applied log
    shows the proposal and its acceptance as one line, and `changes` lists it for the agent.
    Same claim/settle shape as `apply`, so a second writer cannot take the row meanwhile."""
    now = dt.datetime.now().isoformat(timespec="seconds")
    wanted = [str(x) for x in args.op_ids]
    inbox_lock(an)
    try:
        rows = read_inbox(an)
        todo = []
        for oid in wanted:
            row = next((r for r in rows if str(r.get("id")) == oid), None)
            if row is None:
                raise SystemExit(f"no staged operation {oid}")
            if row.get("op") in THREAD_OPS:
                raise SystemExit(f"{oid} is a thread: reply to it or resolve it; there is nothing to accept")
            if row.get("status") not in (None, "pending", "failed", "stalled"):
                raise SystemExit(f"{oid} is {row.get('status')}; nothing to accept")
            row["status"], row["claimed_at"] = "applying", now
            todo.append(dict(row))
        write_inbox(an, rows)
    finally:
        inbox_unlock(an)
    done: list[dict] = []
    failed: dict[str, str] = {}
    accepter = clean_who(getattr(args, "who", None))
    for row in todo:
        op = {k: v for k, v in row.items() if k not in ("status", "claimed_at", "error", "who", "proposed_who")}
        op["proposed_by"] = row.get("by") or "agent"
        op["by"] = "user"
        op["accepted_at"] = now
        # The name on the row becomes the accepter's; a name the staged row already carried
        # (a person's proposal) is who proposed it.
        if clean_who(row.get("who")):
            op["proposed_who"] = clean_who(row.get("who"))
        if accepter:
            op["who"] = accepter
        try:
            res = run_op(an, op)
        except SystemExit as exc:
            failed[str(row["id"])] = str(exc)
            if not getattr(args, "json", False):
                print(f"FAILED {row['id']} {row['op']}: {exc}")
            continue
        done.append(res)
        if not getattr(args, "json", False):
            print(f"accepted {res['id']} {res['op']}: {res['result']}")
    # settle: the accepted rows leave the inbox (they are archived), a failure keeps its reason,
    # and a thread about a proposal that created something follows the thing it created
    retarget = {str(r["id"]): str(r["created"]) for r in done if r.get("created")}
    done_ids = {str(r["id"]) for r in done}
    inbox_lock(an)
    try:
        rows = read_inbox(an)
        keep = []
        for r in rows:
            oid = str(r.get("id"))
            if oid in done_ids:
                continue
            if oid in failed:
                r["status"], r["error"] = "failed", failed[oid]
                r.pop("claimed_at", None)
            if r.get("op") == "comment" and str(r.get("target")) in retarget:
                r["about"] = r["target"]
                r["target"] = retarget[str(r["target"])]
            keep.append(r)
        write_inbox(an, keep)
    finally:
        inbox_unlock(an)
    if getattr(args, "json", False):
        print(json.dumps({"accepted": done, "failed": failed}, ensure_ascii=False, default=json_safe))
    return 1 if failed else 0


def rejected_log_path(an: Analysis) -> Path:
    return an.root / "reviews" / f"{today()}-rejected.jsonl"


def cmd_reject(an: Analysis, args) -> int:
    """Reject staged proposal(s), on the record: each leaves the inbox and is appended to
    `reviews/<date>-rejected.jsonl` with who rejected it and when. The daemon's path for the
    reject button. Any staged operation that is not a thread can be rejected, whoever staged it;
    a thread is resolved or discarded, never rejected.

    Every id is checked before anything changes, so a refusal leaves the inbox as it was. It
    touches only the inbox and its own log, so it runs under `.inbox.lock` alone (no pass lock):
    a row an `apply` has claimed is `applying` and is refused, as `accept` refuses it."""
    now = dt.datetime.now().isoformat(timespec="seconds")
    wanted = list(dict.fromkeys(str(x) for x in args.op_ids))
    who = clean_who(getattr(args, "who", None))
    inbox_lock(an)
    try:
        rows = read_inbox(an)
        chosen: dict[str, dict] = {}
        for oid in wanted:
            row = next((r for r in rows if str(r.get("id")) == oid), None)
            if row is None:
                raise SystemExit(f"no staged operation {oid}")
            if row.get("op") in THREAD_OPS:
                raise SystemExit(f"{oid} is a thread: reply to it or resolve it; there is nothing to reject")
            if row.get("status") not in (None, "pending", "failed", "stalled"):
                raise SystemExit(f"{oid} is {row.get('status')}; nothing to reject")
            chosen[oid] = row
        rejected = []
        for oid in wanted:
            row = {k: v for k, v in chosen[oid].items() if k not in ("claimed_at", "who", "proposed_who")}
            row["status"], row["rejected_at"], row["rejected_by"] = "rejected", now, "user"
            if who:
                row["who"] = who
            if clean_who(chosen[oid].get("who")):
                row["proposed_who"] = clean_who(chosen[oid].get("who"))
            rejected.append(row)
        # Written to the log before the inbox loses the rows, and under the same lock, so an id
        # is always visible in one file or the other and `next_op_id` can never hand it out again.
        path = rejected_log_path(an)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for o in rejected:
                fh.write(json.dumps(o, ensure_ascii=False, default=json_safe) + "\n")
        write_inbox(an, [r for r in rows if str(r.get("id")) not in chosen])
    finally:
        inbox_unlock(an)
    if getattr(args, "json", False):
        print(json.dumps({"rejected": rejected}, ensure_ascii=False, default=json_safe))
    else:
        for o in rejected:
            print(f"rejected {op_one_line(an, {**o, 'who': o.get('proposed_who')})}"
                  + (f" (by {who})" if who else ""))
        print(f"recorded in {path.relative_to(an.root)}")
    return 0


def direct_changes(an: Analysis) -> list[dict]:
    """The researcher's own operations, carried out at once from the workbench, since the agent
    last acknowledged them (`changes --ack`). Read from the applied logs, in id order — ids are
    monotonic and never reused, so no clock is compared."""
    seen = op_number(an.study.get("agent_seen_op"))
    rows = []
    for path in applied_log_paths(an):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if o.get("by") != "user" or o.get("status") != "applied" or o.get("op") in THREAD_OPS:
                continue
            if op_number(o.get("id")) > seen:
                rows.append(o)
    rows.sort(key=lambda o: op_number(o.get("id")))
    return rows


def cmd_changes(an: Analysis, args) -> int:
    """What the researcher did directly since you last looked: the delta review, read from the
    applied logs rather than from a queue of proposals."""
    rows = direct_changes(an)
    if getattr(args, "json", False):
        print(json.dumps({"since": an.study.get("agent_seen_until"), "changes": rows}, ensure_ascii=False, indent=2, default=json_safe))
    else:
        by_view: dict[str, list[dict]] = defaultdict(list)
        for o in rows:
            by_view[str(o.get("view") or "?")].append(o)
        for view in ("transcript", "codebook", "coverage", "themes", "quotes", "study", "any", "?"):
            if not by_view.get(view):
                continue
            print(f"## {view} ({len(by_view[view])})")
            for o in by_view[view]:
                # In a shared session the name leads the line: which of the researchers did it is
                # the first thing to read. A row from before names existed prints as it always did.
                who = clean_who(o.get("who"))
                head = (f"  [{who}] {o.get('applied_at', '')[:16]}  {op_one_line(an, o, sign=False)}" if who
                        else f"  {o.get('applied_at', '')[:16]}  {op_one_line(an, o)}")
                proposer = clean_who(o.get("proposed_who"))
                print(head + (f"  (accepted {proposer}'s proposal)" if proposer
                              else f"  (accepted the {o['proposed_by']}'s proposal)" if o.get("proposed_by") else ""))
                if o.get("result"):
                    print(f"      → {o['result']}")
            print()
        pend = codebook_pending(an)
        if pend:
            print(f"codebook: {len(pend)} unapplied change(s) → v{next_version(an)} at the next coding pass")
        print(f"changes: {len(rows)} direct change(s) by the researcher since {an.study.get('agent_seen_op') or 'the start'}")
    if getattr(args, "ack", False):
        last = max([op_number(o.get("id")) for o in rows] + [op_number(an.study.get("agent_seen_op"))])
        an.study["agent_seen_op"] = f"op-{last:04d}" if last else None
        an.study["agent_seen_until"] = dt.datetime.now().isoformat(timespec="seconds")
        an.save_study()
        print(f"acknowledged through {an.study['agent_seen_op'] or 'nothing yet'}")
    return 0


def cmd_retrim(an: Analysis, args) -> int:
    op = {"op": "retrim", "target": args.extract_id,
          "args": {k: v for k, v in (("from", args.frm), ("to", args.to),
                                     ("start", args.start), ("end", args.end)) if v is not None}}
    ex = an.extract(args.extract_id)
    if ex is not None and not getattr(args, "force", False) and stage_instead_of_editing(an, ex, op):
        return 0
    return run_op_now(an, op)


def cmd_mark_reviewed(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "mark-reviewed", "args": {k: v for k, v in
                                                           (("transcript", args.transcript), ("extracts", args.extracts),
                                                            ("codes", args.codes), ("themes", args.themes)) if v}})


def cmd_reparent(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "reparent", "target": args.code, "args": {"parent": None if args.root else args.to}})


def cmd_split_code(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "split-code", "target": args.code, "args": {
        "new_id": args.new_id, "extracts": args.extracts, "name": args.name,
        "definition": args.definition, "include": args.include, "exclude": args.exclude}})


def cmd_set_field(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "set-field", "target": args.code,
                           "args": {"field": args.field, "value": args.value, "old": args.old, "force": args.force}})


def cmd_code_status(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "code-status", "target": args.code, "args": {"status": args.status}})


def cmd_new_code(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "new-code", "args": {
        "id": args.id, "name": args.name, "definition": args.definition, "parent": args.parent,
        "include": args.include, "exclude": args.exclude, "tags": args.tags}})


def cmd_reread(an: Analysis, args) -> int:
    reqs = an.study.setdefault("reread_requests", [])
    if args.done:
        n = 0
        for r in reqs:
            if r.get("status") == "open" and r.get("transcript") == args.transcript and (not args.code or r.get("code") == args.code):
                r["status"] = "done"
                r["closed"] = today()
                n += 1
        an.save_study()
        print(f"closed {n} re-read request(s) for {args.transcript}")
        return 0
    if args.transcript:
        return run_op_now(an, {"op": "reread-request", "args": {"transcript": args.transcript, "code": args.code, "note": args.note}})
    open_reqs = [r for r in reqs if r.get("status") == "open"]
    for r in open_reqs:
        print(f"- {r['transcript']}" + (f" / `{r['code']}`" if r.get("code") else "") + (f": {r['note']}" if r.get("note") else "") + f"  (asked {r.get('asked')})")
    print(f"reread: {len(open_reqs)} open request(s)")
    return 0


# ------------------------------------------------------------ theme commands
def cmd_theme_new(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "new-theme", "args": {"name": args.name, "parent": args.parent, "rq": args.rq,
                                                       "id": args.id, "brief": args.brief}})


def theme_fit_json(an: Analysis, th: dict) -> dict:
    """Every live code the theme does not already gather, against the theme: the agent's recall check.

    Not a ranking to accept — a guarantee about what was looked at. For each code: how many of
    its extracts also carry a code already in the theme, how much of its cast the theme already
    has, how much its wording shares with the theme's name, essence and brief, and where it is
    currently placed. The agent reads the extracts behind each row against the brief before
    proposing; the numbers only order the reading.
    """
    pids = {p["id"] for p in an.participants()}
    fam = theme_family(an, th)
    theme_ex = {e["id"] for e in an.extracts if {an.resolve_code(c) for c in e.get("codes", [])} & fam}
    theme_ps = {e["participant"] for e in an.extracts if e["id"] in theme_ex}
    theme_tokens = token_set(" ".join(str(th.get(k) or "") for k in ("name", "essence", "brief")))
    rows = []
    for c in an.live_codes():
        if c["id"] in fam:
            continue
        cfam = code_family(an, c["id"]) if not c.get("parent") else {c["id"]}
        mine = [e for e in an.extracts if e.get("participant") in pids and {an.resolve_code(x) for x in e.get("codes", [])} & cfam]
        both = [e for e in mine if e["id"] in theme_ex]
        cps = {e["participant"] for e in mine}
        kinds = Counter(e.get("kind", "said") for e in mine)
        placed = [str(t.get("id")) for t in an.themes["themes"]
                  if c["id"] in (t.get("codes") or []) and t.get("status") not in ("merged", "dropped")]
        ctoks = token_set(" ".join([c["id"].replace(".", " ").replace("-", " "), c.get("name") or "", c.get("definition") or ""]))
        rows.append({
            "code": c["id"], "name": c.get("name") or "", "parent": c.get("parent"), "status": c.get("status"),
            "extracts": len(mine), "participants": len(cps),
            "cooccur": len(both), "cooccur_share": round(len(both) / len(mine), 3) if mine else 0.0,
            "shared_participants": len(cps & theme_ps),
            "lexical": round(jaccard(ctoks, theme_tokens), 3),
            "kinds": {"said": kinds["said"], "did": kinds["did"], "intent": kinds["intent"]},
            "placed_in": placed,
        })
    rows.sort(key=lambda r: (-r["cooccur_share"], -r["cooccur"], -r["shared_participants"], -r["lexical"], r["code"]))
    return {"theme": th.get("id"), "name": th.get("name") or "", "family": sorted(fam),
            "theme_extracts": len(theme_ex), "theme_participants": len(theme_ps), "N": len(pids),
            "brief": th.get("brief") or "", "codes": rows}


def cmd_theme_fit(an: Analysis, args) -> int:
    th = an.theme(args.theme)
    if th is None:
        raise SystemExit(f"no theme {args.theme}")
    data = theme_fit_json(an, th)
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2, default=json_safe))
        return 0
    print(f"# {data['theme']} · {data['name']}: every live code, against the theme ({today()})\n")
    print(f"The theme gathers {', '.join(data['family']) or 'no codes yet'}: {data['theme_extracts']} extract(s) from "
          f"{data['theme_participants']}/{data['N']} participant(s).")
    if data["brief"].strip():
        print("\nBrief:\n" + "\n".join("  " + l for l in data["brief"].strip().splitlines()))
    else:
        print("\nThe theme has no brief yet; read its name and essence as the rule, and say so in the proposal.")
    print("\n| code | n/N | extracts | ride along with the theme | shared participants | wording | said/did/intent | placed in |")
    print("|---|---|---|---|---|---|---|---|")
    for r in data["codes"]:
        ride = f"{r['cooccur']} ({r['cooccur_share']:.0%})" if r["extracts"] else "-"
        k = r["kinds"]
        print(f"| `{r['code']}` {r['name']} | {r['participants']}/{data['N']} | {r['extracts']} | {ride} | {r['shared_participants']} | {r['lexical']:.2f} | {k['said']}/{k['did']}/{k['intent']} | {', '.join(r['placed_in']) or '-'} |")
    print(f"\n{len(data['codes'])} code(s) listed — all of them, not a shortlist. This is a recall check, not a ranking to accept: "
          "read the extracts behind each row (`collate CODE`) against the brief before proposing, and propose with a line of why "
          f"(`stage --op '{{\"op\": \"assign-theme\", \"target\": \"CODE\", \"args\": {{\"theme\": \"{data['theme']}\", \"why\": \"...\"}}}}'`; "
          "add `\"add\": true` for a code already placed in another theme, so accepting adds it here rather than moving it). "
          "A code that never rides along can still belong; a code that always does can still be a different claim.")
    return 0


def close_theme_request(th: dict, kind: str) -> int:
    """Close a theme's open errands of one kind. A `both` request is *narrowed* to its other half
    rather than closed, so servicing the claims never hides a code proposal still owed (or vice
    versa). Returns how many requests moved."""
    other = {"codes": "claims", "claims": "codes"}[kind]
    n = 0
    for r in th.get("requests") or []:
        if r.get("status") != "open":
            continue
        if r.get("kind") == kind:
            r["status"] = "done"
            r["closed"] = today()
            n += 1
        elif r.get("kind") == "both":
            r["kind"] = other
            r["narrowed"] = today()
            n += 1
    return n


# Two or more words between double quotes: a participant's words typed into a claim, whatever their
# length. The paper verifier's five-word heuristic is for finding quotes to check, not for this.
QUOTED_WORDS_RE = re.compile(r'["“][^"”\n]*\S\s+\S[^"”\n]*["”]')


def cmd_theme_claim(an: Analysis, args) -> int:
    """Write the agent's candidate claims for a theme — its field, never staged for acceptance.

    Each claim is a sentence, the tension it survives, and an evidence line the script computes
    here (n/N, the kind mix, the codes) so it can never drift from `coverage` unnoticed. Quotes
    are cited by extract id; the words are rendered by the inspector and the report."""
    th = an.theme(args.theme)
    if th is None:
        raise SystemExit(f"no theme {args.theme}")
    if args.clear:
        th.pop("claims", None)
        th.pop("claims_written", None)
        an.save_themes()
        print(f"{th['id']}: claims cleared")
        return 0
    if args.check:
        stale = claims_stale(an, th)
        for why in stale:
            print(f"stale: {why}")
        ev = claim_evidence(an, th)
        print(f"{th['id']}: {len(th.get('claims') or [])} claim(s); evidence now {ev['n']}/{ev['N']} · said {ev['said']} / did {ev['did']} / intent {ev['intent']}"
              + ("; rewrite them" if stale else "; current"))
        return 1 if stale else 0
    incoming: list[dict] = []
    if args.file:
        raw = json.loads(Path(args.file).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw = [raw]
        incoming = [dict(x) for x in raw]
    if args.text:
        incoming.append({"text": args.text, "tension": args.tension})
    if not incoming:
        raise SystemExit("theme claim needs --text (with --tension) or --file claims.json, or --check / --clear")
    tensions = list(th.get("tensions") or [])
    if not tensions:
        raise SystemExit(f"{th['id']} has no tensions. A claim names the account that complicates it, so record one first "
                         f"(`theme tension {th['id']} --add E-...`); a pattern with no exceptions is one you have not looked at hard enough.")
    cleaned = []
    for i, cl in enumerate(incoming, 1):
        text = norm(str(cl.get("text") or ""))
        if len(text.split()) < 5:
            raise SystemExit(f"claim {i}: a claim is a sentence a reader could disagree with; this one has {len(text.split())} word(s)")
        # A claim may cite an extract by id; it may not carry a participant's words. The inspector
        # and the report render the quote from the extract, which is the only place words come from.
        if find_quotes_in_markdown(text) or QUOTED_WORDS_RE.search(text) or text.lstrip().startswith(">"):
            raise SystemExit(f"claim {i} contains a quotation. Cite the extract by id (E-0041) instead; the words are rendered from the record")
        t_eid = str(cl.get("tension") or "") or tensions[0]
        if t_eid not in tensions:
            raise SystemExit(f"claim {i}: tension {t_eid} is not in {th['id']}'s tensions ({', '.join(tensions)}); add it there first")
        for eid in sorted(set(re.findall(r"\bE-\d{4,}\b", text))):
            if an.extract(eid) is None:
                raise SystemExit(f"claim {i} cites {eid}, which does not exist")
        cleaned.append({"text": text, "tension": t_eid, "evidence": claim_evidence(an, th)})
    if len(cleaned) > 4:
        raise SystemExit("two to four candidate claims per theme; more is a list nobody reads")
    th["claims"] = cleaned if args.replace or not th.get("claims") else list(th["claims"]) + cleaned
    if len(th["claims"]) > 4:
        raise SystemExit(f"{th['id']} would carry {len(th['claims'])} claims; pass --replace, or keep it to four")
    th["claims_written"] = {"by": "agent", "at": dt.datetime.now().isoformat(timespec="seconds"),
                            "version": int(an.codebook.get("version", 1))}
    if args.close_request:
        close_theme_request(th, "claims")
    an.save_themes()
    ev = th["claims"][-1]["evidence"]
    print(f"{th['id']}: {len(th['claims'])} claim(s) written against {ev['n']}/{ev['N']} participants · "
          f"said {ev['said']} / did {ev['did']} / intent {ev['intent']}")
    return 0


def cmd_theme_propose(an: Analysis, args) -> int:
    """The agent's case for what it did *not* propose: the near misses, each with the clause of
    the brief that excluded it, and a second reading of the theme's edge where one exists."""
    th = an.theme(args.theme)
    if th is None:
        raise SystemExit(f"no theme {args.theme}")
    if args.clear:
        th.pop("proposal", None)
        an.save_themes()
        print(f"{th['id']}: proposal cleared")
        return 0
    near = []
    for cid, why in args.near_miss or []:
        if an.code(cid) is None:
            raise SystemExit(f"no code {cid}")
        near.append({"code": cid, "why_not": why})
    if len(near) > 6:
        raise SystemExit("near misses: about five, not every code you passed over")
    if not near and not args.reading:
        raise SystemExit("theme propose needs --near-miss CODE WHY (repeatable) and/or --reading TEXT, or --clear")
    prop = dict(th.get("proposal") or {})
    if near:
        prop["near_misses"] = near
    if args.reading:
        prop["second_reading"] = args.reading
    prop["round"] = args.round or prop.get("round")
    prop["at"] = today()
    th["proposal"] = prop
    if args.close_request:
        close_theme_request(th, "codes")
    an.save_themes()
    print(f"{th['id']}: proposal recorded — {len(near)} near miss(es)" + (", a second reading" if args.reading else ""))
    return 0


def cmd_theme_request(an: Analysis, args) -> int:
    th = an.theme(args.theme) if args.theme else None
    if args.theme and th is None:
        raise SystemExit(f"no theme {args.theme}")
    if args.done:
        if th is None:
            raise SystemExit("theme request --done needs a theme id")
        if args.kind:
            if args.kind not in ("codes", "claims"):
                raise SystemExit("--kind must be codes or claims")
            n = close_theme_request(th, args.kind)
        else:
            n = 0
            for r in th.get("requests") or []:
                if r.get("status") == "open":
                    r["status"] = "done"
                    r["closed"] = today()
                    n += 1
        an.save_themes()
        print(f"{args.theme}: closed {n} request(s)")
        return 0
    if th and (args.codes or args.claims):
        kind = "both" if (args.codes and args.claims) else ("codes" if args.codes else "claims")
        return run_op_now(an, {"op": "theme-request", "target": th["id"], "args": {"kind": kind, "note": args.note}})
    open_reqs = open_theme_requests(an)
    for r in open_reqs:
        if not th or r["theme"] == th["id"]:
            print(f"- {r['theme']} {r['name']}: {r['kind']}" + (f" — {r['note']}" if r.get("note") else "") + f"  (asked {r.get('asked')})")
    print(f"theme request: {len(open_reqs)} open")
    return 0


# ------------------------------------------------------------------ the paper
TEX_TITLE_RE = re.compile(r"\\title\*?\{(.+?)\}", re.S)
TEX_SECTION_RE = re.compile(r"\\(sub)*section\*?\{(.+?)\}")
TEX_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.+?)\\end\{abstract\}", re.S)


def paper_digest(an: Analysis) -> str:
    """A cheap refresher between full reads: title, abstract, headings, and every sentence that
    mentions a research question or a theme by name. Not a substitute for reading the draft."""
    themes = [t for t in an.themes["themes"] if t.get("status") not in ("merged", "dropped") and t.get("id") != MISC_THEME]
    rq_ids = [str(r.get("id")) for r in an.study.get("research_questions") or []]
    out = [f"# Paper digest ({today()})", ""]
    papers = registered_papers(an)
    if not papers:
        out.append("No paper draft is registered. `paper --add <path>` names one (relative to the analysis folder).")
        return "\n".join(out) + "\n"
    for p in papers:
        out.append(f"## {p['path']}" + ("" if p["exists"] else "  (missing)"))
        if not p["exists"]:
            out.append("")
            continue
        text = Path(p["abs"]).read_text(encoding="utf-8", errors="replace")
        is_tex = p["abs"].endswith(".tex") or "\\section" in text
        out.append(f"{p['words']} words")
        m = TEX_TITLE_RE.search(text) if is_tex else re.search(r"^#\s+(.+)$", text, re.M)
        if m:
            out.append(f"**Title:** {norm(m.group(1))}")
        if is_tex:
            am = TEX_ABSTRACT_RE.search(text)
            abstract = norm(re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", " ", am.group(1)).replace("{", " ").replace("}", " ")) if am else ""
            heads = [("  " if h[0] else "") + norm(h[1]) for h in TEX_SECTION_RE.findall(text)]
        else:
            am = re.search(r"^##?\s+Abstract\s*$(.+?)(?=^#)", text, re.M | re.S)
            abstract = norm(am.group(1)) if am else ""
            heads = [norm(h) for h in re.findall(r"^#{1,3}\s+(.+)$", text, re.M)]
        if abstract:
            out += ["", "**Abstract:** " + abstract]
        if heads:
            out += ["", "**Headings:**"] + [f"- {h}" for h in heads]
        body = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", " ", text).replace("{", " ").replace("}", " ") if is_tex else text
        # a heading has no full stop, so it would glue itself onto the sentence after it
        body = re.sub(r"^#{1,6}\s.*$", "", body, flags=re.M)
        sentences = [norm(x) for x in re.split(r"(?<=[.!?])\s+|\n{2,}", body) if len(x.split()) >= 5]
        hits = []
        for sent in sentences:
            why = []
            for rid in rq_ids:
                if re.search(rf"\b{re.escape(rid)}\b", sent):
                    why.append(rid)
            stoks = token_set(sent)
            for t in themes:
                ntoks = token_set(str(t.get("name") or ""))
                if ntoks and len(ntoks & stoks) >= max(2, (len(ntoks) + 1) // 2):
                    why.append(str(t.get("id")))
            if why:
                hits.append((sent, sorted(set(why))))
        if hits:
            out += ["", f"**Sentences that touch a research question or a theme ({len(hits)}):**"]
            for sent, why in hits[:60]:
                out.append(f"- [{', '.join(why)}] {sent[:240]}{'…' if len(sent) > 240 else ''}")
        out.append("")
    framing = str(an.study.get("framing") or "").strip()
    out += ["## Framing (the agent's reading, shown above the Themes board)", "", framing or "_not written yet — read the draft in full, then `paper --framing \"...\"`_", ""]
    return "\n".join(out) + "\n"


def cmd_paper(an: Analysis, args) -> int:
    if args.add:
        path = Path(args.add)
        path = (path if path.is_absolute() else Path.cwd() / path).resolve()
        try:
            rel = str(path.relative_to(an.root.resolve()))
        except ValueError:
            try:
                rel = str(Path("..") / path.relative_to(an.root.resolve().parent))
            except ValueError:
                rel = str(path)
        papers = an.study.setdefault("paper", [])
        if any((p.get("path") if isinstance(p, dict) else p) == rel for p in papers):
            print(f"{rel} is already registered")
        else:
            papers.append({"path": rel})
            an.save_study()
            print(f"registered {rel}" + ("" if path.exists() else "  (warning: the file does not exist yet)"))
            if not str(an.study.get("framing") or "").strip():
                print("next: read it in full, then `paper --framing \"...\"` so the board carries what the paper is arguing")
        return 0
    if args.framing is not None:
        an.study["framing"] = str(args.framing)
        an.save_study()
        memo = an.root / "memos.md"
        body = memo.read_text(encoding="utf-8") if memo.exists() else "# Analytic memos\n"
        memo.write_text(body.rstrip("\n") + f"\n\n## {today()}\n\n- framing written from the paper draft(s): "
                        + "; ".join(p["path"] for p in registered_papers(an)) + "\n", encoding="utf-8")
        print(f"framing written ({len(str(args.framing).split())} words)")
        return 0
    if args.digest:
        print(paper_digest(an))
        return 0
    if args.check:
        files = [Path(p["abs"]) for p in registered_papers(an) if p["exists"]]
        if not files:
            raise SystemExit("no registered paper draft exists on disk")
        total = problems = 0
        for path in files:
            print(f"## {path}")
            n, bad = verify_quotes_file(an, path, quiet=True)
            total += n
            problems += bad
        print(f"paper --check: {total} quote(s) checked across {len(files)} draft(s), {problems} problem(s)")
        return 1 if problems else 0
    papers = registered_papers(an)
    if not papers:
        print("No paper draft registered. `paper --add <path>` names one; the agent then reads it in full at the start of "
              "theme work and writes what it took as `framing`.")
        return 0
    for p in papers:
        print(f"- {p['path']}  " + (f"{p['words']} words" if p["exists"] else "MISSING") + f"  ({p['abs']})")
    framing = str(an.study.get("framing") or "").strip()
    print("\nframing: " + (framing if framing else "not written yet"))
    print("\n`paper --digest` for a refresher; the theme operation reads the draft(s) in full.")
    return 0


def cmd_theme_assign(an: Analysis, args) -> int:
    dest = MISC_THEME if args.misc else (None if args.unplaced else args.to)
    return run_op_now(an, {"op": "assign-theme", "target": args.code, "args": {"theme": dest}})


def cmd_theme_set(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "set-theme-field", "target": args.theme,
                           "args": {"field": args.field, "value": args.value, "old": args.old, "force": args.force}})


def cmd_theme_tension(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "set-tension", "target": args.theme, "args": {"add": args.add, "remove": args.remove}})


def cmd_theme_select(an: Analysis, args) -> int:
    if args.remove:
        for eid in args.remove:
            run_op_now(an, {"op": "deselect-quote", "target": args.theme, "args": {"extract": eid}}, quiet=True)
            print(f"{args.theme}: deselected {eid}")
    for eid in args.add or []:
        run_op_now(an, {"op": "select-quote", "target": args.theme, "args": {"extract": eid, "at": args.at}}, quiet=True)
        print(f"{args.theme}: selected {eid}")
    th = an.theme(args.theme)
    print(f"{args.theme}: {len(th.get('selected_extracts') or [])} quote(s) in order: {', '.join(th.get('selected_extracts') or []) or '-'}")
    return 0


def cmd_theme_trim(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "quote-span", "target": args.theme, "args": {
        "extract": args.extract, "from": args.frm, "to": args.to, "start": args.start, "end": args.end, "clear": args.clear}})


def cmd_theme_merge(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "merge-theme", "target": args.source, "args": {"into": args.target}})


def cmd_theme_drop(an: Analysis, args) -> int:
    return run_op_now(an, {"op": "drop-theme", "target": args.theme, "args": {"why": args.why}})


def theme_mermaid(an: Analysis) -> str:
    """The thematic map, drawn from themes.yaml so the document and the board agree."""
    lines = ["graph LR"]
    placed: set[str] = set()
    for th in an.themes["themes"]:
        if th.get("status") in ("merged", "dropped"):
            continue
        tid = str(th.get("id"))
        label = str(th.get("name") or tid).replace("[", "(").replace("]", ")").replace('"', "'")
        lines.append(f'  {tid}["{label}"]')
        if th.get("parent"):
            lines.append(f"  {th['parent']} --> {tid}")
        for cid in th.get("codes") or []:
            node = re.sub(r"[^A-Za-z0-9]", "_", cid)
            lines.append(f"  {tid} --> {node}({cid})")
            placed.add(cid)
    unplaced = [c["id"] for c in an.live_codes() if c["id"] not in placed and not c.get("parent")]
    if unplaced:
        lines.append('  UNPLACED["unplaced"]')
        for cid in unplaced:
            lines.append(f"  UNPLACED --> {re.sub(r'[^A-Za-z0-9]', '_', cid)}({cid})")
    return "\n".join(lines) + "\n"


def cmd_theme_mermaid(an: Analysis, args) -> int:
    print(theme_mermaid(an))
    return 0


# ------------------------------------------------------------ open the workbench
def app_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "app"


def preflight(an: Analysis) -> tuple[list[str], list[str]]:
    """What `lint:plan` is to a hand-authored plan, this is to a data-driven page."""
    # `validate` already lints the inbox, so this is only validate + verify; repeating the
    # inbox checks here would report every bad line twice.
    errors, warnings = validate(an)
    verrors, vwarnings = verify(an)
    return errors + verrors, warnings + vwarnings


def resolve_open_target(an: Analysis, target: str | None) -> str:
    views = {"transcript", "codebook", "coverage", "themes", "quotes", "study", "history"}
    if not target:
        return "view=transcript"
    if target in views:
        return f"view={target}"
    if an.transcript(target) is not None:
        return f"view=transcript&t={target}"
    if an.extract(target) is not None:
        e = an.extract(target)
        return f"view=transcript&t={e['transcript']}&e={target}"
    if an.code(target) is not None:
        return f"view=codebook&c={target}"
    if an.theme(target) is not None:
        return f"view=themes&th={target}"
    raise SystemExit(f"{target!r} is not a view, transcript, extract, code, or theme id")


def cmd_open(an: Analysis, args) -> int:
    import shutil as _shutil
    import subprocess

    if not (app_dir() / "server.mjs").exists():
        raise SystemExit(f"the workbench app is missing at {app_dir()}")
    if _shutil.which("node") is None:
        raise SystemExit("node is not on PATH; the workbench needs it (the plan viewer does too)")
    errors, warnings = preflight(an)
    for w in warnings[:12]:
        print(f"warning: {w}")
    if len(warnings) > 12:
        print(f"... and {len(warnings) - 12} more warning(s); run `validate` and `verify` for the full list")
    for e in errors:
        print(f"ERROR: {e}")
    if errors and not args.force:
        print(f"open: {len(errors)} error(s). Fix the data first, or pass --force to open anyway.")
        return 1
    rc, out = launch_workbench(an, args)
    sys.stdout.write(out)
    if rc != 0:
        raise SystemExit(f"the workbench daemon did not start (exit {rc})")
    # The handoff (plans/2026-11-14-embedded-claude.plan.md §2.3): inside a Claude Code session, offer this
    # very thread to the page, so the researcher can continue it in the workbench's Agent panel.
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    if session_id and not getattr(args, "no_handoff", False):
        origin = workbench_origin_from(out) or WORKBENCH_DEFAULT_ORIGIN
        ok, msg = offer_handoff(an, origin, session_id)
        (sys.stdout if ok else sys.stderr).write(msg + "\n")
    return 0


def launch_workbench(an: Analysis, args) -> tuple[int, str]:
    """Start (or reuse) the workbench daemon on this folder; returns the exit code and stdout (the URL line)."""
    import subprocess

    params = resolve_open_target(an, args.target)
    cmd = ["node", str(app_dir() / "server.mjs"), str(an.root.resolve()), "--params", params]
    if args.no_open:
        cmd.append("--no-open")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
    return res.returncode, res.stdout


# ---- the terminal handoff: this Claude Code thread, continued in the workbench's Agent panel ----
# The webmcp-bridge daemon (this repo's `webmcp-bridge` Claude Code plugin) keeps a registry of terminal sessions
# offered to pages. `open` offers this session; the page lists it under "From your terminal" and loads
# it under the same id. Found the way the plugin's own hooks find the daemon.
WEBMCP_CANDIDATE_PORTS = (8737, 49237, 52451, 55913, 61327)
WORKBENCH_DEFAULT_ORIGIN = "http://localhost:47821"
WORKBENCH_PIDFILE_DEFAULT = "/tmp/ta-workbench.json"


# The daemon and this script read the same overrides, so a test or a dry run can have a daemon,
# a pidfile and a home of its own and never touch the real ones. Read at call time, not import
# time, so a test can set them after importing this module.
def workbench_pidfile() -> Path:
    return Path(os.environ.get("TA_WORKBENCH_PIDFILE") or WORKBENCH_PIDFILE_DEFAULT)


def workbench_home() -> Path:
    raw = os.environ.get("TA_WORKBENCH_HOME")
    return Path(os.path.abspath(Path(raw).expanduser())) if raw else Path.home() / ".ta-workbench"


def webmcp_daemon_base() -> str | None:
    """`http://127.0.0.1:<port>` of the running webmcp-bridge daemon, or None."""
    import urllib.request

    def is_daemon(port: int | str) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/id", timeout=1) as r:
                return json.load(r).get("daemon") == "webmcp-bridge"
        except Exception:
            return False

    pinned = os.environ.get("WEBMCP_BRIDGE_PORT", "").strip()
    if pinned:
        return f"http://127.0.0.1:{pinned}"
    state = Path(os.environ.get("WEBMCP_BRIDGE_STATE") or Path.home() / ".webmcp-bridge")
    try:
        port = json.loads((state / "daemon.json").read_text()).get("port")
        if port and is_daemon(port):
            return f"http://127.0.0.1:{port}"
    except Exception:
        pass
    for port in WEBMCP_CANDIDATE_PORTS:
        if is_daemon(port):
            return f"http://127.0.0.1:{port}"
    return None


def workbench_origin_from(stdout: str) -> str | None:
    """The workbench's origin from server.mjs's `[ta-workbench] http://localhost:<port>/?analysis=…` line."""
    m = re.search(r"\[ta-workbench\] (https?://[^/\s]+)", stdout)
    return m.group(1) if m else None


def workbench_origin_running() -> str | None:
    """The origin of the workbench daemon already running on this machine, from its pidfile."""
    try:
        port = json.loads(workbench_pidfile().read_text()).get("port")
        return f"http://localhost:{port}" if port else None
    except Exception:
        return None


def offer_handoff(an: Analysis, origin: str, session_id: str, forget: bool = False) -> tuple[bool, str]:
    """Offer (or withdraw) a terminal session to the workbench page at `origin`. Never raises: (ok, one line)."""
    import urllib.error
    import urllib.request

    base = webmcp_daemon_base()
    if base is None:
        return False, "[handoff] skipped: no webmcp-bridge daemon is running (the webmcp-bridge plugin starts one with each Claude Code session)"
    if forget:
        path, body = "/handoffs/forget", {"sessionId": session_id}
    else:
        pid = os.environ.get("CLAUDE_PID", "").strip()
        body = {
            "sessionId": session_id,
            "cwd": str(Path.cwd()),
            "origin": origin,
            "title": f"{an.study.get('study') or an.root.name} · thematic analysis",
            "note": "handed off by ta.py open",
            "tags": {"skill": "thematic-analysis", "analysis": str(an.root.resolve())},
        }
        if pid.isdigit():
            body["pid"] = int(pid)
        path = "/handoff"
    req = urllib.request.Request(f"{base}{path}", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        if e.code == 404 and not forget:
            return False, f"[handoff] skipped: the webmcp-bridge daemon at {base} predates handoffs; restart it from the current plugin (it refused /handoff: {detail})"
        return False, f"[handoff] the webmcp-bridge daemon at {base} refused it ({e.code}): {detail}"
    except Exception as e:  # connection refused, timeout
        return False, f"[handoff] could not reach the webmcp-bridge daemon at {base}: {e}"
    if forget:
        return True, f"[handoff] withdrawn: session {session_id} is no longer offered to the workbench"
    return True, (
        f"[handoff] this terminal thread ({session_id[:8]}…) is waiting in the workbench: Agent → Threads → From your terminal. "
        f"Press Ctrl+D here to release it before continuing in the browser; `claude --resume {session_id}` brings it back."
    )


def cmd_handoff(an: Analysis, args) -> int:
    session_id = (args.session or os.environ.get("CLAUDE_CODE_SESSION_ID", "")).strip()
    if not session_id:
        print("handoff: no session id; run this inside a Claude Code session (its shell commands carry CLAUDE_CODE_SESSION_ID), or pass --session", file=sys.stderr)
        return 2
    origin = args.origin or workbench_origin_running() or WORKBENCH_DEFAULT_ORIGIN
    ok, msg = offer_handoff(an, origin, session_id, forget=args.forget)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def cmd_serve(an: Analysis, args) -> int:
    import subprocess

    cmd = ["node", str(app_dir() / "server.mjs")]
    if args.stop:
        cmd.append("--stop")
    elif args.status:
        cmd.append("--status")
    else:
        cmd += [str(an.root.resolve()), "--no-open"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    sys.stdout.write(res.stdout)
    sys.stderr.write(res.stderr)
    return res.returncode


# ------------------------------------------------------------------ checkpoints
# A copy of the data files, taken by hand, when a share starts and stops, and every five minutes
# of a share in which something changed (the daemon runs `checkpoint --why auto`). They live
# under the workbench's home, not in the analysis folder: two dozen copies of the data per
# session do not belong in the repository that holds the analysis (D-5).
DATA_FILES = ("study.yaml", "codebook.yaml", "extracts.jsonl", "themes.yaml", "inbox.jsonl", "memos.md")
CHECKPOINTS_KEPT = 100
CHECKPOINT_STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})(?:-(\d+))?$")


def _sha1(b: bytes) -> str:
    import hashlib

    return hashlib.sha1(b).hexdigest()


def checkpoint_folder(an: Analysis) -> Path:
    """`$TA_WORKBENCH_HOME/checkpoints/<name>-<8 hex>/`: the name is for the eye (the folder's
    last three path components), the hash of its real path is what keeps two folders apart."""
    real = os.path.realpath(an.root)
    parts = [p for p in Path(real).parts if p not in (os.sep, "/")]
    name = re.sub(r"[^A-Za-z0-9._-]", "_", "-".join(parts[-3:]))[:60]
    return workbench_home() / "checkpoints" / f"{name}-{_sha1(real.encode('utf-8'))[:8]}"


def _private_dir(path: Path) -> None:
    """Create a directory, and any missing parent, readable by its owner only: what goes in it
    is participant data. A directory that already exists is left as it is."""
    missing = []
    p = path
    while not p.exists() and p.parent != p:
        missing.append(p)
        p = p.parent
    for d in reversed(missing):
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            pass


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def list_checkpoints(an: Analysis) -> list[dict]:
    """This folder's checkpoints, oldest first. A checkpoint whose meta.json cannot be read is
    still listed, without its description, but `--restore` refuses it: with no record of which
    files it held, a file it lost could not be told from one it never had."""
    folder = checkpoint_folder(an)
    if not folder.is_dir():
        return []
    out = []
    for p in folder.iterdir():
        m = CHECKPOINT_STAMP_RE.match(p.name)
        if not m or not p.is_dir():
            continue
        try:
            meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
        out.append({"stamp": p.name, "path": p, "meta": meta if isinstance(meta, dict) else None,
                    "key": (m.group(1), int(m.group(2) or 1))})
    out.sort(key=lambda c: c["key"])
    return out


def _checkpoint_hashes(cp: dict) -> dict[str, str]:
    files = (cp.get("meta") or {}).get("files")
    if isinstance(files, dict):
        return {str(k): str((v or {}).get("sha1")) for k, v in files.items()}
    out = {}
    for name in DATA_FILES:
        p = cp["path"] / name
        if p.is_file():
            out[name] = _sha1(p.read_bytes())
    return out


def _checkpoint_intact(cp: dict) -> bool:
    """Whether a checkpoint still holds every file its meta.json records, byte for byte. One with
    no readable meta.json is not intact: there is no saying what it held."""
    files = (cp.get("meta") or {}).get("files")
    if not isinstance(files, dict):
        return False
    for name, rec in files.items():
        try:
            if _sha1((cp["path"] / str(name)).read_bytes()) != str((rec or {}).get("sha1")):
                return False
        except OSError:
            return False
    return True


def _checkpoint_holds(cp: dict, hashes: dict[str, str]) -> bool:
    """Whether this checkpoint is exactly the state `hashes` describes and can still be restored.
    Any doubt (no manifest, a record that is not a mapping, a file that cannot be read) is a no:
    the caller then takes a fresh one instead of leaning on a damaged copy."""
    try:
        return _checkpoint_intact(cp) and _checkpoint_hashes(cp) == hashes
    except (OSError, AttributeError, TypeError, ValueError):
        return False


def _read_data_files(an: Analysis) -> dict[str, bytes]:
    out = {}
    for name in DATA_FILES:
        try:
            out[name] = (an.root / name).read_bytes()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SystemExit(f"could not read {name} ({exc}); no checkpoint was taken")
    return out


def _counts_of(data: dict[str, bytes]) -> dict:
    """What a person recognises a state by, read from the copied bytes themselves (so the counts
    describe exactly what was copied): extracts, live codes, live themes. Best effort: a file
    that will not parse leaves its count null rather than costing the checkpoint."""
    counts: dict = {"extracts": None, "codes": None, "themes": None}
    try:
        counts["extracts"] = sum(1 for line in data.get("extracts.jsonl", b"").decode("utf-8").splitlines() if line.strip())
    except UnicodeDecodeError:
        pass
    try:
        cb = yaml.safe_load(data.get("codebook.yaml", b"").decode("utf-8")) or {}
        counts["codes"] = sum(1 for c in cb.get("codes") or [] if isinstance(c, dict) and c.get("status") in ("candidate", "accepted"))
    except Exception:  # a hand-edited file that will not parse is validate's business, not this one's
        pass
    try:
        th = yaml.safe_load(data.get("themes.yaml", b"").decode("utf-8")) or {}
        counts["themes"] = sum(1 for t in th.get("themes") or [] if isinstance(t, dict) and t.get("status") not in ("merged", "dropped"))
    except Exception:
        pass
    return counts


def take_checkpoint(an: Analysis, why: str | None = None, who: str | None = None,
                    protect: set[str] | frozenset = frozenset(), inbox_held: bool = False) -> dict:
    """Copy the six data files into a new checkpoint, unless nothing changed since the newest.

    The caller holds `.apply.lock` (so no data file is half-written); this takes `.inbox.lock`
    while it reads, which covers the daemon's inbox writes, unless the caller already holds it
    (`inbox_held`: the lock is not re-entrant). Everything is read into memory under the locks
    and written out after, into a hidden folder that is renamed into place whole, so a
    checkpoint either exists complete or not at all."""
    import secrets
    import shutil as _shutil
    import time

    if not inbox_held:
        inbox_lock(an)
    try:
        data = _read_data_files(an)
    finally:
        if not inbox_held:
            inbox_unlock(an)
    files = {name: {"size": len(b), "sha1": _sha1(b)} for name, b in data.items()}
    existing = list_checkpoints(an)
    # "Nothing changed since the newest" is only an answer if the newest can still be restored:
    # its files are read back and compared, six small reads, before it stands in for a copy.
    if existing and _checkpoint_holds(existing[-1], {n: f["sha1"] for n, f in files.items()}):
        return {"skipped": True, "latest": existing[-1]["stamp"]}
    folder = checkpoint_folder(an)
    _private_dir(folder)
    now = dt.datetime.now()
    base = now.strftime("%Y-%m-%dT%H-%M-%S")
    tmp = folder / f".tmp-{base}-{secrets.token_hex(4)}"
    tmp.mkdir(mode=0o700)
    try:
        for name, b in data.items():
            _write_private(tmp / name, b)
        meta = {"root": os.path.realpath(an.root), "at": now.isoformat(timespec="seconds"), "why": why,
                **({"who": who} if who else {}), "files": files, "counts": _counts_of(data)}
        _write_private(tmp / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
        n = 1
        while True:
            stamp = base if n == 1 else f"{base}-{n}"
            dest = folder / stamp
            if not dest.exists():
                try:
                    os.rename(tmp, dest)
                    break
                except OSError:
                    if not dest.exists():
                        raise
            n += 1
    except BaseException:
        _shutil.rmtree(tmp, ignore_errors=True)
        raise
    # Keep the newest hundred. A restore protects the checkpoint it is restoring, which may be
    # the oldest; hidden folders a crashed run left behind go once they are an hour old.
    kept = list_checkpoints(an)
    excess = len(kept) - CHECKPOINTS_KEPT
    for cp in kept:
        if excess <= 0:
            break
        if cp["stamp"] in protect or cp["stamp"] == stamp:
            continue
        _shutil.rmtree(cp["path"], ignore_errors=True)
        excess -= 1
    for p in folder.glob(".tmp-*"):
        try:
            if p.is_dir() and time.time() - p.stat().st_mtime > 3600:
                _shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass
    return {"checkpoint": stamp, "dir": str(dest), "why": why, "skipped": False}


def restore_checkpoint(an: Analysis, stamp: str, who: str | None = None) -> dict:
    """Put the folder back to a checkpoint. In order: (1) reserve the next operation id, (2) take
    a checkpoint of the present, (3) write every file of the checkpoint beside its place, then
    rename each into it, and remove any data file the checkpoint did not have, (4) append one
    `restore` row to today's applied log. The applied log is never rewound: it stays the record
    of what was done, and the restore is one more line in it.

    It is not one transaction: a crash between two renames leaves files of both states. Nothing
    is lost by that (step 2 saved the present, the checkpoint is untouched), and running the same
    restore again finishes it.

    The caller holds `.apply.lock`. `.inbox.lock` is held from (1) to (4): the restored inbox may
    lack ids spent since the checkpoint, and the restore row, whose id was reserved while the
    present inbox still held them, is what keeps them spent. Holding it throughout means no other
    writer can be handed that id meanwhile."""
    cps = list_checkpoints(an)
    target = next((c for c in cps if c["stamp"] == stamp), None)
    if target is None:
        newest = cps[-1]["stamp"] if cps else None
        raise SystemExit(f"there is no checkpoint {stamp} for this folder"
                         + (f" (the newest is {newest}); `checkpoint --list` shows them all." if newest
                            else "; it has none yet."))
    # Read everything first, and check it against the hashes recorded when it was taken: a
    # damaged checkpoint is refused before anything in the folder changes.
    data: dict[str, bytes] = {}
    recorded = (target["meta"] or {}).get("files")
    if not isinstance(recorded, dict) or not recorded:
        raise SystemExit(f"checkpoint {stamp} is damaged: its meta.json is missing or unreadable, so there is no "
                         "saying which files it held. Nothing was changed; `checkpoint --list` shows the others.")
    names = [n for n in recorded if n in DATA_FILES]
    for name in names:
        try:
            b = (target["path"] / name).read_bytes()
        except OSError:
            raise SystemExit(f"checkpoint {stamp} is damaged: {name} is missing from it. Nothing was changed.")
        if _sha1(b) != str((recorded.get(name) or {}).get("sha1")):
            raise SystemExit(f"checkpoint {stamp} is damaged: {name} does not match the hash recorded when it "
                             "was taken. Nothing was changed; `checkpoint --list` shows the others.")
        data[name] = b
    if "study.yaml" not in data:
        raise SystemExit(f"checkpoint {stamp} holds no study.yaml; restoring it would leave no analysis here. Nothing was changed.")
    import secrets

    inbox_lock(an)
    try:
        op_id = next_op_id(an)
        before = take_checkpoint(an, why=f"before restoring {stamp}", who=who, protect={stamp}, inbox_held=True)
        saved = before.get("checkpoint") or before.get("latest")
        token = secrets.token_hex(4)
        # Every replacement is written beside its file before any file changes, so a full disk
        # is met while the folder is still whole. Each keeps the mode of the file it replaces.
        umask = os.umask(0)
        os.umask(umask)
        staged: list[tuple[Path, Path]] = []
        try:
            for name, b in data.items():
                dst = an.root / name
                tmp = dst.with_name(f".{dst.name}.restore-{token}")
                try:
                    mode = dst.stat().st_mode & 0o777
                except OSError:
                    mode = 0o666 & ~umask
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                staged.append((tmp, dst))      # after the open: a file that was already there is not ours to remove
                with os.fdopen(fd, "wb") as fh:
                    fh.write(b)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, mode)
        except BaseException:
            for tmp, _ in staged:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            raise
        # The renames: one system call each, in the same folder. If one fails the folder holds
        # some files of each state; the same command finishes it, and says so.
        try:
            for tmp, dst in staged:
                os.replace(tmp, dst)
            for name in DATA_FILES:
                if name not in data and (an.root / name).exists():
                    (an.root / name).unlink()
        except OSError as exc:
            for tmp, _ in staged:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            raise SystemExit(f"the restore stopped half way ({exc}): some files are from {stamp} and some are not. "
                             f"Run it again to finish: {ta_command(an, 'checkpoint', '--restore', stamp)}\n"
                             f"The state before it is checkpoint {saved}.")
        now = dt.datetime.now().isoformat(timespec="seconds")
        archive_ops(an, [{
            "id": op_id, "at": now, "by": "user", **({"who": who} if who else {}), "view": "any",
            "op": "restore", "target": stamp, "args": {"from": stamp, "saved": saved}, "note": None,
            "status": "applied", "applied_at": now,
            "result": f"restored the folder to the checkpoint of {stamp}; the state before it is checkpoint {saved}",
        }])
    finally:
        inbox_unlock(an)
    an.reload()
    return {"restored": stamp, "saved": saved, "op": op_id}


def _counts_line(counts: dict | None) -> str:
    c = counts or {}
    bits = [f"{c[k]} {k}" for k in ("extracts", "codes", "themes") if c.get(k) is not None]
    return ", ".join(bits)


def cmd_checkpoint(an: Analysis, args) -> int:
    as_json = getattr(args, "json", False)
    who = clean_who(getattr(args, "who", None))
    if args.list:
        rows = [{"stamp": c["stamp"], "at": (c["meta"] or {}).get("at"), "why": (c["meta"] or {}).get("why"),
                 "counts": (c["meta"] or {}).get("counts")} for c in reversed(list_checkpoints(an))]
        if as_json:
            print(json.dumps({"checkpoints": rows}, ensure_ascii=False, default=json_safe))
            return 0
        if not rows:
            print(f"no checkpoints of this folder yet. Take one with: {ta_command(an, 'checkpoint')}")
            return 0
        print(f"# {len(rows)} checkpoint(s) of {an.root.resolve()}, newest first\n")
        for r in rows:
            counts = _counts_line(r["counts"])
            print(f"  {r['stamp']}  {r['why'] or '(no reason given)'}" + (f"  · {counts}" if counts else ""))
        print(f"\nrestore one with: {ta_command(an, 'checkpoint', '--restore', rows[0]['stamp'])}")
        print(f"(they live in {checkpoint_folder(an)})")
        return 0
    if args.restore:
        res = restore_checkpoint(an, args.restore, who=who)
        if as_json:
            print(json.dumps(res, ensure_ascii=False))
            return 0
        print(f"restored the folder to the checkpoint of {res['restored']} ({res['op']} in the applied log).")
        print(f"The state before it is checkpoint {res['saved']}; to go back to it: "
              f"{ta_command(an, 'checkpoint', '--restore', str(res['saved']))}")
        return 0
    res = take_checkpoint(an, why=args.why, who=who)
    if as_json:
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if res["skipped"]:
        print(f"nothing changed since {res['latest']}; no checkpoint taken.")
    else:
        print(f"checkpoint {res['checkpoint']} taken in {res['dir']}")
    return 0


# ---------------------------------------------------------------------- share
# Several researchers in one workbench, through a tunnel to the daemon
# (plans/2026-12-07-shared-session.plan.md §4.2). The daemon holds the share session and decides
# who may do what; this command starts the daemon, takes a checkpoint, opens the session, finds
# or starts the tunnel, and prints the one link. It takes no lock of its own.
TA_SCRIPT_SHOWN = "~/.claude/skills/thematic-analysis/scripts/ta.py"
NGROK_API_PORTS = (4040, 4041, 4042, 4043)
NGROK_LOG = "/tmp/ta-workbench-ngrok.log"
NGROK_WAIT_SECONDS = 15.0
# How long `share --stop` lets the daemon's goodbye travel before it ends the tunnel. The daemon
# tells every guest's tab that the session has ended over the tunnel itself; ngrok stopped a few
# milliseconds later can take that message with it, and the tab is left on a page that will never
# change again. Only waited when a guest is connected.
SHARE_STOP_GRACE_SECONDS = 1.5
FREE_PLAN_NOTE = ("The first visit shows ngrok's\n\"You are about to visit\" page: click Visit Site, once.")


def ta_command(an_or_dir, *args: str) -> str:
    """A command this skill tells the person to run, written out in full."""
    import shlex

    d = an_or_dir.root.resolve() if isinstance(an_or_dir, Analysis) else Path(an_or_dir)
    return " ".join(["uv", "run", TA_SCRIPT_SHOWN, "-d", shlex.quote(str(d)), *(shlex.quote(a) for a in args)])


def local_json(port: int, method: str, path: str, body: dict | None = None, timeout: float = 30.0,
               origin: bool = True) -> tuple[int, object]:
    """One request to a server on this machine (127.0.0.1 only, never through a proxy), with the
    `Origin` the daemon takes for its host. Returns (status, parsed body); a refused connection
    raises `urllib.error.URLError` for the caller to word."""
    import urllib.error
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}
    if origin:
        headers["Origin"] = "http://localhost"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{int(port)}{path}", data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        payload = json.loads(raw.decode("utf-8") or "null")
    except (UnicodeDecodeError, ValueError):
        payload = {"error": raw.decode("utf-8", errors="replace")[:200]}
    return status, payload


def daemon_port() -> int | None:
    """The workbench daemon's port: from its pidfile, and when that has gone, from the record of
    the share it has open."""
    try:
        port = json.loads(workbench_pidfile().read_text(encoding="utf-8")).get("port")
        if port:
            return int(port)
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return _sharing_daemon_port()


def _sharing_daemon_port() -> int | None:
    """Where a daemon whose pidfile has gone is still sharing. The pidfile lives in /tmp and can be
    lost while the daemon runs (the system's sweep; an older daemon deleting it on its way out).
    `share --status` and `share --stop` must still reach a daemon with a tunnel open, so the open
    share's own record names the port, and the daemon there has to answer with that same share."""
    import http.client
    import urllib.error

    try:
        rec = json.loads((workbench_home() / "share.json").read_text(encoding="utf-8"))
        port = rec.get("port")
        if rec.get("active") is not True or isinstance(port, bool) or not isinstance(port, int) or port <= 0:
            return None
        status, share = local_json(port, "GET", "/api/share", timeout=2)
    except (OSError, ValueError, AttributeError, TypeError, urllib.error.URLError, http.client.HTTPException):
        return None
    same = (status == 200 and isinstance(share, dict) and share.get("active") is True
            and share.get("started_at") == rec.get("started_at"))
    return port if same else None


def daemon_call(port: int, method: str, path: str, body: dict | None = None, timeout: float = 30.0) -> tuple[int, dict]:
    import urllib.error

    try:
        status, payload = local_json(port, method, path, body, timeout=timeout)
    except (urllib.error.URLError, OSError) as exc:
        raise SystemExit(f"could not reach the workbench daemon on port {port} ({getattr(exc, 'reason', exc)}). "
                         f"Is it running? `ta.py serve --status` says.")
    return status, payload if isinstance(payload, dict) else {}


def _error_of(payload: dict) -> str:
    return str(payload.get("error") or payload or "no reason given")


def launch_daemon(an: Analysis) -> tuple[int, str, str]:
    """Make sure the daemon is up on this folder, the way `serve` does. The environment is
    inherited, so the TA_WORKBENCH_* overrides reach it."""
    import shutil as _shutil
    import subprocess

    if not (app_dir() / "server.mjs").exists():
        raise SystemExit(f"the workbench app is missing at {app_dir()}")
    if _shutil.which("node") is None:
        raise SystemExit("node is not on PATH; the workbench needs it")
    res = subprocess.run(["node", str(app_dir() / "server.mjs"), str(an.root.resolve()), "--no-open"],
                         capture_output=True, text=True)
    return res.returncode, res.stdout, res.stderr


def find_ngrok_tunnel(port: int, api_ports: tuple[int, ...] | list[int] | None = None) -> str | None:
    """The https address of an ngrok tunnel to this port, asked of ngrok's local API (one per
    running agent, on 4040 and the ports after it)."""
    for api in (NGROK_API_PORTS if api_ports is None else api_ports):
        try:
            status, data = local_json(api, "GET", "/api/tunnels", timeout=1.0, origin=False)
        except Exception:
            continue
        if status != 200 or not isinstance(data, dict):
            continue
        for t in data.get("tunnels") or []:
            if not isinstance(t, dict):
                continue
            addr = str((t.get("config") or {}).get("addr") or "").rstrip("/")
            url = str(t.get("public_url") or "")
            if url.startswith("https://") and (addr.endswith(f":{port}") or addr == str(port)):
                return url.rstrip("/")
    return None


def ngrok_allowed() -> bool:
    """TA_WORKBENCH_NO_NGROK=1 guarantees this command never starts ngrok (tests, dry runs)."""
    return os.environ.get("TA_WORKBENCH_NO_NGROK", "").strip() in ("", "0")


def start_ngrok(port: int):
    """Start `ngrok http <port>` in its own session, its log to NGROK_LOG; None when ngrok is not
    installed or not allowed. Never `--host-header`: the daemon tells the host from a guest by
    the `Host` and forwarding headers, and rewriting `Host` is what would blur that."""
    import shutil as _shutil
    import subprocess

    if not ngrok_allowed():
        return None
    exe = _shutil.which("ngrok")
    if exe is None:
        return None
    log = open(NGROK_LOG, "ab")
    try:
        return subprocess.Popen([exe, "http", str(port), "--log", "stdout", "--log-format", "json"],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    finally:
        log.close()


def stop_ngrok(pid) -> str:
    """Stop the ngrok `share` started — after checking that the pid still is ngrok, since a pid
    can be reused. Returns `stopped`, `gone`, or `not-ngrok`."""
    import signal
    import subprocess

    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return "gone"
    if pid <= 0:
        return "gone"
    try:
        res = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return "gone"
    comm = res.stdout.strip()
    if res.returncode != 0 or not comm:
        return "gone"
    if "ngrok" not in comm.lower():
        return "not-ngrok"
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return "gone"
    return "stopped"


def _git(an: Analysis, *args: str) -> tuple[int, str]:
    import subprocess

    try:
        res = subprocess.run(["git", "-C", str(an.root.resolve()), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return res.returncode, res.stdout


def git_first_name(an: Analysis) -> str | None:
    rc, out = _git(an, "config", "user.name")
    words = out.split() if rc == 0 else []
    return clean_who(words[0]) if words else None


def git_unsaved(an: Analysis) -> list[str] | None:
    """The analysis folder's uncommitted or untracked files in its git repository; None when it
    is not in one (or git is missing), which is nothing to warn about."""
    rc, out = _git(an, "status", "--porcelain", "--", ".")
    if rc != 0:
        return None
    lines = [l for l in out.splitlines() if l.strip()]
    # the locks and temporary files come and go while the daemon works; they are not state
    return [l for l in lines if not re.search(r"(\.lock|\.tmp)\"?$", l.strip())]


def _usage_line(usage: dict | None) -> str | None:
    if not isinstance(usage, dict) or usage.get("requests") is None:
        return None
    req, mb = int(usage.get("requests") or 0), int(usage.get("bytes") or 0) / 1048576
    limits = usage.get("limits") if isinstance(usage.get("limits"), dict) else {}
    r = f"{req:,} of {int(limits['requests']):,} requests" if limits.get("requests") else f"{req:,} requests"
    b = f"{mb:,.0f} MB of {int(limits['bytes']) / 1048576:,.0f} MB" if limits.get("bytes") else f"{mb:,.0f} MB"
    return f"Through the tunnel this month, as this daemon counted it: {r}, {b}."


def _share_link(share: dict) -> str | None:
    if share.get("link"):
        return str(share["link"])
    if share.get("url") and share.get("token"):
        return f"{str(share['url']).rstrip('/')}/join/{share['token']}"
    return None


def _shown_name(path: str | Path) -> str:
    parts = Path(str(path)).parts
    return "/".join(parts[-2:]) if len(parts) >= 2 else str(path)


def _same_folder(a, b) -> bool:
    return bool(a) and bool(b) and os.path.realpath(str(a)) == os.path.realpath(str(b))


def share_status(an: Analysis, args) -> int:
    import urllib.error

    port = daemon_port()
    share = None
    if port is not None:
        try:
            status, share = local_json(port, "GET", "/api/share", timeout=10)
        except (urllib.error.URLError, OSError):
            share = None
        else:
            if status == 404:
                raise SystemExit("the workbench daemon that is running predates shared sessions. Stop it with "
                                 f"`{ta_command(an, 'serve', '--stop')}`; the next `share` starts the current one.")
            if status >= 400 or not isinstance(share, dict):
                raise SystemExit(f"the workbench daemon refused GET /api/share ({status}): {_error_of(share or {})}")
    if getattr(args, "json", False):
        print(json.dumps(share if share is not None else {"active": False, "running": False}, ensure_ascii=False))
        return 0
    if share is None:
        print("Not sharing: the workbench daemon is not running.")
        return 0
    if not share.get("active"):
        print("Not sharing." + (f" (The daemon remembers you as {share['host']}.)" if share.get("host") else ""))
        print(f"Start with: {ta_command(an, 'share')}")
        return 0
    print(f"Sharing {_shown_name(share.get('dir') or '')} as {share.get('host') or 'the host'}"
          + (f", since {share['started_at']}" if share.get("started_at") else "") + ".\n")
    link = _share_link(share)
    print(f"  The link, for everyone:   {link or '(no tunnel yet: rerun share with --url)'}")
    if share.get("frames") is False:
        print("  Screen frames:            kept from guests (--no-frames)")
    people = share.get("people") or []
    if people:
        print()
        width = max(len(str(p.get("name") or "")) for p in people)
        for p in people:
            print(f"  {str(p.get('name') or '?'):<{width}}  {p.get('role') or 'guest':<5}  {'online' if p.get('online') else 'away'}")
    line = _usage_line(share.get("usage"))
    if line:
        print("\n" + line)
    if not _same_folder(share.get("dir"), an.root.resolve()):
        print(f"\nThat is not this folder ({an.root.resolve()}): one share session at a time.")
    return 0


def _guest_connected(share: dict | None) -> bool:
    """Whether anyone but the host had a page open on the share, as the daemon listed it just
    before the stop. Not knowing (the daemon did not say) counts as yes."""
    if not isinstance(share, dict) or not isinstance(share.get("people"), list):
        return True
    return any(isinstance(p, dict) and p.get("role") != "host" and p.get("online") for p in share["people"])


def share_stop(an: Analysis, args) -> int:
    import http.client
    import time
    import urllib.error

    as_json = getattr(args, "json", False)
    port = daemon_port()
    out = None
    before = None       # the share as it was, asked first: the answer to the stop itself can be lost
    lost = None
    # a refused connection, a timeout, or an answer cut off part way (IncompleteRead is neither of the first two)
    unanswered = (urllib.error.URLError, OSError, http.client.HTTPException)
    if port is not None:
        try:
            status, before = local_json(port, "GET", "/api/share", timeout=5)
            if status != 200 or not isinstance(before, dict):
                before = None
        except unanswered:
            before = None
        try:
            # the daemon takes a last checkpoint before it answers, behind any gesture in its queue
            status, out = local_json(port, "DELETE", "/api/share", timeout=120)
        except unanswered as exc:
            out, lost = None, exc
        else:
            if status >= 400 or not isinstance(out, dict):
                raise SystemExit(f"the workbench daemon refused to stop sharing ({status}): {_error_of(out or {})}")
            if "stopped" not in out:
                # 200, but not the daemon's answer to a stop (a body that would not parse): unconfirmed
                out, lost = None, "its answer could not be read"
    if out is None and before is not None and before.get("active"):
        # The daemon was there and sharing, and the stop went unanswered (it forgets the link
        # first, then takes the last checkpoint). The tunnel is still this command's to end.
        pid = before.get("ngrok_pid")
        ngrok = stop_ngrok(pid) if pid else None
        if as_json:
            print(json.dumps({"stopped": None, "running": True, "error": str(lost), "ngrok_stopped": ngrok}))
        else:
            print(f"The workbench daemon did not answer the stop ({lost}). It may have stopped sharing all the same: "
                  f"check with `{ta_command(an, 'share', '--status')}`."
                  + (f" ngrok (pid {pid}): {ngrok}." if pid else ""), file=sys.stderr)
        return 1
    if out is None:
        if as_json:
            print(json.dumps({"stopped": False, "running": False}))
        else:
            print("Nothing to stop: the workbench daemon is not running.")
        return 0
    if not out.get("stopped"):
        if as_json:
            print(json.dumps({**out, "ngrok_stopped": None}, ensure_ascii=False))
        else:
            print("Nothing to stop: no share session is open.")
        return 0
    pid = out.get("ngrok_pid")
    if pid and _guest_connected(before):
        time.sleep(SHARE_STOP_GRACE_SECONDS)
    ngrok = stop_ngrok(pid) if pid else None
    # The session is closed in the daemon's memory either way. `resumable` is the one case that
    # still needs the host: the old session's file could be neither rewritten nor removed, so a
    # daemon started again would open it with the old link.
    left = out.get("resumable") if out.get("unsaved") else None
    if as_json:
        print(json.dumps({**out, "ngrok_stopped": ngrok}, ensure_ascii=False))
        return 1 if left else 0
    print("Stopped sharing. The link no longer works, and every guest's tab says the session has ended.")
    if left:
        print(f"warning: the daemon could not record the stop on disk ({out['unsaved']}), and could not remove the "
              f"saved session either. It is closed for now, but a daemon started again would open it with the old "
              f"link. Delete this file before that happens: {left}", file=sys.stderr)
    elif out.get("unsaved"):
        print(f"warning: the daemon could not record the stop on disk ({out['unsaved']}); the session is closed and "
              "its saved copy was removed, so it cannot resume.")
    cp = out.get("checkpoint")
    stamp = (cp.get("checkpoint") or cp.get("latest")) if isinstance(cp, dict) else cp
    if stamp:
        print(f"Last checkpoint: {stamp}.")
    if ngrok == "stopped":
        print(f"ngrok (pid {pid}) stopped.")
    elif ngrok == "not-ngrok":
        print(f"pid {pid} is no longer ngrok; left it alone.")
    elif ngrok == "gone":
        print(f"ngrok (pid {pid}) had already exited.")
    return 1 if left else 0


def _checkpoint_under_lock(an: Analysis, why: str) -> tuple[dict | None, str | None]:
    """A checkpoint from a command that is not itself a writing command: take the pass lock for
    just this, as the daemon's `checkpoint` would. A failure is reported, not fatal."""
    try:
        apply_lock(an, timeout=DAEMON_LOCK_WAIT_SECONDS)
    except SystemExit as exc:
        return None, str(exc)
    try:
        an.reload()
        return take_checkpoint(an, why=why), None
    except (SystemExit, OSError) as exc:       # a full disk, a home that cannot be written
        return None, str(exc)
    finally:
        apply_unlock(an)


def share_start(an: Analysis, args) -> int:
    import time

    as_json = getattr(args, "json", False)
    say = (lambda *a: print(*a, file=sys.stderr)) if as_json else print
    host_arg = None
    if args.as_name is not None:
        host_arg = clean_who(args.as_name)
        if not host_arg:
            raise SystemExit("--as takes your name as the others will see it, 1 to 40 characters")
    url = None
    if args.url:
        url = args.url.strip().rstrip("/")
        if not re.match(r"^https?://[^\s/?#@]+$", url):
            raise SystemExit("--url takes the tunnel's public address only, like https://example.trycloudflare.com")

    # 1. the same preflight `open` runs
    errors, warnings = preflight(an)
    for w in warnings[:12]:
        say(f"warning: {w}")
    if len(warnings) > 12:
        say(f"... and {len(warnings) - 12} more warning(s); run `validate` and `verify` for the full list")
    for e in errors:
        say(f"ERROR: {e}")
    if errors and not args.force:
        say(f"share: {len(errors)} error(s). Fix the data first, or pass --force to share anyway.")
        return 1

    # 2. the daemon, on this folder
    rc, out, err = launch_daemon(an)
    if rc != 0:
        sys.stderr.write(err)
        raise SystemExit(f"the workbench daemon did not start (exit {rc})")
    port = daemon_port()
    if port is None:
        raise SystemExit(f"the workbench daemon started but left no port in {workbench_pidfile()}")
    status, current = daemon_call(port, "GET", "/api/share")
    if status == 404:
        raise SystemExit("the workbench daemon that is running predates shared sessions. Stop it with "
                         f"`{ta_command(an, 'serve', '--stop')}` and run share again; it starts the current one.")
    real = os.path.realpath(an.root)
    if current.get("active") and current.get("dir") and not _same_folder(current["dir"], real):
        raise SystemExit(f"{current['dir']} is being shared now; one share session at a time. Stop it first: "
                         f"{ta_command(current['dir'], 'share', '--stop')}")
    same = bool(current.get("active")) and _same_folder(current.get("dir"), real)

    # 3. a way back to the state the session starts from
    cp, cp_error = _checkpoint_under_lock(an, "share start")

    # 4. the share session
    body: dict = {"analysis": real, "host": host_arg or clean_who(current.get("host")) or git_first_name(an) or "Host"}
    if args.no_frames:
        body["frames"] = False
    elif not same:
        body["frames"] = True     # running share again leaves an earlier --no-frames as it was
    if args.new_link:
        body["rotate"] = True
    status, share = daemon_call(port, "POST", "/api/share", body)
    if status == 409:
        raise SystemExit(f"another folder is being shared now ({_error_of(share)}); one share session at a time. "
                         f"`{ta_command(an, 'share', '--status')}` says which.")
    if status >= 400:
        raise SystemExit(f"the workbench daemon refused to open the share ({status}): {_error_of(share)}")
    if share.get("unsaved"):
        # --new-link on a disk that would not take it: the old link is dead all the same
        say(f"warning: the daemon could not record the new link on disk ({share['unsaved']}). It holds for as long as "
            "the daemon runs; a daemon started again will have no share open"
            + (f", once this file is deleted (it still holds the old link): {share['resumable']}" if share.get("resumable") else "")
            + f". Run `{ta_command(an, 'share')}` again then.")

    # 5. the tunnel: --url, else an ngrok already running for this port, else one started now
    started = None
    handed_over = False
    try:
        if url is None:
            url = find_ngrok_tunnel(port)
        if url is None and share.get("url") and not share.get("ngrok_pid"):
            url = str(share["url"]).rstrip("/")   # a tunnel this command did not start (an earlier --url): keep it
        if url is None:
            started = start_ngrok(port)
            if started is not None:
                say(f"starting ngrok for port {port} (its log: {NGROK_LOG}) ...")
                deadline = time.time() + NGROK_WAIT_SECONDS
                while url is None and time.time() < deadline and started.poll() is None:
                    time.sleep(0.5)
                    url = find_ngrok_tunnel(port)

        # 6. tell the daemon
        patch: dict = {}
        if url and url != str(share.get("url") or "").rstrip("/"):
            patch["url"] = url
        if started is not None and started.poll() is None:
            patch["ngrok_pid"] = started.pid
        if patch:
            status, share = daemon_call(port, "PATCH", "/api/share", patch)
            if status >= 400:
                raise SystemExit(f"the workbench daemon refused the tunnel's address ({status}): {_error_of(share)}")
        handed_over = True
    finally:
        # An ngrok this command started belongs to it until the daemon holds its pid (which is
        # what lets `share --stop` end it). Interrupted or refused before that, it is stopped
        # here, so no tunnel is left open that nothing knows about.
        if started is not None and not handed_over and started.poll() is None:
            started.terminate()

    # 7. the link, and what to say to the room
    if as_json:
        print(json.dumps({**share, "checkpoint": (cp.get("checkpoint") or cp.get("latest")) if cp else None,
                          **({"checkpoint_error": cp_error} if cp_error else {})}, ensure_ascii=False))
        return 0
    link = _share_link(share)
    print(f"\nSharing {_shown_name(real)} as {share.get('host') or body['host']}.\n")
    if link:
        print(f"  The link, for everyone:   {link}")
    print(f"  You stay on:              http://localhost:{port}/?analysis={_encode_component(real)}")
    print()
    if link:
        print("Each person types their name on first load." + (" " + FREE_PLAN_NOTE if "ngrok" in link else ""))
    else:
        print(f"No tunnel yet. The share session is open; once you have a tunnel to port {port}, run:\n"
              f"  {ta_command(an, 'share', '--url', 'https://<the tunnel address>')}")
        if started is not None and started.poll() is not None:
            print(f"ngrok exited (code {started.returncode}); the end of {NGROK_LOG} says why.")
        elif started is None and ngrok_allowed():
            print("ngrok is not on PATH (brew install ngrok, then ngrok config add-authtoken <token>).")
    if share.get("frames") is False:
        print("Screen frames are kept from guests (--no-frames); you still see them.")
    print()
    line = _usage_line(share.get("usage"))
    if line:
        print(line)
    if cp is not None:
        print(f"Checkpoint taken: {cp['checkpoint']} (every 5 minutes while you share)." if not cp.get("skipped")
              else f"Checkpoint: nothing changed since {cp['latest']} (one is taken every 5 minutes while you share).")
    else:
        print(f"No checkpoint was taken ({cp_error}). Take one with: {ta_command(an, 'checkpoint')}")
    print()
    print(f"  who is here   {ta_command(an, 'share', '--status')}")
    print(f"  stop          {ta_command(an, 'share', '--stop')}")
    unsaved = git_unsaved(an)
    if unsaved:
        print(f"\nThe analysis folder has {len(unsaved)} uncommitted or untracked path(s) in its git repository. "
              "Commit them before the session, so git also holds the state you start from:\n")
        print(f"  git -C {_quoted(real)} add .")
        print(f"  git -C {_quoted(real)} commit -m \"analysis before the shared session\" -- .")
    return 0


def _quoted(s: str) -> str:
    import shlex

    return shlex.quote(s)


def _encode_component(s: str) -> str:
    """As the page's `encodeURIComponent` writes it."""
    import urllib.parse

    return urllib.parse.quote(s, safe="-_.!~*'()")


def cmd_share(an: Analysis, args) -> int:
    if args.stop:
        return share_stop(an, args)
    if args.status:
        return share_status(an, args)
    return share_start(an, args)


# ------------------------------------------------------------------------ cli
# Commands that rewrite study.yaml / codebook.yaml / extracts.jsonl / themes.yaml. `stage`
# and `reply` are not here: they only append to the inbox, which has its own lock. `init`
# is not here either: there is no existing state to protect, and no folder to lock in yet.
WRITING_COMMANDS = {
    "extract", "recode", "retrim", "drop", "mark-coded", "mark-reviewed", "bump",
    "merge-code", "rename-code", "reparent", "split-code", "set-field", "code-status",
    "new-code", "reread", "theme", "apply", "report", "paper", "exec", "changes", "accept",
    "checkpoint",
}
# How long a writing command waits for `.apply.lock`. With several people gesturing while the
# agent works, a command typed in the terminal meets a held lock far more often than it used to,
# and one second was too short to wait it out. What the daemon runs on someone's behalf waits
# longer still: a gesture, an acceptance or a scheduled checkpoint should land after a running
# pass, not fail because of it.
LOCK_WAIT_SECONDS = 10.0
DAEMON_LOCK_WAIT_SECONDS = 20.0
DAEMON_COMMANDS = {"exec", "accept", "checkpoint"}


def find_root(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    for cand in (Path("."), Path("analysis")):
        if (cand / "study.yaml").exists():
            return cand
    return Path(".")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ta.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-d", "--dir", help="analysis folder (default: ./ if it has study.yaml, else ./analysis)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create study.yaml/codebook.yaml/extracts.jsonl/themes.yaml, rostering speakers from transcripts")
    p.add_argument("--transcripts", nargs="*", help="transcript files (watch-recording transcript.md or Speaker: text files)")
    p.add_argument("--study", help="study name")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("validate", help="schema + referential integrity of all four files (and the inbox)")
    p.add_argument("--json", action="store_true", help="machine-readable, for the workbench")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("verify", help="every extract is verbatim at its locator and attributed to the right participant")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("extract", help="add a coded extract by copying text out of the transcript (never by retyping it)")
    p.add_argument("transcript", nargs="?")
    p.add_argument("lines", nargs="?", help="42 or 42-44 (1-indexed, inclusive)")
    p.add_argument("--codes", help="comma-separated code ids")
    p.add_argument("--kind", default="said", help="said | did | intent  (a modal verb is intent, not action)")
    p.add_argument("--from", dest="frm", help="trim: start the quote at this substring")
    p.add_argument("--to", help="trim: end the quote after this substring")
    p.add_argument("--participant", help="force the participant id when the speaker label is not in the roster")
    p.add_argument("--context", help="e.g. condition/system/task the utterance is about")
    p.add_argument("--note")
    p.add_argument("--allow-non-participant", action="store_true")
    p.add_argument("--batch", help="jsonl of {transcript, lines, codes, kind?, from?, to?, context?, note?}")
    p.set_defaults(fn=cmd_extract)

    p = sub.add_parser("recode", help="change an extract's codes/kind/note")
    p.add_argument("extract_id")
    p.add_argument("--set"); p.add_argument("--add"); p.add_argument("--remove"); p.add_argument("--kind"); p.add_argument("--note")
    p.add_argument("--highlight", help="flag as a paper-worthy quote, with the reason (\"no\" clears the flag)")
    p.add_argument("--force", action="store_true", help="edit a reviewed extract directly instead of staging a proposal (drops its stamp)")
    p.set_defaults(fn=cmd_recode)

    p = sub.add_parser("drop", help="delete extracts (and dereference them from themes/examples)")
    p.add_argument("extract_ids", nargs="+")
    p.add_argument("--force", action="store_true", help="drop a reviewed extract directly instead of staging a proposal")
    p.set_defaults(fn=cmd_drop)

    p = sub.add_parser("verify-quotes", help="every quote in a markdown file (review plan, paper draft) is verbatim and attributed correctly")
    p.add_argument("file", nargs="?", help="a markdown/tex file; default: the paper draft(s) registered in study.yaml")
    p.add_argument("--quiet", action="store_true", help="only print problems")
    p.set_defaults(fn=cmd_verify_quotes)

    p = sub.add_parser("paper", help="the paper draft(s) the themes have to land in: register, digest, check, and the agent's framing")
    p.add_argument("--add", metavar="PATH", help="register a draft (path relative to the analysis folder is stored)")
    p.add_argument("--framing", metavar="TEXT", help="write the agent's one-paragraph reading of what the paper argues (shown above the board)")
    p.add_argument("--digest", action="store_true", help="title, abstract, headings, and every sentence touching an RQ or a theme")
    p.add_argument("--check", action="store_true", help="verify-quotes over every registered draft")
    p.set_defaults(fn=cmd_paper)

    p = sub.add_parser("coverage", help="participants x codes x themes, zero-coverage warnings, stale transcripts")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_coverage)

    p = sub.add_parser("dupes", help="codes that may be the same code under two names")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_dupes)

    p = sub.add_parser("cooccur", help="which codes are tagged on the same extracts: merge candidates, and codes with a fault line")
    p.add_argument("--json", action="store_true")
    p.add_argument("--split-min", type=int, default=8, help="how many extracts before a code is examined for a split (default 8)")
    p.set_defaults(fn=cmd_cooccur)

    p = sub.add_parser("stale", help="transcripts not coded with the current codebook version")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_stale)

    p = sub.add_parser("merge-code", help="fold SOURCE into TARGET everywhere; bumps the codebook version")
    p.add_argument("source"); p.add_argument("target"); p.add_argument("--why")
    p.set_defaults(fn=cmd_merge_code)

    p = sub.add_parser("rename-code", help="rename a code id everywhere")
    p.add_argument("old"); p.add_argument("new")
    p.set_defaults(fn=cmd_rename_code)

    p = sub.add_parser("bump", help="mark an application of the codebook: pending edits become a version (mark-coded does this too); --freeze after the last interview")
    p.add_argument("change", nargs="?", help="a label for the changelog entry; the pending changes are listed after it")
    p.add_argument("--freeze", action="store_true")
    p.set_defaults(fn=cmd_bump)

    p = sub.add_parser("mark-coded", help="record that a transcript was fully coded with the current codebook version")
    p.add_argument("transcript")
    p.set_defaults(fn=cmd_mark_coded)

    p = sub.add_parser("collate", help="all extracts for a code (with children) or a theme, grouped by participant")
    p.add_argument("target")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_collate)

    p = sub.add_parser("annotate", help="the transcript with every coded span highlighted, as an interactive-plan page for review")
    p.add_argument("transcript")
    p.add_argument("-o", "--out", help="write here instead of stdout (e.g. reviews/annotated/T-01.plan.md)")
    p.add_argument("--plain", action="store_true", help="plain markdown with code lines under each turn instead of highlights")
    p.set_defaults(fn=cmd_annotate)

    sub.add_parser("codebook-table", help="markdown codebook for an appendix").set_defaults(fn=cmd_codebook_table)
    sub.add_parser("report", help="write reports/{coverage,codebook,themes,quote-bank,audit}.md").set_defaults(fn=cmd_report)

    # ---- the review workbench: staged operations, applied in one pass
    p = sub.add_parser("open", help="open the review workbench on this analysis (preflight, then the browser)")
    p.add_argument("target", nargs="?", help="a transcript / extract / code / theme id, or a view name")
    p.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    p.add_argument("--force", action="store_true", help="open even though the preflight found errors")
    p.add_argument("--no-handoff", action="store_true", help="do not offer this terminal thread to the workbench's Agent panel")
    p.set_defaults(fn=cmd_open)

    p = sub.add_parser("handoff", help="offer this terminal's Claude Code thread to the workbench's Agent panel (open does it too)")
    p.add_argument("--forget", action="store_true", help="withdraw the offer instead")
    p.add_argument("--origin", help="the workbench's origin (default: the running daemon's, else http://localhost:47821)")
    p.add_argument("--session", help="the session id (default: $CLAUDE_CODE_SESSION_ID)")
    p.set_defaults(fn=cmd_handoff)

    p = sub.add_parser("serve", help="start, inspect, or stop the workbench daemon")
    p.add_argument("--status", action="store_true")
    p.add_argument("--stop", action="store_true")
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("inbox", help="the operations the researcher staged in the workbench, grouped by view")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_inbox)

    p = sub.add_parser("apply", help="execute staged operations, run the cascades, archive them to reviews/")
    p.add_argument("op_ids", nargs="*", help="specific op ids; default is none, use --all")
    p.add_argument("--all", action="store_true", help="apply every pending operation")
    p.add_argument("--dry-run", action="store_true", help="say what would happen; write nothing")
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("exec", help="carry out operation(s) at once (the daemon's path for the researcher's gestures; JSON as `stage` takes)")
    p.add_argument("--op", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_exec)

    p = sub.add_parser("accept", help="accept staged proposal(s) now, as the researcher's decision (the daemon's path for the accept button)")
    p.add_argument("op_ids", nargs="+")
    p.add_argument("--who", help="the name of the person accepting, as the others see it (signs the applied row)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_accept)

    p = sub.add_parser("reject", help="reject staged proposal(s), on the record in reviews/<date>-rejected.jsonl (the daemon's path for the reject button)")
    p.add_argument("op_ids", nargs="+")
    p.add_argument("--who", help="the name of the person rejecting, as the others see it")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_reject)

    p = sub.add_parser("checkpoint", help="copy the data files to a checkpoint under ~/.ta-workbench, list them, or restore one")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--list", action="store_true", help="this folder's checkpoints, newest first")
    g.add_argument("--restore", metavar="STAMP", help="put the folder back to this checkpoint (the present is saved first)")
    p.add_argument("--why", help="why this checkpoint, shown by --list")
    p.add_argument("--who", help="the name of the person restoring (signs the restore row)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_checkpoint)

    p = sub.add_parser("share", help="open the workbench to co-analysts through a tunnel, and print the one link")
    p.add_argument("--as", dest="as_name", metavar="NAME", help="your name, as the others will see it")
    p.add_argument("--status", action="store_true", help="the link, who is here, and the month's tunnel count")
    p.add_argument("--stop", action="store_true", help="end the share session: the link dies, a last checkpoint is taken")
    p.add_argument("--new-link", action="store_true", help="a new secret link; everyone holding the old one is let go")
    p.add_argument("--no-frames", action="store_true", help="keep screen frames from guests (saves tunnel bytes)")
    p.add_argument("--url", help="the tunnel's public address, when it is not an ngrok tunnel this command can find")
    p.add_argument("--force", action="store_true", help="share even though the preflight found errors")
    p.add_argument("--json", action="store_true", help="print the daemon's share object (with --status, --stop, or alone)")
    p.set_defaults(fn=cmd_share)

    p = sub.add_parser("changes", help="what the researcher changed directly since you last acknowledged (`--ack`)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--ack", action="store_true", help="record that you have read them")
    p.set_defaults(fn=cmd_changes)

    p = sub.add_parser("stage", help="stage an operation as a proposal for the researcher (JSON, as the workbench writes it)")
    p.add_argument("--op", required=True, help='{"op": "merge-code", "target": "a", "args": {"into": "b"}, "note": "why"} or a JSON list')
    p.set_defaults(fn=cmd_stage)

    p = sub.add_parser("reply", help="reply to a comment thread the researcher left in the workbench")
    p.add_argument("thread"); p.add_argument("text")
    p.set_defaults(fn=cmd_reply)

    p = sub.add_parser("bundle", help="everything a workbench tab needs, as JSON (used by the daemon)")
    p.set_defaults(fn=cmd_bundle)

    p = sub.add_parser("transcript", help="one transcript with its coded spans, resolved speakers, and hints")
    p.add_argument("transcript")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_transcript)

    # ---- edits the workbench stages and the CLI can also make directly
    p = sub.add_parser("retrim", help="re-cut an extract's boundary inside its own turn, keeping its id")
    p.add_argument("extract_id")
    p.add_argument("--from", dest="frm"); p.add_argument("--to")
    p.add_argument("--start", type=int, help="character offset into the normalised turn text")
    p.add_argument("--end", type=int)
    p.add_argument("--force", action="store_true", help="re-cut a reviewed extract directly instead of staging a proposal")
    p.set_defaults(fn=cmd_retrim)

    p = sub.add_parser("mark-reviewed", help="stamp extracts/codes/themes as reviewed at this codebook version")
    p.add_argument("--transcript", help="every extract in this transcript")
    p.add_argument("--extracts", nargs="*"); p.add_argument("--codes", nargs="*"); p.add_argument("--themes", nargs="*")
    p.set_defaults(fn=cmd_mark_reviewed)

    p = sub.add_parser("reparent", help="make a code a child of another, or promote it to top level")
    p.add_argument("code")
    p.add_argument("--to", help="new parent code id")
    p.add_argument("--root", action="store_true", help="promote to top level")
    p.set_defaults(fn=cmd_reparent)

    p = sub.add_parser("split-code", help="carve a child out of a code, moving the extracts that belong to it")
    p.add_argument("code"); p.add_argument("new_id")
    p.add_argument("--extracts", nargs="+", required=True)
    p.add_argument("--name"); p.add_argument("--definition"); p.add_argument("--include"); p.add_argument("--exclude")
    p.set_defaults(fn=cmd_split_code)

    p = sub.add_parser("set-field", help="reword a code's definition / include / exclude / name")
    p.add_argument("code"); p.add_argument("field", choices=sorted(FIELD_NAMES)); p.add_argument("value")
    p.add_argument("--old", help="the text you edited against; refuses if it changed since")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_set_field)

    p = sub.add_parser("code-status", help="accept, retire, or re-open a code")
    p.add_argument("code"); p.add_argument("status", choices=["candidate", "accepted", "retired"])
    p.set_defaults(fn=cmd_code_status)

    p = sub.add_parser("new-code", help="add a code (status candidate) without going through a review round")
    p.add_argument("id"); p.add_argument("definition")
    p.add_argument("--name"); p.add_argument("--parent"); p.add_argument("--include"); p.add_argument("--exclude")
    p.add_argument("--tags", nargs="*")
    p.set_defaults(fn=cmd_new_code)

    p = sub.add_parser("reread", help="record or close a request to re-read a transcript for a code")
    p.add_argument("transcript", nargs="?")
    p.add_argument("--code"); p.add_argument("--note")
    p.add_argument("--done", action="store_true", help="close the open request(s) for this transcript")
    p.set_defaults(fn=cmd_reread)

    # ---- themes
    p = sub.add_parser("theme", help="theme development: assign codes, edit fields, tensions, quotes, the map")
    tsub = p.add_subparsers(dest="theme_cmd", required=True)

    q = tsub.add_parser("new", help="create a theme (a claim, not a topic)")
    q.add_argument("name"); q.add_argument("--parent"); q.add_argument("--rq"); q.add_argument("--id")
    q.add_argument("--brief", help="the researcher's rule, boundary, and intent, as markdown")
    q.set_defaults(fn=cmd_theme_new)

    q = tsub.add_parser("fit", help="every live code against a theme, with the numbers: the agent's recall check before proposing")
    q.add_argument("theme")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_theme_fit)

    q = tsub.add_parser("claim", help="write the agent's candidate claims for a theme (its field; the evidence line is computed here)")
    q.add_argument("theme")
    q.add_argument("--text", help="one claim, a sentence a reader could disagree with; cite extracts by id, never quote")
    q.add_argument("--tension", help="the extract id that complicates this claim (must be in the theme's tensions)")
    q.add_argument("--file", help="JSON list of {text, tension} for several claims at once")
    q.add_argument("--replace", action="store_true", help="replace the existing claims instead of appending")
    q.add_argument("--check", action="store_true", help="has the evidence moved under the claims?")
    q.add_argument("--clear", action="store_true")
    q.add_argument("--close-request", action="store_true", help="also close the theme's open `claims` errand")
    q.set_defaults(fn=cmd_theme_claim)

    q = tsub.add_parser("propose", help="record the agent's case for a theme's edge: the near misses and a second reading")
    q.add_argument("theme")
    q.add_argument("--near-miss", nargs=2, action="append", metavar=("CODE", "WHY_NOT"),
                   help="a code considered and not proposed, with the clause of the brief that excluded it (repeatable)")
    q.add_argument("--reading", help="the other defensible boundary — tight or inclusive — and what it takes and costs")
    q.add_argument("--round")
    q.add_argument("--clear", action="store_true")
    q.add_argument("--close-request", action="store_true", help="also close the theme's open `codes` errand")
    q.set_defaults(fn=cmd_theme_propose)

    q = tsub.add_parser("request", help="the errands a researcher asked of the agent from a theme: list, record, or close")
    q.add_argument("theme", nargs="?")
    q.add_argument("--codes", action="store_true", help="ask for the codes that belong in this theme")
    q.add_argument("--claims", action="store_true", help="ask for candidate claims")
    q.add_argument("--note")
    q.add_argument("--kind", help="with --done: close only this kind")
    q.add_argument("--done", action="store_true", help="close the theme's open request(s)")
    q.set_defaults(fn=cmd_theme_request)

    q = tsub.add_parser("assign", help="place a code in a theme, in the miscellaneous pile, or nowhere")
    q.add_argument("code")
    q.add_argument("--to"); q.add_argument("--misc", action="store_true"); q.add_argument("--unplaced", action="store_true")
    q.set_defaults(fn=cmd_theme_assign)

    q = tsub.add_parser("set", help="edit name / essence / brief / story / rq / in_paper / status")
    q.add_argument("theme"); q.add_argument("field", choices=sorted(THEME_FIELDS)); q.add_argument("value")
    q.add_argument("--old"); q.add_argument("--force", action="store_true")
    q.set_defaults(fn=cmd_theme_set)

    q = tsub.add_parser("tension", help="keep the accounts that complicate the theme")
    q.add_argument("theme"); q.add_argument("--add", nargs="*"); q.add_argument("--remove", nargs="*")
    q.set_defaults(fn=cmd_theme_tension)

    q = tsub.add_parser("select", help="the quotes that go in the paper, in order")
    q.add_argument("theme"); q.add_argument("--add", nargs="*"); q.add_argument("--remove", nargs="*"); q.add_argument("--at", type=int)
    q.set_defaults(fn=cmd_theme_select)

    q = tsub.add_parser("trim", help="cut a selected quote to its inline form (from the extract's own text)")
    q.add_argument("theme"); q.add_argument("extract")
    q.add_argument("--from", dest="frm"); q.add_argument("--to")
    q.add_argument("--start", type=int); q.add_argument("--end", type=int)
    q.add_argument("--clear", action="store_true")
    q.set_defaults(fn=cmd_theme_trim)

    q = tsub.add_parser("merge", help="fold one theme into another")
    q.add_argument("source"); q.add_argument("target")
    q.set_defaults(fn=cmd_theme_merge)

    q = tsub.add_parser("drop", help="drop a theme: status dropped, its codes unplaced again, the record kept (`theme set TH1 status candidate` restores)")
    q.add_argument("theme"); q.add_argument("--why")
    q.set_defaults(fn=cmd_theme_drop)

    q = tsub.add_parser("mermaid", help="the thematic map, drawn from themes.yaml")
    q.set_defaults(fn=cmd_theme_mermaid)

    args = ap.parse_args(argv)
    an = Analysis(find_root(args.dir))
    if args.cmd != "init" and not an.study_path.exists():
        raise SystemExit(f"no study.yaml in {an.root.resolve()}; run `ta.py init` there or pass --dir")
    read_only = args.cmd == "checkpoint" and getattr(args, "list", False)   # listing copies nothing
    if (args.cmd in WRITING_COMMANDS and not read_only) or (args.cmd == "init" and an.study_path.exists()):
        # Every command that rewrites a data file holds the pass lock, and re-reads the files
        # after taking it: two writers loading, mutating and saving whole files from two
        # snapshots would silently keep only the second one's work. Deciding this here, once,
        # is the only way it stays true as commands are added. A command waits for a running
        # pass rather than failing at once (see LOCK_WAIT_SECONDS).
        apply_lock(an, timeout=DAEMON_LOCK_WAIT_SECONDS if args.cmd in DAEMON_COMMANDS else LOCK_WAIT_SECONDS)
        an.reload()
        try:
            return args.fn(an, args)
        finally:
            apply_unlock(an)
    return args.fn(an, args)


if __name__ == "__main__":
    sys.exit(main())
