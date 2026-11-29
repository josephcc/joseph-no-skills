"""Pins the seams of revise.py that would fail silently: where an edit sits in a file that other
edits keep changing, what the renderer keeps and drops from the LaTeX, and what `apply` writes
when decisions nest or the file moved underneath them. Run:

    cd ~/.claude/skills/revise-paper && uv run --with pytest python -m pytest tests -q
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import revise  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "paper"
HAS_TEXCOUNT = shutil.which("texcount") is not None

INTRO_SENT_OLD = "One of the central aims of a survey is to better organize the work that came before it."
INTRO_SENT_NEW = "A central aim of a survey is to organize the work that came before it."


# ---------------------------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------------------------
@pytest.fixture
def paper(tmp_path: Path) -> Path:
    dst = tmp_path / "paper"
    shutil.copytree(FIX, dst)
    return dst


@pytest.fixture
def review(paper: Path) -> Path:
    rdir = paper / "trim"
    assert revise.main(["-d", str(rdir), "init", "--paper", str(paper), "--budget", "40", "--title", "Fixture"]) == 0
    return rdir


def edit_intro_as_applied(paper: Path, review: Path, pairs: list[list[str]]) -> None:
    """Simulate a trim pass that already happened: keep the original as the base, write the
    edited file, then import the pairs against that base."""
    intro = paper / "intro.tex"
    base = intro.read_text()
    edited = base
    for old, new in pairs:
        assert edited.count(old) == 1
        edited = edited.replace(old, new)
    base_file = review / "intro.base.tex"
    base_file.write_text(base)
    intro.write_text(edited)
    edits_json = review / "intro.edits.json"
    edits_json.write_text(json.dumps(pairs))
    assert revise.main(["-d", str(review), "import-edits", "--file", "intro.tex", "--edits", str(edits_json),
                      "--base-file", str(base_file), "--no-words"]) == 0


def load_edits(review: Path) -> dict[str, dict]:
    return {e["id"]: e for e in revise.read_jsonl(review / "edits.jsonl")}


def decide(review: Path, target: str, choice: str) -> None:
    assert revise.main(["-d", str(review), "decide", target, choice]) == 0


def apply(review: Path) -> None:
    assert revise.main(["-d", str(review), "apply", "--no-words"]) == 0


def all_text(tokens: list[dict]) -> str:
    out = []
    for t in tokens:
        if t["k"] == "r":
            out.append(t["v"])
        elif t["k"] == "h":
            out.append(" ".join(r.get("v", "") for r in t["runs"]))
    return " ".join(out)


# ---------------------------------------------------------------------------------------------
# finding and replaying edits
# ---------------------------------------------------------------------------------------------
def test_live_positions_skip_comments():
    text = "a foo\n% foo in a comment\nb foo % trailing foo\n"
    pos = revise.live_positions(text, "foo")
    assert pos == [2, text.index("b foo") + 2]


def test_replay_records_spans_in_the_final_text():
    base = INTRO_SENT_OLD + " Authors describe observations."
    pairs = [["One of the central aims", "A central aim"], ["to better organize", "to organize"]]
    final, recs = revise.replay(base, pairs)
    assert final == INTRO_SENT_NEW + " Authors describe observations."
    assert [final[r["start"]:r["end"]] for r in recs] == ["A central aim", "to organize"]


def test_replay_composes_an_edit_made_inside_an_earlier_edit():
    base = "Her papers covers a wide range of observations, such as task accuracy."
    pairs = [
        ["papers covers a wide range of observations, such as task", "papers cover a wide range of observations, on task"],
        ["cover a wide range of observations, on task", "cover observations on task"],
    ]
    final, recs = revise.replay(base, pairs)
    assert final == "Her papers cover observations on task accuracy."
    assert len(recs) == 1
    assert recs[0]["old"] == pairs[0][0] and recs[0]["new"] == "papers cover observations on task"


def test_replay_rejects_missing_and_ambiguous_edits():
    with pytest.raises(ValueError, match="not found"):
        revise.replay("abc", [["xyz", "q"]])
    with pytest.raises(ValueError, match="2 live matches"):
        revise.replay("ab ab", [["ab", "q"]])


# ---------------------------------------------------------------------------------------------
# rendering the whole paper
# ---------------------------------------------------------------------------------------------
def test_render_keeps_the_paper_and_drops_what_never_prints(review: Path):
    doc = revise.render(revise.Review(review))
    toks = doc["tokens"]
    heads = [(t["num"], " ".join(r.get("v", "") for r in t["runs"]).strip(), t["zone"]) for t in toks if t["k"] == "h"]
    assert ("1", "Introduction", "body") in heads
    assert ("2.1", "Details", "body") in heads
    assert ("A", "Extra Material", "appendix") in heads
    text = all_text(toks)
    assert "a comment line" not in text                       # comments never render
    assert "Alt text" not in text                             # \Description is alt text
    assert "Widget" in text                                   # \newcommand macros expand
    cites = [t for t in toks if t["k"] == "cite"]
    assert cites and cites[0]["n"] == ["1", "2"]              # numbers come from main.aux
    refs = [t for t in toks if t["k"] == "ref"]
    assert any(t["v"] == "2" for t in refs)
    assert "§" in text
    fns = [t for t in toks if t["k"] == "fn"]
    assert fns and "Footnotes are not counted." in " ".join(r["v"] for r in fns[0]["runs"] if r["k"] == "r")
    assert "Footnotes are not counted." not in text           # a footnote is not body text
    figs = [t for t in toks if t["k"] == "fig"]
    assert figs and figs[0]["images"] == ["images/fig.png"] and figs[0]["num"] == "1"
    assert "A caption that does not count." in " ".join(r.get("v", "") for r in figs[0]["caption"])
    assert any(t["k"] == "list" for t in toks) and sum(t["k"] == "item" for t in toks) == 2
    assert any(t["k"] == "math" and "p<0.05" in t["v"] for t in toks)
    assert "85.8%" in text


def test_a_highlight_macro_spans_a_paragraph_break(review: Path):
    toks = revise.render(revise.Review(review))["tokens"]
    i0 = next(i for i, t in enumerate(toks) if t["k"] == "r" and "A highlighted paragraph" in t["v"])
    i1 = next(i for i, t in enumerate(toks) if t["k"] == "r" and "second paragraph" in t["v"])
    assert any(t["k"] == "par" for t in toks[i0:i1])
    # \rev is the paper's own macro, {\color{blue}#1}: expanded, so the colour carries across
    assert "c:#0000FF" in toks[i0]["s"] and "c:#0000FF" in toks[i1]["s"]


def test_edit_markers_land_around_the_edited_text_even_inside_a_macro(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [
        ["One of the central aims of a survey is to better organize", "A central aim of a survey is to organize"],
        ["spans two lines.", "spans lines."],                                   # inside \rev{...}
    ])
    doc = revise.render(revise.Review(review))
    toks = doc["tokens"]
    ids = [e["id"] for e in revise.read_jsonl(review / "edits.jsonl")]
    for eid, expect in zip(ids, ["A central aim of a survey is to organize", "spans lines."]):
        s = next(i for i, t in enumerate(toks) if t["k"] == "mark" and t["e"] == "s" and t["id"] == eid)
        e = next(i for i, t in enumerate(toks) if t["k"] == "mark" and t["e"] == "e" and t["id"] == eid)
        inner = "".join(t["v"] for t in toks[s:e] if t["k"] == "r")
        assert " ".join(inner.split()) == expect
    # the other side of each edit is shipped as runs, so the page can show what was cut
    e0 = doc["edits"][ids[0]]
    assert "One of the central aims" in "".join(r.get("v", "") for r in e0["old_runs"])
    assert e0["line"] == 4


# ---------------------------------------------------------------------------------------------
# applying decisions
# ---------------------------------------------------------------------------------------------
def test_revert_then_keep_round_trips_the_file(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [[INTRO_SENT_OLD, INTRO_SENT_NEW]])
    (eid,) = load_edits(review)
    decide(review, eid, "revert")
    apply(review)
    assert INTRO_SENT_OLD in (paper / "intro.tex").read_text()
    assert load_edits(review)[eid]["side"] == "old"
    decide(review, eid, "keep")
    apply(review)
    assert INTRO_SENT_NEW in (paper / "intro.tex").read_text()
    assert load_edits(review)[eid]["side"] == "new"
    assert all(op["status"] == "applied" for op in revise.read_jsonl(review / "inbox.jsonl"))


def test_reverting_an_earlier_edit_keeps_later_spans_correct(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [
        ["One of the central aims", "A central aim"],
        ["Authors describe", "Writers describe"],
    ])
    first, second = load_edits(review)
    decide(review, first, "revert")
    apply(review)
    text = (paper / "intro.tex").read_text()
    e2 = load_edits(review)[second]
    assert text[e2["start"]:e2["end"]] == "Writers describe"
    decide(review, second, "revert")
    apply(review)
    assert "Authors describe" in (paper / "intro.tex").read_text()


def test_accepting_a_proposal_moots_the_applied_edit_inside_it_and_rejecting_restores_it(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    (inner,) = load_edits(review)
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "Cut the opening sentence", "why": "test",
                                  "edits": [{"file": "intro.tex", "old": "One of the central aims of a survey is to organize the work that came before it.\n", "new": ""}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    pid = next(g["id"] for g in json.loads((review / "groups.json").read_text()) if g["kind"] == "proposed")
    decide(review, pid, "accept")
    apply(review)
    text = (paper / "intro.tex").read_text()
    assert "central aims" not in text
    assert load_edits(review)[inner]["inside"] == pid
    decide(review, pid, "reject")
    apply(review)
    text = (paper / "intro.tex").read_text()
    e = load_edits(review)[inner]
    assert e.get("inside") is None and text[e["start"]:e["end"]] == "to organize"


def test_a_proposal_may_not_cut_through_an_applied_edit(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "bad", "edits": [{"file": "intro.tex", "old": "is to orga", "new": ""}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) != 0


def test_a_move_proposal_deletes_in_one_file_and_inserts_in_another(paper: Path, review: Path):
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "Move the procedure sentence to the appendix", "category": "move",
                                  "edits": [
                                      {"file": "method.tex", "old": "We used a very simple procedure that was quite effective in practice.\n", "new": ""},
                                      {"file": "appendix.tex", "after": "Appendix text is not counted.", "insert": "\nWe used a very simple procedure that was quite effective in practice."},
                                  ]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    pid = next(g["id"] for g in json.loads((review / "groups.json").read_text()))
    decide(review, pid, "accept")
    apply(review)
    assert "simple procedure" not in (paper / "method.tex").read_text()
    assert "simple procedure" in (paper / "appendix.tex").read_text()
    decide(review, pid, "reject")
    apply(review)
    assert "simple procedure" in (paper / "method.tex").read_text()
    assert "simple procedure" not in (paper / "appendix.tex").read_text()


def test_an_edit_reanchors_after_an_outside_change_and_goes_stale_when_its_text_changes(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [[INTRO_SENT_OLD, INTRO_SENT_NEW]])
    (eid,) = load_edits(review)
    intro = paper / "intro.tex"
    intro.write_text("% a co-author added a line above\n" + intro.read_text())
    st = revise.status(revise.Review(review))
    assert eid not in st["stale"]
    intro.write_text(intro.read_text().replace(INTRO_SENT_NEW, "Something else entirely."))
    st = revise.status(revise.Review(review))
    assert eid in st["stale"]
    decide(review, eid, "revert")
    assert revise.main(["-d", str(review), "apply", "--no-words"]) != 0     # refuses to write a stale edit


def test_latest_decision_wins_and_projection_follows_it(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [[INTRO_SENT_OLD, INTRO_SENT_NEW]])
    (eid,) = load_edits(review)
    rows = revise.read_jsonl(review / "edits.jsonl")
    rows[0]["words"] = -3
    revise.write_jsonl(review / "edits.jsonl", rows)
    decide(review, eid, "revert")
    decide(review, eid, "keep")
    decide(review, eid, "revert")
    st = revise.status(revise.Review(review), words_now=100)
    assert st["groups"][eid]["choice"] == "revert"
    assert st["projected"] == 103


@pytest.mark.skipif(not HAS_TEXCOUNT, reason="texcount not installed")
def test_word_deltas_come_from_texcount(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [[INTRO_SENT_OLD, INTRO_SENT_NEW]])
    assert revise.main(["-d", str(review), "words"]) == 0
    (e,) = revise.read_jsonl(review / "edits.jsonl")
    assert e["words"] == -3
    now = revise.paper_words(revise.Review(review))
    assert isinstance(now, int) and now > 0


# ---------------------------------------------------------------------------------------------
# seams found on a real paper
# ---------------------------------------------------------------------------------------------
def test_a_blank_line_after_a_comment_line_still_ends_the_paragraph(paper: Path, review: Path):
    (paper / "method.tex").write_text(
        "\\section{Method}\nFirst paragraph. % a trailing comment\n\nSecond paragraph.\n% only a comment\n\nThird.\n")
    toks = revise.render(revise.Review(review))["tokens"]
    i1 = next(i for i, t in enumerate(toks) if t["k"] == "r" and "First paragraph." in t["v"])
    i2 = next(i for i, t in enumerate(toks) if t["k"] == "r" and "Second paragraph." in t["v"])
    i3 = next(i for i, t in enumerate(toks) if t["k"] == "r" and "Third." in t["v"])
    assert i1 < i2 < i3
    assert sum(t["k"] == "par" for t in toks[i1:i2]) == 1
    assert sum(t["k"] == "par" for t in toks[i2:i3]) == 1


def test_a_forced_line_break_renders_as_a_break():
    ctx = revise.Ctx(None)
    toks = revise.Parser("one\\\\two", ctx).parse()
    assert [t["k"] for t in toks] == ["r", "br", "r"]


def test_two_insertions_at_one_point_render_as_two_closed_marks(paper: Path, review: Path):
    props = review / "p.json"
    props.write_text(json.dumps([
        {"title": "first", "edits": [{"file": "appendix.tex", "after": "Appendix text is not counted.", "insert": " One."}]},
        {"title": "second", "edits": [{"file": "appendix.tex", "after": "Appendix text is not counted.", "insert": " Two."}]},
    ]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    toks = revise.render(revise.Review(review))["tokens"]
    marks = [(t["e"], t["id"]) for t in toks if t["k"] == "mark"]
    stack = []
    for e, i in marks:
        if e == "s":
            stack.append(i)
        else:
            assert stack and stack.pop() == i
    assert not stack and len(marks) == 4
    for gid in ("P01", "P02"):
        decide(review, gid, "accept")
    apply(review)
    assert "Appendix text is not counted. Two. One." in (paper / "appendix.tex").read_text() or \
           "Appendix text is not counted. One. Two." in (paper / "appendix.tex").read_text()


def test_a_proposal_over_exactly_an_applied_edit_hides_it_and_brings_it_back(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    (inner,) = load_edits(review)
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "same span", "edits": [{"file": "intro.tex", "old": "to organize", "new": "to grasp"}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    decide(review, "P01", "accept")
    apply(review)
    assert "to grasp" in (paper / "intro.tex").read_text()
    assert load_edits(review)[inner]["inside"] == "P01"
    decide(review, "P01", "reject")
    apply(review)
    e = load_edits(review)[inner]
    assert e.get("inside") is None and (paper / "intro.tex").read_text()[e["start"]:e["end"]] == "to organize"


@pytest.mark.skipif(not HAS_TEXCOUNT, reason="texcount not installed")
def test_text_moved_into_an_uncounted_file_counts_as_a_cut(paper: Path, review: Path):
    sent = "We used a very simple procedure that was quite effective in practice."
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "move", "category": "move", "edits": [
        {"file": "method.tex", "old": sent + "\n", "new": ""},
        {"file": "appendix.tex", "after": "Appendix text is not counted.", "insert": "\n" + sent},
    ]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props)]) == 0
    eds = load_edits(review)
    assert eds["P01.1"]["words"] == -12 and eds["P01.1"]["counted"] is True
    assert eds["P01.2"]["words"] == 0 and eds["P01.2"]["counted"] is False
    decide(review, "P01", "accept")
    st = revise.status(revise.Review(review), words_now=100)
    assert st["projected"] == 88


def test_fragment_runs_keep_structure_and_marks_carry_the_enclosing_style(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["spans two lines.", "spans lines."]])
    doc = revise.render(revise.Review(review))
    (eid,) = load_edits(review)
    s = next(t for t in doc["tokens"] if t["k"] == "mark" and t["id"] == eid and t["e"] == "s")
    assert "c:#0000FF" in s["s"]
    ctx = revise.Ctx(None)
    runs = revise.parse_fragment("\\section{New Part}\n\\begin{itemize}\n\\item one\n\\end{itemize}", ctx)
    kinds = [t["k"] for t in runs]
    assert "h" in kinds and "list" in kinds and "item" in kinds
    assert next(t for t in runs if t["k"] == "h")["num"] == ""


# ---------------------------------------------------------------------------------------------
# the inbox: many targets in one gesture, clearing, and what apply marks as done
# ---------------------------------------------------------------------------------------------
def test_decide_takes_several_targets_and_clear_undoes_a_choice(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["One of the central aims", "A central aim"],
                                          ["Authors describe", "Writers describe"]])
    a, b = load_edits(review)
    assert revise.main(["-d", str(review), "decide", a, b, "keep"]) == 0
    st = revise.status(revise.Review(review), words_now=0)
    assert st["groups"][a]["choice"] == "keep" and st["groups"][b]["choice"] == "keep"
    assert revise.main(["-d", str(review), "decide", a, "clear"]) == 0
    st = revise.status(revise.Review(review), words_now=0)
    assert st["groups"][a]["choice"] is None and st["counts"]["applied"]["unreviewed"] == 1
    assert revise.main(["-d", str(review), "decide", a, "accept"]) != 0      # wrong verb for an applied cut
    assert not (review / ".inbox.lock").exists()


def test_apply_marks_only_the_operations_it_read(paper: Path, review: Path, monkeypatch):
    edit_intro_as_applied(paper, review, [[INTRO_SENT_OLD, INTRO_SENT_NEW]])
    (eid,) = load_edits(review)
    decide(review, eid, "revert")
    real = revise._transition

    def late_click(*a, **k):                     # a click that lands while apply is running
        revise.main(["-d", str(review), "decide", eid, "keep"])
        monkeypatch.setattr(revise, "_transition", real)
        return real(*a, **k)

    monkeypatch.setattr(revise, "_transition", late_click)
    apply(review)
    ops = revise.read_jsonl(review / "inbox.jsonl")
    assert [o["status"] for o in ops] == ["applied", "pending"]
    st = revise.status(revise.Review(review), words_now=0)
    assert st["groups"][eid]["choice"] == "keep" and st["groups"][eid]["pending"] is True


# ---------------------------------------------------------------------------------------------
# found by the audit
# ---------------------------------------------------------------------------------------------
def test_a_stored_offset_is_trusted_only_with_its_context(paper: Path, review: Path):
    method = paper / "method.tex"
    base = "\\section{Method}\nWe ran it. Then we ran it again.\n"
    method.write_text(base)
    (review / "m.base.tex").write_text(base)
    method.write_text(base.replace("ran it again.", "ran it."))
    (review / "m.json").write_text(json.dumps([["ran it again.", "ran it."]]))
    assert revise.main(["-d", str(review), "import-edits", "--file", "method.tex", "--edits", str(review / "m.json"),
                      "--base-file", str(review / "m.base.tex"), "--no-words"]) == 0
    (eid,) = load_edits(review)
    text = method.read_text()
    d = text.rindex("ran it.") - text.index("ran it.")
    # a co-author adds exactly d characters above: the stored offset now holds the OTHER "ran it."
    method.write_text("%" + "x" * (d - 2) + "\n" + text)
    decide(review, eid, "revert")
    apply(review)
    assert method.read_text().endswith("We ran it. Then we ran it again.\n")


def test_accepting_a_proposal_keeps_a_contained_cut_hidden_even_if_its_text_survives(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    (inner,) = load_edits(review)
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "shorter", "edits": [{"file": "intro.tex",
        "old": "One of the central aims of a survey is to organize the work that came before it.",
        "new": "One of the central aims of a survey is to organize it."}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    decide(review, "P01", "accept")
    apply(review)
    assert load_edits(review)[inner].get("inside") == "P01"
    decide(review, "P01", "reject")
    apply(review)
    e = load_edits(review)[inner]
    assert e.get("inside") is None and (paper / "intro.tex").read_text()[e["start"]:e["end"]] == "to organize"


def test_rejecting_the_host_brings_the_inner_decision_back_into_the_projection(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    (inner,) = load_edits(review)
    decide(review, inner, "revert")                      # decided, then hidden by the proposal below
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "cut", "edits": [{"file": "intro.tex",
        "old": "One of the central aims of a survey is to organize the work that came before it.\n", "new": ""}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    rows = revise.read_jsonl(review / "edits.jsonl")
    for r in rows:
        r["words"] = -3 if r["id"] == inner else -15
    revise.write_jsonl(review / "edits.jsonl", rows)
    decide(review, "P01", "accept")
    apply(review)
    assert load_edits(review)[inner]["inside"] == "P01"
    decide(review, "P01", "reject")
    st = revise.status(revise.Review(review), words_now=100)
    assert st["groups"][inner]["moot"] is None
    assert st["projected"] == 100 + 15 + 3
    apply(review)
    assert "One of the central aims of a survey is to better organize the work" in (paper / "intro.tex").read_text()


def test_render_includes_main_file_text_and_skips_the_author_block(review: Path):
    toks = revise.render(revise.Review(review))["tokens"]
    text = all_text(toks)
    assert "Main-file text renders too." in text
    assert "Secret" not in text
    title = [t for t in toks if t["k"] == "h" and t["level"] == 0]
    assert title and "A Fixture Paper about Widget" in "".join(r.get("v", "") for r in title[0]["runs"])
    intro = next(t for t in toks if t["k"] == "r" and "central aims" in t["v"])
    assert intro["file"] == "intro.tex" and intro["zone"] == "body"
    app = next(t for t in toks if t["k"] == "r" and "Appendix text" in t["v"])
    assert app["zone"] == "appendix"


def test_edits_cannot_point_outside_the_paper(paper: Path, review: Path):
    (paper.parent / "outside.tex").write_text("Do not touch me.\n")
    for f in ("../outside.tex", str(paper.parent / "outside.tex"), "main.aux"):
        props = review / "p.json"
        props.write_text(json.dumps([{"title": "bad", "edits": [{"file": f, "old": "Do not touch me.", "new": ""}]}]))
        assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) != 0


def test_apply_keeps_file_mode_and_line_endings(paper: Path, review: Path):
    intro = paper / "intro.tex"
    base = intro.read_text().replace("\n", "\r\n")
    (review / "crlf.base.tex").write_bytes(base.encode())
    intro.write_bytes(base.replace("to better organize", "to organize").encode())
    intro.chmod(0o644)
    (review / "crlf.json").write_text(json.dumps([["to better organize", "to organize"]]))
    assert revise.main(["-d", str(review), "import-edits", "--file", "intro.tex", "--edits", str(review / "crlf.json"),
                      "--base-file", str(review / "crlf.base.tex"), "--no-words"]) == 0
    (eid,) = load_edits(review)
    before = intro.read_bytes()
    assert b"\r\n" in before
    decide(review, eid, "revert")
    apply(review)
    decide(review, eid, "keep")
    apply(review)
    assert intro.read_bytes() == before
    assert intro.stat().st_mode & 0o777 == 0o644


def test_importing_a_file_twice_is_refused(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    assert revise.main(["-d", str(review), "import-edits", "--file", "intro.tex", "--edits", str(review / "intro.edits.json"),
                      "--base-file", str(review / "intro.base.tex"), "--no-words"]) != 0


def test_import_diff_turns_a_git_change_into_reversible_cuts(paper: Path, review: Path):
    import subprocess
    git = lambda *a: subprocess.run(["git", *a], cwd=paper, check=True, capture_output=True)
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    intro = paper / "intro.tex"
    original = intro.read_text()
    intro.write_text(original.replace("to better organize", "to organize").replace("a second paragraph", "another paragraph"))
    main = paper / "main.tex"
    main_original = main.read_text()
    main.write_text(main_original.replace("\\documentclass{article}", "\\documentclass[11pt]{article}"))
    assert revise.main(["-d", str(review), "import-diff", "--base", "HEAD", "--no-words"]) == 0
    eds = revise.read_jsonl(review / "edits.jsonl")
    # The preamble change is part of the revision too: imported, and shown as source because
    # the paper view cannot draw it (reconcile needs it in the record; see the preamble test).
    assert sorted(e["file"] for e in eds) == ["intro.tex", "intro.tex", "main.tex"]
    rendered = revise.render(revise.Review(review))["edits"]
    assert [e["source"] for e in rendered.values() if e["file"] == "main.tex"] == [True]
    assert not any(e["source"] for e in rendered.values() if e["file"] == "intro.tex")
    for e in eds:
        decide(review, e["id"], "revert")
    apply(review)
    assert intro.read_text() == original and main.read_text() == main_original



# ---------------------------------------------------------------------------------------------
# found by the follow-up audit
# ---------------------------------------------------------------------------------------------
def test_file_aliases_name_one_file(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    assert {e["file"] for e in load_edits(review).values()} == {"intro.tex"}
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "alias", "edits": [{"file": "./sub/../intro.tex", "old": "Authors describe", "new": "Writers describe"}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    assert {e["file"] for e in load_edits(review).values()} == {"intro.tex"}
    assert revise.main(["-d", str(review), "import-edits", "--file", "./intro.tex", "--edits", str(review / "intro.edits.json"),
                      "--base-file", str(review / "intro.base.tex"), "--no-words"]) != 0


def test_a_hidden_edit_is_moot_until_its_host_returns_to_the_side_that_held_it(paper: Path, review: Path):
    intro = paper / "intro.tex"
    sent = "One of the central aims of a survey is to better organize the work that came before it."
    s0 = intro.read_text().index(sent)
    rows = [
        {"id": "P01.1", "group": "P01", "kind": "proposed", "file": "intro.tex", "old": "ORIGINAL.", "new": sent,
         "side": "new", "start": s0, "end": s0 + len(sent), "before": "", "after": "", "words": -5},
        {"id": "A001", "group": "A001", "kind": "applied", "file": "intro.tex", "old": "x", "new": "y", "side": "new",
         "start": None, "end": None, "inside": "P01", "host": "P01.1", "host_side": "new", "rel": 0, "words": -1},
    ]
    revise.write_jsonl(review / "edits.jsonl", rows)
    (review / "groups.json").write_text(json.dumps([{"id": "P01", "kind": "proposed", "title": "t", "why": ""},
                                                    {"id": "A001", "kind": "applied", "title": "", "why": ""}]))
    decide(review, "A001", "revert")
    decide(review, "P01", "reject")             # the host leaves the side that held A001: still hidden
    st = revise.status(revise.Review(review), words_now=100)
    assert st["groups"]["A001"]["moot"] == "P01"
    decide(review, "P01", "accept")             # the host stays on that side: A001's own decision counts
    st = revise.status(revise.Review(review), words_now=100)
    assert st["groups"]["A001"]["moot"] is None


def test_proposal_ids_must_be_plain(paper: Path, review: Path):
    for bad in ("-x", "sec:5", "a b", "x\u0001y"):
        props = review / "p.json"
        props.write_text(json.dumps([{"id": bad, "title": "t", "edits": [{"file": "intro.tex", "old": "Authors describe", "new": "Writers describe"}]}]))
        assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) != 0



# ---------------------------------------------------------------------------------------------
# found by the final audit
# ---------------------------------------------------------------------------------------------
@pytest.mark.skipif(not HAS_TEXCOUNT, reason="texcount not installed")
def test_a_file_included_through_an_alias_still_counts(paper: Path, review: Path):
    (paper / "sub").mkdir()
    main = paper / "main.tex"
    main.write_text(main.read_text().replace("\\input{intro}", "\\input{sub/../intro}"))
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "t", "edits": [{"file": "intro.tex", "old": "Authors describe", "new": "Writers describe and list"}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props)]) == 0
    e = load_edits(review)["P01.1"]
    assert e["counted"] is True and e["words"] == 2


def test_a_numeric_proposal_id_is_refused(paper: Path, review: Path):
    props = review / "p.json"
    props.write_text(json.dumps([{"id": 1, "title": "t", "edits": [{"file": "intro.tex", "old": "Authors describe", "new": "Writers describe"}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) != 0


# ---------------------------------------------------------------------------------------------
# reconcile: git is the authority (Joseph, 2026-11-26)
# ---------------------------------------------------------------------------------------------
def _repo(paper: Path):
    import subprocess
    git = lambda *a: subprocess.run(["git", *a], cwd=paper, check=True, capture_output=True)
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    return git


def test_reconcile_passes_when_the_records_reproduce_the_base(paper: Path, review: Path):
    _repo(paper)
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    # The edits, reverse-applied, must give back exactly what git holds at HEAD.
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0


def test_reconcile_fails_when_the_paper_moved_outside_the_review(paper: Path, review: Path):
    _repo(paper)
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    # Someone edits the paper directly — an Overleaf pull, a hand fix. The
    # records no longer account for the whole difference from the base.
    intro = paper / "intro.tex"
    intro.write_text(intro.read_text() + "\nA sentence nobody recorded.\n")
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) != 0


def test_reconcile_fails_against_the_wrong_base(paper: Path, review: Path):
    git = _repo(paper)
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-aqm", "second")
    # HEAD is now the trimmed text, so reverse-applying the cuts overshoots it.
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) != 0


def test_reconcile_ignores_cuts_the_author_reverted(paper: Path, review: Path):
    _repo(paper)
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"],
                                          ["a second paragraph", "another paragraph"]])
    eds = sorted(load_edits(review))
    decide(review, eds[0], "revert")
    apply(review)
    # One cut is back to base text, the other still trimmed. Both ways the
    # records account for the whole difference from HEAD.
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0


def test_reconcile_refuses_while_a_proposal_is_applied(paper: Path, review: Path):
    _repo(paper)
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "tighten", "edits": [
        {"file": "intro.tex", "old": "Authors describe", "new": "Writers describe"}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    gid = next(e["group"] for e in load_edits(review).values() if e["kind"] == "proposed")
    decide(review, gid, "accept")
    apply(review)
    # The proposal's text is in no revision of the base, so the check is not
    # meaningful and must say so rather than report a confusing difference.
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) != 0


# ---------------------------------------------------------------------------------------------
# [A] the author's own wording, as a third option beside keep/revert
# ---------------------------------------------------------------------------------------------
def amend(review: Path, eid: str, text: str, by: str = "user") -> int:
    return revise.main(["-d", str(review), "amend", eid, "--text", text, "--by", by])


def test_amend_puts_the_authors_wording_in_a_cut_that_is_live(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    assert amend(review, eid, "to arrange") == 0
    apply(review)
    intro = (paper / "intro.tex").read_text()
    assert "to arrange" in intro and "to organize" not in intro
    # It is the cut's new side now, so the machinery sees one decision, not two.
    e = load_edits(review)[eid]
    assert e["new"] == "to arrange" and e["side"] == "new"


def test_amending_keeps_what_the_agent_had_written(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    amend(review, eid, "to arrange")
    apply(review)
    e = load_edits(review)[eid]
    # old is still the paper's original, and the agent's wording is kept for the audit.
    assert e["old"] == "to better organize"
    assert e["new_was"] == "to organize"


def test_reverting_an_amended_cut_restores_the_original_not_the_amendment(paper: Path, review: Path):
    original = (paper / "intro.tex").read_text()
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    amend(review, eid, "to arrange")
    apply(review)
    decide(review, eid, "revert")
    apply(review)
    assert (paper / "intro.tex").read_text() == original


def test_amending_a_reverted_cut_changes_no_file_until_it_is_kept(paper: Path, review: Path):
    original = (paper / "intro.tex").read_text()
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    apply(review)
    assert amend(review, eid, "to arrange") == 0
    apply(review)
    assert (paper / "intro.tex").read_text() == original   # still on the old side
    decide(review, eid, "keep")
    apply(review)
    assert "to arrange" in (paper / "intro.tex").read_text()


def test_amend_rejects_an_unknown_edit(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    assert amend(review, "NOPE", "x") != 0


def test_amending_twice_keeps_the_agents_original_not_the_first_amendment(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    amend(review, eid, "to arrange")
    apply(review)
    amend(review, eid, "to order")
    apply(review)
    e = load_edits(review)[eid]
    assert e["new"] == "to order" and e["new_was"] == "to organize"


# What the author types is raw LaTeX, but the easiest thing to copy is the
# rendered page. Wording copied that way once reached a paper as
# "literature.In a survey of 816 authors, 81% reported ... [34]." — the bare %
# commented out the rest of the line. amend checks it before queueing it.
CITED = "Authors describe \\emph{methods} and \\cpt{results}~\\cite{k1,k2}"


def amend_ops(review: Path) -> list[dict]:
    return [o for o in revise.Review(review).inbox() if o.get("op") == "amend"]


def test_amend_refuses_a_bare_percent(paper: Path, review: Path, capsys):
    gid = a_proposal(review, old=CITED, new="")
    assert amend(review, f"{gid}.1", "Authors report 81% of results~\\cite{k1,k2}") != 0
    assert "\\%" in capsys.readouterr().err
    assert not amend_ops(review)


def test_amend_refuses_a_citation_number_copied_from_the_page(paper: Path, review: Path, capsys):
    gid = a_proposal(review, old=CITED, new="")
    assert amend(review, f"{gid}.1", "Authors describe methods and results [1, 2]") != 0
    assert "\\cite{k1,k2}" in capsys.readouterr().err   # it names the keys to use
    assert not amend_ops(review)


def test_amend_refuses_braces_that_no_longer_balance(paper: Path, review: Path):
    gid = a_proposal(review, old=CITED, new="")
    assert amend(review, f"{gid}.1", "Authors describe \\emph{methods~\\cite{k1,k2}") != 0
    assert not amend_ops(review)


def test_amend_takes_valid_latex_with_an_escaped_percent_and_a_cite(paper: Path, review: Path):
    gid = a_proposal(review, old=CITED, new="")
    assert amend(review, f"{gid}.1", "Authors describe 81\\% of \\emph{methods}~\\cite{k1,k2}") == 0
    assert amend_ops(review)[-1]["args"]["text"] == "Authors describe 81\\% of \\emph{methods}~\\cite{k1,k2}"


def test_amend_keeps_the_whitespace_at_the_edges_of_the_span(paper: Path, review: Path):
    # The span starts with a space the author cannot see in the box, and a
    # newline they leave at the end could open a paragraph after the span.
    gid = a_proposal(review, old=" to better organize the work", new="")
    assert amend(review, f"{gid}.1", "to arrange the work\n") == 0
    assert amend_ops(review)[-1]["args"]["text"] == " to arrange the work"
    decide(review, gid, "accept")
    apply(review)
    assert "survey is to arrange the work that came" in (paper / "intro.tex").read_text()


def test_amending_an_insertion_keeps_its_blank_lines(paper: Path, review: Path):
    props = review / "ins.json"
    props.write_text(json.dumps([{"title": "add", "why": "x", "edits": [
        {"file": "intro.tex", "before": "\\rev{A highlighted", "insert": "A new paragraph.\n\n"}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    eid = next(e["id"] for e in load_edits(review).values() if e["kind"] == "proposed")
    assert amend(review, eid, "A shorter one.\n\n") == 0
    assert amend_ops(review)[-1]["args"]["text"] == "A shorter one.\n\n"


def test_an_empty_amendment_is_still_a_deletion(paper: Path, review: Path):
    gid = a_proposal(review, old=" to better organize the work", new=" to sort the work")
    assert amend(review, f"{gid}.1", "") == 0
    assert amend_ops(review)[-1]["args"]["text"] == ""


def test_the_page_shows_a_queued_amendment_before_it_is_written(paper: Path, review: Path):
    # Drawn from the records alone, "Use this" looked like it did nothing until
    # Write to paper, and the author saved the same wording four times.
    gid = a_proposal(review)
    eid = f"{gid}.1"
    assert amend(review, eid, "People describe") == 0
    e = revise.render(revise.Review(review))["edits"][eid]
    assert e["new_src"] == "People describe" and e["amend_pending"] is True
    assert e["new_was"] == "Writers describe"                  # the agent's wording, still shown
    assert load_edits(review)[eid]["new"] == "Writers describe"  # nothing written yet
    apply(review)
    e = revise.render(revise.Review(review))["edits"][eid]
    assert e["new_src"] == "People describe" and e["amend_pending"] is False


def test_state_names_queued_amendments_so_the_page_knows_to_redraw(paper: Path, review: Path):
    gid = a_proposal(review)
    eid = f"{gid}.1"
    assert revise.status(revise.Review(review))["amends_pending"] == {}
    amend(review, eid, "People describe")
    op = amend_ops(review)[-1]["id"]
    assert revise.status(revise.Review(review))["amends_pending"] == {eid: op}
    apply(review)
    assert revise.status(revise.Review(review))["amends_pending"] == {}


# ---------------------------------------------------------------------------------------------
# [B] comments on a proposal, for the agent to revise it
# ---------------------------------------------------------------------------------------------
def a_proposal(review: Path, old: str = "Authors describe", new: str = "Writers describe") -> str:
    props = review / "p.json"
    props.write_text(json.dumps([{"title": "tighten", "why": "wordy",
                                  "edits": [{"file": "intro.tex", "old": old, "new": new}]}]))
    assert revise.main(["-d", str(review), "propose", "--json", str(props), "--no-words"]) == 0
    return next(e["group"] for e in load_edits(review).values() if e["kind"] == "proposed")


def threads(review: Path) -> list[dict]:
    rv = revise.Review(review)
    return [o for o in rv.inbox() if o.get("op") == "comment"]


def test_a_comment_opens_a_thread_on_the_proposal(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    gid = a_proposal(review)
    assert revise.main(["-d", str(review), "comment", gid, "--text", "too blunt, keep the hedge"]) == 0
    t = threads(review)
    assert len(t) == 1 and t[0]["target"] == gid
    assert t[0]["args"]["text"] == "too blunt, keep the hedge"
    assert t[0]["status"] == "pending"


def test_apply_does_not_swallow_an_open_thread(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    gid = a_proposal(review)
    revise.main(["-d", str(review), "comment", gid, "--text", "needs work"])
    apply(review)
    # A comment is not a decision: apply must leave it open for the agent.
    assert threads(review)[0]["status"] == "pending"


def test_threads_lists_what_the_agent_has_to_answer(paper: Path, review: Path, capsys):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    gid = a_proposal(review)
    revise.main(["-d", str(review), "comment", gid, "--text", "keep the hedge"])
    capsys.readouterr()
    assert revise.main(["-d", str(review), "threads"]) == 0
    out = capsys.readouterr().out
    assert gid in out and "keep the hedge" in out


def test_a_reply_can_resolve_the_thread(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    gid = a_proposal(review)
    revise.main(["-d", str(review), "comment", gid, "--text", "keep the hedge"])
    tid = threads(review)[0]["id"]
    assert revise.main(["-d", str(review), "reply", tid, "--text", "re-proposed as P02", "--resolve"]) == 0
    assert threads(review)[0]["status"] == "resolved"
    rv = revise.Review(review)
    replies = [o for o in rv.inbox() if o.get("op") == "reply"]
    assert len(replies) == 1 and replies[0]["target"] == tid


def test_an_unresolved_reply_leaves_the_thread_open(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    gid = a_proposal(review)
    revise.main(["-d", str(review), "comment", gid, "--text", "why?"])
    tid = threads(review)[0]["id"]
    revise.main(["-d", str(review), "reply", tid, "--text", "because X"])
    assert threads(review)[0]["status"] == "pending"


def test_comment_refuses_a_group_that_is_not_there(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    assert revise.main(["-d", str(review), "comment", "NOPE", "--text", "x"]) != 0


def test_status_counts_open_threads(paper: Path, review: Path, capsys):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    gid = a_proposal(review)
    revise.main(["-d", str(review), "comment", gid, "--text", "keep the hedge"])
    capsys.readouterr()
    revise.main(["-d", str(review), "status"])
    assert "1 open thread" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------
# found by the Codex audit of [A]/[B]/[C]
# ---------------------------------------------------------------------------------------------
def test_an_amendment_alone_counts_as_work_waiting_to_be_written(paper: Path, review: Path):
    # The page enables "Write to paper" from status.pending, which only counted
    # side transitions. An amendment changes no side, so rewording an already
    # live cut left the op stranded in the inbox with the button greyed out.
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    apply(review)
    assert revise.status(revise.Review(review))["pending"] == 0
    amend(review, eid, "to arrange")
    st = revise.status(revise.Review(review))
    assert st["pending"] >= 1
    assert st["groups"][eid]["pending"] is True


def test_amending_an_edit_hidden_inside_a_proposal_is_refused_when_queued(paper: Path, review: Path):
    # A hidden edit comes back only when its host's text still matches
    # cur_text(x) at rel, so rewriting `new` while it is hidden would strand
    # it. Refused at queue time, so the operation never reaches the inbox.
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    live = "One of the central aims of a survey is to organize the work that came before it."
    gid = a_proposal(review, old=live, new="A survey organizes prior work.")
    decide(review, gid, "accept")
    apply(review)
    assert load_edits(review)[eid].get("inside") == gid

    assert amend(review, eid, "to arrange") != 0
    assert not [o for o in revise.Review(review).inbox() if o.get("op") == "amend"]


def test_an_amendment_on_a_hidden_edit_never_blocks_the_way_back(paper: Path, review: Path):
    # The first fix raised inside apply, which deadlocked the author: the
    # rejection that would unhide the edit could not be applied either. An
    # amendment that slips in anyway (another tab, a direct API call) must
    # WAIT, not refuse.
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    live = "One of the central aims of a survey is to organize the work that came before it."
    gid = a_proposal(review, old=live, new="A survey organizes prior work.")
    decide(review, gid, "accept")
    apply(review)

    # Queue it the way a racing tab would, bypassing the queue-time check.
    rv = revise.Review(review)
    inbox = rv.inbox()
    inbox.append({"id": "op-9999", "at": revise.now(), "by": "user", "op": "amend",
                  "target": eid, "args": {"text": "to arrange"}, "note": None, "status": "pending"})
    revise.write_jsonl(rv.inbox_path, inbox)

    # The documented way back must still work.
    decide(review, gid, "reject")
    apply(review)
    e = load_edits(review)[eid]
    assert e.get("inside") in (None, "")           # the edit came back
    assert e["new"] == "to arrange"                # and the amendment landed with it
    assert "to arrange" in (paper / "intro.tex").read_text()


def test_a_deferred_amendment_leaves_edits_untouched_until_it_can_run(paper: Path, review: Path):
    # Codex was right that the old test never queued one. While the edit is
    # hidden, apply must change nothing about it and must keep the operation
    # pending rather than consuming it.
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    live = "One of the central aims of a survey is to organize the work that came before it."
    gid = a_proposal(review, old=live, new="A survey organizes prior work.")
    decide(review, gid, "accept")
    apply(review)

    rv = revise.Review(review)
    inbox = rv.inbox()
    inbox.append({"id": "op-9999", "at": revise.now(), "by": "user", "op": "amend",
                  "target": eid, "args": {"text": "to arrange"}, "note": None, "status": "pending"})
    revise.write_jsonl(rv.inbox_path, inbox)

    before = load_edits(review)[eid]["new"]
    apply(review)                                   # must not raise
    assert load_edits(review)[eid]["new"] == before  # nothing rewritten while hidden
    op = next(o for o in revise.Review(review).inbox() if o["id"] == "op-9999")
    assert op["status"] == "pending"                 # still owed, not swallowed


# ---------------------------------------------------------------------------------------------
# the record of the author's judgements: notes on a decision, and `history`
# ---------------------------------------------------------------------------------------------
def note(review: Path, gid: str, text: str) -> int:
    return revise.main(["-d", str(review), "note", gid, "--text", text])


def test_a_note_records_why_after_the_decision_is_made(paper: Path, review: Path):
    # Attached afterwards, not before: saying why must never stand between the
    # author and the next decision.
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    assert note(review, eid, "the hedge was load-bearing") == 0
    st = revise.status(revise.Review(review))
    assert st["groups"][eid]["note"] == "the hedge was load-bearing"
    assert st["groups"][eid]["choice"] == "revert"   # the decision is untouched


def test_a_note_survives_apply(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    note(review, eid, "keep the hedge")
    apply(review)
    assert revise.status(revise.Review(review))["groups"][eid]["note"] == "keep the hedge"


def test_a_later_note_replaces_an_earlier_one(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    note(review, eid, "first thought")
    note(review, eid, "actually: the hedge was load-bearing")
    assert revise.status(revise.Review(review))["groups"][eid]["note"] == "actually: the hedge was load-bearing"


def test_note_refuses_a_group_that_is_not_there(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    assert note(review, "NOPE", "x") != 0


def test_history_reads_the_judgements_back(paper: Path, review: Path, capsys):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"],
                                          ["a second paragraph", "another paragraph"]])
    a, b = sorted(load_edits(review))
    decide(review, a, "keep")
    decide(review, b, "revert")
    note(review, b, "the rhythm needed the longer phrase")
    capsys.readouterr()
    assert revise.main(["-d", str(review), "history"]) == 0
    out = capsys.readouterr().out
    assert a in out and b in out
    assert "keep" in out and "revert" in out
    assert "the rhythm needed the longer phrase" in out
    # the text that changed, so a decision can be read without the paper open
    assert "to organize" in out


def test_history_can_show_only_the_disagreements(paper: Path, review: Path, capsys):
    # What a later pass actually needs: where the author overruled the agent.
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"],
                                          ["a second paragraph", "another paragraph"]])
    a, b = sorted(load_edits(review))
    decide(review, a, "keep")
    decide(review, b, "revert")
    capsys.readouterr()
    revise.main(["-d", str(review), "history", "--only", "revert,reject"])
    out = capsys.readouterr().out
    assert b in out and a not in out


def test_history_json_is_machine_readable(paper: Path, review: Path, capsys):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    note(review, eid, "keep the hedge")
    capsys.readouterr()
    revise.main(["-d", str(review), "history", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["target"] == eid
    assert rows[0]["choice"] == "revert"
    assert rows[0]["note"] == "keep the hedge"
    assert rows[0]["old"] == "to better organize"
    assert rows[0]["new"] == "to organize"


def test_history_is_quiet_when_nothing_has_been_decided(paper: Path, review: Path, capsys):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    capsys.readouterr()
    assert revise.main(["-d", str(review), "history"]) == 0
    assert "no decisions" in capsys.readouterr().out.lower()


# ---------------------------------------------------------------------------------------------
# rounds: a later pass sees what the author already decided, and must renegotiate to revisit it
# ---------------------------------------------------------------------------------------------
def round_two(paper: Path, prev: Path, tmp_path: Path) -> Path:
    """A second review folder over the same paper, linked to the first."""
    d = tmp_path / "trim-2"
    assert revise.main(["-d", str(d), "init", "--paper", str(paper), "--budget", "100",
                      "--title", "round 2", "--previous", str(prev)]) == 0
    return d


def test_init_records_the_previous_round(paper: Path, review: Path, tmp_path: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    d = round_two(paper, review, tmp_path)
    cfg = json.loads((d / "review.json").read_text())
    assert cfg["previous"]
    assert (d / cfg["previous"]).resolve() == review.resolve()


def test_init_refuses_a_previous_that_is_not_a_review(paper: Path, review: Path, tmp_path: Path):
    assert revise.main(["-d", str(tmp_path / "x"), "init", "--paper", str(paper), "--budget", "100",
                      "--previous", str(tmp_path / "nowhere")]) != 0


def test_history_chain_reaches_back_through_the_rounds(paper: Path, review: Path, tmp_path: Path, capsys):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    apply(review)
    d = round_two(paper, review, tmp_path)
    capsys.readouterr()
    revise.main(["-d", str(d), "history", "--chain"])
    out = capsys.readouterr().out
    assert eid in out and "revert" in out       # the earlier round's decision is visible


def test_proposing_what_the_author_already_restored_is_refused(paper: Path, review: Path, tmp_path: Path, capsys):
    # The whole point: a later pass must not re-propose a cut that was turned
    # down, whether or not the author said why.
    original = "to better organize"
    edit_intro_as_applied(paper, review, [[original, "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    apply(review)                                # the paper holds `original` again
    d = round_two(paper, review, tmp_path)

    props = d / "p.json"
    props.write_text(json.dumps([{"title": "same cut again",
                                  "edits": [{"file": "intro.tex", "old": original, "new": "to organize"}]}]))
    capsys.readouterr()
    assert revise.main(["-d", str(d), "propose", "--json", str(props), "--no-words"]) != 0
    err = capsys.readouterr().err
    assert eid in err and "revert" in err        # it names the decision it would overturn


def test_a_renegotiation_is_allowed_and_carries_the_old_verdict(paper: Path, review: Path, tmp_path: Path):
    original = "to better organize"
    edit_intro_as_applied(paper, review, [[original, "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    note(review, eid, "the hedge was load-bearing")
    apply(review)
    d = round_two(paper, review, tmp_path)

    # Enough genuinely new cuts to stay under the 8% rate.
    again = {"title": "ask again", "reconsider": True,
             "why": "we are 400 words over and this is the least costly",
             "edits": [{"file": "intro.tex", "old": original, "new": "to organize"}]}
    assert _propose(d, [again, *_fresh(paper, 12)]) == 0
    g = next(g for g in revise.Review(d).groups() if g["kind"] == "proposed")
    assert g["reconsiders"]["choice"] == "revert"
    assert g["reconsiders"]["note"] == "the hedge was load-bearing"
    assert g["reconsiders"]["target"] == eid


def _settled(paper: Path, review: Path, pairs: list[list[str]]) -> None:
    """Make a round-1 decision against every pair, so each span is defended."""
    edit_intro_as_applied(paper, review, pairs)
    for eid in load_edits(review):
        decide(review, eid, "revert")
    apply(review)


def _propose(d: Path, specs: list[dict], name: str = "p.json") -> int:
    f = d / name
    f.write_text(json.dumps(specs))
    return revise.main(["-d", str(d), "propose", "--json", str(f), "--no-words"])


_filler_used = 0


def _fresh(paper: Path, n: int) -> list[dict]:
    """n proposals that touch nothing previously decided.

    Written into the paper first, because `propose` only accepts a span that
    is actually live and unique in the file.
    """
    global _filler_used
    m = paper / "method.tex"
    lines, specs = [], []
    for i in range(_filler_used, _filler_used + n):
        lines.append(f"Filler sentence {i} concerning widgets and their uses.")
        specs.append({"title": f"fresh {i}", "edits": [
            {"file": "method.tex", "old": f"sentence {i} concerning widgets", "new": f"sentence {i}"}]})
    _filler_used += n
    m.write_text(m.read_text() + "\n" + "\n".join(lines) + "\n")
    return specs


def test_the_reconsider_limit_is_a_rate_not_a_count(paper: Path, review: Path, tmp_path: Path, capsys):
    # 8% of everything proposed: a pass over a whole paper may reopen more
    # than a pass over one section, because it is proposing more.
    _settled(paper, review, [["to better organize", "to organize"]])
    d = round_two(paper, review, tmp_path)
    again = {"title": "ask again", "reconsider": True, "why": "over budget",
             "edits": [{"file": "intro.tex", "old": "to better organize", "new": "to organize"}]}

    # 1 reconsider among 12 proposals is 8.3% — over the line.
    capsys.readouterr()
    assert _propose(d, [again, *_fresh(paper, 11)]) != 0
    err = capsys.readouterr().err
    assert "8%" in err


def test_a_big_enough_pass_earns_its_reconsider(paper: Path, review: Path, tmp_path: Path):
    _settled(paper, review, [["to better organize", "to organize"]])
    d = round_two(paper, review, tmp_path)
    again = {"title": "ask again", "reconsider": True, "why": "over budget",
             "edits": [{"file": "intro.tex", "old": "to better organize", "new": "to organize"}]}
    # 1 of 13 is 7.7% — under the line.
    assert _propose(d, [again, *_fresh(paper, 12)]) == 0


def test_the_rate_counts_the_whole_round_not_one_call(paper: Path, review: Path, tmp_path: Path, capsys):
    # Otherwise the limit is bypassed by proposing one reconsider at a time.
    _settled(paper, review, [["to better organize", "to organize"],
                             ["a second paragraph", "another paragraph"]])
    d = round_two(paper, review, tmp_path)
    a = {"title": "again a", "reconsider": True, "why": "over budget",
         "edits": [{"file": "intro.tex", "old": "to better organize", "new": "to organize"}]}
    b = {"title": "again b", "reconsider": True, "why": "over budget",
         "edits": [{"file": "intro.tex", "old": "a second paragraph", "new": "another paragraph"}]}
    assert _propose(d, [a, *_fresh(paper, 12)], "p1.json") == 0        # 1 of 13, fine
    capsys.readouterr()
    assert _propose(d, [b], "p2.json") != 0                      # would be 2 of 14
    assert "8%" in capsys.readouterr().err


def test_a_fresh_cut_elsewhere_is_unaffected(paper: Path, review: Path, tmp_path: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    decide(review, eid, "revert")
    apply(review)
    d = round_two(paper, review, tmp_path)
    props = d / "p.json"
    props.write_text(json.dumps([{"title": "somewhere else",
                                  "edits": [{"file": "intro.tex", "old": "Authors describe", "new": "Writers describe"}]}]))
    assert revise.main(["-d", str(d), "propose", "--json", str(props), "--no-words"]) == 0


# ---------------------------------------------------------------------------------------------
# a general revision: the audit of 2026-11-29 (plans/2026-11-29-general-revision.plan.md).
# Each test is one of the probes that showed the tool assumed every change was a cut.
# ---------------------------------------------------------------------------------------------
def _props(review: Path, specs: list[dict], name: str = "p.json") -> int:
    f = review / name
    f.write_text(json.dumps(specs))
    return revise.main(["-d", str(review), "propose", "--json", str(f), "--no-words"])


REWORD = {"title": "v2", "why": "as asked", "edits": [{"file": "intro.tex", "old": "Authors describe", "new": "People describe"}]}


def test_P1_a_replacement_revises_an_accepted_proposal_over_the_same_span(paper: Path, review: Path):
    # The documented protocol: reject, write the rejection, propose the new wording. It used to
    # be refused with "overlaps proposal P01", so the agent amended instead.
    gid = a_proposal(review)
    decide(review, gid, "accept"); apply(review)
    decide(review, gid, "reject"); apply(review)
    assert _props(review, [{**REWORD, "replaces": gid}]) == 0
    groups = {g["id"]: g for g in revise.Review(review).groups()}
    new = next(g for g in groups if g != gid)
    assert groups[gid]["replaced_by"] == new and groups[new]["replaces"] == gid
    decide(review, new, "accept"); apply(review)
    assert "People describe" in (paper / "intro.tex").read_text()


def test_P1b_an_undecided_proposal_must_be_rejected_before_it_is_replaced(paper: Path, review: Path, capsys):
    gid = a_proposal(review)
    assert _props(review, [{**REWORD, "replaces": gid}]) != 0
    assert f"reject {gid}" in capsys.readouterr().err
    decide(review, gid, "reject")
    assert _props(review, [{**REWORD, "replaces": gid}]) == 0


def test_a_replacement_waits_for_the_rejection_to_be_written(paper: Path, review: Path, capsys):
    gid = a_proposal(review)
    decide(review, gid, "accept"); apply(review)
    decide(review, gid, "reject")                       # not written yet: the paper still has it
    assert _props(review, [{**REWORD, "replaces": gid}]) != 0
    assert "apply" in capsys.readouterr().err


def test_overlapping_a_rejected_proposal_says_how_to_revise_it(paper: Path, review: Path, capsys):
    gid = a_proposal(review)
    decide(review, gid, "reject")
    assert _props(review, [REWORD]) != 0
    assert f'"replaces": "{gid}"' in capsys.readouterr().err


def test_a_replaced_proposal_leaves_the_decisions_and_stays_in_the_record(paper: Path, review: Path, capsys):
    gid = a_proposal(review)
    assert revise.main(["-d", str(review), "comment", gid, "--text", "say people"]) == 0
    decide(review, gid, "reject")
    assert _props(review, [{**REWORD, "replaces": gid}]) == 0
    new = next(g["id"] for g in revise.Review(review).groups() if g["id"] != gid)
    st = revise.status(revise.Review(review), words_now=0)
    assert gid not in st["groups"] and st["counts"]["proposed"]["total"] == 1
    assert [t["on"] for t in st["groups"][new]["threads"]] == [gid]     # the thread moved with it
    assert gid + ".1" not in revise.render(revise.Review(review))["edits"]
    capsys.readouterr()
    assert revise.main(["-d", str(review), "decide", gid, "accept"]) != 0
    assert new in capsys.readouterr().err
    assert revise.main(["-d", str(review), "history"]) == 0
    assert f"replaced by {new}" in capsys.readouterr().out
    assert revise.main(["-d", str(review), "verify"]) == 0                 # closed is not stale


def test_P2_a_refused_addition_is_remembered_by_the_next_round(paper: Path, review: Path, tmp_path: Path, capsys):
    ins = [{"title": "add", "why": "x", "edits": [{"file": "intro.tex", "before": "\\rev{A highlighted", "insert": "A new claim. "}]}]
    assert _props(review, ins) == 0
    gid = revise.Review(review).groups()[-1]["id"]
    decide(review, gid, "reject"); apply(review)
    d = round_two(paper, review, tmp_path)
    capsys.readouterr()
    assert _props(d, ins) != 0
    err = capsys.readouterr().err
    assert "refused adding this text" in err and gid in err
    other = [{"title": "add", "why": "x", "edits": [{"file": "intro.tex", "before": "\\rev{A highlighted", "insert": "A different claim. "}]}]
    assert _props(d, other, "q.json") == 0


def test_a_replaced_proposal_is_not_a_verdict_for_the_next_round(paper: Path, review: Path, tmp_path: Path):
    # Its rejection was a step in revising it; the replacement carries the author's answer.
    ins = [{"title": "add", "why": "x", "edits": [{"file": "intro.tex", "before": "\\rev{A highlighted", "insert": "A new claim. "}]}]
    assert _props(review, ins) == 0
    gid = revise.Review(review).groups()[-1]["id"]
    decide(review, gid, "reject")
    again = [{"title": "add", "why": "x", "replaces": gid, "edits": [{"file": "intro.tex", "before": "\\rev{A highlighted", "insert": "A newer claim. "}]}]
    assert _props(review, again, "q.json") == 0
    d = round_two(paper, review, tmp_path)
    assert _props(d, ins) == 0


def test_P3_preamble_edits_are_imported_and_reconcile_passes(paper: Path, review: Path):
    _repo(paper)
    m = paper / "main.tex"
    m.write_text(m.read_text().replace("\\newcommand{\\sysname}{Widget}",
                                       "\\newcommand{\\sysname}{Gadget}\n\\newcommand{\\revone}[1]{#1}")
                 .replace("Main-file text renders too.", "Main-file text renders."))
    assert revise.main(["-d", str(review), "import-diff", "--base", "HEAD", "--no-words"]) == 0
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0
    eds = revise.render(revise.Review(review))["edits"].values()
    assert sorted(e["source"] for e in eds) == [False, True]
    src = next(e for e in eds if e["source"])
    assert src["new_runs"][0]["s"] == ["src"] and "\\revone" in src["new_runs"][0]["v"]


def test_P4_reconcile_keeps_crlf(paper: Path, review: Path):
    intro = paper / "intro.tex"
    intro.write_bytes(intro.read_bytes().replace(b"\n", b"\r\n"))
    _repo(paper)
    intro.write_bytes(intro.read_bytes().replace(b"Authors describe", b"Writers describe"))
    assert revise.main(["-d", str(review), "import-diff", "--base", "HEAD", "--files", "intro.tex", "--no-words"]) == 0
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0


def test_P5_without_texcount_word_deltas_are_left_empty(paper: Path, review: Path, monkeypatch):
    monkeypatch.setattr(revise.shutil, "which", lambda name: None)
    f = review / "p.json"
    f.write_text(json.dumps([REWORD]))
    assert revise.main(["-d", str(review), "propose", "--json", str(f)]) == 0
    assert all(e["words"] is None for e in load_edits(review).values())


def test_P6_a_bib_entry_is_an_edit_like_any_other(paper: Path, review: Path):
    bib = paper / "refs.bib"
    bib.write_text("@misc{k1, title={A}, note={81% of https://x.org/a%20b}}\n")
    m = paper / "main.tex"
    m.write_text(m.read_text().replace("\\end{document}", "\\bibliography{refs}\n\\end{document}"))
    # a % in a .bib is a character, not a comment: text after it is still matched
    spec = [{"title": "cite fix", "category": "fix", "why": "x", "edits": [
        {"file": "intro.tex", "old": "Authors describe", "new": "Writers describe"},
        {"file": "refs.bib", "old": "a%20b}}", "new": "a%20b}}\n@misc{k3, title={C}}"}]}]
    assert _props(review, spec) == 0
    gid = revise.Review(review).groups()[-1]["id"]
    rendered = revise.render(revise.Review(review))["edits"]
    assert rendered[f"{gid}.2"]["source"] and not rendered[f"{gid}.1"]["source"]
    decide(review, gid, "accept"); apply(review)
    assert "@misc{k3" in bib.read_text() and "Writers describe" in (paper / "intro.tex").read_text()
    assert revise.bib_files(revise.Review(review)) == ["refs.bib"]
    assert amend(review, f"{gid}.2", "a%20b}}\n@misc{k3, title={C}") != 0      # braces no longer balance
    assert amend(review, f"{gid}.2", "a%20b}}\n@misc{k3, title={D}}") == 0     # a % is fine in a .bib


def test_build_outputs_and_binaries_are_never_edits(paper: Path, review: Path):
    for f in ("main.aux", "images/fig.png", "main.pdf"):
        with pytest.raises(SystemExit):
            revise.Review(review).path(f)


def test_P8_a_proposal_has_no_default_category(paper: Path, review: Path):
    a_proposal(review)
    assert "category" not in revise.Review(review).groups()[-1]


# -- the renderer ------------------------------------------------------------------------------
def _toks(src: str, ctx=None) -> list[dict]:
    return [t for t in revise.Parser(src, ctx or revise.Ctx(None)).parse() if t["k"] == "r"]


def test_xcolor_draws_the_colour_not_its_name():
    ctx = revise.Ctx(None)
    ctx.colors["Mine"] = "#123456"
    assert [(t["v"], t["s"]) for t in _toks(r"\textcolor{blue}{hello} world", ctx)] == [("hello", ["c:#0000FF"]), (" world", [])]
    assert [(t["v"], t["s"]) for t in _toks(r"\colorbox{yellow}{x}", ctx)] == [("x", ["bg:#FFFF00"])]
    toks = _toks(r"{\color{Mine} red text} plain", ctx)
    assert toks[0]["s"] == ["c:#123456"] and toks[-1]["v"].strip() == "plain" and toks[-1]["s"] == []
    assert "color-mix" in _toks(r"\textcolor{Mine!40}{x}", ctx)[0]["s"][0]


def test_revision_markup_marks_deleted_text_as_deleted():
    seq = lambda src: [(t["v"], t["s"]) for t in _toks(src)]
    assert seq(r"\deleted{old words}") == [("old words", ["mk-del"])]
    assert seq(r"\added[id=R1]{new words}") == [("new words", ["mk-add"])]
    assert seq(r"\replaced{new}{old}") == [("old", ["mk-del"]), ("new", ["mk-add"])]
    assert seq(r"\sout{gone}") == [("gone", ["mk-del"])]
    dif = seq(r"\DIFaddbegin \DIFadd{a}\DIFaddend \DIFdelbegin \DIFdel{b}\DIFdelend")
    assert ("a", ["mk-add"]) in dif and ("b", ["mk-del"]) in dif
    assert "".join(v for v, _ in dif).replace(" ", "") == "ab"           # the markers print nothing
    assert seq(r"\hl{marked}") == [("marked", ["hl"])]


def test_a_papers_own_macro_is_expanded_only_when_its_body_is_readable(paper: Path, review: Path):
    m = paper / "main.tex"
    m.write_text(m.read_text().replace("\\begin{document}", (
        "\\definecolor{RevOne}{HTML}{67308A}\n"
        "\\newcommand{\\DW}[1]{\\textcolor{red}{#1}}\n"
        "\\newcommand{\\chip}[2]{\\tikz{\\node[fill=#1] (chip) {#2};}}\n"
        "\\newcommand{\\cpt}[1]{\\chip{RevOne}{#1}}\n"
        "\\newcommand{\\triple}[3]{\\cpt{#1} #2 \\cpt{#3}}\n"
        "\\begin{document}\nAA \\DW{red words} BB \\triple{LIME}{raises}{trust} CC\n"), 1))
    toks = revise.render(revise.Review(review))["tokens"]
    text = all_text(toks)
    assert "red words" in text and "(chip)" not in text and "node" not in text
    red = next(t for t in toks if t["k"] == "r" and t["v"] == "red words")
    assert red["s"] == ["c:#FF0000"]
    # a rule in review.json draws what the renderer cannot read for itself (the tikz chip)
    cfg = json.loads((review / "review.json").read_text())
    cfg["macros"] = {"cpt": {"style": "chip", "color": "RevOne"}}
    (review / "review.json").write_text(json.dumps(cfg))
    toks = revise.render(revise.Review(review))["tokens"]
    lime = next(t for t in toks if t["k"] == "r" and t["v"] == "LIME")
    assert lime["s"] == ["chip", "c:#67308A"]
    assert any(t["k"] == "r" and "raises" in t["v"] for t in toks)


def test_macro_rules_show_hide_and_body():
    ctx = revise.Ctx(None)
    ctx.rules = {"pair": {"args": 2, "show": 1, "style": "em"}, "gone": {"args": 1, "style": "hide"},
                 "swap": {"body": "#2 then #1"}}
    assert [(t["v"], t["s"]) for t in _toks(r"\pair{shown}{dropped}", ctx)] == [("shown", ["em"])]
    assert _toks(r"a\gone{secret}b", ctx)[0]["v"] == "ab"
    assert "".join(t["v"] for t in _toks(r"\swap{one}{two}", ctx)) == "two then one"


def test_tc_ignore_regions_are_marked_not_counted(review: Path):
    toks = revise.render(revise.Review(review))["tokens"]
    body = next(t for t in toks if t["k"] == "r" and "central aims" in t["v"])
    app = next(t for t in toks if t["k"] == "r" and "Appendix text" in t["v"])
    assert not body.get("nc") and app.get("nc") is True
    assert next(t for t in toks if t["k"] == "banner").get("nc") is True


# -- documents beside the paper ----------------------------------------------------------------
LETTER = """Response to the reviewers

We thank the reviewers. 81% of them liked it.

=====================
REQUIRED CHANGE 1. Strengthen the Discussion
=====================

Status: Done
The Discussion now has three subsections.
"""


def test_a_response_letter_is_reviewed_beside_the_paper(paper: Path, tmp_path: Path):
    (paper / "letters").mkdir()
    letter = paper / "letters" / "rebuttal.txt"
    letter.write_text(LETTER)
    d = tmp_path / "rr"
    assert revise.main(["-d", str(d), "init", "--paper", str(paper), "--title", "R&R",
                      "--document", "letters/rebuttal.txt", "--document-title", "Response letter"]) == 0
    assert revise.Review(d).documents == [{"file": "letters/rebuttal.txt", "title": "Response letter"}]
    # a % in a plain-text letter is a character: matched, proposed, written
    assert _props(d, [{"title": "Letter 1: line numbers", "category": "letter", "why": "x", "edits": [
        {"file": "letters/rebuttal.txt", "old": "three subsections.", "new": "three subsections (lines 1291-1376)."},
        {"file": "letters/rebuttal.txt", "old": "81% of them", "new": "most of them"}]}]) == 0
    doc = revise.render(revise.Review(d))
    toks = doc["tokens"]
    banner = next(t for t in toks if t["k"] == "banner" and t.get("doc"))
    assert banner["v"] == "Response letter" and doc["documents"][0]["file"] == "letters/rebuttal.txt"
    after = toks[toks.index(banner):]
    heads = [t["runs"][0]["v"] for t in after if t["k"] == "h"]
    assert heads == ["REQUIRED CHANGE 1. Strengthen the Discussion"]
    assert all(t.get("nc") for t in after if t["k"] == "r")
    assert any(t["k"] == "br" for t in after)                     # "Status: Done" keeps its own line
    marks = [t["id"] for t in after if t["k"] == "mark"]
    assert sorted(set(marks)) == ["P01.1", "P01.2"] and len(marks) == 4
    assert not any(e["source"] for e in doc["edits"].values())
    assert "81% of them" in "".join(t.get("v", "") for t in doc["edits"]["P01.2"]["old_runs"])
    decide(d, "P01", "accept"); apply(d)
    assert "(lines 1291-1376)" in letter.read_text() and "most of them" in letter.read_text()
    assert amend(d, "P01.2", "nearly 81% of them") == 0           # a % is fine in a letter


def test_add_document_refuses_what_is_not_a_document(paper: Path, review: Path, capsys):
    (paper / "letter.md").write_text("# Response\n\nThanks.\n")
    assert revise.main(["-d", str(review), "add-document", "letter.md", "--title", "Letter"]) == 0
    assert revise.main(["-d", str(review), "add-document", "letter.md"]) != 0              # twice
    assert revise.main(["-d", str(review), "add-document", "../elsewhere.txt"]) != 0       # outside
    assert revise.main(["-d", str(review), "add-document", "main.tex"]) != 0               # the paper
    toks = revise.render(revise.Review(review))["tokens"]
    assert any(t["k"] == "h" and t["runs"][0]["v"] == "Response" for t in toks)


def test_a_made_change_can_be_commented_on(paper: Path, review: Path):
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    eid = next(iter(load_edits(review)))
    assert revise.main(["-d", str(review), "comment", eid, "--text", "redo this one"]) == 0
    assert revise.status(revise.Review(review), words_now=0)["groups"][eid]["threads"][0]["text"] == "redo this one"


# ---------------------------------------------------------------------------------------------
# found by the skill-creator review (2026-11-29): three test tasks run on a plain-LaTeX paper
# ---------------------------------------------------------------------------------------------
def test_F1_citation_numbers_from_a_plain_latex_build(paper: Path, review: Path):
    # Without hyperref or natbib, LaTeX writes \bibcite{key}{n}. These lines are from a real build.
    (paper / "main.aux").write_text("\\relax\n\\bibcite{k1}{3}\n\\bibcite{k2}{4}\n"
                                    "\\newlabel{sec:details}{{2.1}{1}}\n")
    cites = [t for t in revise.render(revise.Review(review))["tokens"] if t["k"] == "cite"]
    assert cites and cites[0]["n"] == ["3", "4"]


def test_F2_reconcile_fails_on_a_changed_file_with_no_record(paper: Path, review: Path, capsys):
    _repo(paper)
    edit_intro_as_applied(paper, review, [["to better organize", "to organize"]])
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0
    # A file of the paper changes and nothing in the review records it: an import that left a
    # file out, a hand fix. reconcile used to compare only files with a record, and passed.
    method = paper / "method.tex"
    method.write_text(method.read_text() + "\nA sentence nobody recorded.\n")
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) != 0
    assert "method.tex: changed since HEAD" in capsys.readouterr().out


def test_F2_reconcile_checks_the_bib_too(paper: Path, review: Path):
    (paper / "main.tex").write_text((paper / "main.tex").read_text().replace(
        "\\end{document}", "\\bibliography{refs}\n\\end{document}"))
    (paper / "refs.bib").write_text("@article{k1, title={One}, year={2020}}\n")
    _repo(paper)
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0
    (paper / "refs.bib").write_text("@article{k1, title={One}, year={2021}}\n")
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) != 0


def test_F3_import_diff_keeps_a_rewording_as_one_decision(paper: Path, review: Path):
    _repo(paper)
    intro = paper / "intro.tex"
    original = intro.read_text()
    # two words changed, two unchanged between them, in one clause: one thought, one decision
    intro.write_text(original.replace("a survey is to better organize", "a review is to properly organize"))
    assert revise.main(["-d", str(review), "import-diff", "--base", "HEAD", "--no-words"]) == 0
    eds = revise.read_jsonl(review / "edits.jsonl")
    assert [(e["old"], e["new"]) for e in eds] == [("survey is to better", "review is to properly")]


def test_F3_import_diff_keeps_changes_in_two_sentences_apart(paper: Path, review: Path):
    _repo(paper)
    intro = paper / "intro.tex"
    t = intro.read_text()
    assert "before it. " in t or "before it.\n" in t
    intro.write_text(t.replace("came before it.", "came earlier.", 1).replace("One of the central", "One of the main", 1))
    assert revise.main(["-d", str(review), "import-diff", "--base", "HEAD", "--no-words"]) == 0
    assert len(revise.read_jsonl(review / "edits.jsonl")) == 2


def test_F3_an_added_preamble_line_is_recorded_as_a_whole_line(paper: Path, review: Path):
    _repo(paper)
    main = paper / "main.tex"
    original = main.read_text()
    main.write_text(original.replace("\\documentclass{article}\n", "\\documentclass{article}\n\\usepackage{microtype}\n"))
    assert revise.main(["-d", str(review), "import-diff", "--base", "HEAD", "--no-words"]) == 0
    eds = revise.read_jsonl(review / "edits.jsonl")
    assert [(e["old"], e["new"]) for e in eds] == [("", "\\usepackage{microtype}\n")]
    assert revise.main(["-d", str(review), "reconcile", "--base", "HEAD"]) == 0
    decide(review, eds[0]["id"], "revert"); apply(review)
    assert main.read_text() == original


def test_F4_a_letter_paragraph_between_two_rules_is_not_a_heading():
    src = ("Response to the reviewers\nSubmission 1234\n==========\n\n"
           "We thank the reviewers for their careful reading.\n\n"
           "==========\nResponse to R1\n==========\n\nR1.1: done.\n\n"
           "Reviewer 2\n----------\nR2.1: done.\n")
    toks = revise.parse_plain(src, "rebuttal.txt")
    heads = [t["runs"][0]["v"] for t in toks if t["k"] == "h"]
    assert heads == ["Response to R1", "Reviewer 2"]
    assert any(t["k"] == "r" and t["v"].startswith("We thank") for t in toks)
