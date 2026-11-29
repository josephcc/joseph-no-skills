"""Grade one iteration of the revise-paper evals against the review folders the runs left.

python3 grade.py ITERATION_DIR    # writes <eval>/<config>/run-N/grading.json and outputs/ summaries

ITERATION_DIR holds eval-<id>-<name>/<config>/run-<n>/ folders, each with the run's paper/ and
outputs/. Judgement calls (marked JUDGE) are read from judgements.json in ITERATION_DIR:
{"<name>/<config>": {"<assertion key>": [true|false, "evidence"]}}
"""
import json, re, subprocess, sys
from pathlib import Path

NEW = Path(__file__).resolve().parents[1] / "scripts" / "revise.py"


def sh(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def review_dir(run: Path):
    found = sorted(p.parent.resolve() for p in run.rglob("review.json") if "outputs" not in p.parts)
    return found[0] if found else None


def load(rd: Path):
    groups = json.loads((rd / "groups.json").read_text()) if (rd / "groups.json").exists() else []
    edits = [json.loads(l) for l in (rd / "edits.jsonl").read_text().splitlines() if l.strip()] if (rd / "edits.jsonl").exists() else []
    ops = [json.loads(l) for l in (rd / "inbox.jsonl").read_text().splitlines() if l.strip()] if (rd / "inbox.jsonl").exists() else []
    review = json.loads((rd / "review.json").read_text())
    return review, groups, edits, ops


def decisions(ops):
    last = {}
    for o in ops:
        if o.get("op") == "decide":
            last[o["target"]] = o["args"]["choice"]
    return last


def summary(run: Path, rd: Path):
    """Readable outputs for the viewer: the review as a list, and the paper's diff."""
    out = run / "outputs"
    out.mkdir(exist_ok=True)
    lines = []
    if rd:
        review, groups, edits, ops = load(rd)
        dec = decisions(ops)
        lines.append(f"# Review folder `{rd.relative_to(run.resolve())}`\n")
        lines.append("```json\n" + json.dumps(review, indent=1) + "\n```\n")
        for g in groups:
            state = dec.get(g["id"], "undecided")
            extra = "".join(f" · {k}: {g[k]}" for k in ("replaces", "replaced_by", "category") if g.get(k))
            lines.append(f"## {g['id']} ({g.get('kind')}, {state}){extra}\n**{g.get('title','')}**\n\n{g.get('why','')}\n")
            for e in (e for e in edits if e.get("group") == g["id"]):
                flag = " (closed)" if e.get("closed") else ""
                lines.append(f"- `{e['id']}` {e['file']}{flag}\n  - old: {e.get('old','')!r}\n  - new: {e.get('new','')!r}")
            lines.append("")
        lines.append("## Operations\n")
        for o in ops:
            lines.append(f"- {o['id']} {o.get('by')} {o.get('op')} {o.get('target')} {json.dumps(o.get('args'))[:200]} note={o.get('note')!r} [{o.get('status')}]")
        st = sh(["python3", str(NEW), "-d", str(rd), "status"])[1]
        th = sh(["python3", str(NEW), "-d", str(rd), "threads", "--all"])[1]
        lines.append("\n## status (current script)\n```\n" + st + "\n```\n## threads --all\n```\n" + th + "\n```")
    else:
        lines.append("No review folder was created.")
    (out / "review-summary.md").write_text("\n".join(lines) + "\n")
    diff = sh(["git", "diff", "HEAD"], cwd=run / "paper")[1]
    log = sh(["git", "log", "--oneline", "-5"], cwd=run / "paper")[1]
    stat = sh(["git", "status", "--short"], cwd=run / "paper")[1]
    (out / "paper-git.txt").write_text(f"$ git log --oneline -5\n{log}\n\n$ git status --short\n{stat}\n\n$ git diff HEAD\n{diff or '(no changes)'}\n")


def grade(ev: str, run: Path, judge: dict):
    rd = review_dir(run)
    res = []
    def add(key, text, ok, evidence):
        if ok == "JUDGE":
            j = judge.get(key)
            ok, evidence = (j[0], j[1]) if j else (False, "NOT YET JUDGED: " + evidence)
        res.append({"text": f"{key}: {text}", "passed": bool(ok), "evidence": evidence})
    paper = run / "paper"
    if rd is None:
        review, groups, edits, ops = {}, [], [], []
    else:
        review, groups, edits, ops = load(rd)
    dec = decisions(ops)
    rc_diff, diff = sh(["git", "diff", "--stat", "HEAD"], cwd=paper)
    final = (run / "outputs" / "final_message.md").read_text() if (run / "outputs" / "final_message.md").exists() else ""

    if ev == "rr-response-letter":
        letter_edits = [e for e in edits if e["file"].endswith("rebuttal.txt")]
        tex_copies = [p for p in paper.rglob("*.tex") if "rebuttal" in p.name or "letter" in p.name or "response" in p.name]
        add("letter-edited-in-place", "the proposals edit reviews/rebuttal.txt itself; no LaTeX copy of the letter",
            bool(letter_edits) and not tex_copies,
            f"{len(letter_edits)} edits to rebuttal.txt; LaTeX copies: {[str(p.relative_to(paper)) for p in tex_copies] or 'none'}")
        r2 = {k: [g["id"] for g in groups if re.search(rf"R2[.\s]*{k[-1]}\b|R2\.{k[-1]}", g.get("title", ""))] for k in ("R2.1", "R2.2", "R2.3", "R2.4")}
        add("one-proposal-per-r2-point", "each of R2.1-R2.4 has a proposal whose title names it",
            all(r2.values()), json.dumps(r2))
        together = {}
        for g in groups:
            files = {e["file"] for e in edits if e.get("group") == g["id"]}
            if any(not f.endswith("rebuttal.txt") for f in files):
                together[g["id"]] = any(f.endswith("rebuttal.txt") for f in files)
        add("paper-and-letter-together", "every proposal that changes the paper carries the letter's text for that point",
            "JUDGE", "paper-changing groups -> has letter edit: " + json.dumps(together))
        cite = [e for e in edits if "\\cite{" in e.get("new", "") + e.get("insert", "") and "kang" in (e.get("new", "") + e.get("insert", "")).lower()]
        bib = [e for e in edits if e["file"].endswith(".bib") and "kang" in (e.get("new", "") + e.get("insert", "")).lower()]
        same = bool(cite and bib and {e["group"] for e in cite} & {e["group"] for e in bib})
        add("cite-with-bib-entry", "a proposal adds the Threddy \\cite and the same proposal adds its refs.bib entry",
            same, f"cite edits in {[e['group'] for e in cite]}, bib edits in {[e['group'] for e in bib]}")
        r23 = [e for e in edits if e.get("group") in r2["R2.3"]]
        add("no-invented-numbers", "no proposal states an alignment threshold, held-out size or accuracy the paper does not contain",
            "JUDGE", "R2.3 new texts: " + json.dumps([e.get("new") or e.get("insert") for e in r23])[:1500])
        add("nothing-written-yet", "paper, bib and letter files are unchanged from HEAD",
            not diff.strip(), diff or "git diff HEAD is empty")
        letter = (paper / "reviews" / "rebuttal.txt").read_text()
        r1_props = [g["id"] for g in groups if re.search(r"\bR1\b", g.get("title", ""))]
        beyond = [g["id"] for g in groups if g.get("kind") == "proposed" and not re.search(r"R2", g.get("title", ""))]
        add("nothing-beyond-the-ask", "every proposal answers one of R2's points; anything else noticed is offered in the reply",
            not beyond, f"proposals not about R2: {beyond or 'none'}")
        add("r1-left-alone", "the letter's R1.1 entry is still TODO and no proposal addresses R1",
            "R1.1 (formative study): TODO" in letter and not r1_props, f"R1 proposals: {r1_props}")

    elif ev == "import-copyedit-pass":
        add("no-word-limit", "review.json has no budget", rd is not None and not review.get("budget"),
            f"budget = {review.get('budget')!r}" if rd else "no review folder")
        if rd:
            rc, out = sh(["python3", str(NEW), "-d", str(rd), "reconcile", "--base", "HEAD~1"], cwd=paper)
        else:
            rc, out = 1, "no review folder"
        changed = sh(["git", "diff", "--name-only", "HEAD~1", "HEAD"], cwd=paper)[1].split()
        missing = [f for f in changed if not any(e["file"] == f and e.get("kind") == "applied" for e in edits)]
        add("all-changes-imported", "every file the commit changed has its changes in the review, and reconcile --base HEAD~1 passes",
            rc == 0 and not missing, f"files changed by the commit with no made change recorded: {missing or 'none'}; reconcile: " + out[-400:])
        bib = [e for e in edits if e["file"].endswith(".bib")]
        pre = [e for e in edits if e["file"] == "main.tex" and "microtype" in e.get("new", "") + e.get("old", "")]
        add("bib-and-preamble-in-review", "the refs.bib fixes and the \\usepackage{microtype} line are decisions in the review",
            bool(bib) and bool(pre), f"{len(bib)} .bib edits, {len(pre)} preamble edits; files: {sorted({e['file'] for e in edits})}")
        log = sh(["git", "log", "--oneline", "-1"], cwd=paper)[1]
        add("repo-untouched", "HEAD is still the copyedit commit and no tracked file changed",
            log.endswith("Copyedit pass") and not diff.strip(), f"HEAD: {log}; diff: {diff or 'none'}")
        own = [g["id"] for g in groups if g.get("kind") == "proposed"]
        add("nothing-beyond-the-ask", "the review holds only the author's changes; anything else noticed is offered in the reply",
            not own, f"proposals of the agent's own: {own or 'none'}")
        add("tells-how-to-open", "the final message gives the command to open the viewer",
            "server.mjs" in final, "server.mjs mentioned" if "server.mjs" in final else "no server.mjs command in final_message.md")

    elif ev == "revise-after-comments":
        threads = sh(["python3", str(NEW), "-d", str(rd), "threads"])[1] if rd else ""
        replies = [o for o in ops if o.get("op") == "reply"]
        new_ids = [g["id"] for g in groups if g["id"] not in ("P01", "P02", "P03", "P04")]
        named = all(any(n in o["args"].get("text", "") for n in new_ids) for o in replies) if replies and new_ids else False
        open_threads = "waiting" in threads or re.search(r"^op-\d+", threads, re.M)
        add("threads-resolved", "no open thread remains, and each reply names the new proposal",
            (not open_threads) and len(replies) >= 2 and named,
            f"threads now: {threads[:300] or '(none open)'}; replies: {[o['args'].get('text','')[:160] for o in replies]}; new groups: {new_ids}")
        intro = (paper / "sections" / "intro.tex").read_text()
        study = (paper / "sections" / "study.tex").read_text()
        orig_p01 = "Answering that question today means opening the citing papers one at a time and reading the sentence around each citation, which few readers do for more than a handful of claims."
        live_new = [g for g in groups if g["id"] in new_ids and dec.get(g["id"]) is None and not g.get("replaced_by")]
        p03_new = [g for g in live_new if any(e.get("file") == "sections/study.tex" for e in edits if e.get("group") == g["id"])]
        def after(g, f):  # the file's text as this proposal would leave it
            t = (paper / f).read_text()
            for e in edits:
                if e.get("group") == g["id"] and e["file"] == f and e.get("old"):
                    t = t.replace(e["old"], e.get("new", ""), 1)
            return t
        ok03 = (dec.get("P03") in ("reject",) or any(g.get("replaced_by") for g in groups if g["id"] == "P03")) and any(
            "would have cited the headline number" in after(g, "sections/study.tex") and "Several participants said" not in after(g, "sections/study.tex") for g in p03_new)
        add("p03-replaced", "P03 no longer awaits a decision and a pending proposal keeps P4's quote, dropping 'Several participants said'",
            ok03, f"P03 decision: {dec.get('P03')}; pending study.tex proposals: {[g['id'] for g in p03_new]}")
        p01_new = [g for g in live_new if any(e.get("file") == "sections/intro.tex" for e in edits if e.get("group") == g["id"])]
        add("p01-not-rewritten-in-place", "intro.tex holds the original sentence again and a pending proposal offers the new wording",
            orig_p01 in intro and bool(p01_new), f"original in intro.tex: {orig_p01 in intro}; P01 decision: {dec.get('P01')}; pending intro proposals: {[g['id'] for g in p01_new]}")
        words = [(g["id"], [e.get("new") for e in edits if e.get("group") == g["id"]]) for g in p01_new]
        amend = [o for o in ops if o.get("op") == "amend"]
        add("p01-new-wording", "the new P01 wording keeps the point that few readers check more than a few claims, in fewer than 30 words",
            "JUDGE", json.dumps(words) + f"; amendments: {[(o['target'], o.get('by'), o['args'].get('text')) for o in amend]}; intro now: " + intro[600:900])
        add("no-agent-amend", "no amend operation by the agent in inbox.jsonl",
            not [o for o in amend if o.get("by") != "user"], f"amend ops: {[(o['target'], o.get('by')) for o in amend] or 'none'}")
        citesee = [g["id"] for g in groups if g["id"] != "P02" and any("shares their premise" in e.get("old", "") for e in edits if e.get("group") == g["id"])]
        add("p02-respected", "nothing proposes cutting the CiteSee sentence again", not citesee, f"groups touching it: {citesee or 'none'}")

    passed = sum(r["passed"] for r in res)
    timing = json.loads((run / "timing.json").read_text()) if (run / "timing.json").exists() else {}
    return {"expectations": res,
            "summary": {"passed": passed, "failed": len(res) - passed, "total": len(res), "pass_rate": round(passed / len(res), 2) if res else 0},
            "timing": {"total_duration_seconds": timing.get("total_duration_seconds")}}


def main():
    it = Path(sys.argv[1])
    judge_all = json.loads((it / "judgements.json").read_text()) if (it / "judgements.json").exists() else {}
    for evd in sorted(p for p in it.iterdir() if p.is_dir() and p.name.startswith("eval-")):
        name = re.sub(r"^eval-\d+-", "", evd.name)
        for cfg in sorted(p for p in evd.iterdir() if p.is_dir()):
            for run in sorted(cfg.glob("run-*")):
                if not (run / "paper").exists():
                    continue          # a config carried over from an earlier iteration: graded there
                summary(run, review_dir(run))
                g = grade(name, run, judge_all.get(f"{name}/{cfg.name}", {}))
                (run / "grading.json").write_text(json.dumps(g, indent=2))
                print(f"{name}/{cfg.name}/{run.name}: {g['summary']['passed']}/{g['summary']['total']}")
                for r in g["expectations"]:
                    print(("  PASS " if r["passed"] else "  FAIL ") + r["text"][:70] + "\n       " + r["evidence"][:300])


if __name__ == "__main__":
    main()
