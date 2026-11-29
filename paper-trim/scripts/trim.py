#!/usr/bin/env python3
"""paper-trim — review a paper's cuts in the context of the whole paper.

A review folder holds a set of edits to a LaTeX paper and the author's decisions on them. An
edit is two texts at one anchor, `old` and `new`, and `side` says which of the two is in the file
right now. An edit already made to the paper (a trim pass) is `applied` and starts on `new`: the
author keeps it or reverts it. A suggested cut is `proposed` and starts on `old`: the author
accepts or rejects it. A decision only ever chooses a side, so every decision can be undone,
including after it has been written into the paper.

The browser never writes a file. It appends one operation per gesture to `inbox.jsonl`, and
`apply` is the only thing that touches the .tex files, edits.jsonl and groups.json. Everything
the page shows that is computed — the rendered paper, word deltas, the projected count — comes
from this script, so a number is never derived twice.

    trim.py -d REVIEW init --paper DIR [--main main.tex] [--budget N] [--title T]
    trim.py -d REVIEW import-edits --file F --edits EDITS.json (--base GITREV | --base-file PATH)
    trim.py -d REVIEW import-diff --base GITREV [--files F ...]
    trim.py -d REVIEW propose --json PROPOSALS.json
    trim.py -d REVIEW words                    recompute every edit's word delta with texcount
    trim.py -d REVIEW render [--json]          the whole paper as a token stream, with edit marks
    trim.py -d REVIEW status [--json]          counts, decisions, the projected word count
    trim.py -d REVIEW decide TARGET CHOICE [--note TEXT]
    trim.py -d REVIEW apply [--dry-run]        write the pending decisions into the paper
    trim.py -d REVIEW verify                   re-anchor every edit and report the stale ones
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


def _amendment_problems(old: str, new: str) -> list[str]:
    """What in an author's wording would break the paper once written. Empty = fine.

    The text box holds raw LaTeX, but what is easiest to copy is the rendered
    page, so the failures are the ones rendering hides.
    """
    out = []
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


def live_positions(text: str, needle: str) -> list[int]:
    """Every position of `needle` that starts on the live part of a line, outside a comment."""
    out, i = [], 0
    if not needle:
        return out
    while True:
        i = text.find(needle, i)
        if i < 0:
            return out
        ls = text.rfind("\n", 0, i) + 1
        head = text[ls:i]
        if not head.lstrip().startswith("%") and not _UNESCAPED_PCT.search(head):
            out.append(i)
        i += 1


def _overlaps(a0: int, a1: int, b0: int, b1: int) -> bool:
    """Do spans [a0,a1) and [b0,b1) overlap? An empty span overlaps only what strictly surrounds it."""
    if a0 == a1:
        return b0 < a0 < b1
    if b0 == b1:
        return a0 < b0 < a1
    return a0 < b1 and b0 < a1


def replay(base: str, pairs: list) -> tuple[str, list[dict]]:
    """Apply (old, new[, why]) pairs to `base` in order, as a trim pass did, and record where each
    edit's `new` text sits in the final text. An edit made inside an earlier edit's new text is
    composed into it; one that swallows earlier edits is merged with them."""
    text, recs = base, []
    for pair in pairs:
        if isinstance(pair, dict):
            old, new, why = pair["old"], pair.get("new", ""), pair.get("why", "")
        else:
            old, new = pair[0], pair[1]
            why = pair[2] if len(pair) > 2 else ""
        pos = live_positions(text, old)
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
    if ed.get("inside"):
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
        """A paper file an edit may touch: a .tex file inside the paper folder, symlinks resolved."""
        p = (self.paper / rel).resolve()
        if p.suffix != ".tex" or (p != self.paper and self.paper not in p.parents):
            raise SystemExit(f"{rel}: not a .tex file inside the paper folder {self.paper}")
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
    tmp = Path(tempfile.mkdtemp(prefix="paper-trim-wc-"))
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


def compute_words(rv: Review, edits: list[dict], only: set[str] | None = None) -> None:
    todo = [e for e in edits if only is None or e["id"] in only]
    if not todo:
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
        if e.get("inside"):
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


def status(rv: Review, words_now: int | None = None) -> dict:
    edits, groups = rv.edits(), rv.groups()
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
        threads_by_group.setdefault(str(root.get("target")), []).append({
            "id": root["id"],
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
        mine = [e for e in edits if e["group"] == gid]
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
    todo = [e for e in edits if e["side"] != want.get(e["group"], e["side"]) and not e.get("inside")]
    bad = [e["id"] for e in todo if e["id"] in stale]
    if bad:
        raise ApplyError("these edits no longer match the paper (re-anchor or drop them first): " + ", ".join(bad))
    report = {"reverted": [], "kept": [], "accepted": [], "rejected": [], "skipped": [], "files": []}
    # Rejecting a proposal brings back the edits it had hidden, and their own decisions may still be
    # waiting, so go round until nothing moves.
    for _ in range(4):
        todo = [e for e in edits if e["side"] != want.get(e["group"], e["side"]) and not e.get("inside") and e.get("start") is not None]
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
    "textsf": None, "mbox": None, "text": None, "textrm": None, "fbox": None, "makebox": None,
    "cpt": "cpt", "relup": "rel-up", "reldn": "rel-dn",
    "edgeup": "edge-up", "edgedn": "edge-dn", "edgeneu": "edge-neu",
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
_SENT_RE = re.compile("\x00([SE])([^\x01]*)\x01")
_PARBREAK = re.compile(r"\n[ \t]*\n\s*")


def _math_display(raw: str) -> str:
    s = _SENT_RE.sub("", raw)
    s = re.sub(r"\\(?:text|mathrm|textbf|boldsymbol|mathbf|mathit|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\([A-Za-z]+)", lambda m: SYMBOLS.get(m.group(1), m.group(1)), s)
    s = s.replace("{", "").replace("}", "").replace("\\,", " ").replace("\\;", " ").replace("\\!", "")
    s = s.replace("~", " ").replace("&", " ").replace("\\\\", " ")
    return re.sub(r"\s+", " ", s).strip().replace("-", "−") if re.fullmatch(r"[−\-\d.\s]+", s.strip() or "x") else re.sub(r"\s+", " ", s).strip()


class Ctx:
    def __init__(self, rv: Review | None = None):
        self.rv = rv
        self.labels: dict[str, str] = {}
        self.cites: dict[str, str] = {}
        self.macros: dict[str, str] = {}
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

    def _read_aux(self) -> None:
        aux = self.rv.paper / (Path(self.rv.main).stem + ".aux")
        if not aux.exists():
            return
        t = aux.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\\newlabel\{([^}]*)\}\{\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", t):
            self.labels.setdefault(m.group(1), re.sub(r"\\[A-Za-z]+\s*", "", m.group(2)).replace("{", "").replace("}", ""))
        for m in re.finditer(r"\\bibcite\{([^}]*)\}\{\{([^{}]*)\}", t):
            self.cites[m.group(1)] = m.group(2)

    def _read_macros(self) -> None:
        try:
            main = self.rv.text(self.rv.main)
        except FileNotFoundError:
            return
        live = "\n".join(l for l in main.splitlines() if not l.lstrip().startswith("%"))
        for m in re.finditer(r"\\(?:re)?newcommand\{?\\([A-Za-z]+)\}?\s*\{", live):
            if live[m.end() - 1] != "{":
                continue
            body, _ = _read_balanced(live, m.end() - 1)
            if body is not None and "#" not in body:
                self.macros[m.group(1)] = body
        for m in re.finditer(r"^%TC:macro\s+\\([A-Za-z]+)\s+\[ignore\]", main, re.M):
            self.notes.add(m.group(1))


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

    # -- output -------------------------------------------------------------------------------
    def _line(self) -> int:
        return self.src.count("\n", 0, self.i) + 1

    def _flush(self) -> None:
        if self.buf:
            v = "".join(self.buf)
            last = self.out[-1] if self.out else None
            if (last and last["k"] == "r" and tuple(last["s"]) == self.buf_styles
                    and last.get("file") == self.file and last.get("zone") == self.ctx.zone):
                last["v"] += v
            else:
                self.out.append({"k": "r", "v": v, "s": list(self.buf_styles), "ln": self._line(),
                                 "file": self.file, "zone": self.ctx.zone})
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

    def _group_styled(self, style: str | None) -> None:
        j = self.i
        while j < self.n and self.src[j] in " \t\n":
            j += 1
        if j < self.n and self.src[j] == "{":
            self.i = j + 1
            if style:
                self.styles.append(style)
            self._run(until_brace=True)
            if style:
                self.styles.pop()

    # -- main loop ------------------------------------------------------------------------------
    def parse(self) -> list[dict]:
        self._run(until_brace=False)
        self._flush()
        return self.out

    def _run(self, until_brace: bool) -> None:
        while self.i < self.n:
            src = self.src   # re-read: a conditional splices the source it keeps
            c = src[self.i]
            if c == "\x00":
                j = src.index(SENT_END, self.i)
                self._emit({"k": "mark", "e": src[self.i + 1].lower(), "id": src[self.i + 2:j]})
                self.i = j + 1
            elif c == "%":
                nl = src.find("\n", self.i)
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

        if name in ctx.macros:
            self._skip_empty_group()
            sub = self._sub(ctx.macros[name], self.styles)
            self._flush()
            self.out.extend(t for t in sub)
            return
        if name in SECTION_CMDS:
            self._heading(SECTION_CMDS[name], star == "*")
            return
        if name in ("rev",) or re.fullmatch(r"rev(one|two|three|four|five|six)", name):
            self._group_styled(f"rev:{name}")
            return
        if name in ctx.notes:
            self._group_styled(f"note:{name}")
            return
        if name in STYLE_CMDS:
            if name in ("textsf", "mbox", "text", "textrm", "fbox", "makebox"):
                self._opt()
            self._group_styled(STYLE_CMDS[name])
            return
        if name == "triple":
            a = self._arg()
            b = self._arg()
            c = self._arg()
            self._flush()
            self.out.extend(self._sub(a or "", self.styles + ["cpt"]))
            self.out.extend(self._sub(b or "", self.styles))
            self.out.extend(self._sub(c or "", self.styles + ["cpt"]))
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
    keep.fragment = True
    out = []
    for t in Parser(src, keep).parse():
        if t["k"] in ("mark", "banner"):
            continue
        if t["k"] == "h":
            t["num"] = ""
        out.append(t)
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
    # An amendment waits in the inbox until `apply`, but the author has to see
    # it the moment they save it: drawn from `new` alone, "Use this" looked like
    # it did nothing, and the same wording was saved four times over.
    queued = _amendments(rv.inbox())
    out_edits = {}
    for e in edits:
        t = texts.get(e["file"], "")
        q = queued.get(e["id"])
        if q is not None:
            e = {**e, "new": q, "new_was": e["new"] if e.get("new_was") is None else e["new_was"]}
        out_edits[e["id"]] = {
            "id": e["id"], "group": e["group"], "kind": e["kind"], "file": e["file"], "side": e["side"],
            "why": e.get("why", ""), "words": e.get("words"), "counted": e.get("counted", True), "inside": e.get("inside"),
            "line": line_of(t, e["start"]) if e.get("start") is not None else e.get("line"),
            "stale": e["id"] in stale,
            "old_runs": parse_fragment(e["old"], ctx), "new_runs": parse_fragment(e["new"], ctx),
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
            "tokens": tokens, "edits": out_edits, "groups": groups}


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
    write_json(d / "review.json", cfg)
    for name in ("edits.jsonl", "inbox.jsonl"):
        (d / name).touch()
    if not (d / "groups.json").exists():
        write_json(d / "groups.json", [])
    print(f"review folder ready: {d}")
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
        # a trim pass that skipped an edit it could not place: replay it the same way
        text, kept = base, []
        for pair in pairs:
            old = pair["old"] if isinstance(pair, dict) else pair[0]
            new = pair.get("new", "") if isinstance(pair, dict) else pair[1]
            pos = live_positions(text, old)
            if len(pos) != 1:
                print(f"skipped ({len(pos)} live matches): {old[:70]!r}", file=sys.stderr)
                continue
            text = text[:pos[0]] + new + text[pos[0] + len(old):]
            kept.append(pair)
        pairs = kept
    try:
        final, recs = replay(base, pairs)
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


def _diff_records(base: str, cur: str) -> list[dict]:
    tok = re.compile(r"\s+|\w+|[^\w\s]")
    bt, ct = tok.findall(base), tok.findall(cur)
    sm = difflib.SequenceMatcher(None, bt, ct, autojunk=False)
    ops = sm.get_opcodes()
    merged: list[list] = []
    for op in ops:
        if op[0] == "equal" and merged and merged[-1][0] != "equal" and "".join(bt[op[1]:op[2]]).strip() == "" and op[2] - op[1] <= 1:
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
        if cur[ls:start].lstrip().startswith("%") or _UNESCAPED_PCT.search(cur[ls:start]):
            continue
        recs.append({"old": old, "new": new, "start": start, "end": start + len(new), "why": ""})
    return recs


def cmd_import_diff(args) -> int:
    rv = Review(args.dir)
    files = args.files or render(rv)["files"]   # the main file and every file it pulls in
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
        recs = _diff_records(base, cur)
        if rel == rv.main:   # a change in the preamble never prints, so it is not a cut to review
            start, end = document_span(cur)
            recs = [r for r in recs if start <= r["start"] and r["end"] <= end]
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


def cmd_propose(args) -> int:
    rv = Review(args.dir)
    specs = json.loads(Path(args.json).read_text(encoding="utf-8"))
    edits, groups = rv.edits(), rv.groups()
    prior = prior_verdicts(rv)
    texts, _ = _locate_all(rv, edits)
    taken = {e["id"] for e in edits} | {g["id"] for g in groups}
    added = []
    for spec in specs:
        gid = spec.get("id") or rv.next_id("P", taken, 2)
        if not isinstance(gid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", gid):
            print(f"{gid!r}: an id is letters, digits, '_' and '-', starting with a letter or digit", file=sys.stderr)
            return 1
        if gid in taken:
            print(f"{gid}: id already used", file=sys.stderr)
            return 1
        taken.add(gid)
        rows = []
        for k, es in enumerate(spec["edits"], 1):
            rel = rv.rel(es["file"])
            if rel not in texts:
                texts[rel] = rv.text(rel)
            text = texts[rel]
            if "old" in es:
                pos = live_positions(text, es["old"])
                if len(pos) != 1:
                    print(f"{gid}.{k}: {len(pos)} live matches for {es['old'][:70]!r}", file=sys.stderr)
                    return 1
                s, e, old, new = pos[0], pos[0] + len(es["old"]), es["old"], es.get("new", "")
            else:
                anchor = es.get("after") or es.get("before")
                pos = live_positions(text, anchor)
                if len(pos) != 1:
                    print(f"{gid}.{k}: {len(pos)} live matches for anchor {anchor[:70]!r}", file=sys.stderr)
                    return 1
                s = e = pos[0] + (len(anchor) if "after" in es else 0)
                old, new = "", es["insert"]
            was = prior.get(_span_key(rel, old)) if old else None
            if was:
                if not spec.get("reconsider"):
                    print(f"{gid}.{k}: the author already chose to keep this text "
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
                if x["kind"] == "proposed" and _overlaps(s, e, x["start"], x["end"]):
                    print(f"{gid}.{k}: overlaps proposal {x['group']}", file=sys.stderr)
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
        row = {"id": gid, "kind": "proposed", "title": spec.get("title", ""), "why": spec.get("why", ""),
               "category": spec.get("category", "cut")}
        if spec.get("_reconsiders"):
            # Shown in the viewer, so the author always sees they are being
            # asked to revisit something rather than meeting it fresh.
            row["reconsiders"] = spec["_reconsiders"]
        groups.append(row)
        added += [r["id"] for r in rows]
    # The rate, over every proposal this round holds — including the ones added
    # by earlier calls. Checked before anything is written, so a refusal leaves
    # the review exactly as it was.
    props = [g for g in groups if g["kind"] == "proposed"]
    again = [g for g in props if g.get("reconsiders")]
    allowed = int(len(props) * RECONSIDER_RATE)
    if len(again) > allowed:
        need = -(-len(again) // RECONSIDER_RATE) if RECONSIDER_RATE else 0
        print(f"{len(again)} of {len(props)} proposals reopen a settled decision "
              f"({len(again) / len(props):.0%}); the limit is {RECONSIDER_RATE:.0%} of what a round "
              f"proposes. This round allows {allowed}. Either keep the strongest "
              f"{allowed if allowed else 'none'}, or bring more genuinely new cuts — "
              f"{int(need)} proposals would carry {len(again)}.", file=sys.stderr)
        return 1
    if not args.no_words:
        compute_words(rv, edits, set(added))
    write_jsonl(rv.edits_path, edits)
    write_json(rv.groups_path, groups)
    print(f"added {len(specs)} proposals ({len(added)} edits)")
    return 0


def cmd_words(args) -> int:
    rv = Review(args.dir)
    edits = rv.edits()
    compute_words(rv, edits)
    write_jsonl(rv.edits_path, edits)
    print(f"word deltas for {len(edits)} edits, applied total {sum(e['words'] for e in edits if e['kind'] == 'applied' and e['side'] == 'new'):+d}")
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
    print(f"{st['title']}: {st['words_now']} words now, {st['projected']} with every decision applied (budget {st['budget']})")
    print(f"  applied cuts: {c['applied']['total']} ({c['applied']['unreviewed']} unreviewed, {c['applied']['kept']} kept, {c['applied']['reverted']} reverted)")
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
    # Checked here, when it is queued, because nothing later looks at the text
    # before `apply` writes it into the paper. The author's wording reached a
    # paper (and its git remote) once as "81% ... [34]." — copied from the
    # rendered page, so the bare % commented out the rest of the line.
    text = _fit_boundaries(ed["old"], args.text)
    problems = _amendment_problems(ed["old"], text)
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
    """comment GROUP --text "..." — ask the agent to revise a proposal.

    A thread, not a decision: it changes no text, so `apply` leaves it alone
    and it stays open until a reply resolves it. That is the whole point —
    the author says what is wrong with a proposal and the agent answers.
    """
    rv = Review(args.dir)
    if args.group not in {g["id"] for g in rv.groups()}:
        print(f"no such group: {args.group}", file=sys.stderr)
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
        g = groups.get(str(root.get("target")), {})
        head = f"{root['id']}  {root.get('target')}"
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


def _span_key(file: str, old: str) -> str:
    """What identifies a span across rounds: its file and its text, whitespace
    flattened so a re-wrapped paragraph still matches."""
    return f"{file}\u0000{' '.join((old or '').split())}"


def prior_verdicts(rv: Review) -> dict[str, dict]:
    """Spans the author defended in an EARLIER round, keyed by span.

    A reverted cut and a rejected proposal both mean the same thing: the text
    in `old` is what they chose to keep. That is what a later pass must not
    quietly propose away again.
    """
    out: dict[str, dict] = {}
    for r in review_chain(rv)[1:]:
        dec = decisions(r)
        groups = {g["id"]: g for g in r.groups()}
        for e in r.edits():
            d = dec.get(e["group"]) or {}
            if d.get("choice") not in ("revert", "reject"):
                continue
            if not (e.get("old") or "").strip():
                continue
            out.setdefault(_span_key(e["file"], e["old"]), {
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
    GLOSS = {"keep": "kept the cut", "revert": "put it back",
             "accept": "accepted the proposal", "reject": "turned it down"}
    for r in rows:
        choice = r["choice"] or "?"
        head = f"{(r['at'] or '')[:16]}  {r['target']:<8} {choice:<7} {GLOSS.get(choice, '')}".rstrip()
        if len(chain) > 1 and r.get("round"):
            head += f"   [{r['round']}]"
        if r["title"]:
            head += f"  — {r['title']}"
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
        print("reconcile checks the trim pass against --base, and an accepted proposal adds text "
              "that revision never had. Reject them, or reconcile against a commit containing them.",
              file=sys.stderr)
        return 1

    by_file: dict[str, list[dict]] = {}
    unlocated = []
    for e in all_edits:
        if e.get("kind") != "applied" or e.get("side") != "new":
            continue   # proposals handled above; a reverted cut already holds the base text
        if e.get("start") is None:
            unlocated.append(e["id"])   # hidden inside something: not in the file to check
            continue
        by_file.setdefault(e["file"], []).append(e)

    ok, bad = 0, []
    for fname, edits in sorted(by_file.items()):
        text = (rv.paper / fname).read_text(encoding="utf-8")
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
    print(f"{ok} file(s) reproduce {args.base} exactly, {len(bad)} do not")
    if bad or unlocated:
        print(
            "The records do not fully account for the change, so an audit, a count or a "
            "report derived from them would be misleading. Re-import against the right base.",
            file=sys.stderr,
        )
    return 1 if (bad or unlocated) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="trim.py", description="Review a paper's cuts in the context of the whole paper.")
    ap.add_argument("-d", "--dir", required=True, help="the review folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--paper", required=True)
    p.add_argument("--main", default="main.tex")
    p.add_argument("--budget", type=int)
    p.add_argument("--title")
    p.add_argument("--previous", default=None, help="the review folder of the round before this one")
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
    p = sub.add_parser("comment", help="ask the agent to revise a proposal")
    p.add_argument("group"); p.add_argument("--text", required=True); p.add_argument("--by", default="user")
    p = sub.add_parser("reply", help="answer a comment thread")
    p.add_argument("thread"); p.add_argument("--text", required=True)
    p.add_argument("--resolve", action="store_true", help="close the thread as answered")
    p.add_argument("--by", default="agent")
    p = sub.add_parser("threads", help="open comment threads, with their replies")
    p.add_argument("--all", action="store_true", help="include resolved threads")
    p = sub.add_parser("amend", help="replace a cut's new wording with the author's own")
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
    "init": cmd_init, "import-edits": cmd_import_edits, "import-diff": cmd_import_diff, "propose": cmd_propose,
    "words": cmd_words, "render": cmd_render, "status": cmd_status, "decide": cmd_decide, "apply": cmd_apply,
    "verify": cmd_verify, "reconcile": cmd_reconcile, "amend": cmd_amend,
    "comment": cmd_comment, "reply": cmd_reply, "threads": cmd_threads,
    "note": cmd_note, "history": cmd_history,
}


if __name__ == "__main__":
    sys.exit(main())
