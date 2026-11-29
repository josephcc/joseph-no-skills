"""Build the three test papers the evals run on, as git repos, from fixture-paper/.

    python3 build_fixtures.py OUT_DIR          # e.g. ../../revise-paper-workspace/fixtures

paper-rr        "Submitted version", then "Reviews, and a start on the response letter" (reviews/).
paper-copyedit  "Submitted version", then "Copyedit pass": typos, -ise to -ize, one reworded
                clause, \\usepackage{microtype} in the preamble, two refs.bib fixes. Not pushed.
paper-trim      "Submitted version", plus an uncommitted review folder revision/ with four trim
                proposals: P01 accepted and written, P02 rejected with the author's reason, P03
                undecided, P04 accepted and written; and two comments from the author, on P01 and P03.

The paper is a small CHI-style paper made for these evals. main.aux comes from a real build
without hyperref, so citations use the plain \\bibcite{key}{n} form.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "fixture-paper"
SCRIPT = HERE.parent / "scripts" / "revise.py"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", *args],
                   cwd=repo, check=True, capture_output=True)


def fresh(out: Path, name: str, reviews: bool) -> Path:
    repo = out / name
    if repo.exists():
        shutil.rmtree(repo)
    shutil.copytree(SRC, repo, ignore=None if reviews else shutil.ignore_patterns("reviews"))
    (repo / "gitignore").rename(repo / ".gitignore")
    git(repo, "init", "-q")
    return repo


def sub(repo: Path, rel: str, a: str, b: str) -> None:
    p = repo / rel
    t = p.read_text()
    assert t.count(a) == 1, (rel, a)
    p.write_text(t.replace(a, b))


def revise(*args: str) -> None:
    subprocess.run([sys.executable, str(SCRIPT), *args], check=True, capture_output=True)


def build(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)

    repo = fresh(out, "paper-rr", reviews=True)
    git(repo, "add", "-A", ":!reviews")
    git(repo, "commit", "-qm", "Submitted version")
    git(repo, "add", "reviews")
    git(repo, "commit", "-qm", "Reviews, and a start on the response letter")

    repo = fresh(out, "paper-copyedit", reviews=False)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Submitted version")
    sub(repo, "sections/related.tex", "recieved", "received")
    sub(repo, "sections/related.tex", "summarise how", "summarize how")
    sub(repo, "sections/related.tex", "criticise it", "criticize it")
    sub(repo, "sections/study.tex", "two two papers", "two papers")
    sub(repo, "sections/intro.tex", "summarised papers more cautiously", "summarized papers more cautiously")
    sub(repo, "sections/discussion.tex", "not only how much they found.", "not just how many contested claims they found.")
    sub(repo, "main.tex", "\\usepackage{graphicx}\n", "\\usepackage{graphicx}\n\\usepackage{microtype}\n")
    sub(repo, "refs.bib", "Hearst, Marti},", "Hearst, Marti A.},")
    sub(repo, "refs.bib", "booktitle = {Proceedings of EMNLP},",
        "booktitle = {Proceedings of the 2006 Conference on Empirical Methods in Natural Language Processing},")
    git(repo, "commit", "-qam", "Copyedit pass")

    repo = fresh(out, "paper-trim", reviews=False)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Submitted version")
    rd = repo / "revision"

    def live(rel: str, s: str) -> str:
        assert (repo / rel).read_text().count(s) == 1, (rel, s)
        return s

    props = [
        {"title": "§1: shorten the cost of checking for disagreement", "category": "rewrite",
         "why": "Says the same thing in 11 words instead of 30; the reader loses the point that few readers do it for more than a handful of claims.",
         "edits": [{"file": "sections/intro.tex",
                    "old": live("sections/intro.tex", "Answering that question today means opening the citing papers one at a time and reading the sentence around each citation, which few readers do for more than a handful of claims."),
                    "new": "Answering it today means reading each citing paper in turn."}]},
        {"title": "§2.2: cut the sentence positioning Marginalia against reading interfaces", "category": "cut",
         "why": "The first paragraph of §2 already says how Marginalia differs from citation-context work; the reader loses the explicit contrast with CiteSee.",
         "edits": [{"file": "sections/related.tex",
                    "old": live("sections/related.tex", " \\sysname{} shares their premise that the paper is the right place to put context, and adds context from the papers that came after it."),
                    "new": ""}]},
        {"title": "§4.2: cut the participants' account of changing what they would cite", "category": "cut",
         "why": "The hedging numbers already carry the result; the reader loses P4's quote.",
         "edits": [{"file": "sections/study.tex",
                    "old": live("sections/study.tex", " Several participants said the margin cards changed which claim they would cite: P4 said they ``would have cited the headline number without knowing two groups failed to reproduce it.''"),
                    "new": ""}]},
        {"title": "§5: cut the future-work paragraph", "category": "cut",
         "why": "Future work is not needed for the argument; the reader loses the plan to share label corrections.",
         "edits": [{"file": "sections/discussion.tex",
                    "old": live("sections/discussion.tex", "\n\n\\paragraph{Future work.} We plan to let readers correct a label in place and to share those corrections across readers, so that the disagreement a community has already sorted out does not have to be sorted out again by each reader."),
                    "new": ""}]},
    ]
    rd.mkdir()
    (rd / "trim-proposals.json").write_text(json.dumps(props, indent=1))
    revise("-d", str(rd), "init", "--paper", str(repo), "--title", "Trim to 820 words", "--budget", "820")
    revise("-d", str(rd), "propose", "--json", str(rd / "trim-proposals.json"))
    revise("-d", str(rd), "decide", "P01", "accept")
    revise("-d", str(rd), "decide", "P02", "reject", "--note",
           "This is where we position against CiteSee; R1 asked about it last round. Keep it.")
    revise("-d", str(rd), "decide", "P04", "accept")
    revise("-d", str(rd), "apply")
    revise("-d", str(rd), "comment", "P01", "--text",
           "I accepted this, but 'in turn' loses the point that almost nobody does this for more than a few "
           "claims, which is our whole motivation. Can you bring that back in fewer words than the original?")
    revise("-d", str(rd), "comment", "P03", "--text",
           "Too much. Keep P4's quote, it's the best evidence we have. Just drop the 'Several participants "
           "said' framing and let P4 speak.")
    (rd / "trim-proposals.json").unlink()
    print(f"built paper-rr, paper-copyedit, paper-trim in {out}")


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else "fixtures"))
