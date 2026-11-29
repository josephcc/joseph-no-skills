#!/usr/bin/env python3
"""revise-paper — review a revision of a paper, change by change, in the context of the whole paper.

A review folder holds a set of edits to a LaTeX paper (and to the documents beside it, such as a
response letter) and the author's decisions on them. An edit is two texts at one anchor, `old` and
`new`, and `side` says which of the two is in the file right now. An edit already made to the
paper (a revision pass: a trim, an R&R, a copyedit) is `applied` and starts on `new`: the author
keeps it or reverts it. A suggested change is `proposed` and starts on `old`: the author accepts
or rejects it. A decision only ever chooses a side, so every decision can be undone, including
after it has been written into the paper.

The browser never writes a file. It appends one operation per gesture to `inbox.jsonl`, and
`apply` is the only thing that touches the paper's files, edits.jsonl and groups.json. Everything
the page shows that is computed — the rendered paper, word deltas, the projected count — comes
from this script, so a number is never derived twice.

    revise.py -d REVIEW init --paper DIR [--main main.tex] [--budget N] [--title T] [--document FILE ...]
    revise.py -d REVIEW add-document FILE [--title T]
    revise.py -d REVIEW import-edits --file F --edits EDITS.json (--base GITREV | --base-file PATH)
    revise.py -d REVIEW import-diff --base GITREV [--files F ...]
    revise.py -d REVIEW propose --json PROPOSALS.json
    revise.py -d REVIEW words                    recompute every edit's word delta with texcount
    revise.py -d REVIEW render [--json]          the whole paper as a token stream, with edit marks
    revise.py -d REVIEW status [--json]          counts, decisions, the projected word count
    revise.py -d REVIEW decide TARGET CHOICE [--note TEXT]
    revise.py -d REVIEW apply [--dry-run]        write the pending decisions into the paper
    revise.py -d REVIEW verify                   re-anchor every edit and report the stale ones
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

CTX = 40  # characters of context stored either side of an edit, for re-anchoring
SENT_S, SENT_E = "\x00S", "\x00E"  # edit sentinels injected before parsing: \x00S<id>\x01
SENT_END = "\x01"
CHOICES = {"applied": ("keep", "revert"), "proposed": ("accept", "reject")}
INBOX_LOCK, APPLY_LOCK = ".inbox.lock", ".apply.lock"
LOCK_STALE_SECONDS = 10.0


# =============================================================================================
# small file helpers
# =============================================================================================
def read_jsonl(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _atomic_write(path: Path, data: str) -> None:
    """Write through a temp file and rename it into place, keeping the file's permissions (a temp
    file starts at 0600) and writing line endings exactly as given."""
    path = Path(path)
    try:
        mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_jsonl(path: Path, rows: list[dict]) -> None:
    _atomic_write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def write_json(path: Path, obj) -> None:
    _atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# =============================================================================================
# locks — the same create-exclusive lockfile protocol as thematic-analysis's ta.py: a lock is
# stolen only when it is stale AND its owner is gone, and released only by the process whose
# token is in the file. The page's daemon never writes; it runs this script, which takes them.
# =============================================================================================
def _lock_holder(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return {}
    try:
        v = json.loads(text or "{}")
    except ValueError:
        return {"pid": int(text)} if text.isdigit() else {}
    if isinstance(v, int):
        return {"pid": v}
    return v if isinstance(v, dict) else {}


def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


@contextmanager
def locked(folder: Path, name: str, timeout: float = 5.0, whose: str = "another process"):
    lock = Path(folder) / name
    token = secrets.token_hex(8)
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"pid": os.getpid(), "token": token, "at": now()}))
            break
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except FileNotFoundError:
                continue
            holder = _lock_holder(lock)
            if age > LOCK_STALE_SECONDS and not _alive(int(holder.get("pid") or 0)):
                aside = lock.with_name(f"{lock.name}.stale-{token}")
                try:  # rename, not unlink: of two processes that both saw it stale, only one wins
                    os.rename(lock, aside)
                    os.unlink(aside)
                except OSError:
                    pass
                continue
            if time.time() > deadline:
                raise SystemExit(f"{name} is held by {whose} (pid {holder.get('pid')}); try again in a moment")
            time.sleep(0.04)
    try:
        yield
    finally:
        holder = _lock_holder(lock) if lock.exists() else None
        if holder is None or holder.get("token") == token:
            try:
                lock.unlink()
            except FileNotFoundError:
                pass


# =============================================================================================
# finding text in live (uncommented) LaTeX
# =============================================================================================
_UNESCAPED_PCT = re.compile(r"(?<!\\)%")
# "[34]" or "[3, 7]" or "[3–5]": a citation as the PDF prints it, which LaTeX
# would print literally. Text copied from a rendered page carries these.
_RENDERED_CITE = re.compile(r"\[\d+(?:\s*[,\u2013-]\s*\d+)*\]")
_CITE_KEYS = re.compile(r"\\cite[a-zA-Z]*\*?(?:\[[^\]]*\])*\{([^}]*)\}")


def _fit_boundaries(old: str, new: str) -> str:
    """Give an author's wording the whitespace at the edges of the span it replaces.

    The span often starts with the space after the previous sentence, and the
    author cannot see it in a text box, so ``literature.In a survey`` happens.
    A newline they leave at the end can meet the one after the span and open a
    new paragraph. Empty wording is a deletion and is kept exactly as given, and
    so is wording for an insertion, whose blank lines are part of what it adds.
    """
    if not new.strip() or not old:
        return new
    lead = old[: len(old) - len(old.lstrip())]
    trail = old[len(old.rstrip()):]
    return lead + new.strip() + trail


def _brace_depth(s: str) -> int:
    """Net { minus } in s, not counting escaped \\{ and \\}."""
    s = re.sub(r"\\[{}]", "", s)
    return s.count("{") - s.count("}")


def _amendment_problems(old: str, new: str, file: str = "x.tex") -> list[str]:
    """What in an author's wording would break the paper once written. Empty = fine.

    The text box holds raw LaTeX, but what is easiest to copy is the rendered
    page, so the failures are the ones rendering hides. Outside LaTeX (a
    plain-text letter) none of them apply, and in a .bib only the braces do.
    """
    out = []
    if not is_tex(file):
        if file.lower().endswith(".bib") and _brace_depth(new) != _brace_depth(old):
            out.append("its { and } do not balance the way the original span's do, which breaks the bibliography")
        return out
    if _UNESCAPED_PCT.search(new):
        out.append("a bare % starts a LaTeX comment, which drops the rest of the line from the paper; "
                   "write \\% for a percent sign")
    keys = [k.strip() for m in _CITE_KEYS.finditer(old) for k in m.group(1).split(",") if k.strip()]
    if keys:
        for m in _RENDERED_CITE.finditer(new):
            if m.group(0) not in old:
                out.append(f"{m.group(0)} is a citation as the PDF prints it, and LaTeX would print it literally; "
                           f"write \\cite{{{','.join(dict.fromkeys(keys))}}}")
                break
    if _brace_depth(new) != _brace_depth(old):
        out.append("its { and } do not balance the way the original span's do, which breaks the build")
    return out


# What a review may edit: any text file in the paper folder, a .bib or a plain-text response
# letter as much as a .tex file. Not a binary, and not what a LaTeX build writes (an edit to
# main.aux would be overwritten by the next build and mean nothing).
NOT_EDITABLE = {
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".eps", ".ps", ".svg", ".tif", ".tiff",
    ".zip", ".gz", ".tgz", ".tar", ".docx", ".doc", ".xlsx", ".pptx", ".odt", ".ttf", ".otf",
    ".woff", ".woff2", ".mp4", ".mov", ".dvi", ".xdv",
    ".aux", ".log", ".bbl", ".blg", ".out", ".toc", ".lof", ".lot", ".fls", ".fdb_latexmk",
    ".synctex", ".bcf", ".run.xml", ".nav", ".snm", ".vrb",
}
TEX_SUFFIXES = (".tex", ".ltx", ".sty", ".cls")


def is_tex(rel: str) -> bool:
    """Is this file LaTeX, where % starts a comment? A .bib, a .txt letter or a .md file is not:
    there a % is a character, as in "81% of" or a URL."""
    return str(rel).lower().endswith(TEX_SUFFIXES)


def live_positions(text: str, needle: str, tex: bool = True) -> list[int]:
    """Every position of `needle` that starts on the live part of a line, outside a comment.
    Outside LaTeX (`tex=False`) every occurrence is live."""
    out, i = [], 0
    if not needle:
        return out
    while True:
        i = text.find(needle, i)
        if i < 0:
            return out
        ls = text.rfind("\n", 0, i) + 1
        head = text[ls:i]
        if not tex or (not head.lstrip().startswith("%") and not _UNESCAPED_PCT.search(head)):
            out.append(i)
        i += 1


def _overlaps(a0: int, a1: int, b0: int, b1: int) -> bool:
    """Do spans [a0,a1) and [b0,b1) overlap? An empty span overlaps only what strictly surrounds it."""
    if a0 == a1:
        return b0 < a0 < b1
    if b0 == b1:
        return a0 < b0 < a1
    return a0 < b1 and b0 < a1


def replay(base: str, pairs: list, tex: bool = True) -> tuple[str, list[dict]]:
    """Apply (old, new[, why]) pairs to `base` in order, as a revision pass did, and record where
    each edit's `new` text sits in the final text. An edit made inside an earlier edit's new text
    is composed into it; one that swallows earlier edits is merged with them."""
    text, recs = base, []
    for pair in pairs:
        if isinstance(pair, dict):
            old, new, why = pair["old"], pair.get("new", ""), pair.get("why", "")
        else:
            old, new = pair[0], pair[1]
            why = pair[2] if len(pair) > 2 else ""
        pos = live_positions(text, old, tex)
        if not pos:
            raise ValueError(f"edit not found in the text: {old[:70]!r}")
        if len(pos) > 1:
            raise ValueError(f"{len(pos)} live matches for {old[:70]!r}")
        s = pos[0]
        e = s + len(old)
        d = len(new) - len(old)
        host = next((r for r in recs if r["end"] > r["start"] and r["start"] <= s and e <= r["end"]), None)
        inner = [r for r in recs if r is not host and (s <= r["start"] and r["end"] <= e) and (r["end"] > r["start"] or s < r["start"] < e)]
        for r in recs:
            if r is host or r in inner:
                continue
            if _overlaps(s, e, r["start"], r["end"]):
                raise ValueError(f"edit cuts through an earlier edit: {old[:70]!r}")
        text = text[:s] + new + text[e:]
        if host:
            rel = s - host["start"]
            host["new"] = host["new"][:rel] + new + host["new"][rel + len(old):]
            host["end"] += d
        else:
            base_old = old
            for r in sorted(inner, key=lambda r: r["start"], reverse=True):
                rel = r["start"] - s
                base_old = base_old[:rel] + r["old"] + base_old[rel + (r["end"] - r["start"]):]
                recs.remove(r)
            recs.append({"old": base_old, "new": new, "start": s, "end": s + len(new), "why": why})
        for r in recs:
            if r is host or (not host and r is recs[-1]):
                continue
            if r["start"] >= e and not (r["start"] == r["end"] == e and d == 0):
                r["start"] += d
                r["end"] += d
    return text, recs


def capture_context(text: str, s: int, e: int) -> tuple[str, str]:
    return text[max(0, s - CTX):s], text[e:e + CTX]


def cur_text(ed: dict) -> str:
    return ed["new"] if ed["side"] == "new" else ed["old"]


def other_text(ed: dict) -> str:
    return ed["old"] if ed["side"] == "new" else ed["new"]


def locate(text: str, ed: dict) -> tuple[int, int] | None:
    """Where the edit's current side sits in `text`: at its recorded offset if the text is still
    there, otherwise wherever its stored context finds it uniquely. None if it is gone."""
    if ed.get("inside") or ed.get("closed"):
        return None
    cur = cur_text(ed)
    s = ed.get("start")
    b, a = ed.get("before", ""), ed.get("after", "")
    # The recorded offset is trusted only when the text around it is still what was recorded:
    # after an outside edit above, the same short phrase can sit at the old offset by chance.
    if s is not None and 0 <= s <= len(text) and text[s:s + len(cur)] == cur:
        if text[:s].endswith(b[-12:]) and text[s + len(cur):].startswith(a[:12]):
            return s, s + len(cur)
    for k in (CTX, 20, 12):
        bb, aa = b[-k:], a[:k]
        needle = bb + cur + aa
        if len(needle.strip()) < 12:
            continue
        hits = _all(text, needle)
        if len(hits) == 1:
            s2 = hits[0] + len(bb)
            return s2, s2 + len(cur)
    # its context changed on both sides: only a long current text is safe to find on its own
    if len(cur) >= 40:
        hits = _all(text, cur)
        if len(hits) == 1:
            return hits[0], hits[0] + len(cur)
    return None


def _all(text: str, needle: str) -> list[int]:
    out, i = [], text.find(needle)
    while i >= 0:
        out.append(i)
        i = text.find(needle, i + 1)
    return out


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


# =============================================================================================
# the review folder
# =============================================================================================
class Review:
    def __init__(self, d: str | Path):
        self.dir = Path(d).resolve()
        cfg_path = self.dir / "review.json"
        if not cfg_path.exists():
            raise SystemExit(f"not a review folder (no review.json): {self.dir}")
        self.cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.paper = (self.dir / self.cfg["paper"]).resolve()
        self.main = self.cfg.get("main", "main.tex")
        self.budget = self.cfg.get("budget")
        self.title = self.cfg.get("title", "")
        # Documents reviewed beside the paper (a response letter), rendered after it and never
        # counted: [{"file": rel to the paper folder, "title": ...}].
        self.documents = [d for d in self.cfg.get("documents") or [] if isinstance(d, dict) and d.get("file")]
        # How to draw this paper's own macros: {"name": {"style"|"color"|"body"|"show"|"args"}}.
        self.macros = self.cfg.get("macros") or {}
        prev = self.cfg.get("previous")
        self.previous = (self.dir / prev).resolve() if prev else None
        self.edits_path = self.dir / "edits.jsonl"
        self.groups_path = self.dir / "groups.json"
        self.inbox_path = self.dir / "inbox.jsonl"

    def edits(self) -> list[dict]:
        return read_jsonl(self.edits_path)

    def groups(self) -> list[dict]:
        return json.loads(self.groups_path.read_text(encoding="utf-8")) if self.groups_path.exists() else []

    def inbox(self) -> list[dict]:
        return read_jsonl(self.inbox_path)

    def path(self, rel: str) -> Path:
        """A paper file an edit may touch: a text file inside the paper folder, symlinks resolved.
        A .bib or a plain-text letter is as editable as a .tex file; a binary or a build output
        is not."""
        p = (self.paper / rel).resolve()
        if p == self.paper or self.paper not in p.parents or p.suffix.lower() in NOT_EDITABLE \
                or p.name.lower().endswith(".synctex.gz"):
            raise SystemExit(f"{rel}: not a text file inside the paper folder {self.paper}")
        return p

    def rel(self, rel: str) -> str:
        """The canonical name of a paper file: its path relative to the paper folder, so that
        `./intro.tex` and `sections/../intro.tex` are the one file `intro.tex` everywhere."""
        return self.path(rel).relative_to(self.paper).as_posix()

    def text(self, rel: str) -> str:
        # newline="" keeps \r\n as it is, so offsets and rewrites never change line endings
        with open(self.path(rel), encoding="utf-8", newline="") as fh:
            return fh.read()

    def tc_header(self) -> str:
        try:
            main = self.text(self.main)
        except FileNotFoundError:
            return ""
        return "\n".join(l for l in main.splitlines() if l.startswith("%TC:"))

    def next_id(self, prefix: str, taken: set[str], width: int) -> str:
        n = 1
        while f"{prefix}{n:0{width}d}" in taken:
            n += 1
        return f"{prefix}{n:0{width}d}"


# =============================================================================================
# word counts — texcount is the authority, as it is for the paper's own count
# =============================================================================================
def texcount_batch(fragments: list[str], header: str = "") -> list[int]:
    if not fragments:
        return []
    if not shutil.which("texcount"):
        raise SystemExit("texcount is not on PATH (it ships with TeX Live)")
    tmp = Path(tempfile.mkdtemp(prefix="revise-paper-wc-"))
    try:
        names = []
        for i, f in enumerate(fragments):
            p = tmp / f"f{i:05d}.tex"
            p.write_text(header + "\n" + f + "\n", encoding="utf-8")
            names.append(p.name)
        counts: dict[str, int] = {}
        for k in range(0, len(names), 200):
            out = subprocess.run(["texcount", "-q", *names[k:k + 200]], cwd=tmp, capture_output=True, text=True).stdout
            cur = None
            for line in out.splitlines():
                m = re.match(r"File: (\S+)", line)
                if m:
                    cur = m.group(1)
                    continue
                m = re.match(r"Words in text: (\d+)", line)
                if m and cur:
                    counts[cur] = int(m.group(1))
                    cur = None
        return [counts.get(n, 0) for n in names]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def paper_words(rv: Review) -> int | None:
    """The paper's own count: the last `Words in text` of `texcount -inc -sum` run from the
    paper folder (run anywhere else and -inc silently counts main.tex alone)."""
    if not shutil.which("texcount"):
        return None
    out = subprocess.run(["texcount", "-inc", "-sum", "-q", rv.main], cwd=rv.paper, capture_output=True, text=True).stdout
    hits = re.findall(r"Words in text: (\d+)", out)
    return int(hits[-1]) if hits else None


def counted_files(rv: Review) -> set[str] | None:
    """The files `texcount -inc` reads for the paper's count. A file it never includes, such as an
    appendix inside %TC:ignore, adds nothing to the count however much text moves into it."""
    if not shutil.which("texcount"):
        return None
    out = subprocess.run(["texcount", "-inc", "-q", rv.main], cwd=rv.paper, capture_output=True, text=True).stdout
    files = set()
    # canonical names, as edits store them: `./sub/../intro.tex` is `intro.tex`
    for name in [rv.main] + [m.group(1) for m in re.finditer(r"Included file: (.+?)\s*$", out, re.M)]:
        try:
            files.add(rv.rel(name))
        except SystemExit:
            pass
    return files


_warned_no_texcount = False


def compute_words(rv: Review, edits: list[dict], only: set[str] | None = None) -> None:
    """Each edit's word delta, from texcount. Without texcount the deltas stay empty: a revision
    with no word limit loses nothing, and one with a limit is told once, not refused."""
    global _warned_no_texcount
    todo = [e for e in edits if only is None or e["id"] in only]
    if not todo:
        return
    if not shutil.which("texcount"):
        for e in todo:
            e.setdefault("words", None)
        if not _warned_no_texcount:
            print("note: texcount is not on PATH (it ships with TeX Live), so word deltas are left empty",
                  file=sys.stderr)
            _warned_no_texcount = True
        return
    counted = counted_files(rv)
    if counted is not None:
        for e in todo:
            e["counted"] = e["file"] in counted
    live = [e for e in todo if e.get("counted", True)]
    counts = texcount_batch([x for e in live for x in (e["old"], e["new"])], rv.tc_header())
    for i, e in enumerate(live):
        e["words"] = counts[2 * i + 1] - counts[2 * i]
    for e in todo:
        if not e.get("counted", True):
            e["words"] = 0


# =============================================================================================
# decisions and status
# =============================================================================================
def decisions(rv: Review, ops: list[dict] | None = None) -> dict[str, dict]:
    """The latest decision per group. A later operation always wins, and `clear` is a decision
    too: it puts the group back to undecided."""
    out: dict[str, dict] = {}
    for op in (rv.inbox() if ops is None else ops):
        tgt = op.get("target")
        if not tgt:
            continue
        slot = out.setdefault(tgt, {"choice": None, "note": None, "pending": False})
        if op.get("op") == "decide":
            slot["choice"] = (op.get("args") or {}).get("choice")
            slot["pending"] = slot["pending"] or op.get("status") == "pending"
            if op.get("note"):
                slot["note"] = op["note"]
        elif op.get("op") == "note":
            slot["note"] = op.get("note") or None
    return out


def desired_side(kind: str, choice: str | None) -> str:
    if kind == "applied":
        return "old" if choice == "revert" else "new"
    return "new" if choice == "accept" else "old"


def _locate_all(rv: Review, edits: list[dict]) -> tuple[dict[str, str], list[str]]:
    texts: dict[str, str] = {}
    stale = []
    for e in edits:
        if e["file"] not in texts:
            try:
                texts[e["file"]] = rv.text(e["file"])
            except FileNotFoundError:
                texts[e["file"]] = ""
        # Hidden inside an accepted proposal, or part of a proposal another one replaced: not
        # in the file to find, and not stale either.
        if e.get("inside") or e.get("closed"):
            e["start"] = e["end"] = None
            continue
        loc = locate(texts[e["file"]], e)
        if loc is None:
            stale.append(e["id"])
            e["start"] = e["end"] = None
        else:
            e["start"], e["end"] = loc
    return texts, stale


def _contains(p: dict, e: dict) -> bool:
    if p is e or p["file"] != e["file"] or p.get("start") is None or e.get("start") is None:
        return False
    if e["start"] == e["end"]:
        return p["start"] < e["start"] < p["end"]
    if (p["start"], p["end"]) == (e["start"], e["end"]):
        return p.get("kind") == "proposed" and e.get("kind") == "applied"
    return p["start"] <= e["start"] and e["end"] <= p["end"]


def replacement_of(groups: list[dict], gid: str) -> str:
    """The proposal that now stands for `gid`: itself, or the last in its chain of replacements."""
    by_id = {g["id"]: g for g in groups}
    seen = set()
    while gid in by_id and by_id[gid].get("replaced_by") and gid not in seen:
        seen.add(gid)
        gid = by_id[gid]["replaced_by"]
    return gid


def status(rv: Review, words_now: int | None = None) -> dict:
    edits, all_groups = rv.edits(), rv.groups()
    # A proposal another one replaced is closed: it is in the record, not among the decisions.
    groups = [g for g in all_groups if not g.get("replaced_by")]
    dec = decisions(rv)
    _, stale = _locate_all(rv, edits)
    if words_now is None:
        words_now = paper_words(rv)
    gkind = {g["id"]: g["kind"] for g in groups}
    want = {g["id"]: desired_side(g["kind"], (dec.get(g["id"]) or {}).get("choice")) for g in groups}
    # an edit sits inside a proposal that is (or will be) cut away: its own decision is moot
    cutting = [p for p in edits if gkind.get(p["group"]) == "proposed" and want.get(p["group"]) == "new" and p["side"] == "old" and p.get("start") is not None]
    def moot_of(e: dict) -> str | None:
        host = e.get("inside")
        if host:   # hidden by a proposal: moot until the proposal goes back to the side that held it
            return host if want.get(host) != e.get("host_side", "old") else None
        return next((p["group"] for p in cutting if _contains(p, e)), None)

    moot = {e["id"]: moot_of(e) for e in edits}
    out_groups = {}
    # [B] comment threads, indexed by the group they hang off, so the page can
    # show the conversation beside the decision it is about.
    inbox_now = rv.inbox()
    # An amendment changes no side, so the side comparison below cannot see it.
    # Counted here or the page's "Write to paper" stays disabled and the op is
    # stranded in the inbox (Codex audit, 2026-11-27).
    pending_amends = {str(o.get("target")) for o in inbox_now
                      if o.get("op") == "amend" and o.get("status") == "pending"}
    threads_by_group: dict[str, list[dict]] = {}
    for root in [o for o in inbox_now if o.get("op") == "comment"]:
        # A thread on a proposal that was replaced belongs to its replacement now: that is
        # where the answer to it is.
        threads_by_group.setdefault(replacement_of(all_groups, str(root.get("target"))), []).append({
            "id": root["id"],
            "on": str(root.get("target")),
            "by": root.get("by", "?"),
            "at": root.get("at"),
            "text": (root.get("args") or {}).get("text", ""),
            "resolved": root.get("status") == "resolved",
            "replies": [{"by": r.get("by", "?"), "at": r.get("at"), "text": (r.get("args") or {}).get("text", "")}
                        for r in inbox_now if r.get("op") == "reply" and r.get("target") == root["id"]],
        })

    projected_delta = 0
    for g in groups:
        gid, kind = g["id"], g["kind"]
        mine = [e for e in edits if e["group"] == gid and not e.get("closed")]
        choice = (dec.get(gid) or {}).get("choice")
        w = want[gid]
        delta = 0
        for e in mine:
            if moot.get(e["id"]) and moot[e["id"]] != gid:
                continue
            if e["side"] != w and e.get("words") is not None:
                delta += e["words"] if w == "new" else -e["words"]
        projected_delta += delta
        out_groups[gid] = {
            "kind": kind,
            "choice": choice,
            "want": w,
            "side": mine[0]["side"] if mine else None,
            "delta": delta,
            "words": sum((e.get("words") or 0) for e in mine),
            "moot": next((moot[e["id"]] for e in mine if moot.get(e["id"]) and moot[e["id"]] != gid), None),
            "stale": any(e["id"] in stale for e in mine),
            "note": (dec.get(gid) or {}).get("note"),
            "pending": (any(e["side"] != w for e in mine if not (moot.get(e["id"]) and moot[e["id"]] != gid))
                        or any(e["id"] in pending_amends for e in mine)),
            "threads": threads_by_group.get(gid, []),
        }
    counts = {"applied": {"total": 0, "unreviewed": 0, "kept": 0, "reverted": 0, "hidden": 0},
              "proposed": {"total": 0, "undecided": 0, "accepted": 0, "rejected": 0}}
    for gid, g in out_groups.items():
        c = counts[g["kind"]]
        c["total"] += 1
        if g["kind"] == "applied":
            if g["moot"] and g["choice"] is None:
                c["hidden"] += 1   # inside an accepted proposal: nothing to review while it stands
            else:
                c[{"keep": "kept", "revert": "reverted"}.get(g["choice"], "unreviewed")] += 1
        else:
            c[{"accept": "accepted", "reject": "rejected"}.get(g["choice"], "undecided")] += 1
    return {
        "title": rv.title,
        "budget": rv.budget,
        "words_now": words_now,
        "projected": None if words_now is None else words_now + projected_delta,
        "groups": out_groups,
        "counts": counts,
        "stale": stale,
        "pending": sum(1 for g in out_groups.values() if g["pending"]),
        # comment threads still waiting on the agent ([B])
        "threads": len(open_threads(inbox_now)),
        # edit id -> the op id of its latest queued amendment. The rendered
        # paper shows queued wording, so the page re-fetches it when this
        # changes, even when only the inbox moved (an amendment from the shell).
        "amends_pending": {str(o.get("target")): o.get("id") for o in inbox_now
                           if o.get("op") == "amend" and o.get("status") == "pending"},
    }


# =============================================================================================
# applying decisions — the only writer of the paper
# =============================================================================================
class ApplyError(Exception):
    pass


def _transition(edits: list[dict], texts: dict[str, str], ed: dict, to: str) -> None:
    f = ed["file"]
    text = texts[f]
    s, e = ed["start"], ed["end"]
    rep = ed["new"] if to == "new" else ed["old"]
    d = len(rep) - (e - s)
    texts[f] = text[:s] + rep + text[e:]
    for x in edits:
        if x is ed or x["file"] != f or x.get("start") is None:
            continue
        if s < e and (x["start"], x["end"]) == (s, e) and ed["kind"] == "proposed" and x["kind"] == "applied":
            x["inside"], x["host"], x["rel"], x["host_side"] = ed["group"], ed["id"], 0, ed["side"]
            x["start"] = x["end"] = None
        elif x["start"] >= e:
            x["start"] += d
            x["end"] += d
        elif x["end"] <= s:
            pass
        elif x["start"] <= s and e <= x["end"]:
            rel = s - x["start"]
            if x["side"] == "new":
                x["new"] = x["new"][:rel] + rep + x["new"][rel + (e - s):]
            else:
                x["old"] = x["old"][:rel] + rep + x["old"][rel + (e - s):]
            x["end"] += d
            x["_dirty"] = True
        elif s <= x["start"] and x["end"] <= e:
            x["inside"] = ed["group"]      # the decision that hides it, shown to the author
            x["host"] = ed["id"]           # the edit whose text held it, used to restore it
            x["host_side"] = ed["side"]    # ...on the way back to this side, and no other
            x["rel"] = x["start"] - s
            x["start"] = x["end"] = None
        else:
            raise ApplyError(f"{ed['id']} and {x['id']} overlap without one containing the other")
    for x in edits:
        if (x.get("host") == ed["id"] and x.get("host_side") == to and x["file"] == f and x is not ed
                and x.get("rel") is not None):
            # only an edit hidden from the side we are returning to comes back
            cur = cur_text(x)
            pos = s + x["rel"]
            if texts[f][pos:pos + len(cur)] == cur:
                x["start"], x["end"] = pos, pos + len(cur)
                for k in ("inside", "host", "host_side", "rel"):
                    x.pop(k, None)
    ed["side"] = to
    ed["start"], ed["end"] = s, s + len(rep)


def apply(rv: Review, dry_run: bool = False, words: bool = True) -> dict:
    with locked(rv.dir, APPLY_LOCK, timeout=1.0, whose="another apply on this review"):
        return _apply(rv, dry_run, words)


def _apply(rv: Review, dry_run: bool, words: bool) -> dict:
    # Read the decisions under the inbox lock, and later mark as applied only the operations
    # read here: a click that lands while this runs stays pending for the next apply.
    with locked(rv.dir, INBOX_LOCK):
        ops = rv.inbox()
    # A comment thread is not a decision and apply changes nothing about it, so
    # it must not be marked applied here — it stays open until a reply resolves
    # it. Without this exclusion the first apply after a comment closes it
    # silently and the agent never sees the question.
    read_ids = {op.get("id") for op in ops
                if op.get("status") == "pending" and op.get("op") not in ("comment", "reply")}
    edits, groups = rv.edits(), rv.groups()
    dec = decisions(rv, ops)
    texts, stale = _locate_all(rv, edits)
    gkind = {g["id"]: g["kind"] for g in groups}

    # The author's own wording, before any side moves: it only changes what the
    # new side SAYS, so a transition afterwards carries it rather than fighting it.
    #
    # Snapshot the files first. Taken any later, an amendment's own change is
    # already in `texts` when the two are compared and apply writes nothing.
    before = dict(texts)
    amends = _amendments(ops)
    by_id = {e["id"]: e for e in edits}
    deferred: set[str] = set()

    def _do_amend(eid: str) -> bool:
        """Put the author's wording on an edit's new side. False = not yet."""
        ed = by_id[eid]
        # Hidden inside an accepted proposal: its text is not in the paper, so
        # the restore would hunt for text the host never held. WAIT rather than
        # refuse — raising here deadlocked the author, because the rejection
        # that would unhide it could not be applied either (Codex follow-up).
        if ed.get("inside"):
            return False
        if ed.get("new_was") is None:
            ed["new_was"] = ed["new"]          # what the agent wrote, kept for the audit
        ed["new"] = amends[eid]
        ed["_dirty"] = True                     # the word delta is no longer what it was
        if ed["side"] == "new" and ed.get("start") is not None:
            # Live in the paper: splice the author's text in, which also shifts
            # every neighbouring offset and refreshes this edit's own span.
            _transition(edits, texts, ed, "new")
        # On the old side there is nothing in the file to change; keeping the
        # cut later writes the author's wording instead of the agent's.
        return True

    if amends:
        unknown = sorted(set(amends) - set(by_id))
        if unknown:
            raise ApplyError("amendments for edits that are not here: " + ", ".join(unknown))
        blocked = sorted(i for i in amends if i in stale)
        if blocked:
            raise ApplyError("these edits no longer match the paper, so they cannot be amended: " + ", ".join(blocked))
        # Inbox order, not sorted by id: that is the order the author queued
        # them in, and amending an outer edit can hide an inner one, so running
        # them out of order could defer an amendment that was ready to go.
        for eid in amends:
            if not _do_amend(eid):
                deferred.add(eid)

    want = {g["id"]: desired_side(g["kind"], (dec.get(g["id"]) or {}).get("choice")) for g in groups}
    todo = [e for e in edits if e["side"] != want.get(e["group"], e["side"])
            and not e.get("inside") and not e.get("closed")]
    bad = [e["id"] for e in todo if e["id"] in stale]
    if bad:
        raise ApplyError("these edits no longer match the paper (re-anchor or drop them first): " + ", ".join(bad))
    report = {"reverted": [], "kept": [], "accepted": [], "rejected": [], "skipped": [], "files": []}
    # Rejecting a proposal brings back the edits it had hidden, and their own decisions may still be
    # waiting, so go round until nothing moves.
    for _ in range(4):
        todo = [e for e in edits if e["side"] != want.get(e["group"], e["side"]) and not e.get("inside")
                and not e.get("closed") and e.get("start") is not None]
        # proposals that cut a region go last, so the applied edits inside them settle first
        todo.sort(key=lambda e: (gkind.get(e["group"]) == "proposed" and want[e["group"]] == "new", e["file"], -(e["start"] or 0)))
        moved = False
        for e in todo:
            if e.get("inside") or e.get("start") is None or e["side"] == want[e["group"]]:
                continue
            if gkind.get(e["group"]) == "applied" and any(
                _contains(p, e) for p in edits if gkind.get(p["group"]) == "proposed" and want[p["group"]] == "new" and p["side"] == "old"
            ):
                if e["group"] not in report["skipped"]:
                    report["skipped"].append(e["group"])   # moot: the proposal around it cuts it away
                continue
            to = want[e["group"]]
            _transition(edits, texts, e, to)
            moved = True
            key = {("applied", "old"): "reverted", ("applied", "new"): "kept",
                   ("proposed", "new"): "accepted", ("proposed", "old"): "rejected"}[(gkind[e["group"]], to)]
            if e["group"] not in report[key]:
                report[key].append(e["group"])
        if not moved:
            break
    # A rejection in this same run may have brought a hidden edit back, so an
    # amendment that was waiting on it lands now rather than next time.
    for eid in sorted(deferred):
        if _do_amend(eid):
            deferred.discard(eid)

    for e in edits:
        if e.get("start") is not None:
            t = texts[e["file"]]
            e["before"], e["after"] = capture_context(t, e["start"], e["end"])
            e["line"] = line_of(t, e["start"])
    dirty = {e["id"] for e in edits if e.pop("_dirty", False)}
    report["files"] = sorted(f for f in texts if texts[f] != before[f])
    if dry_run:
        return report
    if words and dirty and shutil.which("texcount"):
        compute_words(rv, edits, dirty)
    for f in report["files"]:
        _atomic_write(rv.paper / f, texts[f])
    write_jsonl(rv.edits_path, edits)
    stamp = now()
    with locked(rv.dir, INBOX_LOCK):
        inbox = rv.inbox()
        # An amendment still waiting on its host stays pending, so it is not
        # consumed without ever having been carried out.
        waiting = {op.get("id") for op in ops
                   if op.get("op") == "amend" and str(op.get("target")) in deferred}
        for op in inbox:
            if op.get("id") in read_ids and op.get("id") not in waiting and op.get("status") == "pending":
                op["status"] = "applied"
                op["applied_at"] = stamp
        write_jsonl(rv.inbox_path, inbox)
    return report


# =============================================================================================
# rendering: LaTeX -> a flat token stream the page can draw
# =============================================================================================
SYMBOLS = {
    "beta": "β", "alpha": "α", "gamma": "γ", "lambda": "λ", "mu": "μ", "sigma": "σ", "chi": "χ",
    "times": "×", "pm": "±", "cdot": "·", "rightarrow": "→", "leftarrow": "←", "geq": "≥", "leq": "≤",
    "sim": "∼", "mid": "|", "ldots": "…", "dots": "…", "approx": "≈", "neq": "≠", "infty": "∞",
    "textasciitilde": "~", "ae": "æ", "AE": "Æ", "o": "ø", "ss": "ß", "S": "§", "P": "¶",
    "textbackslash": "\\", "textbar": "|", "dag": "†", "ddag": "‡", "copyright": "©", "min": "min",
    "max": "max", "ln": "ln", "log": "log", "exp": "exp", "lvert": "|", "rvert": "|", "left": "", "right": "",
}
STYLE_CMDS = {
    "emph": "em", "textit": "em", "textbf": "b", "texttt": "tt", "textsc": "sc", "underline": "u",
    "uline": "u", "textsf": None, "mbox": None, "text": None, "textrm": None, "fbox": None, "makebox": None,
    "ensuremath": None, "textsuperscript": None, "textsubscript": None,
}
# Revision markup, built in because it is how authors mark a revision: soul and ulem strike-outs,
# the changes package, latexdiff. Text it deletes is drawn struck ("mk-del") in the Changes view
# and left out of the Final view, as the PDF leaves it out; text it adds is "mk-add".
MARK_DEL = {"sout", "st", "xout", "deleted", "DIFdel", "DIFdelFL"}
MARK_ADD = {"added", "DIFadd", "DIFaddFL"}
MARK_HL = {"hl", "highlight"}
COLOR_CMDS = {"textcolor", "color", "colorbox", "fcolorbox", "definecolor", "colorlet"}
_DIF_MARKER = re.compile(r"DIF(?:add|del)(?:begin|end)(?:FL)?")
# The styles a review.json macro rule may name, as the token style the page draws.
RULE_STYLES = {"chip": "chip", "code": "tt", "tt": "tt", "em": "em", "b": "b", "sc": "sc", "u": "u",
               "struck": "mk-del", "added": "mk-add", "hl": "hl", "plain": None}
# xcolor's base colours, and the dvipsnames most often seen in papers.
XCOLOR_NAMES = {
    "red": "#FF0000", "green": "#00FF00", "blue": "#0000FF", "cyan": "#00FFFF", "magenta": "#FF00FF",
    "yellow": "#FFFF00", "black": "#000000", "white": "#FFFFFF", "gray": "#808080", "grey": "#808080",
    "darkgray": "#404040", "lightgray": "#BFBFBF", "brown": "#BF8040", "lime": "#BFFF00",
    "olive": "#808000", "orange": "#FF8000", "pink": "#FFBFBF", "purple": "#BF0040", "teal": "#008080",
    "violet": "#800080",
    "forestgreen": "#009B55", "royalblue": "#0071BC", "navyblue": "#006EB8", "maroon": "#AF3235",
    "brickred": "#B6321C", "olivegreen": "#3C8031", "plum": "#92268F", "bittersweet": "#C04F17",
    "cerulean": "#00A2E3", "emerald": "#00A99D", "goldenrod": "#FFDF42", "mulberry": "#A93C93",
    "periwinkle": "#7977B8", "salmon": "#F69289", "tealblue": "#00AEB3", "violetred": "#EF58A0",
    "wildstrawberry": "#EE2967", "junglegreen": "#00A99A", "darkorchid": "#A4538A", "redviolet": "#A1246B",
}
SECTION_CMDS = {"section": 1, "subsection": 2, "subsubsection": 3, "paragraph": 4}
SKIP_NOARG = {
    "centering", "noindent", "raggedright", "raggedleft", "small", "footnotesize", "scriptsize", "tiny",
    "normalsize", "large", "Large", "hfill", "vfill", "toprule", "midrule", "bottomrule", "hline", "newpage",
    "clearpage", "linewidth", "textwidth", "columnwidth", "maketitle", "tabcolsep", "arraystretch",
    "arraybackslash", "protect", "relax", "par", "bigskip", "medskip", "smallskip", "selectfont", "makeatletter",
    "makeatother", "sloppy", "printbibliography", "item@", "label@",
}
SKIP_ARGS = {  # command -> number of mandatory {} args to drop (optional [] args are dropped too)
    "label": 1, "Description": 1, "vspace": 1, "hspace": 1, "addlinespace": 0, "cmidrule": 1,
    "setlength": 2, "definecolor": 3, "bibliographystyle": 1, "titlenote": 1, "subtitle": 1,
    "author": 1, "affiliation": 1, "institution": 1, "email": 1, "orcid": 1, "city": 1, "country": 1,
    "state": 1, "postcode": 1, "streetaddress": 1, "acmConference": 3, "acmBooktitle": 1, "acmDOI": 1,
    "acmISBN": 1, "acmYear": 1, "copyrightyear": 1, "setcopyright": 1, "received": 1, "settopmatter": 1,
    "authorsaddresses": 1, "shortauthors": 1,
    "bibliography": 1, "ccsdesc": 1, "keywords": 1, "pagestyle": 1, "thispagestyle": 1, "color": 1,
    "fontsize": 2, "graphicspath": 1, "usepackage": 1, "documentclass": 1, "pagefrac": 1,
}
CITE_CMDS = {"cite", "citep", "citet", "citeauthor", "citeyear", "citealp", "parencite", "textcite", "shortcite", "nocite"}
REF_CMDS = {"ref", "autoref", "cref", "Cref", "eqref", "pageref", "footref", "nameref"}
LIST_ENVS = {"itemize": False, "enumerate": True, "description": False}
QUOTE_ENVS = {"quote", "quotation", "verse"}
MATH_ENVS = {"align", "align*", "equation", "equation*", "gather", "gather*", "multline", "multline*", "eqnarray", "displaymath"}
FIG_ENVS = {"figure", "figure*", "wrapfigure", "teaserfigure"}
SKIP_ENVS = {"CCSXML", "comment"}                         # never printed as body text
DEF_CMDS = {"newcommand", "renewcommand", "providecommand", "DeclareRobustCommand"}
TABLE_ENVS = {"table", "table*"}
TABULAR_ENVS = {"tabular": 1, "tabular*": 2, "tabularx": 2, "tabulary": 2, "longtable": 1}
PRE_ENVS = {"verbatim", "lstlisting", "minted", "Verbatim"}
# What the parser draws faithfully. A paper's own macro is expanded only when its body uses
# nothing else, so a \\tikz chip is never spelled out as "(chip) {X};".
KNOWN_CMDS = (set(SYMBOLS) | set(STYLE_CMDS) | set(SECTION_CMDS) | SKIP_NOARG | set(SKIP_ARGS) | CITE_CMDS
              | REF_CMDS | MARK_DEL | MARK_ADD | MARK_HL | COLOR_CMDS
              | {"footnote", "url", "nolinkurl", "href", "item", "begin", "end", "input", "include",
                 "includegraphics", "multicolumn", "xspace", "leavevmode", "replaced", "title", "appendix"})
_SENT_RE = re.compile("\x00([SE])([^\x01]*)\x01")
_PARBREAK = re.compile(r"\n[ \t]*\n\s*")


def _math_display(raw: str) -> str:
    s = _SENT_RE.sub("", raw)
    s = re.sub(r"\\(?:text|mathrm|textbf|boldsymbol|mathbf|mathit|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\([A-Za-z]+)", lambda m: SYMBOLS.get(m.group(1), m.group(1)), s)
    s = s.replace("{", "").replace("}", "").replace("\\,", " ").replace("\\;", " ").replace("\\!", "")
    s = s.replace("~", " ").replace("&", " ").replace("\\\\", " ")
    return re.sub(r"\s+", " ", s).strip().replace("-", "−") if re.fullmatch(r"[−\-\d.\s]+", s.strip() or "x") else re.sub(r"\s+", " ", s).strip()


def _css_color(model: str, spec: str) -> str | None:
    """An xcolor \\definecolor as a CSS colour, or None for a model this does not read."""
    model, spec = model.strip(), spec.strip()
    try:
        if model == "HTML":
            return "#" + spec if re.fullmatch(r"[0-9A-Fa-f]{6}", spec) else None
        nums = [float(x) for x in spec.split(",")]
        if model == "rgb" and len(nums) == 3:
            return "rgb({}, {}, {})".format(*(round(x * 255) for x in nums))
        if model == "RGB" and len(nums) == 3:
            return "rgb({}, {}, {})".format(*(round(x) for x in nums))
        if model == "gray" and len(nums) == 1:
            g = round(nums[0] * 255)
            return f"rgb({g}, {g}, {g})"
        if model == "cmyk" and len(nums) == 4:
            c, m, y, k = nums
            return "rgb({}, {}, {})".format(*(round(255 * (1 - v) * (1 - k)) for v in (c, m, y)))
    except ValueError:
        return None
    return None


def _newcommands(live: str):
    """Every \\newcommand-like definition in `live` as (name, arity, optional default, body)."""
    for m in re.finditer(r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?", live):
        j = m.end()
        while j < len(live) and live[j] in " \t\n":
            j += 1
        if j < len(live) and live[j] == "{":
            inner, j = _read_balanced(live, j)
            name = (inner or "").strip()
        else:
            nm = re.match(r"\\[A-Za-z@]+", live[j:])
            if not nm:
                continue
            name = nm.group(0)
            j += nm.end()
        if not re.fullmatch(r"\\[A-Za-z]+", name):
            continue
        while j < len(live) and live[j] in " \t\n":
            j += 1
        n, default = 0, None
        if j < len(live) and live[j] == "[":
            inner, j = _read_balanced(live, j)
            if (inner or "").strip().isdigit():
                n = int(inner.strip())
            while j < len(live) and live[j] in " \t\n":
                j += 1
            if n and j < len(live) and live[j] == "[":
                default, j = _read_balanced(live, j)
        while j < len(live) and live[j] in " \t\n":
            j += 1
        if j >= len(live) or live[j] != "{":
            continue
        body, _ = _read_balanced(live, j)
        if body is not None:
            yield name[1:], n, default, body


class Ctx:
    def __init__(self, rv: Review | None = None):
        self.rv = rv
        self.labels: dict[str, str] = {}
        self.cites: dict[str, str] = {}
        self.macros: dict[str, str] = {}
        # \newcommand with arguments: name -> (arity, default for an optional first one, body)
        self.argmacros: dict[str, tuple[int, str | None, str]] = {}
        self.colors: dict[str, str] = {}
        # review.json "macros": how to draw a macro the renderer cannot read for itself
        self.rules: dict[str, dict] = {}
        self._expandable: dict[str, bool] = {}
        self.expansions = 0
        self.tc_ignore = False   # inside %TC:ignore ... %TC:endignore: not in the paper's count
        self.notes: set[str] = set()
        self.sec = [0, 0, 0]
        self.appendix = False
        self.fig = 0
        self.tbl = 0
        self.fn = 0
        self.zone = "body"
        self.fragment = False
        self.file = ""
        self.loader = None  # rel path -> text with sentinels injected
        self.canon = None   # rel path -> the canonical file name
        if rv is not None:
            self._read_aux()
            self._read_macros()
            for k, v in (rv.macros or {}).items():
                rule = {"style": v} if isinstance(v, str) else v
                if isinstance(rule, dict) and re.fullmatch(r"[A-Za-z]+", str(k)):
                    self.rules[str(k)] = rule

    def _read_aux(self) -> None:
        aux = self.rv.paper / (Path(self.rv.main).stem + ".aux")
        if not aux.exists():
            return
        t = aux.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\\newlabel\{([^}]*)\}\{\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", t):
            self.labels.setdefault(m.group(1), re.sub(r"\\[A-Za-z]+\s*", "", m.group(2)).replace("{", "").replace("}", ""))
        # natbib and hyperref write \bibcite{key}{{4}{2021}{{Doe}}{{}}}; plain LaTeX writes \bibcite{key}{4}
        for m in re.finditer(r"\\bibcite\{([^}]*)\}\{(?:\{([^{}]*)\}|([^{}]*)\})", t):
            self.cites[m.group(1)] = m.group(2) if m.group(2) is not None else m.group(3)

    def _read_macros(self) -> None:
        try:
            main = self.rv.text(self.rv.main)
        except FileNotFoundError:
            return
        live = "\n".join(l for l in main.splitlines() if not l.lstrip().startswith("%"))
        pre = live[:document_span(live)[0]] or live
        for name, n, default, body in _newcommands(pre):
            if n == 0 and "#" not in body:
                self.macros[name] = body
            elif n:
                self.argmacros[name] = (n, default, body)
        for m in re.finditer(r"\\definecolor\s*\{([^}]*)\}\s*\{([^}]*)\}\s*\{([^}]*)\}", pre):
            css = _css_color(m.group(2), m.group(3))
            if css:
                self.colors[m.group(1).strip()] = css
        for m in re.finditer(r"\\colorlet\s*\{([^}]*)\}\s*\{([^}]*)\}", pre):
            css = self.color(m.group(2))
            if css:
                self.colors[m.group(1).strip()] = css
        for m in re.finditer(r"^%TC:macro\s+\\([A-Za-z]+)\s+\[ignore\]", main, re.M):
            self.notes.add(m.group(1))

    def color(self, expr: str) -> str | None:
        """An xcolor expression as CSS: a name, `name!30` (tinted with white) or `a!30!b`."""
        parts = (expr or "").strip().split("!")
        base = self._named(parts[0])
        if base is None or len(parts) == 1:
            return base
        try:
            pct = float(parts[1])
        except ValueError:
            return base
        other = (self._named(parts[2]) if len(parts) > 2 and parts[2] else None) or "white"
        return f"color-mix(in srgb, {base} {pct:g}%, {other})"

    def _named(self, name: str) -> str | None:
        name = name.strip().lstrip("-")
        if name in self.colors:
            return self.colors[name]
        if name.lower() in XCOLOR_NAMES:
            return XCOLOR_NAMES[name.lower()]
        if re.fullmatch(r"#[0-9A-Fa-f]{3,8}", name):
            return name
        return None

    def known(self, cmd: str, stack: tuple = ()) -> bool:
        """Can the renderer draw `cmd` faithfully? True for what the parser handles, a rule, or a
        macro whose own body is all known. A body with \\tikz in it is not, and is left alone."""
        if cmd in self.rules or cmd in self.macros or cmd in self.notes or cmd in KNOWN_CMDS:
            return True
        if cmd.startswith("if") or cmd in ("fi", "else"):
            return True             # conditionals keep their first branch
        if cmd in self.argmacros:
            return self.expandable(cmd, stack)
        return False

    def expandable(self, name: str, stack: tuple = ()) -> bool:
        if name in self._expandable:
            return self._expandable[name]
        if name in stack:
            return False            # a macro that calls itself is never expanded
        body = self.argmacros[name][2]
        ok = all(self.known(c, stack + (name,)) for c in re.findall(r"\\([A-Za-z@]+)", body))
        self._expandable[name] = ok
        return ok


def _read_balanced(s: str, i: int) -> tuple[str | None, int]:
    """s[i] must be '{' (or '['); return (content, index after the closing brace)."""
    if i >= len(s) or s[i] not in "{[":
        return None, i
    open_c = s[i]
    close_c = "}" if open_c == "{" else "]"
    depth, j = 0, i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "%" and open_c == "{":
            nl = s.find("\n", j)
            j = len(s) if nl < 0 else nl
            continue
        if c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
        j += 1
    return s[i + 1:], len(s)


def _split_depth0(s: str, sep: str) -> list[str]:
    out, depth, cur, i = [], 0, [], 0
    while i < len(s):
        if s.startswith(sep, i) and depth == 0 and not (sep == "&" and i > 0 and s[i - 1] == "\\"):
            out.append("".join(cur))
            cur = []
            i += len(sep)
            continue
        c = s[i]
        if c == "\\" and i + 1 < len(s) and sep != "\\\\":
            cur.append(s[i:i + 2])
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


class Parser:
    def __init__(self, src: str, ctx: Ctx, file: str = ""):
        self.src = src
        self.n = len(src)
        self.i = 0
        self.ctx = ctx
        self.file = file
        self.out: list[dict] = []
        self.styles: list[str] = []
        self.buf: list[str] = []
        self.buf_styles: tuple = ()
        self.env_stack: list[str] = []
        self._grp: list[int] = []   # styles \color pushed in each open group, popped when it closes

    # -- output -------------------------------------------------------------------------------
    def _line(self) -> int:
        return self.src.count("\n", 0, self.i) + 1

    def _flush(self) -> None:
        if self.buf:
            v = "".join(self.buf)
            last = self.out[-1] if self.out else None
            nc = self.ctx.tc_ignore
            if (last and last["k"] == "r" and tuple(last["s"]) == self.buf_styles
                    and last.get("file") == self.file and last.get("zone") == self.ctx.zone
                    and bool(last.get("nc")) == nc):
                last["v"] += v
            else:
                tok = {"k": "r", "v": v, "s": list(self.buf_styles), "ln": self._line(),
                       "file": self.file, "zone": self.ctx.zone}
                if nc:
                    tok["nc"] = True
                self.out.append(tok)
            self.buf = []

    def _text(self, v: str) -> None:
        st = tuple(self.styles)
        if st != self.buf_styles:
            self._flush()
            self.buf_styles = st
        self.buf.append(v)

    def _emit(self, tok: dict) -> None:
        self._flush()
        if tok["k"] == "par" and self.out and self.out[-1]["k"] == "par":
            return
        if tok["k"] in ("cite", "ref", "math", "url", "fn", "mark"):
            tok.setdefault("s", list(self.styles))
        tok.setdefault("file", self.file)
        tok.setdefault("zone", self.ctx.zone)
        if self.ctx.tc_ignore:
            tok.setdefault("nc", True)   # not counted: inside %TC:ignore, or a companion document
        self.out.append(tok)

    def _hoist(self, raw: str) -> str:
        """Edit sentinels inside an atomic argument move out in front of it."""
        for m in _SENT_RE.finditer(raw):
            self._emit({"k": "mark", "e": m.group(1).lower(), "id": m.group(2)})
        return _SENT_RE.sub("", raw)

    # -- helpers ------------------------------------------------------------------------------
    def _skip_ws(self) -> None:
        while self.i < self.n and self.src[self.i] in " \t":
            self.i += 1

    def _peek_ws_nl(self) -> None:
        j = self.i
        while j < self.n and self.src[j] in " \t\n":
            if self.src[j] == "\n" and _PARBREAK.match(self.src, j):
                break
            j += 1
        self.i = j

    def _opt(self) -> str | None:
        j = self.i
        while j < self.n and self.src[j] in " \t\n":
            j += 1
        if j < self.n and self.src[j] == "[":
            body, end = _read_balanced(self.src, j)
            self.i = end
            return body
        return None

    def _arg(self) -> str | None:
        j = self.i
        while j < self.n and self.src[j] in " \t\n":
            j += 1
        if j < self.n and self.src[j] == "{":
            body, end = _read_balanced(self.src, j)
            self.i = end
            return body
        if j < self.n and self.src[j] == "\\":  # a bare macro as argument
            m = re.match(r"\\[A-Za-z]+|\\.", self.src[j:])
            self.i = j + (m.end() if m else 1)
            return self.src[j:self.i]
        return None

    def _sub(self, src: str, styles: list[str] | None = None) -> list[dict]:
        p = Parser(src, self.ctx, self.file)
        p.styles = list(styles or [])
        p.buf_styles = tuple(p.styles)
        return p.parse()

    def _group_styled(self, style: str | list[str] | None) -> None:
        extra = [style] if isinstance(style, str) else [x for x in (style or []) if x]
        j = self.i
        while j < self.n and self.src[j] in " \t\n":
            j += 1
        if j < self.n and self.src[j] == "{":
            self.i = j + 1
            self.styles.extend(extra)
            self._run(until_brace=True)
            if extra:
                del self.styles[-len(extra):]

    # -- main loop ------------------------------------------------------------------------------
    def parse(self) -> list[dict]:
        self._run(until_brace=False)
        self._flush()
        return self.out

    def _run(self, until_brace: bool) -> None:
        self._grp.append(0)
        try:
            self._loop(until_brace)
        finally:
            pushed = self._grp.pop()
            if pushed:
                del self.styles[-pushed:]

    def _loop(self, until_brace: bool) -> None:
        while self.i < self.n:
            src = self.src   # re-read: a conditional splices the source it keeps
            c = src[self.i]
            if c == "\x00":
                j = src.index(SENT_END, self.i)
                self._emit({"k": "mark", "e": src[self.i + 1].lower(), "id": src[self.i + 2:j]})
                self.i = j + 1
            elif c == "%":
                nl = src.find("\n", self.i)
                # texcount's own markers: what lies between them is not in the paper's count
                line = src[self.i:self.n if nl < 0 else nl]
                if re.match(r"%\s*TC:ignore\b", line):
                    self.ctx.tc_ignore = True
                elif re.match(r"%\s*TC:endignore\b", line):
                    self.ctx.tc_ignore = False
                if nl < 0:
                    self.i = self.n
                    continue
                self.i = nl + 1  # TeX eats the newline with the comment
                while self.i < self.n and src[self.i] in " \t":
                    self.i += 1
                # ...but a blank line right after it still ends the paragraph
                if self.i < self.n and src[self.i] == "\n":
                    self._emit({"k": "par"})
                    self.i = re.compile(r"\n\s*").match(src, self.i).end()
            elif c == "}":
                self.i += 1
                if until_brace:
                    return
            elif c == "{":
                self.i += 1
                self._run(until_brace=True)
            elif c == "\\":
                self._command()
            elif c == "$":
                self._math()
            elif c == "\n":
                m = _PARBREAK.match(src, self.i)
                if m:
                    self._emit({"k": "par"})
                    self.i = m.end()
                else:
                    self._text(" ")
                    self.i += 1
            elif c == "~":
                self._text("\u00a0")
                self.i += 1
            elif c == "`":
                if src.startswith("``", self.i):
                    self._text("“")
                    self.i += 2
                else:
                    self._text("‘")
                    self.i += 1
            elif c == "'":
                if src.startswith("''", self.i):
                    self._text("”")
                    self.i += 2
                else:
                    self._text("’")
                    self.i += 1
            elif c == "-":
                if src.startswith("---", self.i):
                    self._text("—")
                    self.i += 3
                elif src.startswith("--", self.i):
                    self._text("–")
                    self.i += 2
                else:
                    self._text("-")
                    self.i += 1
            elif c == "&":
                self._text(" ")
                self.i += 1
            else:
                self._text(c)
                self.i += 1

    def _math(self) -> None:
        src = self.src
        if src.startswith("$$", self.i):
            end = src.find("$$", self.i + 2)
            raw = src[self.i + 2:end if end >= 0 else self.n]
            self.i = self.n if end < 0 else end + 2
            raw = self._hoist(raw)
            self._emit({"k": "math", "v": _math_display(raw), "block": True})
            return
        j = self.i + 1
        while j < self.n and not (src[j] == "$" and src[j - 1] != "\\"):
            j += 1
        raw = src[self.i + 1:j]
        self.i = min(j + 1, self.n)
        raw = self._hoist(raw)
        self._emit({"k": "math", "v": _math_display(raw)})

    def _command(self) -> None:
        src = self.src
        start = self.i
        m = re.match(r"\\([A-Za-z@]+)(\*?)", src[self.i:])
        if not m:  # a one-character command
            ch = src[self.i + 1] if self.i + 1 < self.n else ""
            self.i += 2
            if ch in "%&$#_{}":
                self._text(ch)
            elif ch == "\\":
                if self.env_stack and self.env_stack[-1] in TABULAR_ENVS:
                    self._text(" ")
                else:
                    self._opt()
                    self._emit({"k": "br"})
            elif ch in ",;: ":
                self._text(" ")
            elif ch in "'\"`^~=.":
                arg = self._arg()
                self._text((arg or "").strip("{}"))
            elif ch == "/":
                pass
            elif ch == "\n":
                self._text(" ")
            else:
                self._text(ch)
            return
        name, star = m.group(1), m.group(2)
        self.i += m.end()
        ctx = self.ctx

        if name == "appendix":
            ctx.appendix, ctx.sec, ctx.zone = True, [0, 0, 0], "appendix"
            self._emit({"k": "banner", "v": "Appendix"})
            return
        if name == "title":
            self._opt()
            body = self._hoist_all_to_front(self._arg() or "")
            runs = [t for t in self._sub(body) if t["k"] in ("r", "cite", "ref", "math")]
            self._emit({"k": "h", "level": 0, "num": "", "runs": runs, "ln": self._line()})
            return
        if name in ("def", "gdef", "edef", "xdef"):
            self._skip_cs()
            j = self.src.find("{", self.i)
            if j >= 0:
                body, end = _read_balanced(self.src, j)
                self._hoist(self.src[self.i:j] + (body or ""))
                self.i = end
            return
        if name in ("let", "newif"):
            self._skip_cs()
            if name == "let":
                while self.i < self.n and self.src[self.i] in " =":
                    self.i += 1
                self._skip_cs()
            return
        if name in DEF_CMDS:
            self._arg()
            self._opt()
            self._opt()
            self._hoist(self._arg() or "")
            return
        if name.startswith("if") and name != "ifthenelse":
            self._conditional(name)
            return
        if name in ("else", "fi"):
            return

        if name in ctx.rules:
            self._rule(name, start)
            return
        if name in ctx.macros:
            self._skip_empty_group()
            sub = self._sub(ctx.macros[name], self.styles)
            self._flush()
            self.out.extend(t for t in sub)
            return
        if name in SECTION_CMDS:
            self._heading(SECTION_CMDS[name], star == "*")
            return
        if name in ctx.notes:
            self._group_styled(f"note:{name}")
            return
        if name in ctx.argmacros and ctx.expandable(name) and ctx.expansions < 20000:
            n, default, body = ctx.argmacros[name]
            self._splice(body, self._read_args(n, default is not None, default), start)
            return
        if self._markup(name):
            return
        if name in STYLE_CMDS:
            if name in ("textsf", "mbox", "text", "textrm", "fbox", "makebox"):
                self._opt()
            self._group_styled(STYLE_CMDS[name])
            return
        if name in CITE_CMDS:
            self._opt()
            self._opt()
            keys = self._hoist(self._arg() or "")
            nums = [ctx.cites.get(k.strip(), "?") for k in keys.split(",") if k.strip()]
            if name != "nocite":
                self._emit({"k": "cite", "n": nums, "keys": [k.strip() for k in keys.split(",") if k.strip()]})
            return
        if name in REF_CMDS:
            lab = self._hoist(self._arg() or "").strip()
            self._emit({"k": "ref", "v": ctx.labels.get(lab, "??"), "label": lab})
            return
        if name == "footnote":
            self._opt()
            body = self._arg() or ""
            body = self._hoist_all_to_front(body)
            ctx.fn += 1
            runs = [t for t in self._sub(body) if t["k"] in ("r", "cite", "ref", "math", "url")]
            self._emit({"k": "fn", "n": ctx.fn, "runs": runs})
            return
        if name in ("url", "nolinkurl"):
            self._emit({"k": "url", "v": self._hoist(self._arg() or "")})
            return
        if name == "href":
            self._arg()
            self._group_styled(None)
            return
        if name == "input" or name == "include":
            rel = (self._arg() or "").strip()
            if not rel.endswith(".tex"):
                rel += ".tex"
            if ctx.loader:
                sub = ctx.loader(rel)
                if sub is not None:
                    p = Parser(sub, ctx, ctx.canon(rel) if ctx.canon else rel)
                    p.styles = list(self.styles)
                    p.buf_styles = tuple(p.styles)
                    self._emit({"k": "par"})
                    self.out.extend(p.parse())
                    self._emit({"k": "par"})
            return
        if name == "begin":
            self._begin()
            return
        if name == "end":
            env = (self._arg() or "").strip()
            if env == "abstract":
                ctx.zone = "appendix" if ctx.appendix else "body"
            if self.env_stack and self.env_stack[-1] == env:
                self.env_stack.pop()
                if env in LIST_ENVS:
                    self._emit({"k": "/list"})
                elif env in QUOTE_ENVS:
                    self._emit({"k": "/quote"})
            return
        if name == "item":
            label = self._opt()
            self._emit({"k": "item", "label": self._sub(label) if label else []})
            return
        if name == "includegraphics":
            self._opt()
            self._emit({"k": "img", "v": self._hoist(self._arg() or "")})
            return
        if name == "lstinputlisting":
            self._opt()
            self._emit({"k": "pre", "v": f"[listing: {self._hoist(self._arg() or '')}]"})
            return
        if name == "multicolumn":
            self._arg()
            self._arg()
            self._group_styled(None)
            return
        if name in SKIP_NOARG:
            self._skip_empty_group()
            return
        if name in SKIP_ARGS:
            self._opt()
            for _ in range(SKIP_ARGS[name]):
                self._hoist(self._arg() or "")
            if name == "cmidrule":
                pass
            return
        if name in SYMBOLS:
            self._skip_empty_group()
            self._text(SYMBOLS[name])
            return
        # anything else: drop the name, keep the text of its arguments
        self._opt()

    # -- a paper's own macros, and revision markup ----------------------------------------------
    def _read_args(self, n: int, optional_first: bool, default: str | None = None) -> list[str]:
        args = []
        if optional_first:
            o = self._opt()
            args.append(default if o is None else o)
            n -= 1
        args += [self._arg() or "" for _ in range(max(0, n))]
        return args

    def _splice(self, body: str, args: list[str], start: int) -> None:
        """Replace the macro call with its body, arguments filled in, and parse on from there.
        Edit marks in an argument the body drops are kept; an argument used twice carries its
        marks only once."""
        used: set[int] = set()

        def fill(m: re.Match) -> str:
            k = int(m.group(1)) - 1
            if k >= len(args):
                return ""
            a = args[k] if k not in used else _SENT_RE.sub("", args[k])
            used.add(k)
            return a

        out = re.sub(r"#(\d)", fill, body)
        for k, a in enumerate(args):
            if k not in used:
                self._hoist(a)
        self.ctx.expansions += 1
        self.src = self.src[:start] + "{" + out + "}" + self.src[self.i:]
        self.n = len(self.src)
        self.i = start

    def _rule(self, name: str, start: int) -> None:
        """Draw a macro the way review.json says: a style and colour on one argument, or a body
        to expand. Written by the agent after reading the preamble, for macros the renderer
        cannot read for itself (a \\tikz chip, a macro made with \\csname)."""
        rule = self.ctx.rules[name]
        defined = self.ctx.argmacros.get(name)
        if rule.get("args") is not None:
            n = int(rule["args"])
        elif "body" in rule:
            n = max([int(d) for d in re.findall(r"#(\d)", str(rule["body"]))] + [0])
        else:
            n = defined[0] if defined else 1
        args = self._read_args(n, bool(defined and defined[1] is not None), defined[1] if defined else None)
        if "body" in rule:
            if self.ctx.expansions < 20000:
                self._splice(str(rule["body"]), args, start)
            return
        show = int(rule.get("show") or len(args) or 1) - 1
        for k, a in enumerate(args):
            if k != show:
                self._hoist(a)
        text = args[show] if 0 <= show < len(args) else ""
        style = rule.get("style")
        if style == "hide":
            self._hoist(text)
            return
        extra = [RULE_STYLES.get(style, None)] if style else []
        if rule.get("color"):
            css = self.ctx.color(str(rule["color"])) or str(rule["color"])
            extra.append(f"c:{css}")
        self._flush()
        self.out.extend(self._sub(text, self.styles + [x for x in extra if x]))

    def _markup(self, name: str) -> bool:
        """xcolor, highlights and the usual revision markup. True when it handled `name`."""
        ctx = self.ctx
        if name == "textcolor":
            self._opt()
            css = ctx.color(self._hoist(self._arg() or ""))
            self._group_styled(f"c:{css}" if css else None)
        elif name == "color":
            self._opt()
            css = ctx.color(self._hoist(self._arg() or ""))
            if css and self._grp:
                self.styles.append(f"c:{css}")
                self._grp[-1] += 1      # until the group it sits in closes
        elif name == "colorbox":
            self._opt()
            css = ctx.color(self._hoist(self._arg() or ""))
            self._group_styled(f"bg:{css}" if css else None)
        elif name == "fcolorbox":
            self._opt()
            self._hoist(self._arg() or "")
            css = ctx.color(self._hoist(self._arg() or ""))
            self._group_styled(f"bg:{css}" if css else None)
        elif name in ("definecolor", "colorlet"):
            for _ in range(3 if name == "definecolor" else 2):
                self._hoist(self._arg() or "")
        elif name in MARK_HL:
            self._group_styled("hl")
        elif name in MARK_DEL:
            self._opt()
            self._group_styled("mk-del")
        elif name in MARK_ADD:
            self._opt()
            self._group_styled("mk-add")
        elif name == "replaced":
            # changes: \replaced[opts]{new}{old}. Old first, as everywhere on this page.
            self._opt()
            new, old = self._arg() or "", self._arg() or ""
            self._flush()
            self.out.extend(self._sub(old, self.styles + ["mk-del"]))
            self.out.extend(self._sub(new, self.styles + ["mk-add"]))
        elif _DIF_MARKER.fullmatch(name):
            pass
        elif name == "xspace":
            nxt = self.src[self.i] if self.i < self.n else ""
            if nxt.isalnum() or nxt in "\\(":
                self._text(" ")
        elif name == "leavevmode":
            pass
        else:
            return False
        return True

    def _skip_cs(self) -> None:
        """Step over one control sequence (or one character), as \\let and \\def read them."""
        while self.i < self.n and self.src[self.i] in " \t\n":
            self.i += 1
        m = re.match(r"\\[A-Za-z@]+|\\.|.", self.src[self.i:], re.S)
        if m:
            self.i += m.end()

    def _conditional(self, name: str) -> None:
        """A TeX conditional cannot be evaluated here. Keep its first branch and drop the \\else
        branch (\\iffalse the other way round). That keeps an author block written as
        \\ifanonymous\\else\\input{authors}\\fi out of the page. Edit marks in the dropped branch
        are kept, so no edit loses one of its two marks."""
        src = self.src
        depth, j, else_at = 0, self.i, None
        first, second, end = src[self.i:], "", self.n
        while j < self.n:
            c = src[j]
            if c == "%":
                nl = src.find("\n", j)
                j = self.n if nl < 0 else nl + 1
                continue
            if c == "\\":
                m = re.match(r"\\([A-Za-z@]+)", src[j:])
                if not m:
                    j += 2
                    continue
                w = m.group(1)
                if w.startswith("if") and w != "ifthenelse":
                    depth += 1
                elif w == "fi":
                    if depth == 0:
                        first = src[self.i:else_at[0]] if else_at else src[self.i:j]
                        second = src[else_at[1]:j] if else_at else ""
                        end = j + m.end()
                        break
                    depth -= 1
                elif w == "else" and depth == 0 and else_at is None:
                    else_at = (j, j + m.end())
                j += m.end()
                continue
            j += 1
        keep, drop = (second, first) if name == "iffalse" else (first, second)
        self._hoist(drop)
        self.src = src[:self.i] + keep + src[end:]
        self.n = len(self.src)

    def _hoist_all_to_front(self, body: str) -> str:
        for m in _SENT_RE.finditer(body):
            self._emit({"k": "mark", "e": m.group(1).lower(), "id": m.group(2)})
        return _SENT_RE.sub("", body)

    def _skip_empty_group(self) -> None:
        if self.src.startswith("{}", self.i):
            self.i += 2
        elif self.i < self.n and self.src[self.i] == " ":
            # TeX swallows spaces after a control word; keep one so words do not fuse
            pass

    def _heading(self, level: int, starred: bool) -> None:
        ctx = self.ctx
        self._opt()
        title = self._arg() or ""
        title = self._hoist_all_to_front(title)
        num = ""
        if level <= 3 and not starred:
            ctx.sec[level - 1] += 1
            for k in range(level, 3):
                ctx.sec[k] = 0
            parts = ctx.sec[:level]
            first = chr(ord("A") + parts[0] - 1) if ctx.appendix else str(parts[0])
            num = ".".join([first] + [str(x) for x in parts[1:]])
        runs = [t for t in self._sub(title) if t["k"] in ("r", "cite", "ref", "math")]
        self._emit({"k": "h", "level": level, "num": num, "runs": runs, "ln": self._line()})

    def _begin(self) -> None:
        env = (self._arg() or "").strip()
        src = self.src
        if env in FIG_ENVS or env in TABLE_ENVS or env in TABULAR_ENVS or env in MATH_ENVS or env in PRE_ENVS:
            body, end = self._env_body(env)
            ln = self._line()
            self.i = end
            body = self._hoist_all_to_front(body)
            if env in MATH_ENVS:
                self._emit({"k": "math", "v": _math_display(body), "block": True})
            elif env in PRE_ENVS:
                self._emit({"k": "pre", "v": body.strip("\n")})
            elif env in FIG_ENVS:
                self._figure(body, ln)
            elif env in TABLE_ENVS:
                self._table(body, ln, captioned=True)
            else:
                self._table(f"\\begin{{{env}}}{body}\\end{{{env}}}", ln, captioned=False)
            return
        if env in SKIP_ENVS:
            body, end = self._env_body(env)
            self.i = end
            self._hoist(body)
            return
        if env == "abstract":
            self.env_stack.append(env)
            self.ctx.zone = "abstract"
            self._emit({"k": "h", "level": 1, "num": "", "runs": [{"k": "r", "v": "Abstract", "s": []}], "ln": self._line()})
            return
        if env in LIST_ENVS:
            self.env_stack.append(env)
            self._emit({"k": "list", "ordered": LIST_ENVS[env]})
            return
        if env in QUOTE_ENVS:
            self.env_stack.append(env)
            self._emit({"k": "quote"})
            return
        if env == "minipage":
            self._opt()
            self._arg()
        elif env in ("abstract", "center", "flushleft", "flushright", "document"):
            pass
        else:
            self._opt()
        self.env_stack.append(env)

    def _env_body(self, env: str) -> tuple[str, int]:
        src = self.src
        start = self.i
        depth = 1
        pat = re.compile(r"\\(begin|end)\{" + re.escape(env) + r"\}")
        for m in pat.finditer(src, start):
            ls = src.rfind("\n", 0, m.start()) + 1
            if _UNESCAPED_PCT.search(src[ls:m.start()]):
                continue
            depth += 1 if m.group(1) == "begin" else -1
            if depth == 0:
                return src[start:m.start()], m.end()
        return src[start:], self.n

    def _caption(self, body: str) -> list[dict]:
        m = re.search(r"\\caption\s*(\[[^\]]*\])?\s*\{", body)
        if not m:
            return []
        cap, _ = _read_balanced(body, m.end() - 1)
        return [t for t in self._sub(cap or "") if t["k"] in ("r", "cite", "ref", "math")]

    def _label(self, body: str) -> str | None:
        m = re.search(r"\\label\{([^}]*)\}", body)
        return m.group(1) if m else None

    def _figure(self, body: str, ln: int) -> None:
        ctx = self.ctx
        live = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("%"))
        images = re.findall(r"\\includegraphics\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", live)
        lab = self._label(live)
        ctx.fig += 1
        fallback = "" if ctx.fragment else str(ctx.fig)
        num = ctx.labels.get(lab, fallback) if lab else fallback
        tables = []
        for tm in re.finditer(r"\\begin\{(tabular\*?|tabularx|tabulary)\}", live):
            tb, _ = self._env_body_in(live, tm.group(1), tm.end())
            tables.append(self._rows(tb, tm.group(1)))
        self._emit({"k": "fig", "num": num, "label": lab, "images": images, "caption": self._caption(live),
                    "tables": tables, "ln": ln})

    def _env_body_in(self, s: str, env: str, start: int) -> tuple[str, int]:
        depth = 1
        pat = re.compile(r"\\(begin|end)\{" + re.escape(env) + r"\}")
        for m in pat.finditer(s, start):
            depth += 1 if m.group(1) == "begin" else -1
            if depth == 0:
                return s[start:m.start()], m.end()
        return s[start:], len(s)

    def _rows(self, tabular_body: str, env: str) -> list[list[list[dict]]]:
        b = tabular_body
        for _ in range(TABULAR_ENVS.get(env, 1)):  # the column spec (and width)
            b2 = b.lstrip()
            if b2.startswith("{"):
                _, end = _read_balanced(b2, 0)
                b = b2[end:]
        b = "\n".join(l for l in b.splitlines() if not l.lstrip().startswith("%"))
        rows = []
        for row in _split_depth0(b, "\\\\"):
            row = re.sub(r"\\(toprule|midrule|bottomrule|hline|addlinespace(\[[^\]]*\])?|cmidrule(\([^)]*\))?\{[^}]*\})", "", row)
            if not row.strip():
                continue
            cells = [[t for t in self._sub(c) if t["k"] in ("r", "cite", "ref", "math")] for c in _split_depth0(row, "&")]
            if any(any((t.get("v") or "").strip() for t in c) for c in cells):
                rows.append(cells)
        return rows

    def _table(self, body: str, ln: int, captioned: bool) -> None:
        ctx = self.ctx
        live = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("%"))
        lab = self._label(live) if captioned else None
        if captioned:
            ctx.tbl += 1
        num = (ctx.labels.get(lab) if lab else None) or (str(ctx.tbl) if captioned and not ctx.fragment else "")
        tables = []
        for tm in re.finditer(r"\\begin\{(tabular\*?|tabularx|tabulary)\}", live):
            tb, _ = self._env_body_in(live, tm.group(1), tm.end())
            tables.append(self._rows(tb, tm.group(1)))
        self._emit({"k": "tbl", "num": num, "label": lab, "caption": self._caption(live) if captioned else [],
                    "tables": tables, "ln": ln})


def parse_fragment(src: str, ctx: Ctx) -> list[dict]:
    """One side of an edit, parsed on its own. Headings, figures and tables in it get no number
    (the page shows them as new), and edit marks are dropped."""
    keep = Ctx(None)
    keep.labels, keep.cites, keep.macros, keep.notes = ctx.labels, ctx.cites, ctx.macros, ctx.notes
    keep.argmacros, keep.colors, keep.rules, keep._expandable = ctx.argmacros, ctx.colors, ctx.rules, ctx._expandable
    keep.fragment = True
    out = []
    for t in Parser(src, keep).parse():
        if t["k"] in ("mark", "banner"):
            continue
        if t["k"] == "h":
            t["num"] = ""
        out.append(t)
    return out


_RULE_LINE = re.compile(r"[ \t]*([=\-_*~#])\1{2,}[ \t]*\r?")
_MD_HEADING = re.compile(r"(#{1,6})[ \t]+(.*?)[ \t#]*\r?")


def parse_plain(src: str, file: str = "", md: bool = False, fragment: bool = False) -> list[dict]:
    """A plain-text document (a response letter kept as .txt, or .md) as the same token stream.

    Blank lines end a paragraph and single line breaks are kept, since a letter is laid out by
    line. A line of ===== or ----- is a rule; a single line framed directly by two rules, or
    underlined by one, or a markdown `#` line, is a heading. Edit sentinels pass through as marks. Nothing here is counted.
    """
    lines = src.split("\n")
    bare = [_SENT_RE.sub("", l) for l in lines]
    kind = []
    for b in bare:
        if not b.strip():
            kind.append("blank")
        elif _RULE_LINE.fullmatch(b) and not (md and b.lstrip().startswith("#")):
            kind.append("rule")
        elif md and _MD_HEADING.fullmatch(b):
            kind.append("md")
        else:
            kind.append("text")

    def at(j: int) -> str | None:
        return kind[j] if 0 <= j < len(kind) else None

    def is_heading(i: int) -> bool:
        # One line, framed directly by two rules, or underlined by one with nothing of its own
        # paragraph above it. A paragraph that merely sits between two rules, with blank lines
        # around it (a letter's opening thanks), stays a paragraph.
        if at(i + 1) != "rule":
            return False
        return at(i - 1) in ("rule", "blank", None)

    out: list[dict] = []
    base = {"file": file, "zone": "document", "nc": True}

    def marks(line: str) -> None:
        for m in _SENT_RE.finditer(line):
            if not fragment:
                out.append({"k": "mark", "e": m.group(1).lower(), "id": m.group(2), **base})

    in_para = False
    for i, (line, k) in enumerate(zip(lines, kind)):
        ln = i + 1
        if k in ("blank", "rule"):
            marks(line)
            if in_para or k == "rule":
                out.append({"k": "par", **base})
            in_para = False
            continue
        heading = k == "md" or is_heading(i)
        if heading:
            marks(line)
            text = _MD_HEADING.fullmatch(bare[i]).group(2) if k == "md" else bare[i].strip()
            level = len(_MD_HEADING.fullmatch(bare[i]).group(1)) if k == "md" else 1
            if in_para:
                out.append({"k": "par", **base})
            out.append({"k": "h", "level": level, "num": "", "ln": ln,
                        "runs": [{"k": "r", "v": text, "s": [], **base}], **base})
            in_para = False
            continue
        if in_para:
            out.append({"k": "br", **base})
        pos = 0
        for m in _SENT_RE.finditer(line):
            if m.start() > pos:
                out.append({"k": "r", "v": line[pos:m.start()].rstrip("\r"), "s": [], "ln": ln, **base})
            if not fragment:
                out.append({"k": "mark", "e": m.group(1).lower(), "id": m.group(2), **base})
            pos = m.end()
        if pos < len(line):
            out.append({"k": "r", "v": line[pos:].rstrip("\r"), "s": [], "ln": ln, **base})
        in_para = True
    return out


def bib_files(rv: Review) -> list[str]:
    """The .bib files the paper names (\\bibliography, \\addbibresource), as edit file names."""
    try:
        main = rv.text(rv.main)
    except (FileNotFoundError, SystemExit):
        return []
    live = "\n".join(l for l in main.splitlines() if not l.lstrip().startswith("%"))
    out = []
    for m in re.finditer(r"\\(?:bibliography|addbibresource)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", live):
        for name in m.group(1).split(","):
            name = name.strip()
            if not name:
                continue
            if not name.endswith(".bib"):
                name += ".bib"
            try:
                if rv.path(name).is_file():
                    out.append(rv.rel(name))
            except SystemExit:
                pass
    return out


def _inject(text: str, eds: list[dict]) -> str:
    """Put a start and an end sentinel around each located edit. Outer spans open first and close
    last; an edit that ends where another starts closes before it opens."""
    events = []
    for k, e in enumerate(eds):
        s, t = e["start"], e["end"]
        r = 0 if e.get("kind") == "proposed" else 1
        if s == t:   # an insertion point: its two marks sit together, between closing and opening spans
            events.append(((s, 1, k, 0), s, e["id"], "S"))
            events.append(((s, 1, k, 1), s, e["id"], "E"))
        else:        # at one position, spans close innermost first and open outermost first
            events.append(((s, 2, -(t - s), r, k), s, e["id"], "S"))
            events.append(((t, 0, t - s, -r, -k), t, e["id"], "E"))
    events.sort(key=lambda x: x[0])
    out, last = [], 0
    for _, pos, eid, kind in events:
        out.append(text[last:pos])
        out.append(f"\x00{kind}{eid}{SENT_END}")
        last = pos
    out.append(text[last:])
    return "".join(out)


def document_span(text: str) -> tuple[int, int]:
    """Where the document body of the main file starts and ends (the preamble never prints)."""
    b = live_positions(text, "\\begin{document}")
    start = b[0] + len("\\begin{document}") if b else 0
    e = [p for p in live_positions(text, "\\end{document}") if p >= start]
    return start, (e[0] if e else len(text))


def render(rv: Review) -> dict:
    edits, groups = rv.edits(), rv.groups()
    texts, stale = _locate_all(rv, edits)
    ctx = Ctx(rv)
    by_file: dict[str, list[dict]] = {}
    for e in edits:
        if e.get("start") is not None:
            by_file.setdefault(e["file"], []).append(e)

    def loader(rel: str) -> str | None:
        try:
            key = rv.rel(rel)
            t = rv.text(key)
        except (FileNotFoundError, SystemExit):
            return None
        return _inject(t, by_file.get(key, []))

    files: list[str] = []

    def loading(rel: str) -> str | None:
        src = loader(rel)
        if src is not None and rv.rel(rel) not in files:
            files.append(rv.rel(rel))
        return src

    ctx.loader = loading
    ctx.canon = rv.rel
    main_src = loading(rv.main)
    if main_src is None:
        raise SystemExit(f"no {rv.main} in {rv.paper}")
    start, end = document_span(main_src)
    tokens = Parser(main_src[start:end], ctx, rv.main).parse()
    main_rel = rv.rel(rv.main)
    body = document_span(texts.get(main_rel) or rv.text(rv.main))

    # Documents reviewed beside the paper, after it: never counted, each under its banner.
    documents = []
    for d in rv.documents:
        try:
            rel = rv.rel(d["file"])
        except SystemExit:
            continue
        if rel in files:
            continue              # the paper already includes it
        src = loading(rel)
        if src is None:
            continue
        title = d.get("title") or rel
        documents.append({"file": rel, "title": title})
        ctx.sec, ctx.appendix, ctx.zone, ctx.tc_ignore = [0, 0, 0], False, "document", True
        tokens.append({"k": "banner", "v": title, "doc": True, "file": rel, "zone": "document", "nc": True})
        if is_tex(rel):
            a, b = document_span(src)
            tokens += Parser(src[a:b], ctx, rel).parse()
        else:
            tokens += parse_plain(src, rel, md=rel.lower().endswith(".md"))
        tokens.append({"k": "par", "file": rel, "zone": "document", "nc": True})

    def drawn(e: dict) -> bool:
        """Can the paper view draw this edit where it sits? Not in the preamble, which never
        prints, and not in a file nothing renders (a .bib): those show as source."""
        if e.get("start") is None:
            return True
        if e["file"] not in files:
            return False
        if e["file"] == main_rel:
            return body[0] <= e["start"] and e["end"] <= body[1]
        return True

    def runs(e: dict, text: str, source: bool) -> list[dict]:
        if source:
            return [{"k": "r", "v": text, "s": ["src"]}] if text else []
        if not is_tex(e["file"]):
            return parse_plain(text, e["file"], fragment=True)
        return parse_fragment(text, ctx)

    # An amendment waits in the inbox until `apply`, but the author has to see
    # it the moment they save it: drawn from `new` alone, "Use this" looked like
    # it did nothing, and the same wording was saved four times over.
    queued = _amendments(rv.inbox())
    out_edits = {}
    for e in edits:
        if e.get("closed"):
            continue              # a replaced proposal: in the record, not on the page
        t = texts.get(e["file"], "")
        q = queued.get(e["id"])
        source = not drawn(e)
        if q is not None:
            e = {**e, "new": q, "new_was": e["new"] if e.get("new_was") is None else e["new_was"]}
        out_edits[e["id"]] = {
            "id": e["id"], "group": e["group"], "kind": e["kind"], "file": e["file"], "side": e["side"],
            "why": e.get("why", ""), "words": e.get("words"), "counted": e.get("counted", True), "inside": e.get("inside"),
            "line": line_of(t, e["start"]) if e.get("start") is not None else e.get("line"),
            "stale": e["id"] in stale,
            # Where the paper view cannot draw it (the preamble, a .bib), the page shows it as
            # source, in the list after the paper's decisions and in the inspector.
            "source": source,
            "old_runs": runs(e, e["old"], source), "new_runs": runs(e, e["new"], source),
            # The raw LaTeX of both sides. The runs are for reading; these are
            # what the author edits when they want their own wording, and what
            # `amend` expects back. `new_was` is the agent's text once the
            # author has replaced it, so the page can still show what it was.
            "old_src": e["old"], "new_src": e["new"], "new_was": e.get("new_was"),
            # The new side shown is the author's queued wording, not yet in the
            # records or the paper; the word count catches up on Write to paper.
            "amend_pending": q is not None,
        }
    return {"title": rv.title, "budget": rv.budget, "paper": str(rv.paper), "files": files,
            "documents": documents, "tokens": tokens, "edits": out_edits, "groups": groups}


# =============================================================================================
# commands
# =============================================================================================
def _git_show(rv: Review, rev: str, rel: str) -> str:
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=rv.paper, capture_output=True, text=True)
    if top.returncode != 0:
        raise SystemExit(f"the paper folder is not in a git repo: {rv.paper}")
    root = Path(top.stdout.strip())
    path = (rv.paper / rel).resolve().relative_to(root)
    # bytes, decoded by hand: text mode would turn \r\n into \n and break the byte-identity check
    r = subprocess.run(["git", "show", f"{rev}:{path.as_posix()}"], cwd=root, capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"git show {rev}:{path} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout.decode("utf-8")


def cmd_init(args) -> int:
    d = Path(args.dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    paper = Path(args.paper).resolve()
    if not (paper / args.main).exists():
        print(f"no {args.main} in {paper}", file=sys.stderr)
        return 1
    cfg = {"paper": os.path.relpath(paper, d), "main": args.main, "budget": args.budget, "title": args.title or paper.name, "created": now()}
    # A later round links back to the one before it, so the agent can read what
    # the author already decided without being told where to look.
    if args.previous:
        prev = Path(args.previous).resolve()
        if not (prev / "review.json").exists():
            print(f"not a review folder: {prev}", file=sys.stderr)
            return 1
        cfg["previous"] = os.path.relpath(prev, d)
    titles = list(args.document_title or [])
    docs = []
    for k, f in enumerate(args.document or []):
        doc = _document_entry(paper, f, titles[k] if k < len(titles) else None)
        if isinstance(doc, str):
            print(doc, file=sys.stderr)
            return 1
        docs.append(doc)
    if docs:
        cfg["documents"] = docs
    write_json(d / "review.json", cfg)
    for name in ("edits.jsonl", "inbox.jsonl"):
        (d / name).touch()
    if not (d / "groups.json").exists():
        write_json(d / "groups.json", [])
    print(f"review folder ready: {d}")
    return 0


def _document_entry(paper: Path, f: str, title: str | None) -> dict | str:
    """A companion document as review.json stores it, or the reason it cannot be one. `f` is
    relative to the paper folder (or absolute inside it), like every file an edit names."""
    p = (paper / f).resolve()
    if p == paper or paper not in p.parents or p.suffix.lower() in NOT_EDITABLE:
        return f"{f}: a document must be a text file inside the paper folder {paper}"
    if not p.is_file():
        return f"{f}: no such file in {paper}"
    return {"file": p.relative_to(paper).as_posix(), "title": title or p.stem.replace("-", " ").replace("_", " ")}


def cmd_add_document(args) -> int:
    """add-document FILE [--title T]: review a document beside the paper (a response letter).

    It is rendered after the paper under its own banner, never counted, and every decision on
    it is written into the file itself, so the file the co-authors edit stays the record.
    """
    rv = Review(args.dir)
    doc = _document_entry(rv.paper, args.file, args.title)
    if isinstance(doc, str):
        print(doc, file=sys.stderr)
        return 1
    if doc["file"] == rv.rel(rv.main) or any(d["file"] == doc["file"] for d in rv.documents):
        print(f"{doc['file']} is already part of this review", file=sys.stderr)
        return 1
    cfg = dict(rv.cfg)
    cfg["documents"] = [*rv.documents, doc]
    write_json(rv.dir / "review.json", cfg)
    print(f"added {doc['file']} as \"{doc['title']}\"")
    return 0


def _add_applied(rv: Review, rel: str, recs: list[dict], text: str) -> list[str]:
    edits, groups = rv.edits(), rv.groups()
    taken = {e["id"] for e in edits} | {g["id"] for g in groups}
    new_ids = []
    for r in sorted(recs, key=lambda r: r["start"]):
        eid = rv.next_id("A", taken, 3)
        taken.add(eid)
        b, a = capture_context(text, r["start"], r["end"])
        edits.append({"id": eid, "group": eid, "kind": "applied", "file": rel, "old": r["old"], "new": r["new"],
                      "why": r.get("why", ""), "side": "new", "start": r["start"], "end": r["end"],
                      "before": b, "after": a, "words": None, "line": line_of(text, r["start"])})
        groups.append({"id": eid, "kind": "applied", "title": "", "why": r.get("why", ""), "file": rel})
        new_ids.append(eid)
    write_jsonl(rv.edits_path, edits)
    write_json(rv.groups_path, groups)
    return new_ids


def cmd_import_edits(args) -> int:
    rv = Review(args.dir)
    rel = rv.rel(args.file)
    if any(e["file"] == rel and e["kind"] == "applied" for e in rv.edits()):
        print(f"{rel} already has imported edits in this review; importing again would duplicate them", file=sys.stderr)
        return 1
    if args.base_file:
        with open(args.base_file, encoding="utf-8", newline="") as fh:
            base = fh.read()
    elif args.base:
        base = _git_show(rv, args.base, rel)
    else:
        print("give --base GITREV or --base-file PATH", file=sys.stderr)
        return 2
    pairs = json.loads(Path(args.edits).read_text(encoding="utf-8"))
    if args.skip_missing:
        # a pass that skipped an edit it could not place: replay it the same way
        text, kept = base, []
        for pair in pairs:
            old = pair["old"] if isinstance(pair, dict) else pair[0]
            new = pair.get("new", "") if isinstance(pair, dict) else pair[1]
            pos = live_positions(text, old, is_tex(rel))
            if len(pos) != 1:
                print(f"skipped ({len(pos)} live matches): {old[:70]!r}", file=sys.stderr)
                continue
            text = text[:pos[0]] + new + text[pos[0] + len(old):]
            kept.append(pair)
        pairs = kept
    try:
        final, recs = replay(base, pairs, is_tex(rel))
    except ValueError as e:
        print(f"replay failed: {e}", file=sys.stderr)
        return 1
    cur = rv.text(rel)
    if final != cur:
        sm = difflib.SequenceMatcher(None, final, cur, autojunk=False)
        i = next((op[1] for op in sm.get_opcodes() if op[0] != "equal"), 0)
        print(f"replaying the edits on the base does not reproduce {rel} (first difference near line {line_of(cur, i)})", file=sys.stderr)
        return 1
    ids = _add_applied(rv, rel, recs, cur)
    if not args.no_words:
        edits = rv.edits()
        compute_words(rv, edits, set(ids))
        write_jsonl(rv.edits_path, edits)
    print(f"imported {len(ids)} applied edits from {rel}")
    return 0


def _diff_records(base: str, cur: str, tex: bool = True) -> list[dict]:
    tok = re.compile(r"\s+|\w+|[^\w\s]")
    bt, ct = tok.findall(base), tok.findall(cur)
    sm = difflib.SequenceMatcher(None, bt, ct, autojunk=False)
    ops = sm.get_opcodes()
    merged: list[list] = []
    for k, op in enumerate(ops):
        if op[0] == "equal" and merged and merged[-1][0] != "equal" and "".join(bt[op[1]:op[2]]).strip() == "" and op[2] - op[1] <= 1:
            merged[-1] = ["replace", merged[-1][1], op[2], merged[-1][3], op[4]]
            continue
        # Two changes a word or two apart in one clause are one rewording ("not only how much"
        # -> "not just how many contested claims"): one decision, since reverting half of it
        # leaves text nobody wrote.
        if (op[0] == "equal" and merged and merged[-1][0] != "equal" and k + 1 < len(ops)
                and ops[k + 1][0] != "equal" and _one_clause(bt[op[1]:op[2]])):
            merged[-1] = ["replace", merged[-1][1], op[2], merged[-1][3], op[4]]
            continue
        if merged and op[0] != "equal" and merged[-1][0] != "equal":
            merged[-1] = ["replace", merged[-1][1], op[2], merged[-1][3], op[4]]
            continue
        merged.append(list(op))
    recs = []
    for tag, i1, i2, j1, j2 in merged:
        if tag == "equal":
            continue
        start = len("".join(ct[:j1]))
        old, new = "".join(bt[i1:i2]), "".join(ct[j1:j2])
        ls = cur.rfind("\n", 0, start) + 1
        if tex and (cur[ls:start].lstrip().startswith("%") or _UNESCAPED_PCT.search(cur[ls:start])):
            continue
        old, new, start = _on_line_boundaries(cur, old, new, start)
        recs.append({"old": old, "new": new, "start": start, "end": start + len(new), "why": ""})
    return recs


def _one_clause(tokens: list[str]) -> bool:
    """Whether the unchanged text between two changes is short enough to make them one rewording:
    at most two words, on one line, with no punctuation that ends a clause."""
    s = "".join(tokens)
    return sum(1 for x in tokens if re.match(r"\w", x)) <= 2 and "\n" not in s and not re.search(r"[.;:!?]", s)


def _on_line_boundaries(cur: str, old: str, new: str, start: int) -> tuple[str, str, int]:
    """Slide a pure insertion or deletion of whole lines so it starts at a line start.

    A word diff may place an added line one token early: `'' -> '}\\n\\usepackage{microtype'`
    inserted inside the line above it rather than `'\\usepackage{microtype}\\n'` at the start of a
    line. Rotating the text right while the character after it equals its first character leaves
    the file the same and moves the span to where a reader expects it."""
    text = new if not old else old
    if (old and new) or "\n" not in text:
        return old, new, start
    at, pos = start, start + len(new)               # pos: the character after the span, in cur
    for _ in range(len(text)):
        if at == 0 or cur[at - 1] == "\n":
            return (old, text, at) if new else (text, new, at)
        if pos >= len(cur) or cur[pos] != text[0]:
            break
        text = text[1:] + text[0]
        at += 1
        pos += 1
    return old, new, start                          # cannot reach a line start: leave it as found


def revision_files(rv: Review) -> list[str]:
    """The files a revision of this paper consists of: the main file, every file it pulls in, the
    documents beside it, and its bibliography."""
    return list(dict.fromkeys(render(rv)["files"] + bib_files(rv)))


def cmd_import_diff(args) -> int:
    rv = Review(args.dir)
    files = args.files or revision_files(rv)
    done = {e["file"] for e in rv.edits() if e["kind"] == "applied"}
    total = []
    for rel in files:
        rel = rv.rel(rel)
        if rel in done:
            print(f"skipped {rel}: it already has imported edits in this review", file=sys.stderr)
            continue
        base = _git_show(rv, args.base, rel)
        cur = rv.text(rel)
        if base == cur:
            continue
        # A change in the preamble never prints, but it is part of the revision (a new revision
        # colour, a %TC line) and reconcile needs it in the record. The page shows it as source.
        recs = _diff_records(base, cur, is_tex(rel))
        if recs:
            total += _add_applied(rv, rel, recs, cur)
    if total and not args.no_words:
        edits = rv.edits()
        compute_words(rv, edits, set(total))
        write_jsonl(rv.edits_path, edits)
    print(f"imported {len(total)} applied edits from git {args.base}")
    return 0


# What share of a round's proposals may reopen something the author already
# settled. A rate, not a count (Joseph, 2026-11-28): a pass over a whole paper
# proposes far more than a pass over one section, and may fairly revisit more.
# Counted over the WHOLE round, not one `propose` call, or the limit is dodged
# by proposing one reconsider at a time.
RECONSIDER_RATE = 0.08


def _replace_problem(rv: Review, groups: dict[str, dict], dec: dict, edits: list[dict], old_gid, new_gid: str) -> str | None:
    """Why `new_gid` may not replace `old_gid`, or None when it may.

    A replacement is how the agent revises its own proposal (after a comment, say). The one it
    replaces must be rejected first, and if it had been accepted the rejection must be written:
    the author agreed to the words they read, so accepted text is never rewritten in place.
    """
    g = groups.get(str(old_gid))
    if g is None:
        return f"{new_gid}: replaces {old_gid!r}, which is not a proposal in this review"
    if g.get("kind") != "proposed":
        return (f"{new_gid}: {old_gid} is a change already made, not a proposal; to redo it, propose "
                "over its span instead (accepting that proposal hides the change inside it)")
    if g.get("replaced_by"):
        return f"{new_gid}: {old_gid} was already replaced by {g['replaced_by']}; replace that one instead"
    if (dec.get(old_gid) or {}).get("choice") != "reject":
        return (f"{new_gid}: reject {old_gid} before replacing it "
                f"(decide {old_gid} reject --by agent --note \"replaced by {new_gid}: <why>\")")
    if any(e["side"] != "old" for e in edits if e["group"] == old_gid):
        return (f"{new_gid}: {old_gid} is rejected but still written into the paper; run apply first, so "
                "the paper goes back to what it said before the new wording is proposed")
    return None


def cmd_propose(args) -> int:
    rv = Review(args.dir)
    specs = json.loads(Path(args.json).read_text(encoding="utf-8"))
    edits, groups = rv.edits(), rv.groups()
    by_gid = {g["id"]: g for g in groups}
    dec = decisions(rv)
    prior = prior_verdicts(rv)
    texts, _ = _locate_all(rv, edits)
    taken = {e["id"] for e in edits} | {g["id"] for g in groups}
    added = []
    replaced: dict[str, str] = {}          # old proposal -> the one that replaces it
    for spec in specs:
        gid = spec.get("id") or rv.next_id("P", taken, 2)
        if not isinstance(gid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", gid):
            print(f"{gid!r}: an id is letters, digits, '_' and '-', starting with a letter or digit", file=sys.stderr)
            return 1
        if gid in taken:
            print(f"{gid}: id already used", file=sys.stderr)
            return 1
        taken.add(gid)
        old_gid = spec.get("replaces")
        if old_gid is not None:
            why_not = _replace_problem(rv, by_gid, dec, edits, old_gid, gid)
            if why_not is None and old_gid in replaced:
                why_not = f"{gid}: {old_gid} is already replaced by {replaced[old_gid]} in this file"
            if why_not:
                print(why_not, file=sys.stderr)
                return 1
            replaced[old_gid] = gid
        rows = []
        for k, es in enumerate(spec["edits"], 1):
            rel = rv.rel(es["file"])
            if rel not in texts:
                texts[rel] = rv.text(rel)
            text = texts[rel]
            tex = is_tex(rel)
            if "old" in es:
                pos = live_positions(text, es["old"], tex)
                if len(pos) != 1:
                    print(f"{gid}.{k}: {len(pos)} live matches for {es['old'][:70]!r}", file=sys.stderr)
                    return 1
                s, e, old, new = pos[0], pos[0] + len(es["old"]), es["old"], es.get("new", "")
            else:
                anchor = es.get("after") or es.get("before")
                pos = live_positions(text, anchor, tex)
                if len(pos) != 1:
                    print(f"{gid}.{k}: {len(pos)} live matches for anchor {anchor[:70]!r}", file=sys.stderr)
                    return 1
                s = e = pos[0] + (len(anchor) if "after" in es else 0)
                old, new = "", es["insert"]
            # What the author refused in an earlier round: text they kept (a cut or a rewording
            # turned down), or text they would not have added.
            was = prior.get(_span_key(rel, old)) if old else prior.get(_insert_key(rel, new))
            if was:
                if not spec.get("reconsider"):
                    what = "chose to keep this text" if old else "refused adding this text"
                    print(f"{gid}.{k}: the author already {what} "
                          f"({was['target']} in {was['round']!r}: {was['choice']}"
                          + (f" — {was['note']}" if was.get("note") else "")
                          + "). Leave it, or set \"reconsider\": true with a \"why\" saying what "
                          "changed since.", file=sys.stderr)
                    return 1
                if not str(spec.get("why", "")).strip():
                    print(f"{gid}: a reconsider needs a \"why\" — the author is being asked to "
                          "change their mind, so say what changed since.", file=sys.stderr)
                    return 1
                spec.setdefault("_reconsiders", was)
            for x in edits + rows:
                if x["file"] != rel or x.get("start") is None:
                    continue
                if x["group"] == old_gid:
                    continue     # the proposal this one replaces: it closes when this one lands
                if x["kind"] == "proposed" and _overlaps(s, e, x["start"], x["end"]):
                    hint = ""
                    if (dec.get(x["group"]) or {}).get("choice") == "reject":
                        hint = f"; to revise it, set \"replaces\": \"{x['group']}\""
                    print(f"{gid}.{k}: overlaps proposal {x['group']}{hint}", file=sys.stderr)
                    return 1
                inside = (s <= x["start"] and x["end"] <= e) if x["end"] > x["start"] else (s < x["start"] < e)
                if _overlaps(s, e, x["start"], x["end"]) and not inside:
                    print(f"{gid}.{k}: cuts through edit {x['id']}", file=sys.stderr)
                    return 1
            b, a = capture_context(text, s, e)
            rows.append({"id": f"{gid}.{k}", "group": gid, "kind": "proposed", "file": rel, "old": old, "new": new,
                         "why": es.get("why", ""), "side": "old", "start": s, "end": e, "before": b, "after": a,
                         "words": None, "line": line_of(text, s)})
        edits += rows
        row = {"id": gid, "kind": "proposed", "title": spec.get("title", ""), "why": spec.get("why", "")}
        # Free text (cut, move, rewrite, add, fix, typo, letter...). No default: a rewording
        # labelled "cut" because nobody said otherwise is a wrong label, not a missing one.
        if spec.get("category"):
            row["category"] = spec["category"]
        if old_gid is not None:
            row["replaces"] = old_gid
        if spec.get("_reconsiders"):
            # Shown in the viewer, so the author always sees they are being
            # asked to revisit something rather than meeting it fresh.
            row["reconsiders"] = spec["_reconsiders"]
        groups.append(row)
        added += [r["id"] for r in rows]
    # The rate, over every proposal this round holds — including the ones added
    # by earlier calls. Checked before anything is written, so a refusal leaves
    # the review exactly as it was. A replaced proposal no longer counts.
    props = [g for g in groups if g["kind"] == "proposed" and not g.get("replaced_by") and g["id"] not in replaced]
    again = [g for g in props if g.get("reconsiders")]
    allowed = int(len(props) * RECONSIDER_RATE)
    if len(again) > allowed:
        need = -(-len(again) // RECONSIDER_RATE) if RECONSIDER_RATE else 0
        print(f"{len(again)} of {len(props)} proposals reopen a settled decision "
              f"({len(again) / len(props):.0%}); the limit is {RECONSIDER_RATE:.0%} of what a round "
              f"proposes. This round allows {allowed}. Either keep the strongest "
              f"{allowed if allowed else 'none'}, or bring more genuinely new proposals — "
              f"{int(need)} proposals would carry {len(again)}.", file=sys.stderr)
        return 1
    # Close what was replaced: its edits leave the paper's decisions (they hold the old side,
    # which is what the file says anyway) and stay in the record, pointing at what replaced them.
    for old_gid, new_gid in replaced.items():
        by_gid[old_gid]["replaced_by"] = new_gid
        for e in edits:
            if e["group"] == old_gid:
                e["closed"] = new_gid
                e["start"] = e["end"] = None
    if not args.no_words:
        compute_words(rv, edits, set(added))
    write_jsonl(rv.edits_path, edits)
    write_json(rv.groups_path, groups)
    print(f"added {len(specs)} proposals ({len(added)} edits)"
          + (f"; replaced {', '.join(f'{o} with {n}' for o, n in replaced.items())}" if replaced else ""))
    return 0


def cmd_words(args) -> int:
    rv = Review(args.dir)
    edits = rv.edits()
    compute_words(rv, edits)
    write_jsonl(rv.edits_path, edits)
    made = [e.get("words") for e in edits if e["kind"] == "applied" and e["side"] == "new"]
    if any(w is None for w in made):
        print(f"word deltas for {len(edits)} edits (some could not be counted)")
    else:
        print(f"word deltas for {len(edits)} edits, made changes in the paper total {sum(made):+d}")
    return 0


def cmd_render(args) -> int:
    doc = render(Review(args.dir))
    print(json.dumps(doc, ensure_ascii=False))
    return 0


def cmd_status(args) -> int:
    st = status(Review(args.dir))
    if args.json:
        print(json.dumps(st, ensure_ascii=False))
        return 0
    c = st["counts"]
    line = f"{st['title']}: {st['words_now']} words now, {st['projected']} with every decision applied"
    print(line + (f" (limit {st['budget']})" if st["budget"] is not None else ""))
    print(f"  made changes: {c['applied']['total']} ({c['applied']['unreviewed']} unreviewed, {c['applied']['kept']} kept, {c['applied']['reverted']} reverted)")
    print(f"  proposals:    {c['proposed']['total']} ({c['proposed']['undecided']} undecided, {c['proposed']['accepted']} accepted, {c['proposed']['rejected']} rejected)")
    if st.get("threads"):
        n = st["threads"]
        print(f"  {n} open thread{'' if n == 1 else 's'} waiting on the agent")
    if st["stale"]:
        print(f"  stale: {', '.join(st['stale'])}")
    return 0


def cmd_decide(args) -> int:
    """decide TARGET [TARGET ...] CHOICE — one operation per group, appended under the lock."""
    rv = Review(args.dir)
    if len(args.targets) < 2:
        print("usage: decide TARGET [TARGET ...] CHOICE", file=sys.stderr)
        return 2
    *targets, choice = args.targets
    groups = {g["id"]: g for g in rv.groups()}
    edits = {e["id"]: e for e in rv.edits()}
    gids: list[str] = []
    for t in targets:
        gid = t if t in groups else (edits[t]["group"] if t in edits else None)
        if gid is None:
            print(f"no such edit or group: {t}", file=sys.stderr)
            return 1
        if groups[gid].get("replaced_by"):
            print(f"{gid} was replaced by {replacement_of(list(groups.values()), gid)}; decide on that one",
                  file=sys.stderr)
            return 1
        kind = groups[gid]["kind"]
        if choice != "clear" and choice not in CHOICES[kind]:
            print(f"{gid} is {kind}: choose one of {', '.join(CHOICES[kind])}, or clear", file=sys.stderr)
            return 1
        if gid not in gids:
            gids.append(gid)
    with locked(rv.dir, INBOX_LOCK):
        inbox = rv.inbox()
        n = max([int(op["id"].split("-")[1]) for op in inbox if re.fullmatch(r"op-\d+", str(op.get("id", "")))] + [0])
        stamp = now()
        for gid in gids:
            n += 1
            inbox.append({"id": f"op-{n:04d}", "at": stamp, "by": args.by, "op": "decide", "target": gid,
                          "args": {"choice": None if choice == "clear" else choice}, "note": args.note,
                          "status": "pending"})
        write_jsonl(rv.inbox_path, inbox)
    return 0


def cmd_apply(args) -> int:
    rv = Review(args.dir)
    try:
        rep = apply(rv, dry_run=args.dry_run, words=not args.no_words)
    except ApplyError as e:
        print(f"apply refused: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rep))
    else:
        verb = "would change" if args.dry_run else "changed"
        print(f"{verb} {len(rep['files'])} file(s): {', '.join(rep['files']) or '-'}")
        for k in ("reverted", "kept", "accepted", "rejected", "skipped"):
            if rep[k]:
                print(f"  {k}: {', '.join(rep[k])}")
    return 0


def cmd_verify(args) -> int:
    rv = Review(args.dir)
    edits = rv.edits()
    _, stale = _locate_all(rv, edits)
    print(f"{len(edits)} edits, {len(stale)} stale" + (f": {', '.join(stale)}" if stale else ""))
    return 1 if stale else 0


def cmd_amend(args) -> int:
    """amend EDIT --text "..." — the author's own wording, beside keep and revert.

    Not a third `side`. The engine is built on two texts and a side that picks
    one; a third would reach into apply, moot_of, capture, restore and the word
    counts. Instead the author's wording *becomes* the edit's new side. The
    decision stays one decision, revert still restores the paper's original,
    and every later check — reconcile included — keeps working unchanged.

    The agent's wording is kept in `new_was`, so an audit can still show what
    was proposed against what the author wrote. A second amendment does not
    overwrite it: the agent's original is the one worth keeping.
    """
    rv = Review(args.dir)
    ed = next((e for e in rv.edits() if e["id"] == args.edit), None)
    if ed is None:
        print(f"no such edit: {args.edit}", file=sys.stderr)
        return 1
    # A hidden edit's text is not in the paper. Refuse here so the operation
    # never enters the inbox, where it would sit in apply's way.
    if ed.get("inside"):
        print(f"{args.edit} is hidden inside accepted proposal {ed['inside']}; "
              "reject that proposal first, then amend it", file=sys.stderr)
        return 1
    if ed.get("closed"):
        print(f"{args.edit} belongs to {ed['group']}, which {ed['closed']} replaced; amend that one", file=sys.stderr)
        return 1
    # Checked here, when it is queued, because nothing later looks at the text
    # before `apply` writes it into the paper. The author's wording reached a
    # paper (and its git remote) once as "81% ... [34]." — copied from the
    # rendered page, so the bare % commented out the rest of the line.
    text = _fit_boundaries(ed["old"], args.text)
    problems = _amendment_problems(ed["old"], text, ed["file"])
    if problems:
        print(f"{args.edit}: not queued, because this wording would break the paper:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    with locked(rv.dir, INBOX_LOCK):
        inbox = rv.inbox()
        n = max([int(op["id"].split("-")[1]) for op in inbox if re.fullmatch(r"op-\d+", str(op.get("id", "")))] + [0])
        inbox.append({"id": f"op-{n + 1:04d}", "at": now(), "by": args.by, "op": "amend",
                      "target": args.edit, "args": {"text": text}, "note": args.note,
                      "status": "pending"})
        write_jsonl(rv.inbox_path, inbox)
    return 0


def _next_op_id(inbox: list[dict]) -> str:
    n = max([int(op["id"].split("-")[1]) for op in inbox if re.fullmatch(r"op-\d+", str(op.get("id", "")))] + [0])
    return f"op-{n + 1:04d}"


def cmd_comment(args) -> int:
    """comment GROUP --text "..." — ask the agent to revise a proposal, or to redo a made change.

    A thread, not a decision: it changes no text, so `apply` leaves it alone
    and it stays open until a reply resolves it. That is the whole point —
    the author says what is wrong with a proposal and the agent answers.
    """
    rv = Review(args.dir)
    groups = rv.groups()
    if args.group not in {g["id"] for g in groups}:
        print(f"no such group: {args.group}", file=sys.stderr)
        return 1
    if replacement_of(groups, args.group) != args.group:
        print(f"{args.group} was replaced by {replacement_of(groups, args.group)}; comment on that one", file=sys.stderr)
        return 1
    if not args.text.strip():
        print("a comment needs text", file=sys.stderr)
        return 1
    with locked(rv.dir, INBOX_LOCK):
        inbox = rv.inbox()
        inbox.append({"id": _next_op_id(inbox), "at": now(), "by": args.by, "op": "comment",
                      "target": args.group, "args": {"text": args.text}, "note": None,
                      "status": "pending"})
        write_jsonl(rv.inbox_path, inbox)
    return 0


def cmd_reply(args) -> int:
    """reply THREAD --text "..." [--resolve] — the agent answering the author.

    Resolving is deliberate and separate: an answer does not always settle the
    question, and a thread the author is still arguing with should stay open.
    """
    rv = Review(args.dir)
    with locked(rv.dir, INBOX_LOCK):
        inbox = rv.inbox()
        root = next((o for o in inbox if o.get("id") == args.thread and o.get("op") == "comment"), None)
        if root is None:
            print(f"no such thread: {args.thread}", file=sys.stderr)
            return 1
        inbox.append({"id": _next_op_id(inbox), "at": now(), "by": args.by, "op": "reply",
                      "target": args.thread, "args": {"text": args.text}, "note": None,
                      "status": "applied"})
        if args.resolve:
            root["status"] = "resolved"
            root["resolved_at"] = now()
        write_jsonl(rv.inbox_path, inbox)
    return 0


def open_threads(inbox: list[dict]) -> list[dict]:
    """Comment threads still waiting on the agent, oldest first."""
    return [o for o in inbox if o.get("op") == "comment" and o.get("status") not in ("resolved",)]


def cmd_threads(args) -> int:
    """What the author has asked for, with every reply under it."""
    rv = Review(args.dir)
    inbox = rv.inbox()
    groups = {g["id"]: g for g in rv.groups()}
    roots = [o for o in inbox if o.get("op") == "comment"] if args.all else open_threads(inbox)
    if not roots:
        print("no open threads")
        return 0
    for root in roots:
        target = str(root.get("target"))
        now_on = replacement_of(list(groups.values()), target)
        g = groups.get(now_on, {})
        head = f"{root['id']}  {target}" + (f" -> {now_on} (replaced)" if now_on != target else "")
        if g.get("kind"):
            head += f"  ({g['kind']}"
            if g.get("title"):
                head += f": {g['title']}"
            head += ")"
        if root.get("status") == "resolved":
            head += "  [resolved]"
        print(head)
        print(f"  {root.get('by', '?')}: {(root.get('args') or {}).get('text', '')}")
        for r in inbox:
            if r.get("op") == "reply" and r.get("target") == root["id"]:
                print(f"    {r.get('by', '?')}: {(r.get('args') or {}).get('text', '')}")
    return 0


def _amendments(ops: list[dict]) -> dict[str, str]:
    """The latest amendment per edit among the operations this apply read."""
    out: dict[str, str] = {}
    for op in ops:
        if op.get("op") == "amend" and op.get("status") == "pending":
            text = (op.get("args") or {}).get("text")
            if isinstance(text, str):
                out[str(op.get("target"))] = text
    return out


def review_chain(rv: Review) -> list[Review]:
    """This review, then the one before it, and so on. Cycles are ignored."""
    chain, seen, cur = [], set(), rv
    while cur is not None and str(cur.dir) not in seen:
        chain.append(cur)
        seen.add(str(cur.dir))
        nxt = cur.previous
        cur = Review(nxt) if nxt and (nxt / "review.json").exists() else None
    return chain


def _insert_key(file: str, new: str) -> str:
    """What identifies an addition across rounds: its file and the text it adds, whitespace
    flattened. Kept apart from _span_key, which names text that was already there."""
    return f"{file}\u0000+{' '.join((new or '').split())}"


def _span_key(file: str, old: str) -> str:
    """What identifies a span across rounds: its file and its text, whitespace
    flattened so a re-wrapped paragraph still matches."""
    return f"{file}\u0000{' '.join((old or '').split())}"


def prior_verdicts(rv: Review) -> dict[str, dict]:
    """What the author refused in an EARLIER round, keyed by span.

    A reverted change and a rejected proposal both mean the same thing: the
    text in `old` is what they chose to keep. That is what a later pass must
    not quietly propose away again. When `old` is empty the change was an
    addition, and what they refused is the text in `new`: keyed by that, so
    the same sentence is not simply offered again.

    A proposal that was replaced is not a verdict: its rejection was a step in
    revising it, and the one that replaced it carries the author's answer.
    """
    out: dict[str, dict] = {}
    for r in review_chain(rv)[1:]:
        dec = decisions(r)
        groups = {g["id"]: g for g in r.groups()}
        for e in r.edits():
            d = dec.get(e["group"]) or {}
            if d.get("choice") not in ("revert", "reject"):
                continue
            if groups.get(e["group"], {}).get("replaced_by") or e.get("closed"):
                continue
            if (e.get("old") or "").strip():
                key = _span_key(e["file"], e["old"])
            elif (e.get("new") or "").strip():
                key = _insert_key(e["file"], e["new"])
            else:
                continue
            out.setdefault(key, {
                "round": r.title,
                "review": str(r.dir),
                "target": e["group"],
                "choice": d["choice"],
                "note": d.get("note"),
                "title": groups.get(e["group"], {}).get("title", ""),
            })
    return out


def cmd_note(args) -> int:
    """note GROUP --text "..." — why the author decided what they decided.

    Attached after the fact rather than asked for up front: saying why must
    never stand between the author and the next decision. 211 decisions in one
    evening only happens if deciding stays one keystroke.
    """
    rv = Review(args.dir)
    if args.group not in {g["id"] for g in rv.groups()}:
        print(f"no such group: {args.group}", file=sys.stderr)
        return 1
    with locked(rv.dir, INBOX_LOCK):
        inbox = rv.inbox()
        inbox.append({"id": _next_op_id(inbox), "at": now(), "by": args.by, "op": "note",
                      "target": args.group, "args": {}, "note": args.text, "status": "applied"})
        write_jsonl(rv.inbox_path, inbox)
    return 0


def history_rows(rv: Review) -> list[dict]:
    """Every decision the author made, in the order they made it.

    One row per `decide` operation, not per group: the point is the record of
    what they did, including a mind changed later. The note is whatever was
    current for that group at the end, since a note is attached afterwards.
    """
    inbox = rv.inbox()
    notes: dict[str, str] = {}
    for op in inbox:
        if op.get("op") == "note" and op.get("note"):
            notes[str(op.get("target"))] = op["note"]
        elif op.get("op") == "decide" and op.get("note"):
            notes[str(op.get("target"))] = op["note"]
    groups = {g["id"]: g for g in rv.groups()}
    by_group: dict[str, list[dict]] = {}
    for e in rv.edits():
        by_group.setdefault(e["group"], []).append(e)

    rows = []
    for op in inbox:
        if op.get("op") != "decide":
            continue
        gid = str(op.get("target"))
        g = groups.get(gid, {})
        eds = by_group.get(gid, [])
        rows.append({
            "at": op.get("at"),
            "op": op.get("id"),
            "target": gid,
            "kind": g.get("kind"),
            "title": g.get("title") or "",
            "why": g.get("why") or (eds[0].get("why") if eds else "") or "",
            "choice": (op.get("args") or {}).get("choice"),
            "note": notes.get(gid),
            "file": eds[0]["file"] if eds else None,
            "old": eds[0]["old"] if len(eds) == 1 else None,
            "new": eds[0]["new"] if len(eds) == 1 else None,
            "edits": len(eds),
            "replaced_by": g.get("replaced_by"),
        })
    return rows


def cmd_history(args) -> int:
    """The author's judgements, read back.

    `--only revert,reject` is the view a later pass wants: where the author
    overruled the agent, and why. Proposing the same cut again after it was
    turned down is the thing this exists to prevent.
    """
    rv = Review(args.dir)
    chain = review_chain(rv) if getattr(args, "chain", False) else [rv]
    rows = []
    for r in reversed(chain):            # oldest round first: the story in order
        for row in history_rows(r):
            row["round"] = r.title
            rows.append(row)
    if args.only:
        want = {c.strip() for c in args.only.split(",") if c.strip()}
        rows = [r for r in rows if r["choice"] in want]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    if not rows:
        print("no decisions recorded yet")
        return 0
    # The raw choice first, because it is what the UI's buttons say and what
    # anyone greps this file for; the gloss is for reading.
    GLOSS = {"keep": "kept the change", "revert": "put the original back",
             "accept": "accepted the proposal", "reject": "turned it down"}
    for r in rows:
        choice = r["choice"] or "?"
        head = f"{(r['at'] or '')[:16]}  {r['target']:<8} {choice:<7} {GLOSS.get(choice, '')}".rstrip()
        if len(chain) > 1 and r.get("round"):
            head += f"   [{r['round']}]"
        if r["title"]:
            head += f"  — {r['title']}"
        if r.get("replaced_by"):
            head += f"  (replaced by {r['replaced_by']})"
        print(head)
        if r["old"] is not None and r["new"] is not None:
            print(f"    {r['old']!r}")
            print(f"    → {r['new']!r}")
        elif r["edits"] > 1:
            print(f"    ({r['edits']} edits)")
        if r["note"]:
            print(f"    why: {r['note']}")
    kept = sum(1 for r in rows if r["choice"] in ("keep", "accept"))
    against = sum(1 for r in rows if r["choice"] in ("revert", "reject"))
    with_why = sum(1 for r in rows if r["note"])
    print(f"\n{len(rows)} decision(s): {kept} for, {against} against; {with_why} say why")
    return 0


def cmd_reconcile(args) -> int:
    """Check the records still account for exactly what git says changed.

    `import-edits` proves the edit list against a revision at import time, and
    nothing re-checks after that, so the records can drift: the folder is
    rebuilt from sources, text arrives from a shared editor, a file is fixed by
    hand. A report built on them afterwards describes what was true at import,
    not what happened.

    The check: take each file as it stands, reverse-apply every applied edit
    (new -> old, highest offset first so earlier offsets stay valid), and
    compare byte-for-byte with the file at --base. Passing means the records
    are a complete account of the difference, so anything derived from them can
    be trusted. Failing means git holds a change they do not explain.
    """
    rv = Review(args.dir)
    all_edits = rv.edits()

    # An applied proposal puts text in the paper that is at no offset of
    # --base, so unwinding the cuts cannot land on it. Say that plainly rather
    # than print a diff the reader has to interpret.
    live = sorted(e["id"] for e in all_edits if e.get("kind") == "proposed" and e.get("side") == "new")
    if live:
        print(f"{len(live)} proposal edit(s) applied: {', '.join(live[:6])}" + ("…" if len(live) > 6 else ""))
        print("reconcile checks the made changes against --base, and an accepted proposal adds text "
              "that revision never had. Reject them, or reconcile against a commit containing them.",
              file=sys.stderr)
        return 1

    by_file: dict[str, list[dict]] = {}
    unlocated = []
    for e in all_edits:
        if e.get("kind") != "applied" or e.get("side") != "new":
            continue   # proposals handled above; a reverted change already holds the base text
        if e.get("start") is None:
            unlocated.append(e["id"])   # hidden inside something: not in the file to check
            continue
        by_file.setdefault(e["file"], []).append(e)

    ok, bad = 0, []
    for fname, edits in sorted(by_file.items()):
        text = rv.text(fname)   # newline="": \r\n stays as git stores it
        misplaced = []
        for e in sorted(edits, key=lambda x: x["start"], reverse=True):
            s, t = e["start"], e["end"]
            if text[s:t] != e["new"]:
                misplaced.append(e["id"])
                continue
            text = text[:s] + e["old"] + text[t:]
        before = _git_show(rv, args.base, fname)
        if text == before and not misplaced:
            ok += 1
            continue
        n = min(len(text), len(before))
        at = next((k for k in range(n) if text[k] != before[k]), n)
        bad.append((fname, misplaced, at, text[max(0, at - 50):at + 50], before[max(0, at - 50):at + 50]))

    # A file git changed with no made change recorded for it has nothing to reverse-apply, so the
    # loop above never looks at it. Compare every other file of the revision with the base as it
    # stands: a change there is one the records do not account for.
    unrecorded = []
    for fname in revision_files(rv):
        fname = rv.rel(fname)
        if fname in by_file:
            continue
        try:
            before = _git_show(rv, args.base, fname)
        except SystemExit:
            unrecorded.append((fname, f"not in {args.base}"))
            continue
        try:
            now_text = rv.text(fname)
        except FileNotFoundError:
            unrecorded.append((fname, "deleted since"))
            continue
        if now_text == before:
            ok += 1
        else:
            unrecorded.append((fname, f"line {line_of(now_text, next((k for k in range(min(len(now_text), len(before))) if now_text[k] != before[k]), min(len(now_text), len(before))))}"))

    for fname, where in unrecorded:
        print(f"!! {fname}: changed since {args.base} ({where}), and no made change in the review accounts for it")
    for fname, misplaced, at, got, want in bad:
        print(f"!! {fname}: does not reproduce {args.base}")
        if misplaced:
            print(f"     edits whose text is not where they say it is: {', '.join(misplaced)}")
        print(f"     first difference at char {at}")
        print(f"       rebuilt:  {got!r}")
        print(f"       {args.base}:  {want!r}")
    if unlocated:
        print(f"!! {len(unlocated)} applied edit(s) have no position and could not be checked: "
              f"{', '.join(sorted(unlocated))}")
    print(f"{ok} file(s) reproduce {args.base} exactly, {len(bad) + len(unrecorded)} do not")
    if bad or unlocated or unrecorded:
        print(
            "The records do not fully account for the change, so an audit, a count or a "
            "report derived from them would be misleading. Re-import against the right base.",
            file=sys.stderr,
        )
    return 1 if (bad or unlocated or unrecorded) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="revise.py", description="Review a revision of a paper, change by change, in the context of the whole paper.")
    ap.add_argument("-d", "--dir", required=True, help="the review folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--paper", required=True)
    p.add_argument("--main", default="main.tex")
    p.add_argument("--budget", type=int)
    p.add_argument("--title")
    p.add_argument("--previous", default=None, help="the review folder of the round before this one")
    p.add_argument("--document", action="append", metavar="FILE",
                   help="a document reviewed beside the paper (a response letter), relative to the paper folder; repeatable")
    p.add_argument("--document-title", action="append", metavar="TITLE", help="its title, in the same order as --document")
    p = sub.add_parser("add-document", help="review a document beside the paper (a response letter)")
    p.add_argument("file", help="relative to the paper folder")
    p.add_argument("--title")
    p = sub.add_parser("import-edits")
    p.add_argument("--file", required=True)
    p.add_argument("--edits", required=True)
    p.add_argument("--base")
    p.add_argument("--base-file")
    p.add_argument("--skip-missing", action="store_true", help="skip an edit with no single live match, as the pass did")
    p.add_argument("--no-words", action="store_true")
    p = sub.add_parser("import-diff")
    p.add_argument("--base", required=True)
    p.add_argument("--files", nargs="*")
    p.add_argument("--no-words", action="store_true")
    p = sub.add_parser("propose")
    p.add_argument("--json", required=True)
    p.add_argument("--no-words", action="store_true")
    sub.add_parser("words")
    p = sub.add_parser("render")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("decide")
    p.add_argument("targets", nargs="+", metavar="TARGET ... CHOICE")
    p.add_argument("--note")
    p.add_argument("--by", default="user")
    p = sub.add_parser("apply")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-words", action="store_true")
    p.add_argument("--json", action="store_true")
    sub.add_parser("verify")
    p = sub.add_parser("note", help="why the author decided what they decided")
    p.add_argument("group"); p.add_argument("--text", required=True); p.add_argument("--by", default="user")
    p = sub.add_parser("history", help="the author's judgements, in the order they made them")
    p.add_argument("--only", default=None, help="choices to show, e.g. revert,reject")
    p.add_argument("--chain", action="store_true", help="include earlier rounds")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("comment", help="ask the agent to revise a proposal or redo a made change")
    p.add_argument("group"); p.add_argument("--text", required=True); p.add_argument("--by", default="user")
    p = sub.add_parser("reply", help="answer a comment thread")
    p.add_argument("thread"); p.add_argument("--text", required=True)
    p.add_argument("--resolve", action="store_true", help="close the thread as answered")
    p.add_argument("--by", default="agent")
    p = sub.add_parser("threads", help="open comment threads, with their replies")
    p.add_argument("--all", action="store_true", help="include resolved threads")
    p = sub.add_parser("amend", help="replace an edit's new wording with the author's own")
    p.add_argument("edit", help="the edit id to reword")
    p.add_argument("--text", required=True, help="the author's wording for this span")
    p.add_argument("--by", default="user")
    p.add_argument("--note", default=None)
    p = sub.add_parser("reconcile", help="check the records still account for what git says changed")
    p.add_argument("--base", required=True, help="the revision the applied edits were made against")
    args = ap.parse_args(argv)
    try:
        return _COMMANDS[args.cmd](args)
    except SystemExit as e:   # our own refusals carry a message: report it and fail
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 1
        raise


_COMMANDS = {
    "init": cmd_init, "add-document": cmd_add_document, "import-edits": cmd_import_edits, "import-diff": cmd_import_diff, "propose": cmd_propose,
    "words": cmd_words, "render": cmd_render, "status": cmd_status, "decide": cmd_decide, "apply": cmd_apply,
    "verify": cmd_verify, "reconcile": cmd_reconcile, "amend": cmd_amend,
    "comment": cmd_comment, "reply": cmd_reply, "threads": cmd_threads,
    "note": cmd_note, "history": cmd_history,
}


if __name__ == "__main__":
    sys.exit(main())
