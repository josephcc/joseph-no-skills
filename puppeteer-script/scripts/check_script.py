#!/usr/bin/env python3
"""Check a Puppeteer talk script.

Parses the file the way the app does (Sources/PrompterCore/Script.swift), reports what would
silently come out wrong, and estimates how long the talk runs.

    python3 check_script.py talk.md
    python3 check_script.py talk.md --wpm 150 --expansion 1.6

Exits 1 if anything is an error (the app would read something you didn't mean), 0 otherwise.
Stdlib only, Python 3.10+.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# --- the words the tracker ignores -------------------------------------------------
# Copied from TextNorm.swift so "content word" means here what it means to the tracker.
# tests/test_check_script.py compares the two and fails if the app's list moves.
STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "so", "if", "then", "than", "of", "to", "in", "on", "at",
    "by", "for", "with", "from", "into", "onto", "about", "as", "up", "down", "out", "over", "under",
    "again", "also", "just", "very", "really", "too", "not", "no", "yes", "ok", "okay", "yeah",
    "i", "im", "ive", "ill", "id", "me", "my", "mine", "we", "were", "us", "our", "ours", "weve",
    "well", "you", "youre", "youll", "youve", "youd", "your", "yours", "he", "she", "it", "its",
    "itll", "they", "them", "their", "theyre", "this", "that", "thats", "these", "those", "there",
    "theres", "here", "heres", "what", "whats", "which", "who", "whom", "whose", "when", "where",
    "why", "how", "is", "are", "was", "be", "been", "being", "am", "do", "does", "did", "done",
    "dont", "doesnt", "didnt", "isnt", "arent", "wasnt", "have", "has", "had", "having", "can",
    "cant", "could", "will", "wont", "would", "should", "shall", "may", "might", "must", "let",
    "lets", "get", "got", "go", "going", "gonna", "want", "wanna", "like", "kind", "sort", "thing",
    "things", "1", "some", "any", "all", "each", "every", "more", "most", "other", "such", "only",
    "own", "same", "now", "right", "see", "look", "way", "much", "many", "lot", "bit", "little",
    "something", "anything", "everything", "actually", "basically", "maybe", "still", "even",
    "because", "while", "both", "either", "after", "before", "first", "next", "back", "through",
}

CHECKPOINT_ROW = re.compile(
    r"^\|\s*((?:Step\s+(\d+)|Close)[^|]*?)\s*\|\s*(\d+):(\d\d)\s*\|\s*(\d+):(\d\d)\s*\|",
    re.IGNORECASE,
)
ENTITIES = {"&quot;": '"', "&amp;": "&", "&lt;": "<", "&gt;": ">", "&#39;": "'"}


# --- what a script is --------------------------------------------------------------


@dataclass
class Item:
    kind: str  # step | say | action | note | wait | image
    text: str
    line: int  # 1-based, in the file
    step: int = -1  # index into Script.steps
    during_wait: bool = False
    paragraph_start: bool = False
    src: str | None = None
    path: Path | None = None


@dataclass
class Step:
    number: int
    title: str
    line: int
    says: list[str] = field(default_factory=list)


@dataclass
class Checkpoint:
    label: str
    step_number: int | None  # None for "Close": the last step
    expected: int  # seconds
    cut_after: int
    line: int


@dataclass
class Script:
    items: list[Item] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    checkpoints: list[Checkpoint] = field(default_factory=list)
    late_cuts: list[str] = field(default_factory=list)
    has_script_heading: bool = False
    body: range = range(0)
    dropped_says: list[int] = field(default_factory=list)
    unreadable_checkpoint_rows: list[tuple[int, str]] = field(default_factory=list)
    has_checkpoint_section: bool = False

    def items_of(self, kind: str) -> list[Item]:
        return [i for i in self.items if i.kind == kind]


def script_body(lines: list[str]) -> tuple[range, bool]:
    """The part of the file that is the script, as the app finds it: under a `# …script…`
    heading, up to the next top-level heading — or, failing that, from the first `##` to the end,
    which is how notes end up as steps."""
    for i, line in enumerate(lines):
        if line.startswith("# ") and "the script" in line.lower():
            end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("# ")), len(lines))
            return range(i + 1, end), True
    start = next((i for i, line in enumerate(lines) if line.startswith("## ")), 0)
    return range(start, len(lines)), False


def step_heading(line: str) -> tuple[int | None, str] | None:
    if not line.startswith("## "):
        return None
    rest = line[3:].strip()
    head, dot, tail = rest.partition(".")
    if dot and head.strip().isdigit():
        return int(head.strip()), tail.strip()
    return None, rest


def attribute(name: str, tag: str) -> str | None:
    m = re.search(rf'{name}="([^"]*)"', tag)
    return m.group(1) if m else None


def decode(text: str) -> str:
    for k, v in ENTITIES.items():
        text = text.replace(k, v)
    return text


def plain(text: str) -> str:
    return text.replace("**", "").replace("`", "")


def parse(text: str, base_dir: Path | None = None) -> Script:
    base = Path(base_dir or ".")
    lines = text.split("\n")
    s = Script()
    s.body, s.has_script_heading = script_body(lines)
    in_say = pending_wait = paragraph_break = False

    def add(kind: str, body: str, line: int, **kw) -> Item:
        item = Item(kind=kind, text=body, line=line, step=max(0, len(s.steps) - 1), **kw)
        s.items.append(item)
        return item

    for i in s.body:
        raw = lines[i]
        line, number = raw.strip(), i + 1
        was_say, in_say = in_say, False

        if line.startswith(">"):
            in_say = True
            said = plain(line[1:].strip())
            if not said:
                paragraph_break = True
                continue
            if not s.steps:
                s.dropped_says.append(number)
                continue
            item = add("say", said, number, during_wait=pending_wait)
            item.paragraph_start = (not was_say) or paragraph_break
            s.steps[-1].says.append(said)
            paragraph_break = False
            continue

        if was_say:
            pending_wait = False
        paragraph_break = False
        if not line or line == "---" or line.startswith("<sub>"):
            continue

        heading = step_heading(line)
        if heading is not None:
            n, title = heading
            s.steps.append(Step(number=n if n is not None else len(s.steps) + 1, title=title, line=number))
            add("step", title, number)
            pending_wait = False
            continue

        if not s.steps:
            continue
        if line.startswith("▸"):
            add("action", line[1:].strip(), number)
            pending_wait = False
        elif line.startswith("<img"):
            src = attribute("src", line)
            add(
                "image",
                decode(attribute("alt", line) or ""),
                number,
                src=src,
                path=(base / src) if src else None,
            )
        elif line.startswith("<"):
            continue
        elif line.lower().startswith("*wait line"):
            add("wait", line.strip("*: ").rstrip("*").strip("*: "), number)
            pending_wait = True
        elif (raw.startswith(" ") or raw.startswith("\t")) and s.items and s.items[-1].kind in ("action", "note"):
            s.items[-1].text += " " + line
        else:
            add("note", line, number)

    s.checkpoints, s.has_checkpoint_section, s.unreadable_checkpoint_rows = parse_checkpoints(lines)
    s.late_cuts = parse_late_cuts(lines)
    return s


def section(lines: list[str], word: str) -> range | None:
    for i, line in enumerate(lines):
        if line.startswith("#") and word in line.lower():
            end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("#")), len(lines))
            return range(i + 1, end)
    return None


def parse_checkpoints(lines: list[str]) -> tuple[list[Checkpoint], bool, list[tuple[int, str]]]:
    """Every row the app reads, and every row that looks like one but isn't — a table where one
    row of four is malformed looks right and silently loses that checkpoint."""
    rows = section(lines, "checkpoint")
    if rows is None:
        return [], False, []
    out: list[Checkpoint] = []
    unreadable: list[tuple[int, str]] = []
    after_header = False
    for i in rows:
        line = lines[i].strip()
        if not line.startswith("|"):
            continue
        if set(line) <= set("|- :"):  # the | --- | separator: data rows follow it
            after_header = True
            continue
        m = CHECKPOINT_ROW.match(line)
        if not m:
            if after_header:
                unreadable.append((i + 1, line))
            continue
        out.append(
            Checkpoint(
                label=m.group(1),
                step_number=int(m.group(2)) if m.group(2) else None,
                expected=int(m.group(3)) * 60 + int(m.group(4)),
                cut_after=int(m.group(5)) * 60 + int(m.group(6)),
                line=i + 1,
            )
        )
    return out, True, unreadable


def parse_late_cuts(lines: list[str]) -> list[str]:
    rows = section(lines, "running late")
    if rows is None:
        return []
    out: list[str] = []
    for i in rows:
        raw, line = lines[i], lines[i].strip()
        head, dot, tail = line.partition(".")
        if dot and head.isdigit() and not raw.startswith(" "):
            out.append(tail.strip())
        elif line and raw.startswith(" ") and out:
            out[-1] += " " + line
    return out


# --- what can be wrong with one ----------------------------------------------------


@dataclass
class Finding:
    level: str  # error | warning
    message: str
    line: int | None = None


def content_words(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return [w.replace("'", "") for w in words if w.replace("'", "") not in STOPWORDS and not w.isdigit()]


def check(s: Script) -> list[Finding]:
    out: list[Finding] = []
    err = lambda m, line=None: out.append(Finding("error", m, line))  # noqa: E731
    warn = lambda m, line=None: out.append(Finding("warning", m, line))  # noqa: E731

    # The script's own shape.
    if not s.has_script_heading:
        swallowed = s.has_checkpoint_section or s.late_cuts
        message = (
            "No `# The script` heading, so everything from the first `##` to the end of the file is "
            "the script — your notes become steps. Put the lines to say under a `# The script` heading."
        )
        (err if swallowed else warn)(message)
    if s.dropped_says:
        err(
            f"{len(s.dropped_says)} line(s) to say come before the first step, and the app drops "
            f"them: nothing above the first `##` heading is ever shown.",
            s.dropped_says[0],
        )
    if not s.steps:
        err("No steps: a step is a `## 1. Title` heading.")
        return out
    numbers = [st.number for st in s.steps]
    if numbers != list(range(1, len(numbers) + 1)):
        err(
            f"Steps are numbered {', '.join(str(n) for n in numbers)}; they have to run 1…"
            f"{len(numbers)} with no gaps or repeats, because the checkpoints find a step by its number.",
            s.steps[0].line,
        )

    # Screenshots.
    for img in s.items_of("image"):
        if img.path is None:
            err("An <img> with no src.", img.line)
        elif not img.path.exists():
            err(f"The screenshot {img.src} isn't there ({img.path}).", img.line)
        elif not img.text:
            warn(f"The screenshot {img.src} has no alt text, so the app shows no caption.", img.line)

    # The clock.
    row_form = (
        "A row reads `| Step 3, what's done | 2:05 | 2:35 |` — a step number or `Close`, then "
        "m:ss for when it is due, then m:ss for when to start cutting."
    )
    if s.has_checkpoint_section and not s.checkpoints:
        err(f"The checkpoints table has no row the app can read, so the clock has nothing to go on. {row_form}")
    for line, text in s.unreadable_checkpoint_rows:
        err(f"The app can't read this checkpoint row, and keeps going without it: {short(text, 60)} {row_form}", line)
    for c in s.checkpoints:
        if c.step_number is not None and c.step_number not in numbers:
            err(f"The checkpoint \"{c.label}\" is for step {c.step_number}, which isn't in the script.", c.line)
        if c.cut_after <= c.expected:
            err(
                f"The checkpoint \"{c.label}\" would have you cut at {mmss(c.cut_after)}, which is "
                f"not after the {mmss(c.expected)} it is due.",
                c.line,
            )
    expected = [c.expected for c in s.checkpoints]
    if expected != sorted(expected):
        warn("The checkpoints run backwards in time: each one should be later than the one above it.")

    # Lines to say.
    says = s.items_of("say")
    if not says:
        err("Nothing to say: lines to say are quoted, `> like this`.")
    for st in s.steps:
        if not st.says:
            warn(f"Step {st.number} ({st.title}) has nothing to say in it.", st.line)
    for item in says:
        words = set(content_words(item.text))
        if len(words) < 2:
            warn(
                f"\"{short(item.text)}\" has fewer than two words the tracker can use, so it can't "
                f"move to this line on its own — say it as part of the line before or after it.",
                item.line,
            )
    for a, b in zip(says, says[1:]):
        if a.step != b.step:
            continue
        wa, wb = set(content_words(a.text)), set(content_words(b.text))
        if min(len(wa), len(wb)) >= 3 and len(wa & wb) / min(len(wa), len(wb)) >= 0.8:
            warn(
                f"\"{short(b.text)}\" is nearly the same words as the line above it. The app can't "
                f"tell them apart, so neither will be nagged about when you skip one.",
                b.line,
            )

    # Waits.
    for item in s.items:
        if item.kind != "wait":
            continue
        after = [i for i in s.items if i.line > item.line]
        if not after or after[0].kind != "say":
            warn(
                f"The wait line at {item.line} has no lines to say under it, so there's nothing to "
                f"fill the gap with while you wait.",
                item.line,
            )
    return out


def short(text: str, width: int = 44) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


# --- how long it runs --------------------------------------------------------------


@dataclass
class StepTiming:
    number: int
    title: str
    lines: int
    words: int
    seconds: float


@dataclass
class CheckpointTiming:
    label: str
    expected: int
    estimate: float
    over: bool


@dataclass
class Timing:
    steps: list[StepTiming]
    checkpoints: list[CheckpointTiming]
    total_seconds: float
    words: int


def timing(s: Script, wpm: float = 150, expansion: float = 1.6) -> Timing:
    """What the script takes to say. `expansion` is how much more you say than you wrote: measured
    at 1.6–1.7× on real runs, so the written words are a floor, not the number."""
    steps: list[StepTiming] = []
    for st in s.steps:
        words = sum(len(line.split()) for line in st.says)
        steps.append(
            StepTiming(st.number, st.title, len(st.says), words, words / wpm * 60 * expansion)
        )
    cumulative, through = 0.0, {}
    for st in steps:
        cumulative += st.seconds
        through[st.number] = cumulative
    checkpoints = []
    for c in s.checkpoints:
        number = c.step_number if c.step_number is not None else (steps[-1].number if steps else 0)
        estimate = through.get(number, cumulative)
        # Compared at the second it is reported at, so a checkpoint is never flagged as missed
        # while the two times it prints are the same.
        checkpoints.append(CheckpointTiming(c.label, c.expected, estimate, round(estimate) > c.expected))
    return Timing(steps, checkpoints, cumulative, sum(st.words for st in steps))


def mmss(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


# --- the report --------------------------------------------------------------------


def report(path: Path, s: Script, t: Timing, findings: list[Finding], wpm: float, expansion: float) -> str:
    lines = [
        f"{path.name} — {len(s.steps)} steps, {len(s.items_of('say'))} lines to say, {t.words} words",
        "",
    ]
    width = max((len(f"{st.number}. {st.title}") for st in t.steps), default=10)
    for st in t.steps:
        lines.append(
            f"  {f'{st.number}. {st.title}':<{width}}  {st.lines:>3} lines  {st.words:>4} words  {mmss(st.seconds):>5}"
        )
    lines += ["", f"  {'total':<{width}}  {len(s.items_of('say')):>3} lines  {t.words:>4} words  "
              f"{mmss(t.total_seconds):>5}   at {wpm:g} wpm × {expansion:g}"]

    if t.checkpoints:
        lines += ["", "checkpoints"]
        for c in t.checkpoints:
            verdict = "— you reach it at" if not c.over else "— at this pace you reach it at"
            flag = "  ⚠" if c.over else ""
            lines.append(f"  {c.label:<{width + 8}}  due {mmss(c.expected):>5}  {verdict} {mmss(c.estimate)}{flag}")
    if s.late_cuts:
        lines += ["", f"{len(s.late_cuts)} cut(s) ready if you run late."]

    errors = [f for f in findings if f.level == "error"]
    warnings = [f for f in findings if f.level == "warning"]
    for group, title in ((errors, "error"), (warnings, "warning")):
        if not group:
            continue
        lines += ["", f"{len(group)} {title}{'' if len(group) == 1 else 's'}"]
        for f in group:
            where = f"line {f.line}: " if f.line else ""
            lines.append(f"  - {where}{f.message}")
    if not errors and not warnings:
        lines += ["", "nothing to report."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a Puppeteer talk script.")
    ap.add_argument("script", help="the .md file")
    ap.add_argument("--wpm", type=float, default=150, help="speaking rate of the written words (default 150)")
    ap.add_argument(
        "--expansion", type=float, default=1.6,
        help="how much more you say than you wrote, measured at 1.6–1.7 on real runs (default 1.6)",
    )
    args = ap.parse_args(argv)

    path = Path(args.script)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        print(f"Can't read {path}: {e}")
        return 1
    s = parse(text, base_dir=path.parent)
    findings = check(s)
    print(report(path, s, timing(s, args.wpm, args.expansion), findings, args.wpm, args.expansion))
    return 1 if any(f.level == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
