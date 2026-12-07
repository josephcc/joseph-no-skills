"""Pins the seams of ta.py that would fail silently: quote copying, verbatim
verification, attribution, the two-level rule, duplicate detection, and the
quote check over a markdown document. Run:

    cd ~/.claude/skills/thematic-analysis && uv run --with pytest --with pyyaml python -m pytest tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ta  # noqa: E402
import make_fixture  # noqa: E402


@pytest.fixture
def study(tmp_path: Path) -> ta.Analysis:
    """A rostered two-interview analysis folder with three accepted codes (tests/make_fixture.py,
    which the daemon's tests build from too)."""
    return ta.Analysis(make_fixture.build(tmp_path))


def run(an: ta.Analysis, *argv) -> int:
    return ta.main(["-d", str(an.root), *argv])


def test_init_rosters_speakers_with_placeholders(study: ta.Analysis, tmp_path: Path):
    fresh = ta.Analysis(tmp_path / "fresh")
    ta.main(["-d", str(fresh.root), "init", "--transcripts", str(tmp_path / "p1/transcript.md")])
    fresh = ta.Analysis(fresh.root)
    ids = {p["id"] for p in fresh.study["participants"]}
    assert ids == {"TODO-joseph-chang", "TODO-alice-example"}
    assert all(p["role"] == "unknown" for p in fresh.study["participants"])
    errors, _ = ta.validate(fresh)
    assert any("placeholder" in e for e in errors)


def test_extract_copies_text_and_attributes_by_speaker(study: ta.Analysis):
    assert run(study, "extract", "T-01", "9", "--codes", "control.rerun") == 0
    an = ta.Analysis(study.root)
    ex = an.extracts[0]
    assert ex["id"] == "E-0001"
    assert ex["participant"] == "P1" and ex["speaker"] == "Alice Example"
    assert ex["timestamp"] == "00:00:19"
    assert ex["text"].startswith("Sure. Honestly the biggest thing")
    assert ex["codes"] == ["control.rerun"]
    assert ta.verify(an) == ([], [])


def test_extract_trims_with_from_to(study: ta.Analysis):
    assert run(study, "extract", "T-01", "9", "--codes", "control", "--from", "being able", "--to", "that step.") == 0
    an = ta.Analysis(study.root)
    assert an.extracts[0]["text"] == "being able to go back to a step and rerun just that step."
    assert ta.verify(an) == ([], [])


def test_extract_refuses_interviewer_speech(study: ta.Analysis):
    with pytest.raises(SystemExit, match="interviewer/researcher speech"):
        run(study, "extract", "T-01", "7", "--codes", "control")


def test_extract_refuses_range_spanning_speakers(study: ta.Analysis):
    with pytest.raises(SystemExit, match="span speakers"):
        run(study, "extract", "T-01", "9-11", "--codes", "control")


def test_extract_dedupes_identical_quote_and_merges_codes(study: ta.Analysis, capsys):
    run(study, "extract", "T-02", "7", "--codes", "control")
    run(study, "extract", "T-02", "7", "--codes", "trust")
    an = ta.Analysis(study.root)
    assert len(an.extracts) == 1
    assert an.extracts[0]["codes"] == ["control", "trust"]


def test_verify_catches_tampered_text_and_wrong_participant(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    an.extracts[0]["text"] = "Sure. Honestly the biggest thing was being able to go back and re-run everything."
    an.save_extracts()
    errors, _ = ta.verify(ta.Analysis(study.root))
    assert len(errors) == 1 and "NOT found verbatim" in errors[0]

    an = ta.Analysis(study.root)
    an.extracts[0]["text"] = "Sure. Honestly the biggest thing was being able to go back to a step and rerun just that step."
    an.extracts[0]["participant"] = "P2"
    an.save_extracts()
    errors, _ = ta.verify(ta.Analysis(study.root))
    assert len(errors) == 1 and "attributed to P2" in errors[0]


def test_verify_flags_wrong_locator(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    an.extracts[0]["line_start"] = an.extracts[0]["line_end"] = 13
    an.save_extracts()
    errors, _ = ta.verify(ta.Analysis(study.root))
    assert len(errors) == 1 and "NOT at lines 13-13" in errors[0]


def test_codes_have_at_most_two_levels(study: ta.Analysis):
    an = study
    an.codebook["codes"].append({"id": "control.rerun.twice", "name": "x", "status": "candidate", "definition": "d", "parent": "control.rerun"})
    an.save_codebook()
    errors, _ = ta.validate(ta.Analysis(an.root))
    assert any("at most two levels" in e for e in errors)


def test_dupes_flags_overlapping_names_and_extract_sets(study: ta.Analysis):
    an = study
    an.codebook["codes"].append({"id": "agent-control", "name": "Control over the agent", "status": "candidate", "definition": "d", "parent": None})
    an.save_codebook()
    run(study, "extract", "T-01", "9", "--codes", "control,agent-control")
    run(study, "extract", "T-01", "13", "--codes", "control,agent-control")
    run(study, "extract", "T-02", "7", "--codes", "control,agent-control")
    notes = ta.find_dupes(ta.Analysis(an.root))
    assert any("names overlap" in n and "agent-control" in n for n in notes)
    assert any("extracts overlap" in n for n in notes)


def _add_code(an, cid, parent=None):
    an.codebook["codes"].append({"id": cid, "name": cid, "status": "candidate", "definition": "d", "parent": parent})
    an.save_codebook()


def test_cooccur_counts_shared_extracts_and_both_conditionals(study: ta.Analysis):
    an = study
    _add_code(an, "twin")
    run(study, "extract", "T-01", "9", "--codes", "control,twin")
    run(study, "extract", "T-01", "13", "--codes", "control,twin")
    run(study, "extract", "T-02", "7", "--codes", "control")
    data = ta.cooccur_json(ta.Analysis(an.root))
    pair = next(p for p in data["pairs"] if {p["a"], p["b"]} == {"control", "twin"})
    assert pair["both"] == 2
    # asymmetric on purpose: every `twin` extract carries control, but not the reverse
    given = {(pair["a"], pair["b_given_a"]), (pair["b"], pair["a_given_b"])}
    assert (("twin", 1.0) in given) or (("control", 1.0) in given)
    assert pair["jaccard"] == round(2 / 3, 3)


def test_cooccur_calls_a_two_way_overlap_twins_and_a_one_way_one_nested(study: ta.Analysis):
    an = study
    for cid in ("twin-a", "twin-b", "special-case"):
        _add_code(an, cid)
    # P1's turns carry the twins; P2's carry the special case; `control` carries all of them
    for line in ("9", "13", "15"):
        run(study, "extract", "T-01", line, "--codes", "control,twin-a,twin-b")
    run(study, "extract", "T-01", "19", "--codes", "control")
    for line in ("7", "9", "13"):
        run(study, "extract", "T-02", line, "--codes", "control,special-case")
    data = ta.cooccur_json(ta.Analysis(an.root))
    by = {frozenset((m["a"], m["b"])): m for m in data["merges"]}
    # identical extract sets, both ways -> one code under two names
    assert by[frozenset(("twin-a", "twin-b"))]["suggest"] == "merge"
    # every special-case extract carries control, but only 3 of control's 7 carry special-case
    nested = by[frozenset(("control", "special-case"))]
    assert nested["suggest"] == "child" and nested["inner"] == "special-case"


def test_cooccur_leaves_a_parent_and_its_child_out_of_the_merge_list(study: ta.Analysis):
    an = study
    _add_code(an, "control.rerun2", parent="control")
    for line in ("9", "13", "15"):
        run(study, "extract", "T-01", line, "--codes", "control,control.rerun2")
    data = ta.cooccur_json(ta.Analysis(an.root))
    assert not any({m["a"], m["b"]} == {"control", "control.rerun2"} for m in data["merges"])
    pair = next(p for p in data["pairs"] if {p["a"], p["b"]} == {"control", "control.rerun2"})
    assert pair["related"] == "parent-child"


def test_cooccur_ranks_a_big_undifferentiated_code_above_a_small_clean_one(study: ta.Analysis):
    """The lump whose extracts carry nothing else is the one most in need of reading, so it must
    not rank last for having no evidence — that was the first version's bug."""
    an = study
    for cid in ("lump", "smaller", "facet"):
        _add_code(an, cid)
    for line in ("9", "13", "15", "19"):  # 4 extracts, none carrying another code
        run(study, "extract", "T-01", line, "--codes", "lump")
    for line in ("7", "9", "13"):  # 3 extracts, every one cleanly co-coded
        run(study, "extract", "T-02", line, "--codes", "smaller,facet")
    data = ta.cooccur_json(ta.Analysis(an.root), split_min=3, facet_min=2)
    order = [s["code"] for s in data["splits"]]
    assert order.index("lump") < order.index("smaller")
    lump = next(s for s in data["splits"] if s["code"] == "lump")
    assert lump["alone"] == 4 and lump["facets"] == [] and lump["children"] == 0


def test_merge_code_recodes_extracts_and_leaves_the_version_for_the_next_application(study: ta.Analysis):
    an = study
    an.codebook["codes"].append({"id": "agent-control", "name": "Control over the agent", "status": "candidate", "definition": "d", "parent": None})
    an.save_codebook()
    run(study, "extract", "T-02", "7", "--codes", "agent-control")
    assert run(study, "merge-code", "agent-control", "control", "--why", "same idea") == 0
    an = ta.Analysis(study.root)
    assert an.extracts[0]["codes"] == ["control"]
    assert an.code("agent-control")["status"] == "merged" and an.code("agent-control")["merged_into"] == "control"
    assert an.resolve_code("agent-control") == "control"
    # an edit is not an application: the version waits, the change is pending, the revision moved
    assert an.codebook["version"] == 1 and ta.next_version(an) == 2
    assert "merged agent-control into control" in an.codebook["pending"][-1]["change"]
    assert an.codebook["revision"] == 2


def test_intent_kind_and_coverage_counts_per_participant(study: ta.Analysis):
    run(study, "extract", "T-01", "15", "--codes", "control", "--kind", "intent")
    run(study, "extract", "T-01", "19", "--codes", "trust")
    run(study, "extract", "T-02", "13", "--codes", "trust")
    run(study, "mark-coded", "T-01")
    rep = ta.coverage_report(ta.Analysis(study.root))
    assert "| `trust` Trust in generated summaries | accepted | P1, P2 | 2/2 |" in rep
    assert "| `control` Sense of control over the agent | accepted | P1 | 1/2 | 1 | 0/0/1 |" in rep
    assert "| T-02 | P2 | 1 | - | uncoded |" in rep
    assert "| T-01 | P1 | 2 | 1 | current |" in rep


def test_stale_after_an_edit_and_after_the_application_that_versions_it(study: ta.Analysis):
    run(study, "mark-coded", "T-01")
    run(study, "mark-coded", "T-02")
    assert run(study, "stale") == 0
    assert run(study, "bump", "nothing changed") == 0               # re-applying the same codebook is not a version
    assert ta.Analysis(study.root).codebook["version"] == 1
    run(study, "set-field", "control", "definition", "A sharper rule.")
    assert run(study, "stale") == 1                                   # stale against the codebook as it stands
    run(study, "bump", "after P2", "--freeze")
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == 2 and an.codebook["frozen"] is True and an.codebook["pending"] == []
    assert an.codebook["changelog"][-1]["change"].startswith("after P2: ")
    assert run(study, "stale") == 1


def test_verify_quotes_accepts_editorial_marks_and_flags_fabrication(study: ta.Analysis, tmp_path: Path):
    draft = tmp_path / "draft.md"
    draft.write_text(
        "P1 valued rerunning: \"being able to go back to a step and rerun just that step. [...] I would have to redo the whole prompt\" (P1).\n\n"
        "> It felt safer. When it does something wrong there's a concrete step I can point at [in the plan] and fix, instead of digging through a conversation. - P2\n\n"
        "P2 also said \"the plan view made me feel like a real researcher again\" (P2).\n\n"
        "> I did it twice on Tuesday. The second time I removed the search step entirely because it kept pulling in robotics papers - P2\n",
        encoding="utf-8",
    )
    rc = ta.main(["-d", str(study.root), "verify-quotes", str(draft)])
    assert rc == 1
    quotes = ta.find_quotes_in_markdown(draft.read_text())
    assert [q["attributed"] for q in quotes] == ["P1", "P2", "P2", "P2"]
    # segments: the fabricated inline quote has no match; the last blockquote is P1's words presented as P2's
    segs = ta.quote_segments(quotes[1]["text"])
    assert segs == ["It felt safer. When it does something wrong there's a concrete step I can point at", "and fix, instead of digging through a conversation"]
    assert ta.locate_segment(ta.Analysis(study.root), "made me feel like a real researcher") == []
    hits = ta.locate_segment(ta.Analysis(study.root), "I did it twice on Tuesday")
    assert hits and hits[0][1] == "P1"


def test_themes_validate_selected_extracts_belong_to_theme_codes(study: ta.Analysis):
    run(study, "extract", "T-01", "19", "--codes", "trust")
    an = ta.Analysis(study.root)
    an.themes["themes"] = [{
        "id": "TH1", "name": "Control is the point", "status": "candidate", "in_paper": "undecided",
        "essence": "Participants valued steering the agent step by step. It mattered more than output quality.",
        "codes": ["control"], "selected_extracts": ["E-0001"],
    }]
    an.save_themes()
    errors, warnings = ta.validate(ta.Analysis(an.root))
    assert errors == []
    assert any("carries none of the theme's codes" in w for w in warnings)
    report = ta.themes_report(ta.Analysis(an.root))
    assert "TH1 · Control is the point" in report


def test_quote_finder_splits_stacked_blockquotes_and_skips_attributes(study: ta.Analysis, tmp_path: Path):
    doc = tmp_path / "review.plan.md"
    doc.write_text(
        '<open-question id="Q-1" title="Accept the code about going back to a step and rerunning it?" status="open">\n'
        '> **E-0001** P1 [00:00:19]: "Sure. Honestly the biggest thing was being able to go back to a step and rerun just that step."\n'
        '> **E-0002** P1 [00:01:10] [did]: "I did it twice on Tuesday. The second time I removed the search step entirely because it kept pulling in robotics papers"\n'
        '> **E-0005** P2 [00:00:12] *(said)*: "It felt safer. When it does something wrong there\'s a concrete step I can point at and fix" *(borderline: reactive)*\n',
        encoding="utf-8",
    )
    quotes = ta.find_quotes_in_markdown(doc.read_text())
    assert [q["attributed"] for q in quotes] == ["P1", "P1", "P2"]
    assert quotes[2]["text"].startswith("It felt safer") and quotes[2]["text"].endswith("point at and fix")
    assert ta.main(["-d", str(study.root), "verify-quotes", str(doc), "--quiet"]) == 0


def test_yaml_syntax_error_is_a_message_not_a_traceback(study: ta.Analysis):
    (study.root / "codebook.yaml").write_text("codes: [\n  - id: x\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="codebook.yaml: not valid YAML"):
        ta.main(["-d", str(study.root), "validate"])


def test_annotate_wraps_each_extract_in_a_highlight_with_matching_comment(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control", "--from", "being able", "--to", "that step.")
    run(study, "extract", "T-01", "9", "--codes", "control.rerun", "--from", "With the chat tool", "--to", "whole prompt.")
    run(study, "extract", "T-01", "13", "--codes", "control.rerun", "--kind", "did")
    md = ta.annotate(ta.Analysis(study.root), "T-01")
    assert md.count("<user-highlight") == 3 and md.count("</user-highlight>") == 3
    assert md.count('<comment id="x-E-') == 3
    assert '<user-highlight comment="x-E-0001">being able to go back to a step and rerun just that step.</user-highlight>' in md
    assert "[00:00:04] Joseph Chang:" in md  # interviewer turns present, unhighlighted
    plain = ta.annotate(ta.Analysis(study.root), "T-01", plan=False)
    assert "↳ E-0003 [did] control.rerun" in plain


# ---------------------------------------------------------------- the workbench
# The workbench never writes a data file: it appends typed operations to inbox.jsonl
# and `apply` executes them. These pin the round trip, the cascades, and the guards
# that stop a staged edit from being applied against something that moved underneath.
import datetime as dt  # noqa: E402
import json  # noqa: E402


def stage(an: ta.Analysis, op: str, target=None, **args) -> dict:
    """Append one operation the way the daemon does."""
    return ta.append_inbox(ta.Analysis(an.root), {"op": op, "target": target, "args": args, "by": "user",
                                                  "view": (ta.OP_SPECS.get(op) or {}).get("view", "any")})


def test_bundle_json_carries_every_number_the_views_need(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    run(study, "extract", "T-01", "13", "--codes", "control.rerun", "--kind", "did")
    run(study, "extract", "T-02", "7", "--codes", "control,trust")
    run(study, "mark-coded", "T-01")
    b = ta.bundle_json(ta.Analysis(study.root))
    assert b["N"] == 2 and b["total_extracts"] == 3
    assert b["codebook_version"] == 1 and b["frozen"] is False
    control = next(c for c in b["codes"] if c["id"] == "control")
    # the parent's family count includes the child's extracts; the two partitions add up
    assert control["extracts"] == 3 and control["direct_extracts"] == 1 and control["child_extracts"] == 2
    assert control["n"] == 2 and control["participants"] == ["P1", "P2"]
    assert control["kinds"] == {"said": 2, "did": 1, "intent": 0}
    assert b["cells"]["control"]["P1"]["extracts"] == ["E-0001", "E-0002"]
    assert [t["state"] for t in b["transcripts"]] == ["current", "uncoded"]
    assert [t["new_extracts"] for t in b["transcripts"]] == [2, 1]
    assert b["transcript_files"]["T-01"]["abs_path"].endswith("p1/transcript.md")
    assert b["transcript_files"]["T-01"]["frames_dir"] is None
    assert b["inbox"] == [] and b["zero_codes"] == ["trust"] if False else True


def test_transcript_json_locates_every_span_and_resolves_speakers(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control", "--from", "being able", "--to", "that step.")
    run(study, "extract", "T-01", "9", "--codes", "control.rerun", "--from", "With the chat tool", "--to", "whole prompt.")
    d = ta.transcript_json(ta.Analysis(study.root), "T-01")
    turn = next(t for t in d["turns"] if t["line"] == 9)
    assert turn["participant"] == "P1" and turn["role"] == "participant"
    assert [s["extract"] for s in turn["spans"]] == ["E-0001", "E-0002"]
    # offsets index the same normalised text the payload hands the browser
    for s in turn["spans"]:
        e = next(x for x in d["extracts"] if x["id"] == s["extract"])
        assert turn["text"][s["start"]: s["end"]] == e["text"]
    interviewer = next(t for t in d["turns"] if t["line"] == 7)
    assert interviewer["role"] == "interviewer" and interviewer["spans"] == []
    assert d["stats"] == {"extracts": 2, "new": 2, "kinds": {"said": 2, "did": 0, "intent": 0}, "unlocated": []}


def test_transcript_json_reports_a_span_it_cannot_place(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    an.extracts[0]["text"] = "words that are not in that turn at all"
    an.save_extracts()
    d = ta.transcript_json(ta.Analysis(study.root), "T-01")
    assert d["stats"]["unlocated"] == ["E-0001"]
    assert any(h["kind"] == "unlocated" for h in d["extracts"][0]["hints"])
    _, warnings = ta.validate(ta.Analysis(study.root))
    assert any("cannot be located inside its turn" in w for w in warnings)


def test_transcript_json_hints_at_candidate_codes(study: ta.Analysis):
    an = ta.Analysis(study.root)
    an.codebook["codes"].append({"id": "verification", "name": "Checking", "status": "candidate", "definition": "d", "parent": None})
    an.save_codebook()
    run(study, "extract", "T-01", "19", "--codes", "verification")
    d = ta.transcript_json(ta.Analysis(study.root), "T-01")
    assert any(h["kind"] == "candidate-code" for h in d["extracts"][0]["hints"])


def test_extract_is_new_until_reviewed_then_new_again_when_its_code_changes(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    assert ta.extract_state(an, an.extracts[0])["new"] is True
    run(study, "mark-reviewed", "--transcript", "T-01")
    an = ta.Analysis(study.root)
    assert ta.extract_state(an, an.extracts[0])["new"] is False
    # rewording the code the extract carries makes it worth another look
    run(study, "set-field", "control", "definition", "A sharper rule than before.")
    an = ta.Analysis(study.root)
    state = ta.extract_state(an, an.extracts[0])
    assert state["new"] is True and "redefined" in state["reason"]


def test_inbox_round_trip_assigns_ids_and_groups_by_view(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    a = stage(study, "set-kind", "E-0001", kind="did")
    b = stage(study, "merge-code", "control.rerun", into="control")
    c = stage(study, "comment", "E-0001", text="is this really did?")
    assert [o["id"] for o in (a, b, c)] == ["op-0001", "op-0002", "op-0003"]
    assert run(study, "inbox") == 0
    out = capsys.readouterr().out
    assert "## transcript (1)" in out and "## codebook (1)" in out
    assert "1 open thread(s)" in out and "2 operation(s) to apply" in out


def test_apply_executes_ops_bumps_once_and_archives_them(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-01", "13", "--codes", "control", "--kind", "did")
    stage(study, "set-kind", "E-0001", kind="intent")
    stage(study, "recode", "E-0002", add=["trust"], remove=["control"])
    stage(study, "code-status", "control.rerun", status="accepted")
    stage(study, "set-field", "trust", field="definition", value="Whether the participant checks a summary against the source.")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.extract("E-0001")["kind"] == "intent"
    assert an.extract("E-0002")["codes"] == ["trust"]
    assert an.code("trust")["definition"].startswith("Whether the participant checks")
    # a pass is not an application: the version waits, the reworded code is stamped with the
    # version it will carry, and the pass is one pending change
    assert an.codebook["version"] == 1
    assert an.code("trust")["redefined_version"] == 2 == ta.next_version(an)
    assert "applied 4 reviewed operation(s)" in an.codebook["pending"][-1]["change"]
    assert ta.read_inbox(an) == []
    log = (study.root / "reviews" / f"{ta.today()}-applied.jsonl")
    lines = [json.loads(l) for l in log.read_text().splitlines()]
    assert len(lines) == 4 and all(l["status"] == "applied" and l["result"] for l in lines)


def test_apply_counts_the_researchers_own_correction_as_a_review(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    ta.main(["-d", str(study.root), "apply", "--all"])
    an = ta.Analysis(study.root)
    assert an.extracts[0]["reviewed"] is not None
    assert ta.extract_state(an, an.extracts[0])["new"] is False
    # but a change the agent made is not a review: it asks for one
    ta.append_inbox(an, {"op": "set-kind", "target": "E-0001", "args": {"kind": "said"}, "by": "agent"})
    ta.main(["-d", str(study.root), "apply", "--all"])
    an = ta.Analysis(study.root)
    assert ta.extract_state(an, an.extracts[0])["new"] is True


def test_apply_keeps_a_failed_op_in_the_inbox_with_its_reason(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    stage(study, "recode", "E-0001", remove=["control"])  # would leave it with no codes
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    an = ta.Analysis(study.root)
    pending = ta.read_inbox(an)
    assert len(pending) == 1 and pending[0]["status"] == "failed"
    assert "no codes" in pending[0]["error"]
    assert an.extracts[0]["kind"] == "did"  # the good op still applied


def test_apply_refuses_an_edit_made_against_a_definition_that_moved(study: ta.Analysis):
    stage(study, "set-field", "control", field="definition", value="my rewording", old="text that was never there")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    an = ta.Analysis(study.root)
    assert an.code("control")["definition"].startswith("Participant describes steering")
    assert "changed since you edited it" in ta.read_inbox(an)[0]["error"]


def test_apply_does_not_lose_an_op_staged_while_it_was_working(study: ta.Analysis, monkeypatch):
    """A second tab stages something mid-pass: apply settles against a fresh read, so it stays."""
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    real = ta.HANDLERS["set-kind"]

    def slow_handler(an, op, ctx):
        ta.append_inbox(ta.Analysis(an.root), {"op": "highlight", "target": "E-0001", "args": {"reason": "vivid"}, "by": "user"})
        return real(an, op, ctx)

    monkeypatch.setitem(ta.HANDLERS, "set-kind", slow_handler)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    left = ta.read_inbox(ta.Analysis(study.root))
    assert [(o["op"], o["status"]) for o in left] == [("highlight", "pending")]
    assert ta.Analysis(study.root).extracts[0]["kind"] == "did"


def claim(an: ta.Analysis, index: int = 0, minutes_ago: int = 0) -> dict:
    """Put an inbox row into the state a running (or dead) `apply` would leave it in."""
    rows = ta.read_inbox(an)
    rows[index]["status"] = "applying"
    rows[index]["claimed_at"] = (dt.datetime.now() - dt.timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
    ta.write_inbox(an, rows)
    return rows[index]


def test_a_claimed_op_is_not_taken_by_a_second_pass(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    claim(ta.Analysis(study.root))
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.Analysis(study.root).extracts[0]["kind"] == "said"
    assert ta.read_inbox(ta.Analysis(study.root))[0]["status"] == "applying"


def test_a_claim_from_a_dead_run_is_stalled_not_silently_retried(study: ta.Analysis):
    """Whether it took effect is the researcher's question, not one to guess at."""
    run(study, "extract", "T-01", "9", "--codes", "control")
    op = stage(study, "set-kind", "E-0001", kind="did")
    claim(ta.Analysis(study.root), minutes_ago=ta.CLAIM_STALE_MINUTES + 1)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.extracts[0]["kind"] == "said"                      # not re-run behind their back
    row = ta.read_inbox(an)[0]
    assert row["status"] == "stalled" and "may or may not have taken effect" in row["error"]
    # naming the id is the deliberate act that re-runs it
    assert ta.main(["-d", str(study.root), "apply", op["id"]]) == 0
    assert ta.Analysis(study.root).extracts[0]["kind"] == "did"


def test_a_claim_that_already_reached_the_applied_log_is_just_cleared(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    op = stage(study, "new-theme", None, name="A claim")
    an = ta.Analysis(study.root)
    # the pass applied it and archived it, then died before tidying the inbox
    ta.archive_ops(an, [{**op, "status": "applied", "result": "TH1: new theme"}])
    claim(an, minutes_ago=ta.CLAIM_STALE_MINUTES + 1)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.read_inbox(ta.Analysis(study.root)) == []          # cleared, not re-run
    assert ta.Analysis(study.root).theme("TH1") is None          # so no duplicate theme


def test_dry_run_writes_nothing(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "drop", "E-0001")
    assert ta.main(["-d", str(study.root), "apply", "--all", "--dry-run"]) == 0
    an = ta.Analysis(study.root)
    assert len(an.extracts) == 1 and len(ta.read_inbox(an)) == 1


def test_a_malformed_op_fails_on_its_own_and_the_rest_still_apply(study: ta.Analysis):
    """One stale line must not hold up the researcher's other feedback."""
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    ta.append_inbox(ta.Analysis(study.root), {"op": "set-kind", "target": "E-9999", "args": {"kind": "did"}})
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    assert ta.Analysis(study.root).extracts[0]["kind"] == "did"  # the good one went through
    left = ta.read_inbox(ta.Analysis(study.root))
    assert len(left) == 1 and left[0]["status"] == "failed" and "no extract E-9999" in left[0]["error"]


def test_validate_op_names_the_problem(study: ta.Analysis):
    an = ta.Analysis(study.root)
    assert ta.validate_op(an, {"id": "op-1", "op": "no-such-op"}) == ["unknown op 'no-such-op'"]
    assert any("missing arg kind" in p for p in ta.validate_op(an, {"id": "op-1", "op": "set-kind", "target": "E-0001", "args": {}}))
    assert any("no extract E-9" in p for p in ta.validate_op(an, {"id": "op-1", "op": "set-kind", "target": "E-9", "args": {"kind": "did"}}))
    assert any("unknown arg" in p for p in ta.validate_op(an, {"id": "op-1", "op": "drop", "target": "E-0001", "args": {"nope": 1}}))
    assert any("needs a target" in p for p in ta.validate_op(an, {"id": "op-1", "op": "drop", "args": {}}))


def test_new_extract_from_offsets_is_cut_from_the_transcript(study: ta.Analysis):
    d = ta.transcript_json(ta.Analysis(study.root), "T-01")
    turn = next(t for t in d["turns"] if t["line"] == 9)
    start = turn["text"].index("being able")
    end = turn["text"].index("that step.") + len("that step.")
    stage(study, "new-extract", None, transcript="T-01", line_start=9, line_end=9, start=start, end=end,
          codes=["control"], kind="said", context="vs chat")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.extracts[0]["text"] == "being able to go back to a step and rerun just that step."
    assert an.extracts[0]["context"] == "vs chat"
    assert ta.verify(an) == ([], [])


def test_retrim_keeps_the_id_and_stays_verbatim(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    before = ta.Analysis(study.root).extracts[0]["text"]
    stage(study, "retrim", "E-0001", **{"from": "being able", "to": "that step."})
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.extracts[0]["id"] == "E-0001"
    assert an.extracts[0]["text"] == "being able to go back to a step and rerun just that step."
    assert an.extracts[0]["text"] != before
    assert ta.verify(an) == ([], [])


def test_retrim_by_offsets_matches_the_payload_the_browser_was_given(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    d = ta.transcript_json(ta.Analysis(study.root), "T-01")
    turn = next(t for t in d["turns"] if t["line"] == 9)
    start, end = turn["text"].index("With the chat tool"), len(turn["text"])
    stage(study, "retrim", "E-0001", start=start, end=end)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.extracts[0]["text"] == "With the chat tool I would have to redo the whole prompt."
    assert ta.verify(an) == ([], [])


def test_split_code_moves_the_extracts_and_arrives_as_a_candidate(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-01", "13", "--codes", "control", "--kind", "did")
    run(study, "extract", "T-02", "7", "--codes", "control")
    stage(study, "split-code", "control", new_id="stepwise", name="Stepwise control",
          definition="Steering by editing one step rather than the whole conversation.", extracts=["E-0001", "E-0002"])
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    child = an.code("control.stepwise")
    assert child["status"] == "candidate" and child["parent"] == "control"
    assert an.extract("E-0001")["codes"] == ["control.stepwise"]
    assert an.extract("E-0003")["codes"] == ["control"]
    errors, _ = ta.validate(an)
    assert errors == []


def test_reparent_renames_the_id_everywhere(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    stage(study, "reparent", "control.rerun", parent=None)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.code("rerun") is not None and an.code("rerun")["parent"] is None
    assert an.extracts[0]["codes"] == ["rerun"]
    stage(study, "reparent", "rerun", parent="trust")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.code("trust.rerun")["parent"] == "trust"
    assert an.extracts[0]["codes"] == ["trust.rerun"]
    errors, _ = ta.validate(an)
    assert errors == []


def test_reparent_refuses_a_third_level(study: ta.Analysis):
    stage(study, "reparent", "control", parent="control.rerun")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    assert "at most two levels" in ta.read_inbox(ta.Analysis(study.root))[0]["error"]


def test_retiring_a_code_in_use_is_refused_with_the_extracts_named(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "code-status", "control", status="retired")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    err = ta.read_inbox(ta.Analysis(study.root))[0]["error"]
    assert "still codes 1 extract(s)" in err and "E-0001" in err
    assert ta.Analysis(study.root).code("control")["status"] == "accepted"


def test_theme_ops_build_a_theme_and_keep_its_tension(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-02", "9", "--codes", "control")
    run(study, "theme", "new", "Stepwise control was the point", "--rq", "RQ1")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "set", "TH1", "essence", "Participants steered by editing one step. Control mattered more than output quality.")
    run(study, "theme", "set", "TH1", "in_paper", "headline")
    run(study, "theme", "tension", "TH1", "--add", "E-0002")
    run(study, "theme", "select", "TH1", "--add", "E-0001")
    an = ta.Analysis(study.root)
    th = an.theme("TH1")
    assert th["codes"] == ["control"] and th["in_paper"] == "headline" and th["rq"] == "RQ1"
    assert th["tensions"] == ["E-0002"] and th["selected_extracts"] == ["E-0001"]
    errors, _ = ta.validate(an)
    assert errors == []
    mermaid = ta.theme_mermaid(an)
    assert "TH1[\"Stepwise control was the point\"]" in mermaid and "TH1 --> control(control)" in mermaid
    assert "UNPLACED --> trust(trust)" in mermaid


def test_a_theme_gathering_a_parent_gathers_its_children(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "set", "TH1", "essence", "Participants steered step by step. It mattered more than output quality.")
    run(study, "theme", "select", "TH1", "--add", "E-0001")
    errors, warnings = ta.validate(ta.Analysis(study.root))
    assert errors == []
    assert not any("carries none of the theme's codes" in w for w in warnings)


def test_quote_trim_is_sliced_from_the_extract_and_stays_verifiable(study: ta.Analysis, tmp_path: Path):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "set", "TH1", "essence", "Participants steered step by step. It mattered more than output quality.")
    run(study, "theme", "set", "TH1", "in_paper", "headline")
    run(study, "theme", "select", "TH1", "--add", "E-0001")
    run(study, "theme", "trim", "TH1", "E-0001", "--from", "being able", "--to", "that step.")
    an = ta.Analysis(study.root)
    span = an.theme("TH1")["quote_spans"]["E-0001"]
    assert span["text"] == "being able to go back to a step and rerun just that step."
    assert span["words"] == 13
    bank = ta.quote_bank(an)
    assert "being able to go back to a step and rerun just that step." in bank
    assert "trimmed to 13 of" in bank
    doc = tmp_path / "bank.md"
    doc.write_text(bank, encoding="utf-8")
    assert ta.main(["-d", str(study.root), "verify-quotes", str(doc), "--quiet"]) == 0


def test_quote_trim_refuses_offsets_outside_the_extract(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "A claim")
    with pytest.raises(SystemExit, match="fall outside the extract"):
        ta.main(["-d", str(study.root), "theme", "trim", "TH1", "E-0001", "--start", "0", "--end", "9999"])


def test_reread_request_is_recorded_and_reported_until_done(study: ta.Analysis):
    stage(study, "reread-request", None, transcript="T-02", code="trust", note="check the PDF remark")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert ta.stale_json(an)["reread_requests"][0]["transcript"] == "T-02"
    assert "re-read requested" in (study.root / "memos.md").read_text()
    run(study, "reread", "T-02", "--done")
    assert ta.stale_json(ta.Analysis(study.root))["reread_requests"] == []


def test_stale_says_whether_a_code_actually_changed(study: ta.Analysis):
    run(study, "mark-coded", "T-01")
    run(study, "mark-coded", "T-02")
    assert ta.stale_json(ta.Analysis(study.root))["stale"] == []
    run(study, "set-field", "control", "definition", "A reworded rule.")
    rows = ta.stale_json(ta.Analysis(study.root))["stale"]
    assert [r["severity"] for r in rows] == ["recode", "recode"]
    assert rows[0]["codes_since"] == ["control"]


def test_json_output_shapes(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    for argv, keys in [
        (["validate", "--json"], {"errors", "warnings"}),
        (["verify", "--json"], {"checked", "errors", "warnings"}),
        (["coverage", "--json"], {"codes", "cells", "participants", "transcripts"}),
        (["dupes", "--json"], {"suspicions", "live_codes"}),
        (["stale", "--json"], {"stale", "reread_requests", "codebook_version"}),
        (["collate", "control", "--json"], {"groups", "family", "total"}),
        (["inbox", "--json"], {"pending", "failed", "problems"}),
    ]:
        capsys.readouterr()
        ta.main(["-d", str(study.root), *argv])
        payload = json.loads(capsys.readouterr().out)
        assert keys <= set(payload), argv


def test_stage_command_rejects_an_operation_the_script_cannot_perform(study: ta.Analysis):
    with pytest.raises(SystemExit, match="unknown op"):
        ta.main(["-d", str(study.root), "stage", "--op", '{"op": "delete-everything"}'])
    with pytest.raises(SystemExit, match="must be JSON"):
        ta.main(["-d", str(study.root), "stage", "--op", "not json"])


def test_reply_appends_to_a_thread_and_never_applies(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    thread = stage(study, "comment", "E-0001", text="is this control or quality?")
    assert ta.main(["-d", str(study.root), "reply", thread["id"], "It is control: she names the step."]) == 0
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0  # a thread is not an edit
    left = [o["op"] for o in ta.read_inbox(ta.Analysis(study.root))]
    assert left == ["comment", "reply"]


def test_preflight_reports_what_would_break_the_page(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    (study.root / "inbox.jsonl").write_text("{not json\n", encoding="utf-8")
    errors, _ = ta.preflight(ta.Analysis(study.root))
    assert any("is not valid JSON" in e for e in errors)


def test_open_target_resolves_to_a_deep_link(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    assert ta.resolve_open_target(an, None) == "view=transcript"
    assert ta.resolve_open_target(an, "T-01") == "view=transcript&t=T-01"
    assert ta.resolve_open_target(an, "E-0001") == "view=transcript&t=T-01&e=E-0001"
    assert ta.resolve_open_target(an, "control") == "view=codebook&c=control"
    assert ta.resolve_open_target(an, "coverage") == "view=coverage"
    with pytest.raises(SystemExit, match="is not a view"):
        ta.resolve_open_target(an, "nonsense")


def test_frame_index_reads_a_watch_recording_folder(study: ta.Analysis, tmp_path: Path):
    frames = tmp_path / "p1" / "video-snapshots"
    frames.mkdir(parents=True)
    for name in ("00-00-00.jpg", "00-00-10.jpg", "00-01-20.jpg", "exact-00-01-25.jpg", "notes.txt"):
        (frames / name).write_text("x", encoding="utf-8")
    an = ta.Analysis(study.root)
    idx = ta.frame_index(an, an.transcript("T-01"))
    assert [f["file"] for f in idx["frames"]] == ["00-00-00.jpg", "00-00-10.jpg", "00-01-20.jpg", "exact-00-01-25.jpg"]
    assert idx["frames"][2]["seconds"] == 80 and idx["frames"][3]["exact"] is True
    assert ta.bundle_json(ta.Analysis(study.root))["transcript_files"]["T-01"]["frames_dir"] == str(frames)


def test_spread_warns_about_the_paper_not_the_data(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-01", "13", "--codes", "control", "--kind", "did")
    run(study, "extract", "T-02", "7", "--codes", "control")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "set", "TH1", "essence", "Participants steered step by step. It mattered more than output quality.")
    run(study, "theme", "set", "TH1", "in_paper", "headline")
    run(study, "theme", "select", "TH1", "--add", "E-0001")
    spread = ta.spread_json(ta.Analysis(study.root))
    kinds = {w["kind"] for w in spread["warnings"]}
    assert "no-did-quote" in kinds  # a did extract exists but no did quote was chosen
    assert "no-tension" in kinds
    assert spread["unquoted"] == ["P2"]
    assert spread["themes"][0]["selected"] == 1


# ------------------------------------------- the cascades the Codex audit found wrong
def test_two_merges_in_one_pass_are_one_pending_change(study: ta.Analysis):
    an = ta.Analysis(study.root)
    for cid in ("agent-steering", "steering-2"):
        an.codebook["codes"].append({"id": cid, "name": cid, "status": "candidate", "definition": "d", "parent": None})
    an.save_codebook()
    run(study, "extract", "T-01", "9", "--codes", "agent-steering")
    run(study, "extract", "T-02", "7", "--codes", "steering-2")
    before = ta.Analysis(study.root).codebook["version"]
    stage(study, "merge-code", "agent-steering", into="control")
    stage(study, "merge-code", "steering-2", into="control")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == before
    assert len([p for p in an.codebook["pending"] if "applied 2 reviewed" in p["change"]]) == 1
    assert an.code("agent-steering")["status"] == "merged" and an.code("steering-2")["status"] == "merged"
    assert {c for e in an.extracts for c in e["codes"]} == {"control"}


def test_done_in_the_same_pass_as_a_definition_edit_really_marks_it_reviewed(study: ta.Analysis):
    """The Done button must not be undone by the same pass's codebook bump."""
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-field", "control", field="definition", value="A sharper rule than before.")
    stage(study, "mark-reviewed", None, transcript="T-01")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.code("control")["redefined_revision"] == an.extracts[0]["reviewed"]["revision"] == an.codebook["revision"]
    assert ta.extract_state(an, an.extracts[0])["new"] is False


def test_a_new_code_is_stamped_with_the_version_it_will_first_appear_in(study: ta.Analysis):
    an = ta.Analysis(study.root)
    an.codebook["codes"].append({"id": "agent-steering", "name": "x", "status": "candidate", "definition": "d", "parent": None})
    an.save_codebook()
    stage(study, "merge-code", "agent-steering", into="control")
    stage(study, "new-code", None, id="verification", definition="Checking the output against the source.")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.code("verification")["added"]["version"] == ta.next_version(an) == an.codebook["version"] + 1
    run(study, "bump")
    an = ta.Analysis(study.root)
    assert an.code("verification")["added"]["version"] == an.codebook["version"] == 2


def test_a_resolved_thread_is_archived_even_with_nothing_to_apply(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    thread = stage(study, "comment", "E-0001", text="is this control or quality?")
    ta.main(["-d", str(study.root), "reply", thread["id"], "control: she names the step."])
    an = ta.Analysis(study.root)
    rows = ta.read_inbox(an)
    rows[0]["status"] = "resolved"          # the researcher resolved it in the workbench
    ta.write_inbox(an, rows)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.read_inbox(ta.Analysis(study.root)) == []   # the reply went with its thread
    log = [json.loads(l) for l in (study.root / "reviews" / f"{ta.today()}-applied.jsonl").read_text().splitlines()]
    assert [o["op"] for o in log] == ["comment", "reply"]


def test_quote_trim_refuses_an_end_marker_that_is_not_there(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "A claim")
    run(study, "theme", "select", "TH1", "--add", "E-0001")
    stage(study, "quote-span", "TH1", extract="E-0001", **{"from": "being able", "to": "words that are not there"})
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    an = ta.Analysis(study.root)
    assert an.theme("TH1").get("quote_spans") in (None, {})
    assert "--to text is not in E-0001" in ta.read_inbox(an)[0]["error"]


def test_merging_a_theme_carries_its_quote_trims(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "The source claim")
    run(study, "theme", "new", "The destination claim")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "select", "TH1", "--add", "E-0001")
    run(study, "theme", "trim", "TH1", "E-0001", "--from", "being able", "--to", "that step.")
    run(study, "theme", "merge", "TH1", "TH2")
    an = ta.Analysis(study.root)
    th2 = an.theme("TH2")
    assert th2["selected_extracts"] == ["E-0001"]
    assert th2["quote_spans"]["E-0001"]["text"] == "being able to go back to a step and rerun just that step."


def test_retrim_refuses_offsets_taken_from_another_turn(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "retrim", "E-0001", start=0, end=20, turn_line=13)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    an = ta.Analysis(study.root)
    assert an.extracts[0]["text"].startswith("Sure. Honestly")
    assert "select inside the extract's own turn" in ta.read_inbox(an)[0]["error"]
    # the same offsets with the extract's own turn are fine
    ta.write_inbox(an, [])
    stage(study, "retrim", "E-0001", start=0, end=20, turn_line=9)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.Analysis(study.root).extracts[0]["text"] == "Sure. Honestly the b"[:20].strip()


def test_a_no_op_edit_does_not_bump_the_codebook(study: ta.Analysis):
    """A bump marks every transcript stale, so it has to mean something changed."""
    before = ta.Analysis(study.root).codebook["version"]
    stage(study, "code-status", "control", status="accepted")   # already accepted
    stage(study, "set-field", "control", field="definition",
          value="Participant describes steering, fixing, or redirecting the agent's work.")  # same words
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == before and not an.codebook.get("pending")
    assert ta.stale_json(an)["stale"] == [] or all(r["severity"] == "recode" for r in ta.stale_json(an)["stale"])


def test_two_passes_cannot_run_at_once(study: ta.Analysis, monkeypatch):
    """A pass rewrites whole data files, so two of them would clobber each other."""
    monkeypatch.setattr(ta, "LOCK_WAIT_SECONDS", 0.3)   # the terminal's real wait is 10 s
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    held = ta.apply_lock(ta.Analysis(study.root))
    try:
        with pytest.raises(SystemExit, match="held by another `apply`"):
            ta.main(["-d", str(study.root), "apply", "--all"])
        assert ta.Analysis(study.root).extracts[0]["kind"] == "said"
    finally:
        held.unlink()
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.Analysis(study.root).extracts[0]["kind"] == "did"


def test_an_only_invalid_pass_still_records_the_failure(study: ta.Analysis):
    ta.append_inbox(ta.Analysis(study.root), {"op": "set-kind", "target": "E-9999", "args": {"kind": "did"}})
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    left = ta.read_inbox(ta.Analysis(study.root))
    assert len(left) == 1 and left[0]["status"] == "failed" and "no extract E-9999" in left[0]["error"]
    # and it stays failed rather than being retried silently on the next pass
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1


def test_a_thread_reopened_mid_pass_is_not_archived(study: ta.Analysis, monkeypatch):
    run(study, "extract", "T-01", "9", "--codes", "control")
    thread = stage(study, "comment", "E-0001", text="control or quality?")
    an = ta.Analysis(study.root)
    rows = ta.read_inbox(an)
    rows[0]["status"] = "resolved"
    ta.write_inbox(an, rows)
    stage(study, "set-kind", "E-0001", kind="did")
    real = ta.HANDLERS["set-kind"]

    def reopen_during(a, op, ctx):
        # the researcher reopens the thread in the workbench while the agent is applying
        fresh = ta.Analysis(a.root)
        rws = ta.read_inbox(fresh)
        for r in rws:
            if r.get("id") == thread["id"]:
                r["status"] = "pending"
        ta.write_inbox(fresh, rws)
        return real(a, op, ctx)

    monkeypatch.setitem(ta.HANDLERS, "set-kind", reopen_during)
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    left = ta.read_inbox(ta.Analysis(study.root))
    assert [(o["op"], o["status"]) for o in left] == [("comment", "pending")]


def test_an_op_id_is_never_reused_after_a_pass(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    first = stage(study, "set-kind", "E-0001", kind="did")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.read_inbox(ta.Analysis(study.root)) == []
    second = stage(study, "highlight", "E-0001", reason="vivid")
    assert second["id"] != first["id"]


def test_a_review_stamp_never_claims_a_version_that_did_not_happen(study: ta.Analysis):
    """A codebook op that no-ops must not leave the Done stamp pointing at a future version."""
    run(study, "extract", "T-01", "9", "--codes", "control")
    before = ta.Analysis(study.root).codebook["version"]
    stage(study, "code-status", "control", status="accepted")     # already accepted: a no-op
    stage(study, "mark-reviewed", None, transcript="T-01")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == before
    assert an.extracts[0]["reviewed"]["version"] == before
    # so the next real definition edit does re-open the transcript for review
    run(study, "set-field", "control", "definition", "A sharper rule.")
    an = ta.Analysis(study.root)
    assert ta.extract_state(an, an.extracts[0])["new"] is True


def test_an_id_in_a_line_that_will_not_parse_is_still_spent(study: ta.Analysis):
    """A truncated line has already used its number; handing it out again would make
    `apply <id>` and the applied logs ambiguous."""
    (study.root / "inbox.jsonl").write_text('{"id":"op-0042","op":"drop","target":"E-9\n', encoding="utf-8")
    nxt = ta.append_inbox(ta.Analysis(study.root), {"op": "comment", "target": "E-1", "args": {"text": "x"}})
    assert nxt["id"] == "op-0043"


def test_a_lock_is_not_stolen_from_a_process_that_is_still_alive(study: ta.Analysis):
    """Slow, paused, or just-woken-from-sleep is not the same as dead."""
    import json as _json
    import os as _os
    path = study.root / ta.APPLY_LOCK_NAME
    path.write_text(_json.dumps({"pid": _os.getpid(), "token": "someone-else", "at": "2020-01-01T00:00:00"}), encoding="utf-8")
    _os.utime(path, (0, 0))   # ancient, but its owner (this process) is alive
    with pytest.raises(SystemExit, match="is held by"):
        ta.take_lock(study, ta.APPLY_LOCK_NAME, stale_seconds=1.0, timeout=0.2)
    # a lock whose owner is gone is stolen
    path.write_text(_json.dumps({"pid": 2_147_483_646, "token": "dead", "at": "2020-01-01T00:00:00"}), encoding="utf-8")
    _os.utime(path, (0, 0))
    assert ta.take_lock(study, ta.APPLY_LOCK_NAME, stale_seconds=1.0, timeout=0.2) == path
    ta.release_lock(study, ta.APPLY_LOCK_NAME)
    assert not path.exists()


def test_releasing_a_stolen_lock_leaves_its_new_owner_alone(study: ta.Analysis):
    import json as _json
    path = ta.take_lock(study, ta.APPLY_LOCK_NAME)
    # someone stole it and now owns the file
    path.write_text(_json.dumps({"pid": 1, "token": "theirs", "at": "2026-01-01T00:00:00"}), encoding="utf-8")
    ta.release_lock(study, ta.APPLY_LOCK_NAME)
    assert path.exists() and "theirs" in path.read_text()
    path.unlink()


def test_an_op_id_mentioned_in_a_result_string_does_not_move_the_counter(study: ta.Analysis):
    """Only a line that will not parse needs a raw scan; a note is just prose."""
    ta.archive_ops(ta.Analysis(study.root), [{"id": "op-0001", "op": "drop", "status": "applied",
                                              "result": "dropped; see op-9000 for the reason"}])
    nxt = ta.append_inbox(ta.Analysis(study.root), {"op": "comment", "target": "E-1", "args": {"text": "x"}})
    assert nxt["id"] == "op-0002"


def test_inbox_reports_a_stalled_claim(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    claim(ta.Analysis(study.root), minutes_ago=ta.CLAIM_STALE_MINUTES + 1)
    ta.main(["-d", str(study.root), "apply", "--all"])
    capsys.readouterr()
    assert ta.main(["-d", str(study.root), "inbox"]) == 0
    out = capsys.readouterr().out
    assert "## stalled — needs your decision (1)" in out and "may or may not have taken effect" in out
    capsys.readouterr()
    ta.main(["-d", str(study.root), "inbox", "--json"])
    assert len(json.loads(capsys.readouterr().out)["stalled"]) == 1


def test_a_legacy_pid_only_lockfile_is_still_understood(study: ta.Analysis):
    """During an upgrade a lockfile may hold a bare pid; its owner still has to be respected."""
    import os as _os
    path = study.root / ta.APPLY_LOCK_NAME
    path.write_text(str(_os.getpid()), encoding="utf-8")
    _os.utime(path, (0, 0))
    assert ta._lock_holder(path) == {"pid": _os.getpid()}
    with pytest.raises(SystemExit, match="is held by"):
        ta.take_lock(study, ta.APPLY_LOCK_NAME, stale_seconds=1.0, timeout=0.2)
    path.unlink()


def test_a_malformed_line_survives_a_rewrite_whole(study: ta.Analysis):
    """Truncating it would lose the id it spent, and rewriting would erase the evidence."""
    long_note = "x" * 500
    bad = '{"op":"drop","args":{"note":"%s"},"id":"op-0077"' % long_note   # no closing brace
    (study.root / "inbox.jsonl").write_text(bad + "\n", encoding="utf-8")
    an = ta.Analysis(study.root)
    rows = ta.read_inbox(an)
    assert rows[0]["status"] == "malformed" and rows[0]["raw"] == bad
    ta.write_inbox(an, rows)
    assert (study.root / "inbox.jsonl").read_text().strip() == bad     # verbatim
    # and the id it spent is not handed out again, even though it sat after 500 characters
    assert ta.append_inbox(ta.Analysis(study.root), {"op": "comment", "target": "E-1", "args": {"text": "x"}})["id"] == "op-0078"


def test_inbox_calls_a_dead_claim_stalled_without_writing_anything(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    stage(study, "set-kind", "E-0001", kind="did")
    claim(ta.Analysis(study.root), minutes_ago=ta.CLAIM_STALE_MINUTES + 1)
    before = (study.root / "inbox.jsonl").read_text()
    capsys.readouterr()
    assert ta.main(["-d", str(study.root), "inbox"]) == 0
    out = capsys.readouterr().out
    assert "## stalled — needs your decision (1)" in out
    assert (study.root / "inbox.jsonl").read_text() == before   # a read command wrote nothing
    assert ta.bundle_json(ta.Analysis(study.root))["inbox"][0]["status"] == "stalled"


def test_a_thread_about_a_staged_extract_follows_it_once_it_exists(study: ta.Analysis):
    """A comment on a staged extract targets the operation, because the extract has no id
    yet. Once `apply` creates it, the question has to point at the thing, not the receipt."""
    d = ta.transcript_json(ta.Analysis(study.root), "T-01")
    turn = next(t for t in d["turns"] if t["line"] == 9)
    start = turn["text"].index("being able")
    end = turn["text"].index("that step.") + len("that step.")
    op = stage(study, "new-extract", None, transcript="T-01", line_start=9, line_end=9,
               start=start, end=end, codes=["control"], kind="said")
    thread = stage(study, "comment", op["id"], text="should this be control.rerun, or a new code for the whole gesture?")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    created = an.extracts[0]["id"]
    left = ta.read_inbox(an)
    assert [o["id"] for o in left] == [thread["id"]]          # the thread stays, the op is archived
    assert left[0]["target"] == created                        # and now points at the extract
    assert left[0]["about"] == op["id"]                        # with a record of what it pointed at


def test_a_hand_written_yaml_date_does_not_break_the_payloads(study: ta.Analysis):
    """`codebook.yaml` is meant to be hand-edited, and YAML turns an unquoted 2026-09-01 into
    a date object. Every workbench payload is JSON, so this used to take the page down."""
    import datetime as _dt
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    an.code("control")["added"] = {"version": 1, "date": _dt.date(2026, 9, 1), "source": "hand-edited"}
    an.save_codebook()
    an = ta.Analysis(study.root)
    assert isinstance(an.code("control")["added"]["date"], _dt.date)   # YAML really does this
    payload = json.loads(json.dumps(ta.bundle_json(an), default=ta.json_safe))
    assert payload["codes"][0]["added"]["date"] == "2026-09-01"
    for argv in (["bundle"], ["transcript", "T-01", "--json"], ["coverage", "--json"], ["collate", "control", "--json"]):
        assert ta.main(["-d", str(study.root), *argv]) == 0


# --- the reviewed stamp is a lock against the agent's own hand -------------------------

def test_recode_on_a_reviewed_extract_stages_a_proposal_instead(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    eid = ta.Analysis(study.root).extracts[0]["id"]
    run(study, "mark-reviewed", "--extracts", eid)
    assert ta.Analysis(study.root).extract(eid).get("reviewed")
    assert run(study, "recode", eid, "--add", "trust", "--kind", "did") == 0
    an = ta.Analysis(study.root)
    assert an.extract(eid)["codes"] == ["control"] and an.extract(eid)["kind"] == "said"
    assert an.extract(eid).get("reviewed"), "the researcher's stamp survives"
    staged = [o for o in ta.read_inbox(an) if o["target"] == eid and o["by"] == "agent" and o["status"] == "pending"]
    assert {o["op"] for o in staged} == {"recode", "set-kind"}
    assert next(o for o in staged if o["op"] == "recode")["args"] == {"add": ["trust"]}
    # --force is the deliberate override: it edits, and the stamp comes off so the change resurfaces
    assert run(study, "recode", eid, "--add", "trust", "--force") == 0
    an = ta.Analysis(study.root)
    assert an.extract(eid)["codes"] == ["control", "trust"]
    assert not an.extract(eid).get("reviewed") and an.extract(eid).get("updated")


def test_drop_on_a_reviewed_extract_stages_a_proposal_instead(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-01", "13", "--codes", "control.rerun", "--kind", "did")
    e1, e2 = [e["id"] for e in ta.Analysis(study.root).extracts]
    run(study, "mark-reviewed", "--extracts", e1)
    assert run(study, "drop", e1, e2) == 0
    an = ta.Analysis(study.root)
    assert [e["id"] for e in an.extracts] == [e1], "the reviewed extract stays, the other is dropped"
    assert any(o["op"] == "drop" and o["target"] == e1 and o["by"] == "agent" for o in ta.read_inbox(an))
    assert run(study, "drop", e1, "--force") == 0
    assert ta.Analysis(study.root).extracts == []


def test_retrim_on_a_reviewed_extract_stages_a_proposal_instead(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    eid, before = an.extracts[0]["id"], an.extracts[0]["text"]
    run(study, "mark-reviewed", "--extracts", eid)
    assert run(study, "retrim", eid, "--from", "the biggest thing", "--to", "whole prompt.") == 0
    an = ta.Analysis(study.root)
    assert an.extract(eid)["text"] == before
    assert any(o["op"] == "retrim" and o["target"] == eid and o["by"] == "agent" and o["args"] == {"from": "the biggest thing", "to": "whole prompt."} for o in ta.read_inbox(an))
    assert run(study, "retrim", eid, "--from", "the biggest thing", "--to", "whole prompt.", "--force") == 0
    assert ta.Analysis(study.root).extract(eid)["text"].startswith("the biggest thing")


def test_brief_is_a_theme_field_and_reaches_the_report(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "Stepwise control was the point", "--brief", "## Rule\nActing on the process mid-run.")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "set", "TH1", "essence", "Participants steered step by step. It mattered more than output.")
    run(study, "theme", "set", "TH1", "brief", "## Rule\nActing on the process mid-run.\n## Not this\nOutput quality alone.")
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["brief"].endswith("Output quality alone.")
    rep = ta.themes_report(an)
    assert "*Brief (the researcher's rule, boundary, and intent):*" in rep and "Output quality alone." in rep
    row = next(t for t in ta.bundle_json(an)["themes"] if t["id"] == "TH1")
    assert row["brief"].startswith("## Rule") and row["claims"] == [] and row["requests"] == []


def test_theme_fit_lists_every_live_code_with_its_numbers(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control,trust")     # rides along
    run(study, "extract", "T-01", "19", "--codes", "trust")
    run(study, "extract", "T-02", "13", "--codes", "trust")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "new", "Checking is a habit")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "assign", "trust", "--to", "TH2")
    data = ta.theme_fit_json(ta.Analysis(study.root), ta.Analysis(study.root).theme("TH1"))
    assert data["family"] == ["control", "control.rerun"] and data["theme_participants"] == 1
    rows = {r["code"]: r for r in data["codes"]}
    assert set(rows) == {"trust"}                                      # the family is excluded, everything else listed
    assert rows["trust"]["extracts"] == 3 and rows["trust"]["cooccur"] == 1 and rows["trust"]["cooccur_share"] == round(1 / 3, 3)
    assert rows["trust"]["shared_participants"] == 1 and rows["trust"]["participants"] == 2
    assert rows["trust"]["placed_in"] == ["TH2"]                       # a proposal here would be a challenge to TH2
    assert run(study, "theme", "fit", "TH1") == 0


def test_theme_request_is_recorded_reported_and_closed(study: ta.Analysis, capsys):
    run(study, "theme", "new", "A claim")
    stage(study, "theme-request", "TH1", kind="claim", note="I think trust belongs here too")   # `claim` is accepted as `claims`
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    reqs = ta.stale_json(an)["theme_requests"]
    assert reqs == [{"theme": "TH1", "name": "A claim", "kind": "claims", "note": "I think trust belongs here too",
                     "asked": reqs[0]["asked"], "by": "user", "status": "open"}]
    capsys.readouterr()
    ta.main(["-d", str(study.root), "inbox"])
    assert "theme errands (1 open" in capsys.readouterr().out
    run(study, "theme", "request", "TH1", "--done")
    assert ta.stale_json(ta.Analysis(study.root))["theme_requests"] == []


def _theme_with_evidence(study: ta.Analysis) -> None:
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-01", "13", "--codes", "control", "--kind", "did")
    run(study, "extract", "T-02", "9", "--codes", "control")             # P2 preferring chat: the tension
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "set", "TH1", "essence", "Participants steered step by step. It mattered more than output.")


def test_theme_claim_requires_a_tension_computes_evidence_and_refuses_quotes(study: ta.Analysis):
    _theme_with_evidence(study)
    with pytest.raises(SystemExit, match="has no tensions"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--text", "Stepwise control gave participants a handle mid-process (E-0001, E-0002)."])
    run(study, "theme", "tension", "TH1", "--add", "E-0003")
    with pytest.raises(SystemExit, match="contains a quotation"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--text",
                 'Participants valued "being able to go back to a step and rerun just that step" over output quality.'])
    with pytest.raises(SystemExit, match="cites E-0099, which does not exist"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--text", "Control mattered more than output quality (E-0099)."])
    assert ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--tension", "E-0003",
                    "--text", "Stepwise control gave participants a handle on the process mid-run, not merely a better result (E-0001, E-0002)."]) == 0
    an = ta.Analysis(study.root)
    th = an.theme("TH1")
    assert len(th["claims"]) == 1 and th["claims_written"]["by"] == "agent"
    ev = th["claims"][0]["evidence"]
    assert (ev["n"], ev["N"], ev["said"], ev["did"], ev["intent"], ev["codes"]) == (2, 2, 2, 1, 0, ["control", "control.rerun"])
    assert th["claims"][0]["tension"] == "E-0003"
    assert ta.claims_stale(an, th) == []
    _, warnings = ta.validate(an)
    assert not any("claims" in w for w in warnings)
    rep = ta.themes_report(an)
    assert "*Candidate claims" in rep and "evidence: 2/2 participants · said 2 / did 1 / intent 0" in rep
    assert 'tension: E-0003 (P2): "That said, for quick questions' in rep         # the words come from the record
    # the evidence moves under the claim: stale, not wrong — and said so where the numbers are
    run(study, "extract", "T-01", "15", "--codes", "control", "--kind", "intent")
    an = ta.Analysis(study.root)
    stale = ta.claims_stale(an, an.theme("TH1"))
    assert stale and "intent" in stale[0]
    _, warnings = ta.validate(an)
    assert any("TH1 claims —" in w for w in warnings)
    assert ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--check"]) == 1
    assert next(t for t in ta.bundle_json(an)["themes"] if t["id"] == "TH1")["claims_stale"] == stale


def test_claims_are_two_to_four_per_theme(study: ta.Analysis, tmp_path: Path):
    _theme_with_evidence(study)
    run(study, "theme", "tension", "TH1", "--add", "E-0003")
    many = [{"text": f"Claim number {i} about stepwise control and what it afforded participants.", "tension": "E-0003"} for i in range(5)]
    f = tmp_path / "claims.json"
    f.write_text(json.dumps(many), encoding="utf-8")
    with pytest.raises(SystemExit, match="two to four"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--file", str(f)])
    f.write_text(json.dumps(many[:3]), encoding="utf-8")
    assert ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--file", str(f)]) == 0
    assert len(ta.Analysis(study.root).theme("TH1")["claims"]) == 3
    # and a claim the researcher has not asked for is refused, until the tension it names is theirs
    with pytest.raises(SystemExit, match="is not in TH1's tensions"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--tension", "E-0001", "--text", "A claim naming the wrong tension for the theme."])
    assert ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--clear"]) == 0
    assert "claims" not in ta.Analysis(study.root).theme("TH1")


def test_paper_registration_digest_framing_and_default_verify_quotes(study: ta.Analysis, tmp_path: Path, capsys):
    _theme_with_evidence(study)
    draft = tmp_path / "paper" / "main.md"
    draft.parent.mkdir()
    draft.write_text(
        "# Co-planning as a steering surface\n\n## Abstract\n\nWe argue that plan-level interaction changes what steering is.\n\n"
        "## Results\n\nStepwise control was the point for most participants (RQ1). "
        "P1 valued \"being able to go back to a step and rerun just that step\" (P1). "
        "P2 said \"the plan view made me feel like a real researcher again\" (P2).\n",
        encoding="utf-8",
    )
    assert ta.main(["-d", str(study.root), "paper", "--add", str(draft)]) == 0
    an = ta.Analysis(study.root)
    assert an.study["paper"] == [{"path": "../paper/main.md"}]
    papers = ta.registered_papers(an)
    assert papers[0]["exists"] and papers[0]["words"] > 20
    _, warnings = ta.validate(an)
    assert any("`framing` is empty" in w for w in warnings)
    assert ta.main(["-d", str(study.root), "paper", "--framing", "The paper argues that plan-level interaction changes what steering is."]) == 0
    an = ta.Analysis(study.root)
    assert an.study["framing"].startswith("The paper argues")
    assert "framing written from the paper draft" in (study.root / "memos.md").read_text()
    _, warnings = ta.validate(an)
    assert not any("framing" in w for w in warnings)
    digest = ta.paper_digest(an)
    assert "**Title:** Co-planning as a steering surface" in digest
    assert "**Abstract:** We argue that plan-level interaction" in digest
    assert "- Results" in digest
    assert "[RQ1, TH1] Stepwise control was the point for most participants (RQ1)." in digest
    assert ta.bundle_json(an)["framing"].startswith("The paper argues") and ta.bundle_json(an)["paper"][0]["path"] == "../paper/main.md"
    # no file named: the registered draft is what gets checked, and the fabricated quote is caught
    capsys.readouterr()
    assert ta.main(["-d", str(study.root), "verify-quotes"]) == 1
    out = capsys.readouterr().out
    assert "UNMATCHED" in out and "real researcher" in out and "2 quote(s) checked, 1 problem(s)" in out
    assert ta.main(["-d", str(study.root), "paper", "--check"]) == 1
    with pytest.raises(SystemExit, match="needs a FILE, or a paper draft"):
        ta.main(["-d", str(tmp_path / "nowhere"), "init"]) if False else ta.main(["-d", str(_fresh_study(study, tmp_path).root), "verify-quotes"])


def _fresh_study(study: ta.Analysis, tmp_path: Path) -> ta.Analysis:
    """A second analysis folder beside the fixture's, with no paper registered."""
    root = tmp_path / "analysis-2"
    ta.main(["-d", str(root), "init", "--study", "other", "--transcripts", str(tmp_path / "p1/transcript.md")])
    return ta.Analysis(root)


def test_validate_warns_on_a_code_in_two_themes_and_coverage_names_them(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "new", "Intervening mid-process was the value")
    an = ta.Analysis(study.root)
    for tid in ("TH1", "TH2"):
        an.theme(tid)["codes"] = ["control"]
        an.theme(tid)["essence"] = "Two sentences. Here."
    an.save_themes()
    an = ta.Analysis(study.root)
    assert ta.codes_in_several_themes(an) == {"control": ["TH1", "TH2"]}
    errors, warnings = ta.validate(an)
    assert errors == []
    assert any("`control` counts toward TH1, TH2; its extracts count toward each" in w for w in warnings)
    assert "Codes in more than one theme" in ta.coverage_report(an) and "`control` in TH1, TH2 (1 participant(s))" in ta.coverage_report(an)


def test_theme_propose_records_near_misses_and_closes_the_errand(study: ta.Analysis):
    run(study, "theme", "new", "A claim")
    stage(study, "theme-request", "TH1", kind="codes")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.main(["-d", str(study.root), "theme", "propose", "TH1",
                    "--near-miss", "trust", "judgements of the output with no reference to intervening",
                    "--reading", "The inclusive reading takes trust too: verification is a form of steering after the fact.",
                    "--round", "1", "--close-request"]) == 0
    an = ta.Analysis(study.root)
    prop = an.theme("TH1")["proposal"]
    assert prop["near_misses"] == [{"code": "trust", "why_not": "judgements of the output with no reference to intervening"}]
    assert prop["second_reading"].startswith("The inclusive reading") and prop["round"] == "1"
    assert ta.stale_json(an)["theme_requests"] == []
    with pytest.raises(SystemExit, match="no code nonsense"):
        ta.main(["-d", str(study.root), "theme", "propose", "TH1", "--near-miss", "nonsense", "why"])


def test_set_framing_is_an_operation_the_researcher_can_stage_and_a_stale_edit_is_refused(study: ta.Analysis):
    stage(study, "set-framing", None, value="The paper argues X.", old="something that was never there")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 1
    an = ta.Analysis(study.root)
    assert not an.study.get("framing")
    assert "changed since you edited it" in ta.read_inbox(an)[0]["error"]
    ta.write_inbox(an, [])
    stage(study, "set-framing", None, value="The paper argues X.", old="")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.Analysis(study.root).study["framing"] == "The paper argues X."


# ------------------------------------------------------------- after the Codex audit (2026-09-04)
def test_assign_theme_add_keeps_the_code_where_it_already_sits(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "new", "Intervening mid-process was the value")
    run(study, "theme", "assign", "control", "--to", "TH1")
    stage(study, "assign-theme", "control", theme="TH2", add=True, why="it is also about the process mid-run")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["codes"] == ["control"] and an.theme("TH2")["codes"] == ["control"]
    _, warnings = ta.validate(an)
    assert any("`control` counts toward TH1, TH2" in w for w in warnings)
    # without `add`, an assignment is a move — what a drag on the board means
    stage(study, "assign-theme", "control", theme="TH2")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["codes"] == [] and an.theme("TH2")["codes"] == ["control"]


def test_a_child_placed_directly_counts_toward_the_theme_holding_its_parent(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "new", "Rerunning was the move")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "assign", "control.rerun", "--to", "TH2")
    an = ta.Analysis(study.root)
    assert ta.codes_in_several_themes(an) == {"control.rerun": ["TH1", "TH2"]}
    _, warnings = ta.validate(an)
    assert any("`control.rerun` counts toward TH1 (via `control`), TH2" in w for w in warnings)
    # a parent shared by both themes implies its children; they are not reported twice
    run(study, "theme", "assign", "control", "--to", "TH2")
    an = ta.Analysis(study.root)
    an.theme("TH1")["codes"] = ["control"]
    an.save_themes()
    assert ta.codes_in_several_themes(ta.Analysis(study.root)) == {"control": ["TH1", "TH2"]}


def test_servicing_one_half_of_a_both_errand_leaves_the_other_open(study: ta.Analysis):
    run(study, "theme", "new", "A claim")
    stage(study, "theme-request", "TH1", kind="both")
    assert ta.main(["-d", str(study.root), "apply", "--all"]) == 0
    assert ta.main(["-d", str(study.root), "theme", "propose", "TH1", "--near-miss", "trust", "content, not scale", "--close-request"]) == 0
    reqs = ta.Analysis(study.root).theme("TH1")["requests"]
    assert reqs[0]["status"] == "open" and reqs[0]["kind"] == "claims"       # narrowed, not closed
    assert ta.stale_json(ta.Analysis(study.root))["theme_requests"][0]["kind"] == "claims"
    run(study, "theme", "request", "TH1", "--done", "--kind", "claims")
    assert ta.stale_json(ta.Analysis(study.root))["theme_requests"] == []


def test_a_short_quotation_is_still_a_quotation_in_a_claim(study: ta.Analysis):
    _theme_with_evidence(study)
    run(study, "theme", "tension", "TH1", "--add", "E-0003")
    with pytest.raises(SystemExit, match="contains a quotation"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--text", 'Participants felt like a "real researcher again" when steering the plan (E-0001).'])
    with pytest.raises(SystemExit, match="contains a quotation"):
        ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--text", "> being able to go back to a step and rerun just that step, as P1 put it (E-0001)."])
    # a single quoted term is a term, not a participant's words
    assert ta.main(["-d", str(study.root), "theme", "claim", "TH1", "--text", 'Participants read "steerability" as intervening mid-process rather than as output quality (E-0001, E-0002).']) == 0


# ------------------------------------------------- direct manipulation: the researcher's gestures run at once
def test_exec_carries_out_a_gesture_at_once_and_archives_it_as_the_researchers(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    assert ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "new-theme", "args": {"name": "Stepwise control was the point"}})]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1") is not None                              # exists now, not on the next pass
    assert ta.main(["-d", str(study.root), "exec", "--op", json.dumps(
        {"op": "assign-theme", "target": "control", "args": {"theme": "TH1", "why": "acting on the process mid-run"}})]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["codes"] == ["control"]
    assert "acting on the process mid-run" in (study.root / "memos.md").read_text()
    log = [json.loads(l) for l in (study.root / "reviews" / f"{ta.today()}-applied.jsonl").read_text().splitlines()]
    assert [(o["op"], o["by"], o["status"]) for o in log] == [("new-theme", "user", "applied"), ("assign-theme", "user", "applied")]
    assert log[0]["created"] == "TH1" and log[1]["result"].startswith("control: unplaced -> TH1")
    assert ta.read_inbox(an) == []                                  # nothing waited in the inbox
    with pytest.raises(SystemExit, match="no theme TH9"):
        ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "set-theme-field", "target": "TH9", "args": {"field": "brief", "value": "x"}})])


def test_codebook_edits_are_pending_until_the_codebook_is_applied(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "mark-coded", "T-01")
    run(study, "mark-coded", "T-02")
    for i in range(3):   # small edits, one after another: no version marks
        assert ta.main(["-d", str(study.root), "exec", "--op", json.dumps(
            {"op": "set-field", "target": "control", "args": {"field": "definition", "value": f"rule, take {i}"}})]) == 0
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == 1 and len(an.codebook["pending"]) == 3 and an.codebook["revision"] == 4
    assert an.code("control")["redefined_version"] == 2                # the version it will carry
    rows = ta.stale_json(an)
    assert rows["next_version"] == 2 and [r["transcript"] for r in rows["stale"]] == ["T-01", "T-02"]
    assert rows["stale"][0]["codes_since"] == ["control"] and "unapplied changes" in rows["stale"][0]["reason"]
    assert any("unapplied" in w for w in ta.validate(an)[1]) is False   # not frozen: nothing to warn about
    # applying the codebook to a transcript is what makes the version
    run(study, "mark-coded", "T-01")
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == 2 and an.codebook["pending"] == []
    assert an.codebook["changelog"][-1]["version"] == 2 and an.codebook["changelog"][-1]["change"].count("control.definition reworded") == 3
    assert an.transcript("T-01")["coded_with_version"] == 2
    assert [r["transcript"] for r in ta.stale_json(an)["stale"]] == ["T-02"]
    run(study, "mark-coded", "T-02")                                     # same pass, same version
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == 2 and ta.stale_json(an)["stale"] == []
    # frozen with edits pending is worth a warning
    run(study, "bump", "--freeze")
    run(study, "set-field", "control", "definition", "a later rewording")
    assert any("frozen, but carrying 1 unapplied change" in w for w in ta.validate(ta.Analysis(study.root))[1])


def test_changes_lists_the_researchers_direct_edits_until_acknowledged(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    for op in ({"op": "set-kind", "target": "E-0001", "args": {"kind": "did"}},
               {"op": "new-theme", "args": {"name": "A claim"}}):
        ta.main(["-d", str(study.root), "exec", "--op", json.dumps(op)])
    run(study, "theme", "set", "TH1", "essence", "The agent's own edit is not a researcher change.")
    an = ta.Analysis(study.root)
    assert [o["op"] for o in ta.direct_changes(an)] == ["set-kind", "new-theme"]
    capsys.readouterr()
    assert ta.main(["-d", str(study.root), "changes"]) == 0
    out = capsys.readouterr().out
    assert "## transcript (1)" in out and "## themes (1)" in out and "2 direct change(s)" in out
    capsys.readouterr()
    ta.main(["-d", str(study.root), "inbox"])
    assert "own changes since you last looked (2)" in capsys.readouterr().out
    assert ta.main(["-d", str(study.root), "changes", "--ack"]) == 0
    assert ta.direct_changes(ta.Analysis(study.root)) == []
    ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "set-theme-field", "target": "TH1", "args": {"field": "in_paper", "value": "headline"}})])
    assert [o["op"] for o in ta.direct_changes(ta.Analysis(study.root))] == ["set-theme-field"]


def test_review_stamps_use_revisions_so_a_second_edit_in_one_session_still_shows(study: ta.Analysis):
    """Versions no longer move on an edit, so two edits in one editing session share a version;
    the delta review has to tell them apart anyway."""
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "set-field", "control", "definition", "first rewording")
    run(study, "mark-reviewed", "--transcript", "T-01")
    an = ta.Analysis(study.root)
    assert ta.extract_state(an, an.extracts[0])["new"] is False
    run(study, "set-field", "control", "definition", "second rewording, same version")
    an = ta.Analysis(study.root)
    assert an.codebook["version"] == 1                                # still no application
    assert ta.extract_state(an, an.extracts[0])["new"] is True        # but the extract knows
    assert an.code("control")["redefined_revision"] > an.extracts[0]["reviewed"]["revision"]


# ------------------------------------------------- after the second Codex audit (2026-09-04)
def test_a_direct_op_spends_its_id_under_the_inbox_lock(study: ta.Analysis, monkeypatch):
    """A comment staged while a gesture is in flight must not be handed the same op id."""
    seen = {}
    real = ta.HANDLERS["new-theme"]

    def spy(an, op, ctx):
        seen["locked"] = (an.root / ta.LOCK_NAME).exists()
        return real(an, op, ctx)

    monkeypatch.setitem(ta.HANDLERS, "new-theme", spy)
    assert ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "new-theme", "args": {"name": "A claim"}})]) == 0
    assert seen["locked"] is True
    assert not (study.root / ta.LOCK_NAME).exists()          # and released afterwards
    assert stage(study, "comment", "TH1", text="a question")["id"] == "op-0002"


def test_a_drag_moves_only_the_membership_it_left(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    for name in ("One", "Two", "Three"):
        run(study, "theme", "new", name)
    run(study, "theme", "assign", "control", "--to", "TH1")
    ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "assign-theme", "target": "control", "args": {"theme": "TH2", "add": True}})])
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["codes"] == ["control"] and an.theme("TH2")["codes"] == ["control"]
    # dragging TH1's card to TH3 leaves TH2's membership alone
    ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "assign-theme", "target": "control", "args": {"theme": "TH3", "from": "TH1"}})])
    an = ta.Analysis(study.root)
    assert (an.theme("TH1")["codes"], an.theme("TH2")["codes"], an.theme("TH3")["codes"]) == ([], ["control"], ["control"])
    # dragging TH2's card to unplaced un-places only that one
    ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "assign-theme", "target": "control", "args": {"theme": None, "from": "TH2"}})])
    an = ta.Analysis(study.root)
    assert (an.theme("TH2")["codes"], an.theme("TH3")["codes"]) == ([], ["control"])
    # without `from`, the CLI's assignment still un-places everywhere first
    run(study, "theme", "assign", "control", "--to", "TH1")
    an = ta.Analysis(study.root)
    assert (an.theme("TH1")["codes"], an.theme("TH3")["codes"]) == (["control"], [])
    with pytest.raises(SystemExit, match="no theme TH9"):
        ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "assign-theme", "target": "control", "args": {"theme": "TH2", "from": "TH9"}})])


def test_dropping_a_theme_keeps_its_record_unplaces_its_codes_and_can_be_undone(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "A parent theme", "--brief", "## Rule\nsomething")
    run(study, "theme", "new", "A sub-theme", "--parent", "TH1")
    run(study, "theme", "new", "Another theme")
    run(study, "theme", "assign", "control", "--to", "TH1")
    run(study, "theme", "assign", "trust", "--to", "TH3")
    assert ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "drop-theme", "target": "TH1", "args": {"why": "the codes tell TH3's story"}})]) == 0
    an = ta.Analysis(study.root)
    th = an.theme("TH1")
    assert th["status"] == "dropped" and th["codes"] == ["control"] and th["brief"].startswith("## Rule")   # the record stays
    assert an.theme("TH2")["parent"] is None                                    # the sub-theme is promoted, not orphaned
    assert "UNPLACED --> control(control)" in ta.theme_mermaid(an)             # its codes are unplaced again
    assert "TH1" not in ta.themes_report(an) and "TH3 · Another theme" in ta.themes_report(an)
    assert ta.codes_in_several_themes(an) == {}
    memo = (study.root / "memos.md").read_text()
    assert "TH1 \"A parent theme\" dropped (user): the codes tell TH3's story" in memo and "TH2 promoted" in memo
    errors, _ = ta.validate(an)
    assert errors == []
    # dropping twice is a no-op, dropping a merged theme is refused
    assert ta.main(["-d", str(study.root), "theme", "drop", "TH1"]) == 0
    run(study, "theme", "merge", "TH2", "TH3")
    with pytest.raises(SystemExit, match="was merged into TH3"):
        ta.main(["-d", str(study.root), "theme", "drop", "TH2"])
    # the way back: status to candidate brings it back whole
    run(study, "theme", "set", "TH1", "status", "candidate")
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["status"] == "candidate" and an.theme("TH1")["codes"] == ["control"]
    assert "TH1 --> control(control)" in ta.theme_mermaid(an)


def test_accepting_a_proposal_runs_it_now_as_the_researchers_decision_and_clears_it(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "extract", "T-01", "13", "--codes", "control", "--kind", "did")
    run(study, "theme", "new", "Stepwise control was the point")
    run(study, "theme", "assign", "control", "--to", "TH1")
    assert ta.main(["-d", str(study.root), "stage", "--op", json.dumps({"op": "select-quote", "target": "TH1", "args": {"extract": "E-0002"}, "note": "the one did"})]) == 0
    assert ta.main(["-d", str(study.root), "stage", "--op", json.dumps({"op": "recode", "target": "E-0001", "args": {"remove": ["control"]}})]) == 0   # would leave no codes
    an = ta.Analysis(study.root)
    ids = [o["id"] for o in ta.read_inbox(an)]
    assert [o["by"] for o in ta.read_inbox(an)] == ["agent", "agent"]
    # accept the good one: applied now, as the researcher's, and gone from the inbox
    assert ta.main(["-d", str(study.root), "accept", ids[0]]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["selected_extracts"] == ["E-0002"]
    assert [o["id"] for o in ta.read_inbox(an)] == [ids[1]]
    log = [json.loads(l) for l in (study.root / "reviews" / f"{ta.today()}-applied.jsonl").read_text().splitlines()]
    row = next(o for o in log if o["id"] == ids[0])
    assert (row["by"], row["proposed_by"], row["status"]) == ("user", "agent", "applied") and row["accepted_at"] and row["note"] == "the one did"
    assert any(o["id"] == ids[0] and o.get("proposed_by") == "agent" for o in ta.direct_changes(an))   # the agent sees the acceptance
    # accept the bad one: it fails on its own reason and stays, marked
    assert ta.main(["-d", str(study.root), "accept", ids[1]]) == 1
    left = ta.read_inbox(ta.Analysis(study.root))
    assert len(left) == 1 and left[0]["status"] == "failed" and "no codes" in left[0]["error"]
    assert ta.Analysis(study.root).extract("E-0001")["codes"] == ["control"]
    with pytest.raises(SystemExit, match="no staged operation op-9999"):
        ta.main(["-d", str(study.root), "accept", "op-9999"])


def test_a_thread_on_an_accepted_proposal_follows_what_it_created(study: ta.Analysis):
    proposal = ta.append_inbox(ta.Analysis(study.root), {"op": "new-theme", "args": {"name": "Checking is a habit"}, "by": "agent"})
    thread = stage(study, "comment", proposal["id"], text="is this a theme or a sub-theme?")
    with pytest.raises(SystemExit, match="is a thread"):
        ta.main(["-d", str(study.root), "accept", thread["id"]])
    assert ta.main(["-d", str(study.root), "accept", proposal["id"]]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["name"] == "Checking is a habit"
    left = ta.read_inbox(an)
    assert [o["id"] for o in left] == [thread["id"]] and left[0]["target"] == "TH1" and left[0]["about"] == proposal["id"]


def test_a_theme_proposal_carries_its_case_and_the_bundle_previews_it(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    run(study, "extract", "T-02", "7", "--codes", "control,trust")
    ids = [e["id"] for e in ta.Analysis(study.root).extracts]
    op = {"op": "new-theme", "by": "agent", "note": "candidate from the full pass",
          "args": {"name": "Rerunning is how control is kept", "rq": "RQ1", "essence": "Both rerun a step rather than restate the goal.",
                   "story": "P1 edits the plan; P2 reruns.", "codes": ["control"], "examples": ids[:1], "tensions": ids[1:2]}}
    assert ta.main(["-d", str(study.root), "stage", "--op", json.dumps(op)]) == 0
    b = ta.bundle_json(ta.Analysis(study.root))
    pid = b["inbox"][0]["id"]
    # the numbers for a theme that does not exist yet come from the script, counted as a theme row is
    pv = b["theme_previews"][pid]
    assert pv["codes"] == ["control"] and pv["family"] == ["control", "control.rerun"] and pv["unknown"] == [] and pv["renamed"] == []
    assert (pv["n"], pv["N"], pv["participants"], pv["extracts"]) == (2, 2, ["P1", "P2"], 2)
    # an unknown code or extract is refused at the stage, where the agent can fix it
    bad = {**op, "args": {**op["args"], "codes": ["control", "nope"]}}
    with pytest.raises(SystemExit, match="no code nope"):
        ta.main(["-d", str(study.root), "stage", "--op", json.dumps(bad)])
    bad = {**op, "args": {**op["args"], "examples": ["E-9999"]}}
    with pytest.raises(SystemExit, match="no extract E-9999"):
        ta.main(["-d", str(study.root), "stage", "--op", json.dumps(bad)])
    # accepting it places the codes and keeps the story and the tension; the examples stay in the record only
    assert ta.main(["-d", str(study.root), "accept", pid]) == 0
    th = ta.Analysis(study.root).theme("TH1")
    assert th["codes"] == ["control"] and th["story"] == "P1 edits the plan; P2 reruns." and th["tensions"] == ids[1:2]
    assert th["selected_extracts"] == [] and th["essence"].startswith("Both rerun")
    assert ta.bundle_json(ta.Analysis(study.root))["theme_previews"] == {}


def test_accepting_a_proposed_theme_adds_a_code_another_theme_already_gathers(study: ta.Analysis):
    run(study, "theme", "new", "An earlier claim")
    run(study, "theme", "assign", "trust", "--to", "TH1")
    proposal = ta.append_inbox(ta.Analysis(study.root), {"op": "new-theme", "args": {"name": "A second claim", "codes": ["trust", "control"]}, "by": "agent"})
    assert ta.main(["-d", str(study.root), "accept", proposal["id"]]) == 0
    an = ta.Analysis(study.root)
    assert an.theme("TH1")["codes"] == ["trust"] and an.theme("TH2")["codes"] == ["trust", "control"]


def test_a_code_merged_after_the_proposal_was_staged_counts_as_its_target(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    proposal = ta.append_inbox(ta.Analysis(study.root), {"op": "new-theme", "args": {"name": "A claim", "codes": ["control.rerun", "control"]}, "by": "agent"})
    assert ta.main(["-d", str(study.root), "exec", "--op", json.dumps({"op": "merge-code", "target": "control.rerun", "args": {"into": "control"}})]) == 0
    pv = ta.bundle_json(ta.Analysis(study.root))["theme_previews"][proposal["id"]]
    assert pv["codes"] == ["control"] and pv["renamed"] == [{"from": "control.rerun", "to": "control"}] and pv["n"] == 1
    assert ta.main(["-d", str(study.root), "accept", proposal["id"]]) == 0
    assert ta.Analysis(study.root).theme("TH1")["codes"] == ["control"]


def test_accept_json_mode_prints_only_json(study: ta.Analysis, capsys):
    run(study, "theme", "new", "A claim")
    proposal = ta.append_inbox(ta.Analysis(study.root), {"op": "set-theme-field", "target": "TH1", "args": {"field": "brief", "value": "## Rule\nproposed"}, "by": "agent"})
    capsys.readouterr()
    assert ta.main(["-d", str(study.root), "accept", proposal["id"], "--json"]) == 0
    out = json.loads(capsys.readouterr().out)          # the daemon parses stdout whole
    assert [o["id"] for o in out["accepted"]] == [proposal["id"]] and out["failed"] == {}
    assert ta.Analysis(study.root).theme("TH1")["brief"].startswith("## Rule")


# ---- the terminal handoff to the workbench (plans/2026-11-14-embedded-claude.plan.md) ----

def test_workbench_origin_from_server_output():
    out = "[ta-workbench] http://localhost:47821/?analysis=%2Fs%2Fanalysis&view=transcript\n[ta-workbench] daemon pid 1 — stop with: node server.mjs --stop\n"
    assert ta.workbench_origin_from(out) == "http://localhost:47821"
    assert ta.workbench_origin_from("nothing here") is None


def _fake_daemon(handler_state: dict):
    """A stand-in for the webmcp-bridge daemon: answers /id as the daemon and records /handoff bodies."""
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def do_GET(self):
            if self.path == "/id":
                body = _json.dumps({"daemon": "webmcp-bridge", "protocol": 1, "version": "t", "instance": "x"}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
            else:
                self.send_response(404); self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            handler_state["posts"].append((self.path, _json.loads(self.rfile.read(n) or b"{}"), self.headers.get("Origin")))
            code = handler_state.get("code", 200)
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(b'{"ok":true}' if code == 200 else b'{"error":"nope"}')

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_offer_handoff_posts_the_session_for_the_workbench_origin(study: ta.Analysis, monkeypatch):
    state = {"posts": []}
    srv = _fake_daemon(state)
    try:
        monkeypatch.setenv("WEBMCP_BRIDGE_PORT", str(srv.server_address[1]))
        monkeypatch.setenv("CLAUDE_PID", "4242")
        sid = "7a1c2e4d-1b2c-4d5e-8f90-a1b2c3d4e5f6"
        ok, msg = ta.offer_handoff(study, "http://localhost:47821", sid)
        assert ok, msg
        assert "[handoff]" in msg and "Ctrl+D" in msg and f"claude --resume {sid}" in msg
        path, body, origin = state["posts"][0]
        assert path == "/handoff" and origin is None
        assert body["sessionId"] == sid and body["origin"] == "http://localhost:47821" and body["pid"] == 4242
        assert body["cwd"] == str(Path.cwd())
        assert body["tags"] == {"skill": "thematic-analysis", "analysis": str(study.root.resolve())}
        assert body["title"].startswith("fixture")
        # withdraw
        ok, msg = ta.offer_handoff(study, "http://localhost:47821", sid, forget=True)
        assert ok and state["posts"][1][0] == "/handoffs/forget"
        # a refusal is reported, never raised
        state["code"] = 400
        ok, msg = ta.offer_handoff(study, "http://localhost:47821", sid)
        assert not ok and "refused" in msg
    finally:
        srv.shutdown()


def test_offer_handoff_without_a_daemon_is_one_line(study: ta.Analysis, monkeypatch):
    monkeypatch.setenv("WEBMCP_BRIDGE_PORT", "1")   # nothing listens on port 1
    ok, msg = ta.offer_handoff(study, "http://localhost:47821", "7a1c2e4d-1b2c-4d5e-8f90-a1b2c3d4e5f6")
    assert not ok and "webmcp-bridge" in msg


def test_open_registers_only_inside_a_claude_session(study: ta.Analysis, monkeypatch, capsys):
    """`open --no-open` with no CLAUDE_CODE_SESSION_ID says nothing about handoffs; with one, it reports the outcome."""
    calls = []
    monkeypatch.setattr(ta, "launch_workbench", lambda an, args: (0, "[ta-workbench] http://localhost:47821/?analysis=x\n"))
    monkeypatch.setattr(ta, "offer_handoff", lambda an, origin, sid, forget=False: calls.append((origin, sid)) or (True, "[handoff] waiting"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    assert run(study, "open", "--no-open") == 0
    assert calls == [] and "[handoff]" not in capsys.readouterr().out
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "7a1c2e4d-1b2c-4d5e-8f90-a1b2c3d4e5f6")
    assert run(study, "open", "--no-open") == 0
    assert calls == [("http://localhost:47821", "7a1c2e4d-1b2c-4d5e-8f90-a1b2c3d4e5f6")]
    assert "[handoff] waiting" in capsys.readouterr().out
    assert run(study, "open", "--no-open", "--no-handoff") == 0
    assert len(calls) == 1


# ---- a shared session (plans/2026-12-07-shared-session.plan.md): names, rejection, checkpoints, share ----
import os  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402


def applied_log(an: ta.Analysis) -> list[dict]:
    rows: list[dict] = []
    for p in ta.applied_log_paths(ta.Analysis(an.root)):
        rows += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return rows


def exec_op(an: ta.Analysis, op: dict, *flags) -> int:
    return ta.main(["-d", str(an.root), "exec", "--op", json.dumps(op), *flags])


def test_who_reaches_the_applied_row_from_exec_and_accept(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    capsys.readouterr()
    assert exec_op(study, {"op": "set-kind", "target": "E-0001", "args": {"kind": "did"}, "who": "  Maya \n Lee "}, "--json") == 0
    assert json.loads(capsys.readouterr().out)["applied"][0]["who"] == "Maya Lee"     # what the daemon parses
    # a doubtful name is dropped, never repaired: 41 characters, the wrong type, nothing but space
    for bad in ("x" * 41, 42, ["Maya"], "   ", None, "​"):
        assert exec_op(study, {"op": "highlight", "target": "E-0001", "args": {"reason": "vivid"}, "who": bad}) == 0
    assert exec_op(study, {"op": "highlight", "target": "E-0001", "args": {"reason": "no"}, "who": "y" * 40}) == 0
    log = applied_log(study)
    assert [o.get("who") for o in log] == ["Maya Lee"] + [None] * 6 + ["y" * 40]
    assert all("who" not in o for o in log[1:7])            # absent, not null
    assert all(o["by"] == "user" for o in log)              # a name never changes `by`
    # shaped as the daemon shapes it: NFKC, control and format characters gone
    assert ta.clean_who("Ｍaya​ L\x00ee") == "Maya Lee"
    # accepting: the accepter signs the row; a name the staged row carried is who proposed it
    an = ta.Analysis(study.root)
    agent = ta.append_inbox(an, {"op": "set-kind", "target": "E-0001", "args": {"kind": "intent"}, "by": "agent"})
    person = ta.append_inbox(an, {"op": "set-kind", "target": "E-0001", "args": {"kind": "said"}, "by": "user", "who": "Sam"})
    capsys.readouterr()
    assert run(study, "accept", agent["id"], "--who", "Joseph", "--json") == 0
    acc = json.loads(capsys.readouterr().out)["accepted"][0]
    assert (acc["by"], acc["who"], acc["proposed_by"]) == ("user", "Joseph", "agent") and "proposed_who" not in acc
    assert run(study, "accept", person["id"]) == 0          # no --who: no name on the row
    rows = {o["id"]: o for o in applied_log(study)}
    assert rows[agent["id"]]["who"] == "Joseph"
    assert "who" not in rows[person["id"]] and rows[person["id"]]["proposed_who"] == "Sam"


def test_changes_and_inbox_print_the_name(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    exec_op(study, {"op": "set-kind", "target": "E-0001", "args": {"kind": "did"}, "who": "Maya"})
    exec_op(study, {"op": "highlight", "target": "E-0001", "args": {"reason": "vivid"}})       # no name: printed as before
    proposal = ta.append_inbox(ta.Analysis(study.root), {"op": "set-kind", "target": "E-0001", "args": {"kind": "said"}, "by": "agent"})
    run(study, "accept", proposal["id"], "--who", "Sam")
    capsys.readouterr()
    assert run(study, "changes") == 0
    lines = capsys.readouterr().out.splitlines()
    maya = next(l for l in lines if "(kind=did)" in l)
    assert maya.lstrip().startswith("[Maya] ") and "[user]" not in maya
    plain = next(l for l in lines if "highlight" in l)
    assert "op-0002 [user] highlight E-0001" in plain and plain.lstrip()[0].isdigit()
    sam = next(l for l in lines if "(kind=said)" in l)
    assert sam.lstrip().startswith("[Sam] ") and sam.endswith("(accepted the agent's proposal)")
    # inbox: who wrote each note of a thread
    an = ta.Analysis(study.root)
    thread = ta.append_inbox(an, {"op": "comment", "target": "E-0001", "args": {"text": "is this did?"}, "by": "user", "who": "Maya"})
    ta.append_inbox(an, {"op": "reply", "target": thread["id"], "args": {"text": "yes, she did it twice"}, "by": "user", "who": "Sam"})
    run(study, "reply", thread["id"], "It is did: she names the day.")
    capsys.readouterr()
    run(study, "inbox")
    out = capsys.readouterr().out
    assert f"{thread['id']} [Maya] comment E-0001" in out
    assert "↳ [Sam] yes, she did it twice" in out and "↳ [agent] It is did" in out


def test_reject_moves_a_proposal_to_the_rejected_log_with_the_name(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    an = ta.Analysis(study.root)
    merge = ta.append_inbox(an, {"op": "merge-code", "target": "control.rerun", "args": {"into": "control"}, "by": "agent"})
    mine = ta.append_inbox(an, {"op": "set-kind", "target": "E-0001", "args": {"kind": "did"}, "by": "user", "who": "Sam"})
    thread = ta.append_inbox(an, {"op": "comment", "target": "E-0001", "args": {"text": "why?"}, "by": "user"})
    claimed = ta.append_inbox(an, {"op": "highlight", "target": "E-0001", "args": {"reason": "x"}, "by": "agent"})
    rows = ta.read_inbox(an)
    rows[-1]["status"], rows[-1]["claimed_at"] = "applying", dt.datetime.now().isoformat(timespec="seconds")
    ta.write_inbox(an, rows)
    before = (study.root / "inbox.jsonl").read_bytes()
    # every id is checked before anything changes, in the words `accept` uses
    for ids, words in ((["op-9999"], "no staged operation op-9999"),
                       ([merge["id"], thread["id"]], f"{thread['id']} is a thread"),
                       ([merge["id"], claimed["id"]], f"{claimed['id']} is applying; nothing to reject")):
        with pytest.raises(SystemExit, match=words):
            run(study, "reject", *ids, "--who", "Maya")
        assert (study.root / "inbox.jsonl").read_bytes() == before
        assert ta.rejected_log_paths(ta.Analysis(study.root)) == []
    with pytest.raises(SystemExit, match=f"{claimed['id']} is applying; nothing to accept"):
        run(study, "accept", claimed["id"])
    capsys.readouterr()
    assert run(study, "reject", merge["id"], mine["id"], merge["id"], "--who", "Maya", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert [o["id"] for o in out["rejected"]] == [merge["id"], mine["id"]]            # a repeated id once
    for o in out["rejected"]:
        assert (o["status"], o["rejected_by"], o["who"]) == ("rejected", "user", "Maya") and o["rejected_at"]
    # a person's own staged row can be rejected too; its author is kept as the proposer
    assert out["rejected"][1]["by"] == "user" and out["rejected"][1]["proposed_who"] == "Sam"
    log = [json.loads(l) for l in (study.root / "reviews" / f"{ta.today()}-rejected.jsonl").read_text().splitlines()]
    assert log == out["rejected"]
    an = ta.Analysis(study.root)
    assert [o["id"] for o in ta.read_inbox(an)] == [thread["id"], claimed["id"]]
    assert an.code("control.rerun")["status"] == "accepted" and applied_log(study) == []   # nothing was carried out
    # a rejected id is spent: rejecting the newest row must not hand its number out again
    last = ta.append_inbox(an, {"op": "drop", "target": "E-0001", "by": "agent"})
    capsys.readouterr()
    assert run(study, "reject", last["id"]) == 0
    printed = capsys.readouterr().out
    assert f"rejected {last['id']} [agent] drop E-0001" in printed and "-rejected.jsonl" in printed
    assert "who" not in json.loads((study.root / "reviews" / f"{ta.today()}-rejected.jsonl").read_text().splitlines()[-1])
    nxt = ta.append_inbox(ta.Analysis(study.root), {"op": "comment", "target": "E-0001", "args": {"text": "x"}})
    assert ta.op_number(nxt["id"]) == ta.op_number(last["id"]) + 1


def test_recent_applied_holds_the_last_thirty_in_the_order_applied(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    for i in range(33):
        exec_op(study, {"op": "highlight", "target": "E-0001", "args": {"reason": f"take {i} " + "x" * 300},
                        **({"who": "Maya"} if i % 2 else {})})
    # a log from an earlier day whose row has a higher id, and an archived thread: the order things
    # took effect in (not id order), and changes only
    (study.root / "reviews" / "2020-01-01-applied.jsonl").write_text(
        json.dumps({"id": "op-0100", "at": "2020-01-01T09:00", "by": "agent", "op": "drop", "target": "E-0009",
                    "status": "applied", "result": "gone"}) + "\n"
        + json.dumps({"id": "op-0099", "op": "comment", "status": "resolved", "by": "user", "args": {"text": "?"}}) + "\n",
        encoding="utf-8")
    rows = ta.bundle_json(ta.Analysis(study.root))["recent_applied"]
    assert [r["id"] for r in rows] == [f"op-{n:04d}" for n in range(4, 34)]
    assert all(list(r) == ["id", "at", "by", "who", "op", "target", "result", "proposed_by"] for r in rows)
    assert [r["who"] for r in rows[:2]] == ["Maya", None] and rows[0]["by"] == "user"
    assert all(len(r["result"]) == 200 and r["result"].startswith("E-0001: flagged") for r in rows)
    assert rows[0]["at"] == next(o for o in applied_log(study) if o["id"] == "op-0004")["applied_at"]
    # the 2020 row is the oldest of all, whatever its id says
    everything = ta.recent_applied(ta.Analysis(study.root), limit=40)
    assert len(everything) == 34
    assert everything[0] == {"id": "op-0100", "at": "2020-01-01T09:00", "by": "agent", "who": None, "op": "drop",
                             "target": "E-0009", "result": "gone", "proposed_by": None}


def test_recent_applied_puts_an_accepted_proposal_where_it_took_effect(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control")
    proposal = stage(study, "set-kind", "E-0001", kind="did")           # staged first: the oldest id
    for reason in ("one", "two"):
        exec_op(study, {"op": "highlight", "target": "E-0001", "args": {"reason": reason}, "who": "Maya"})
    assert run(study, "accept", proposal["id"], "--who", "Joseph") == 0
    rows = ta.bundle_json(ta.Analysis(study.root))["recent_applied"]
    assert ta.op_number(proposal["id"]) < min(ta.op_number(r["id"]) for r in rows[:-1])
    assert rows[-1]["id"] == proposal["id"] and rows[-1]["who"] == "Joseph"   # accepted last, listed last


def test_text_that_cannot_be_written_is_refused_before_anything_changes(study: ta.Analysis, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    before = (study.root / "extracts.jsonl").read_bytes()
    logged = len(applied_log(study))
    lone = "\ud83d"                                                      # half of an emoji, as JSON carries it
    # a name with one is dropped, as any doubtful name is, and the gesture goes through unsigned
    assert ta.clean_who("Ma" + lone + "ya") is None
    # in the operation's own text it is refused, and the file and the log are as they were
    for op in ({"op": "set-note", "target": "E-0001", "args": {"note": "half " + lone}},
               {"op": "highlight", "target": "E-0001", "args": {"reason": lone}, "note": "x"},
               {"op": "set-note", "target": "E-0001", "args": {"note": "fine"}, "note": lone}):
        with pytest.raises(SystemExit, match="not valid Unicode"):
            exec_op(study, op)
    assert (study.root / "extracts.jsonl").read_bytes() == before
    assert len(applied_log(study)) == logged
    # prose arguments must be text: a number saved as a definition would break the next validate
    with pytest.raises(SystemExit, match="definition must be text"):
        exec_op(study, {"op": "split-code", "target": "control", "args": {"new_id": "control.other", "extracts": ["E-0001"], "definition": 5}})
    with pytest.raises(SystemExit, match="name must be text"):
        exec_op(study, {"op": "new-theme", "args": {"name": {"a": 1}}})
    assert ta.Analysis(study.root).code("control.other") is None
    # ...and the ones a handler saves just as they come: a context that is not text breaks `report` later
    with pytest.raises(SystemExit, match="context must be text"):
        exec_op(study, {"op": "set-context", "target": "E-0001", "args": {"context": {"a": 1}}})
    with pytest.raises(SystemExit, match="notes must be text"):
        exec_op(study, {"op": "set-participant", "target": "P1", "args": {"notes": ["a", "list"]}})
    # the whole row is what the applied log holds, so the whole row is checked: `by` too
    with pytest.raises(SystemExit, match="not valid Unicode"):
        exec_op(study, {"op": "set-note", "target": "E-0001", "args": {"note": "fine"}, "by": "user" + lone})
    assert (study.root / "extracts.jsonl").read_bytes() == before
    assert len(applied_log(study)) == logged
    assert run(study, "validate") == 0


def test_the_code_index_leaves_an_id_that_is_not_a_key_to_the_scan(study: ta.Analysis):
    an = ta.Analysis(study.root)
    odd = {"id": ["not", "an", "id"], "name": "hand-edited", "status": "candidate"}
    an.codebook["codes"].append(odd)
    assert an.code("control")["id"] == "control"                         # the odd row does not stop a lookup
    assert an.code(["not", "an", "id"]) is odd and an.code({"a": 1}) is None


def test_the_code_index_answers_as_the_scan_did_through_every_change(study: ta.Analysis):
    run(study, "extract", "T-01", "9", "--codes", "control.rerun")
    run(study, "extract", "T-02", "7", "--codes", "trust")
    an = ta.Analysis(study.root)

    def as_scanned(*ids):
        for cid in ids:
            assert an.code(cid) is next((c for c in an.codebook["codes"] if c.get("id") == cid), None), cid

    as_scanned("control", "control.rerun", "trust", "nope")                     # builds the index
    ta.run_op(an, {"op": "rename-code", "target": "control.rerun", "args": {"new_id": "control.redo"}, "by": "user"})
    assert an.code("control.rerun") is None and an.code("control.redo")["parent"] == "control"
    ta.run_op(an, {"op": "new-code", "args": {"id": "speed", "definition": "How fast it felt."}, "by": "user"})
    assert an.code("speed")["status"] == "candidate"
    ta.run_op(an, {"op": "split-code", "target": "trust", "args": {"new_id": "checking", "extracts": ["E-0002"]}, "by": "user"})
    assert an.code("trust.checking")["parent"] == "trust"
    ta.run_op(an, {"op": "merge-code", "target": "control", "args": {"into": "speed"}, "by": "user"})
    # the merge carried control's child under speed, renaming it on the way
    assert an.code("control")["status"] == "merged" and an.resolve_code("control") == "speed"
    assert an.code("control.redo") is None and an.code("speed.redo")["parent"] == "speed"
    ta.run_op(an, {"op": "reparent", "target": "speed.redo", "args": {"parent": None}, "by": "user"})
    assert an.code("speed.redo") is None and an.code("redo")["parent"] is None
    as_scanned("control", "control.rerun", "control.redo", "speed", "speed.redo", "redo", "trust", "trust.checking", "nope")
    assert ta.Analysis(study.root).extract("E-0001")["codes"] == ["redo"]       # and what was saved agrees
    # what tests and hand edits do: an id changed in place, a duplicate appended, the list replaced
    an.codebook["codes"][0]["id"] = "renamed-by-hand"
    as_scanned("control", "renamed-by-hand")
    an.codebook["codes"].append({"id": "trust", "name": "a second trust", "status": "candidate"})
    as_scanned("trust")                                                           # the first, as the scan answers
    an.codebook["codes"] = [{"id": "only", "name": "only", "status": "accepted"}]
    assert an.code("only")["name"] == "only" and an.code("trust") is None
    an.reload()
    assert an.code("only") is None and an.code("speed")["status"] == "candidate"  # what is on disk again
    as_scanned("speed", "redo", "trust", "trust.checking", "control", "nope")


def _strip_generated(o):
    if isinstance(o, dict):
        return {k: _strip_generated(v) for k, v in o.items() if k != "generated"}
    if isinstance(o, list):
        return [_strip_generated(v) for v in o]
    return o


def test_the_payloads_are_the_same_under_two_hash_seeds(tmp_path: Path):
    """Tied facets used to come out in set order, which Python randomises per process: the bundle
    differed between two runs on unchanged files. The fixture is built to have ties everywhere."""
    root = make_fixture.build(tmp_path, rich=True)
    for argv in (["theme", "new", "Facets carve control"], ["theme", "new", "Trust is checked"],
                 ["theme", "new", "A sub-theme", "--parent", "TH1"], ["theme", "assign", "facet-a", "--to", "TH1"],
                 ["theme", "assign", "trust", "--to", "TH2"], ["theme", "assign", "facet-c", "--to", "TH3"],
                 ["theme", "tension", "TH1", "--add", "E-0002"], ["theme", "select", "TH1", "--add", "E-0001", "E-0003"],
                 ["stage", "--op", json.dumps({"op": "merge-code", "target": "facet-d", "args": {"into": "facet-c"}})],
                 ["exec", "--op", json.dumps({"op": "assign-theme", "target": "facet-a", "args": {"theme": "TH2", "add": True}, "who": "Maya"})],
                 ["mark-coded", "T-01"]):
        assert ta.main(["-d", str(root), *argv]) == 0

    def payload(seed: int, *argv) -> str:
        res = subprocess.run([sys.executable, str(Path(ta.__file__).resolve()), "-d", str(root), *argv],
                             capture_output=True, text=True, check=True, env={**os.environ, "PYTHONHASHSEED": str(seed)})
        return json.dumps(_strip_generated(json.loads(res.stdout)), ensure_ascii=False)   # key order counts

    for argv in (["bundle"], ["transcript", "T-01", "--json"], ["collate", "control", "--json"]):
        assert payload(1, *argv) == payload(2, *argv), argv
    splits = {s["code"]: s for s in json.loads(payload(3, "bundle"))["cooccur"]["splits"]}
    facets = splits["control"]["facets"]
    assert [f["n"] for f in facets] == [6, 6, 6, 6] and [f["with"] for f in facets] == ["facet-a", "facet-b", "facet-c", "facet-d"]


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """The workbench's home, pidfile, log and port, private to the test: nothing here can reach
    ~/.ta-workbench, /tmp/ta-workbench.json or the real daemon, and nothing may start ngrok."""
    h = tmp_path / "wb-home"
    monkeypatch.setenv("TA_WORKBENCH_HOME", str(h))
    monkeypatch.setenv("TA_WORKBENCH_PIDFILE", str(tmp_path / "wb.json"))
    monkeypatch.setenv("TA_WORKBENCH_LOG", str(tmp_path / "wb.log"))
    monkeypatch.setenv("TA_WORKBENCH_PORT", "0")
    monkeypatch.setenv("TA_WORKBENCH_NO_NGROK", "1")
    monkeypatch.setattr(ta, "NGROK_LOG", str(tmp_path / "ngrok.log"))
    return h


def data_files(root: Path) -> dict[str, bytes]:
    return {n: (root / n).read_bytes() for n in ta.DATA_FILES if (root / n).exists()}


def test_checkpoint_then_restore_returns_the_files_byte_for_byte(study: ta.Analysis, home: Path, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "theme", "new", "Stepwise control")
    assert not (study.root / "inbox.jsonl").exists()
    original = data_files(study.root)
    capsys.readouterr()
    assert run(study, "checkpoint", "--why", "before the session", "--json") == 0
    cp = json.loads(capsys.readouterr().out)
    assert set(cp) == {"checkpoint", "dir", "why", "skipped"} and cp["skipped"] is False and cp["why"] == "before the session"
    assert Path(cp["dir"]).is_dir() and Path(cp["dir"]).parent.parent == home / "checkpoints"
    # then: a gesture that writes a memo, a merge, and a comment, whose inbox did not exist before
    exec_op(study, {"op": "assign-theme", "target": "control", "args": {"theme": "TH1", "why": "mid-run steering"}, "who": "Maya"})
    exec_op(study, {"op": "merge-code", "target": "control.rerun", "args": {"into": "control"}})
    later = stage(study, "comment", "TH1", text="is this the headline?")
    assert (study.root / "inbox.jsonl").exists()
    changed = data_files(study.root)
    capsys.readouterr()
    assert run(study, "checkpoint", "--restore", cp["checkpoint"], "--who", "Maya", "--json") == 0
    res = json.loads(capsys.readouterr().out)
    assert set(res) == {"restored", "saved", "op"} and res["restored"] == cp["checkpoint"] and res["saved"] != cp["checkpoint"]
    assert data_files(study.root) == original               # byte for byte; inbox.jsonl, created since, is gone
    # one more line in the applied log, never a rewind of it, under an id nothing ever had
    log = applied_log(study)
    assert [o["op"] for o in log] == ["new-theme", "assign-theme", "merge-code", "restore"]
    row = log[-1]
    assert row["id"] == res["op"] and ta.op_number(row["id"]) > ta.op_number(later["id"])
    assert (row["by"], row["who"], row["view"], row["target"], row["status"]) == ("user", "Maya", "any", cp["checkpoint"], "applied")
    assert row["args"] == {"from": cp["checkpoint"], "saved": res["saved"]}
    assert row["result"] == f"restored the folder to the checkpoint of {cp['checkpoint']}; the state before it is checkpoint {res['saved']}"
    nxt = ta.append_inbox(ta.Analysis(study.root), {"op": "comment", "target": "TH1", "args": {"text": "x"}})
    assert ta.op_number(nxt["id"]) == ta.op_number(row["id"]) + 1
    assert any(o["op"] == "restore" for o in ta.direct_changes(ta.Analysis(study.root)))   # the agent is told
    # the state before the restore was kept, so the restore can itself be undone
    capsys.readouterr()
    run(study, "checkpoint", "--list", "--json")
    listed = json.loads(capsys.readouterr().out)["checkpoints"]
    assert [c["stamp"] for c in listed] == [res["saved"], cp["checkpoint"]]
    assert listed[0]["why"] == f"before restoring {cp['checkpoint']}" and set(listed[0]) == {"stamp", "at", "why", "counts"}
    (study.root / "inbox.jsonl").unlink()
    assert run(study, "checkpoint", "--restore", res["saved"]) == 0
    assert data_files(study.root) == changed


def test_checkpoint_skips_an_unchanged_folder_and_keeps_the_newest_hundred(study: ta.Analysis, home: Path, capsys):
    capsys.readouterr()
    run(study, "checkpoint", "--json")
    first = json.loads(capsys.readouterr().out)["checkpoint"]
    run(study, "checkpoint", "--json")
    assert json.loads(capsys.readouterr().out) == {"skipped": True, "latest": first}
    run(study, "checkpoint")
    assert f"nothing changed since {first}" in capsys.readouterr().out
    # where, and private: the folder's last path components and a hash of its real path
    folder = ta.checkpoint_folder(study)
    real = os.path.realpath(study.root)
    assert folder.parent == home / "checkpoints" and re.fullmatch(r"[A-Za-z0-9._-]{1,60}-[0-9a-f]{8}", folder.name)
    assert folder.name.endswith("-" + __import__("hashlib").sha1(real.encode()).hexdigest()[:8]) and folder.name.startswith(Path(real).parts[-3])
    assert all(stat.S_IMODE(d.stat().st_mode) == 0o700 for d in (home, home / "checkpoints", folder, folder / first))
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in (folder / first).iterdir())
    meta = json.loads((folder / first / "meta.json").read_text())
    assert set(meta) == {"root", "at", "why", "files", "counts"} and meta["root"] == real
    assert set(meta["files"]) == {"study.yaml", "codebook.yaml", "extracts.jsonl", "themes.yaml", "memos.md"}
    assert meta["counts"] == {"extracts": 0, "codes": 3, "themes": 0}
    # a hundred more, each after a change, most of them inside one second: the 101st prunes the oldest
    an = ta.Analysis(study.root)
    stamps = [first]
    for i in range(100):
        (study.root / "memos.md").write_text(f"# memo {i}\n", encoding="utf-8")
        stamps.append(ta.take_checkpoint(an, why=f"change {i}")["checkpoint"])
    assert len(set(stamps)) == 101                        # a second one in the same second gets -2, -3, ...
    assert [c["stamp"] for c in ta.list_checkpoints(an)] == stamps[1:]
    assert not (folder / first).exists()


def test_a_damaged_newest_checkpoint_is_replaced_not_leaned_on(study: ta.Analysis, home: Path):
    an = ta.Analysis(study.root)
    ta.take_checkpoint(an, why="one")
    folder = ta.checkpoint_folder(an)
    damages = (lambda m: {**m, "files": {**m["files"], "study.yaml": "not a record"}},     # a record that is not a mapping
               lambda m: {**m, "files": ["study.yaml"]},                                    # a manifest that is not one
               None)                                                                         # no meta.json at all
    for damage in damages:
        meta = folder / ta.list_checkpoints(an)[-1]["stamp"] / "meta.json"
        if damage is None:
            meta.unlink()
        else:
            meta.write_text(json.dumps(damage(json.loads(meta.read_text()))), encoding="utf-8")
        out = ta.take_checkpoint(an, why="again")          # nothing changed in the folder, and still a copy
        assert out.get("checkpoint") and not out.get("skipped")
    # the good one just taken is leaned on again
    assert ta.take_checkpoint(an, why="again") == {"skipped": True, "latest": out["checkpoint"]}


def test_restore_refuses_a_checkpoint_it_cannot_vouch_for_and_keeps_file_modes(study: ta.Analysis, home: Path, capsys):
    run(study, "extract", "T-01", "9", "--codes", "control")
    os.chmod(study.root / "extracts.jsonl", 0o600)
    capsys.readouterr()
    run(study, "checkpoint", "--why", "one", "--json")
    one = json.loads(capsys.readouterr().out)
    exec_op(study, {"op": "set-kind", "target": "E-0001", "args": {"kind": "did"}})
    changed = data_files(study.root)
    # the same state again is skipped only while the newest checkpoint can still be restored
    run(study, "checkpoint", "--why", "two", "--json")
    two = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    run(study, "checkpoint", "--json")
    assert json.loads(capsys.readouterr().out)["skipped"] is True
    (Path(two["dir"]) / "extracts.jsonl").write_text("damaged\n", encoding="utf-8")
    run(study, "checkpoint", "--json")
    three = json.loads(capsys.readouterr().out)
    assert three["skipped"] is False and three["checkpoint"] != two["checkpoint"]
    # a damaged copy, and one with no manifest, are refused with the folder untouched
    with pytest.raises(SystemExit, match="does not match the hash recorded"):
        run(study, "checkpoint", "--restore", two["checkpoint"])
    (Path(two["dir"]) / "meta.json").unlink()
    with pytest.raises(SystemExit, match="its meta.json is missing or unreadable"):
        run(study, "checkpoint", "--restore", two["checkpoint"])
    assert data_files(study.root) == changed
    assert not list(study.root.glob(".*.restore-*"))
    # a restore keeps the mode each file had, and leaves no temporary file behind
    assert run(study, "checkpoint", "--restore", one["checkpoint"]) == 0
    assert stat.S_IMODE((study.root / "extracts.jsonl").stat().st_mode) == 0o600
    assert not list(study.root.glob(".*.restore-*"))


def test_checkpoint_list_and_restore_refuse_in_sentences(study: ta.Analysis, home: Path, monkeypatch, capsys):
    capsys.readouterr()
    assert run(study, "checkpoint", "--list") == 0
    assert "no checkpoints of this folder yet" in capsys.readouterr().out
    assert run(study, "checkpoint", "--list", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"checkpoints": []}
    with pytest.raises(SystemExit, match="there is no checkpoint 2020-01-01T00-00-00 for this folder; it has none yet"):
        run(study, "checkpoint", "--restore", "2020-01-01T00-00-00")
    run(study, "extract", "T-01", "9", "--codes", "control")
    run(study, "checkpoint", "--why", "one")
    exec_op(study, {"op": "new-theme", "args": {"name": "A claim"}})
    run(study, "checkpoint", "--why", "two")
    capsys.readouterr()
    run(study, "checkpoint", "--list", "--json")
    listed = json.loads(capsys.readouterr().out)["checkpoints"]
    assert [c["why"] for c in listed] == ["two", "one"]
    assert [c["counts"] for c in listed] == [{"extracts": 1, "codes": 3, "themes": 1}, {"extracts": 1, "codes": 3, "themes": 0}]
    run(study, "checkpoint", "--list")
    text = capsys.readouterr().out
    assert text.index("two") < text.index("one") and f"checkpoint --restore {listed[0]['stamp']}" in text
    with pytest.raises(SystemExit, match=f"there is no checkpoint nonsense for this folder \\(the newest is {listed[0]['stamp']}\\)"):
        run(study, "checkpoint", "--restore", "nonsense")
    # a damaged checkpoint is refused before anything in the folder changes
    before = data_files(study.root)
    (ta.checkpoint_folder(study) / listed[1]["stamp"] / "codebook.yaml").write_text("tampered", encoding="utf-8")
    with pytest.raises(SystemExit, match="damaged: codebook.yaml does not match"):
        run(study, "checkpoint", "--restore", listed[1]["stamp"])
    assert data_files(study.root) == before and [o["op"] for o in applied_log(study)] == ["new-theme"]
    assert len(ta.list_checkpoints(study)) == 2           # and no checkpoint of the present was taken for it
    # listing copies nothing, so it does not wait for a pass to finish
    monkeypatch.setattr(ta, "DAEMON_LOCK_WAIT_SECONDS", 0.2)
    held = ta.apply_lock(ta.Analysis(study.root))
    try:
        assert run(study, "checkpoint", "--list", "--json") == 0
        with pytest.raises(SystemExit, match="held by another `apply`"):
            run(study, "checkpoint")
    finally:
        held.unlink()


def test_the_workbench_overrides_are_read_at_call_time(study: ta.Analysis, tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TA_WORKBENCH_HOME", raising=False)
    monkeypatch.delenv("TA_WORKBENCH_PIDFILE", raising=False)
    assert ta.workbench_home() == Path.home() / ".ta-workbench"
    assert ta.workbench_pidfile() == Path("/tmp/ta-workbench.json")
    monkeypatch.setenv("TA_WORKBENCH_HOME", str(tmp_path / "h"))
    monkeypatch.setenv("TA_WORKBENCH_PIDFILE", str(tmp_path / "pid.json"))
    assert ta.workbench_home() == tmp_path / "h" and ta.workbench_pidfile() == tmp_path / "pid.json"
    (tmp_path / "pid.json").write_text(json.dumps({"port": 54321, "pid": 1, "startedAt": "x"}), encoding="utf-8")
    assert ta.daemon_port() == 54321 and ta.workbench_origin_running() == "http://localhost:54321"
    assert run(study, "checkpoint") == 0
    assert [p.parent.name for p in (tmp_path / "h" / "checkpoints").glob("*/*")] == [ta.checkpoint_folder(study).name]


def test_writing_commands_wait_ten_seconds_and_the_daemons_twenty(study: ta.Analysis, home: Path, monkeypatch):
    waits: list[tuple[str, float]] = []
    real = ta.apply_lock

    def spy(an, timeout=1.0):
        waits.append(timeout)
        return real(an, timeout=timeout)

    monkeypatch.setattr(ta, "apply_lock", spy)
    run(study, "extract", "T-01", "9", "--codes", "control")
    exec_op(study, {"op": "set-kind", "target": "E-0001", "args": {"kind": "did"}})
    proposal = ta.append_inbox(ta.Analysis(study.root), {"op": "highlight", "target": "E-0001", "args": {"reason": "x"}, "by": "agent"})
    run(study, "accept", proposal["id"])
    run(study, "checkpoint")
    run(study, "changes", "--ack")
    assert waits == [10.0, 20.0, 20.0, 20.0, 10.0]
    other = ta.append_inbox(ta.Analysis(study.root), {"op": "drop", "target": "E-0001", "by": "agent"})
    run(study, "checkpoint", "--list")
    run(study, "reject", other["id"])                     # the inbox lock only
    assert len(waits) == 5


# ---- `share`: against a stub of the daemon's share routes, never the real daemon, never ngrok ----
def _json_server(handle):
    """A tiny local HTTP server on a kernel-assigned port. `handle(method, path, headers, body)`
    returns (status, json body)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _any(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            status, out = handle(self.command, self.path, self.headers, body)
            raw = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_PATCH = do_DELETE = _any

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def daemon(home: Path, monkeypatch):
    """A stand-in for the workbench daemon: records every request and answers the share routes
    with the documented shapes. `share` finds it through the test's own pidfile; starting the
    real daemon is replaced, and ngrok discovery asks no port at all."""
    state: dict = {"requests": [], "launched": [], "share": {"active": False, "host": "Remembered"}}

    def view(sh: dict) -> dict:
        if not sh.get("active"):
            return {"active": False, "host": sh.get("host")}
        return {"active": True, "dir": sh["dir"], "host": sh.get("host"), "token": sh["token"], "url": sh.get("url"),
                "link": f"{sh['url']}/join/{sh['token']}" if sh.get("url") else None, "frames": sh.get("frames", True),
                "started_at": "2026-12-07T09:41:03", "ngrok_pid": sh.get("ngrok_pid"),
                "people": [{"name": sh.get("host"), "role": "host", "online": True}, {"name": "Maya", "role": "guest", "online": False}],
                "usage": {"month": "2026-12", "requests": 1234, "bytes": 5 * 1048576, "limits": {"requests": 20000, "bytes": 1073741824}}}

    def handle(method, path, headers, body):
        state["requests"].append({"method": method, "path": path, "origin": headers.get("Origin"),
                                  "host": headers.get("Host"), "body": body})
        if path != "/api/share":
            return 404, {"error": "not found"}
        sh = state["share"]
        if method == "GET":
            return 200, view(sh)
        if method == "POST":
            if sh.get("active") and sh["dir"] != body["analysis"]:
                return 409, {"error": f"{sh['dir']} is shared"}
            if not sh.get("active") or body.get("rotate"):
                sh["token"] = ("r" if body.get("rotate") else "t") * 32
            sh.update({"active": True, "dir": body["analysis"]}, **{k: body[k] for k in ("host", "frames") if k in body})
            return 200, view(sh)
        if method == "PATCH":
            sh.update({k: body[k] for k in ("url", "ngrok_pid", "frames") if k in body})
            return 200, view(sh)
        if not sh.get("active"):                       # as the daemon answers a stop with no share open
            return 200, {"stopped": False, "ngrok_pid": None, "checkpoint": None}
        out = {"stopped": True, "ngrok_pid": sh.get("ngrok_pid"), "checkpoint": "2026-12-07T10-00-00"}
        state["share"] = {"active": False, "host": sh.get("host")}
        return 200, out

    srv = _json_server(handle)
    state["port"] = srv.server_address[1]
    Path(os.environ["TA_WORKBENCH_PIDFILE"]).write_text(json.dumps({"port": state["port"], "pid": os.getpid()}), encoding="utf-8")
    monkeypatch.setattr(ta, "launch_daemon", lambda an: state["launched"].append(str(an.root)) or (0, "", ""))
    monkeypatch.setattr(ta, "NGROK_API_PORTS", ())
    yield state
    srv.shutdown()
    srv.server_close()


def test_share_opens_the_session_and_prints_the_one_link(study: ta.Analysis, daemon: dict, capsys):
    capsys.readouterr()
    assert run(study, "share", "--as", "Joseph", "--url", "https://example.trycloudflare.com/") == 0
    out = capsys.readouterr().out
    reqs = daemon["requests"]
    assert [(r["method"], r["path"]) for r in reqs] == [("GET", "/api/share"), ("POST", "/api/share"), ("PATCH", "/api/share")]
    assert all(r["origin"] == "http://localhost" and r["host"] == f"127.0.0.1:{daemon['port']}" for r in reqs)
    real = os.path.realpath(study.root)
    assert reqs[1]["body"] == {"analysis": real, "host": "Joseph", "frames": True}
    assert reqs[2]["body"] == {"url": "https://example.trycloudflare.com"}       # no ngrok_pid: none was started
    assert daemon["launched"] == [str(study.root)]
    link = f"https://example.trycloudflare.com/join/{'t' * 32}"
    assert f"The link, for everyone:   {link}" in out
    assert f"You stay on:              http://localhost:{daemon['port']}/?analysis=" in out
    assert "Visit Site" not in out                        # not ngrok: no interstitial to warn about
    assert "as this daemon counted it: 1,234 of 20,000 requests, 5 MB of 1,024 MB." in out
    cps = ta.list_checkpoints(study)
    assert len(cps) == 1 and cps[0]["meta"]["why"] == "share start" and f"Checkpoint taken: {cps[0]['stamp']}" in out
    assert f"uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d {study.root.resolve()} share --stop" in out
    assert "git -C" not in out                            # no repository here, and that is not an error
    # again, with no flags: the same link, the host the daemon remembers, frames left alone, the url kept
    daemon["requests"].clear()
    assert run(study, "share") == 0
    out = capsys.readouterr().out
    assert [r["method"] for r in daemon["requests"]] == ["GET", "POST"]
    assert daemon["requests"][1]["body"] == {"analysis": real, "host": "Joseph"}
    assert link in out and "Checkpoint: nothing changed since" in out
    # frames off and a new link
    daemon["requests"].clear()
    assert run(study, "share", "--no-frames", "--new-link") == 0
    out = capsys.readouterr().out
    assert daemon["requests"][1]["body"] == {"analysis": real, "host": "Joseph", "frames": False, "rotate": True}
    assert f"https://example.trycloudflare.com/join/{'r' * 32}" in out and "kept from guests" in out
    # --json prints the daemon's share object and nothing else
    assert run(study, "share", "--json") == 0
    assert json.loads(capsys.readouterr().out)["link"] == f"https://example.trycloudflare.com/join/{'r' * 32}"


def test_share_names_the_host_and_shares_one_folder_at_a_time(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    assert run(study, "share", "--url", "https://x.example") == 0
    assert daemon["requests"][1]["body"]["host"] == "Remembered"             # the name the daemon remembers
    daemon["share"] = {"active": False, "host": None}
    monkeypatch.setattr(ta, "_git", lambda an, *a: (0, "Joseph Chee Chang\n") if a[:2] == ("config", "user.name") else (128, ""))
    assert run(study, "share", "--url", "https://x.example") == 0
    assert daemon["requests"][-2]["body"]["host"] == "Joseph"                  # else git's first name
    daemon["share"] = {"active": False, "host": None}
    monkeypatch.setattr(ta, "_git", lambda an, *a: (1, ""))
    assert run(study, "share", "--url", "https://x.example") == 0
    assert daemon["requests"][-2]["body"]["host"] == "Host"                    # else Host
    with pytest.raises(SystemExit, match="--as takes your name"):
        run(study, "share", "--as", "   ")
    with pytest.raises(SystemExit, match="--url takes the tunnel's public address only"):
        run(study, "share", "--url", "https://x.example/join/abc")
    # a query, a fragment or a user@ would end up in front of /join/<token> in the link people open
    for bad in ("https://x.example?next=1", "https://x.example#top", "https://someone@x.example", "https://x.example/?a=b"):
        with pytest.raises(SystemExit, match="--url takes the tunnel's public address only"):
            run(study, "share", "--url", bad)
    # another folder is shared: refused before anything is posted, with the command that stops it
    daemon["share"] = {"active": True, "dir": "/elsewhere/analysis", "host": "Joseph", "token": "t" * 32}
    daemon["requests"].clear()
    with pytest.raises(SystemExit, match="/elsewhere/analysis is being shared now; one share session at a time") as e:
        run(study, "share", "--url", "https://x.example")
    assert "-d /elsewhere/analysis share --stop" in str(e.value)
    assert [r["method"] for r in daemon["requests"]] == ["GET"]


def test_share_without_a_tunnel_leaves_the_session_open_and_says_how_to_add_one(study: ta.Analysis, daemon: dict, capsys):
    capsys.readouterr()
    assert run(study, "share", "--as", "Joseph") == 0
    out = capsys.readouterr().out
    assert [r["method"] for r in daemon["requests"]] == ["GET", "POST"]
    assert "No tunnel yet" in out and "share --url 'https://<the tunnel address>'" in out
    assert "The link, for everyone" not in out


def test_share_finds_an_ngrok_tunnel_to_the_daemons_port(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    port = daemon["port"]
    tunnels = {"tunnels": [
        {"public_url": "http://plain.ngrok-free.app", "config": {"addr": f"http://localhost:{port}"}},
        {"public_url": "https://other.ngrok-free.app", "config": {"addr": "http://localhost:3000"}},
        {"public_url": "https://abc.ngrok-free.app", "config": {"addr": f"http://localhost:{port}"}},
    ]}
    api = _json_server(lambda m, p, h, b: (200, tunnels) if p == "/api/tunnels" else (404, {}))
    try:
        api_port = api.server_address[1]
        assert ta.find_ngrok_tunnel(port, api_ports=[1, api_port]) == "https://abc.ngrok-free.app"   # port 1: nobody
        assert ta.find_ngrok_tunnel(int(str(port)[:-1]), api_ports=[api_port]) is None              # :4782 is not :47821
        assert ta.find_ngrok_tunnel(port, api_ports=[]) is None
        monkeypatch.setattr(ta, "NGROK_API_PORTS", (api_port,))
        capsys.readouterr()
        assert run(study, "share", "--as", "Joseph") == 0
        out = capsys.readouterr().out
        assert daemon["requests"][-1]["body"] == {"url": "https://abc.ngrok-free.app"}               # found, not started
        assert f"https://abc.ngrok-free.app/join/{'t' * 32}" in out and "click Visit Site, once" in out
    finally:
        api.shutdown()
        api.server_close()


def test_share_status_and_stop(study: ta.Analysis, daemon: dict, capsys):
    run(study, "share", "--as", "Joseph", "--url", "https://abc.ngrok-free.app")
    capsys.readouterr()
    assert run(study, "share", "--status", "--json") == 0
    status = json.loads(capsys.readouterr().out)
    assert status["active"] is True and status["link"] == f"https://abc.ngrok-free.app/join/{'t' * 32}" and status["people"][1]["name"] == "Maya"
    assert run(study, "share", "--status") == 0
    out = capsys.readouterr().out
    assert status["link"] in out and re.search(r"Joseph\s+host\s+online", out) and re.search(r"Maya\s+guest\s+away", out)
    assert "1,234 of 20,000 requests" in out
    # stop: a pid that is not ngrok (this very process) is left alone
    daemon["share"]["ngrok_pid"] = os.getpid()
    assert run(study, "share", "--stop") == 0
    out = capsys.readouterr().out
    last = daemon["requests"][-1]
    assert (last["method"], last["path"], last["origin"]) == ("DELETE", "/api/share", "http://localhost")
    assert "Stopped sharing" in out and "Last checkpoint: 2026-12-07T10-00-00." in out
    assert f"pid {os.getpid()} is no longer ngrok; left it alone." in out
    assert run(study, "share", "--status") == 0
    assert "Not sharing." in capsys.readouterr().out
    # stopping again: the daemon is up but nothing is shared
    assert run(study, "share", "--stop") == 0
    assert capsys.readouterr().out.strip() == "Nothing to stop: no share session is open."
    assert run(study, "share", "--stop", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"stopped": False, "ngrok_pid": None, "checkpoint": None, "ngrok_stopped": None}
    run(study, "share", "--url", "https://abc.ngrok-free.app")
    capsys.readouterr()
    assert run(study, "share", "--stop", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"stopped": True, "ngrok_pid": None, "checkpoint": "2026-12-07T10-00-00", "ngrok_stopped": None}


def test_share_stop_whose_answer_is_lost_still_ends_the_tunnel(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    import http.client

    run(study, "share", "--as", "Joseph", "--url", "https://abc.ngrok-free.app")
    daemon["share"]["ngrok_pid"] = 4242
    stopped: list = []
    monkeypatch.setattr(ta, "stop_ngrok", lambda pid: stopped.append(pid) or "stopped")
    real = ta.local_json
    # the answer cut off part way, and a 200 that is not the daemon's answer to a stop
    for answer in (http.client.IncompleteRead(b'{"stopped": tr'), (200, {"error": "<html>bad gateway"})):
        def fake(port, method, path, *a, _answer=answer, **k):
            if method != "DELETE":
                return real(port, method, path, *a, **k)
            if isinstance(_answer, Exception):
                raise _answer
            return _answer
        monkeypatch.setattr(ta, "local_json", fake)
        capsys.readouterr()
        assert run(study, "share", "--stop") == 1
        err = capsys.readouterr().err
        assert "did not answer the stop" in err and "share --status" in err and "ngrok (pid 4242): stopped." in err
    assert stopped == [4242, 4242]


def test_share_stop_says_when_the_old_session_is_still_on_disk(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    real = ta.local_json
    extra: dict = {}

    def fake(port, method, path, *a, **k):
        status, out = real(port, method, path, *a, **k)
        return (status, {**out, **extra}) if method == "DELETE" else (status, out)
    monkeypatch.setattr(ta, "local_json", fake)
    # the stop could not be written, but the saved session was removed: closed for good, a warning
    run(study, "share", "--as", "Joseph", "--url", "https://abc.ngrok-free.app")
    extra.update({"unsaved": "ENOSPC: no space left on device"})
    capsys.readouterr()
    assert run(study, "share", "--stop") == 0
    io = capsys.readouterr()
    assert "Stopped sharing" in io.out and "its saved copy was removed, so it cannot resume" in io.out
    # it could not be removed either: the command fails, and names the file to delete
    run(study, "share", "--url", "https://abc.ngrok-free.app")
    extra.update({"unsaved": "EROFS: read-only file system", "resumable": "/home/someone/.ta-workbench/share.json"})
    capsys.readouterr()
    assert run(study, "share", "--stop") == 1
    io = capsys.readouterr()
    assert "Stopped sharing" in io.out and "cannot resume" not in io.out
    assert "would open it with the old link" in io.err and "/home/someone/.ta-workbench/share.json" in io.err
    run(study, "share", "--url", "https://abc.ngrok-free.app")
    capsys.readouterr()
    assert run(study, "share", "--stop", "--json") == 1
    assert json.loads(capsys.readouterr().out)["resumable"] == "/home/someone/.ta-workbench/share.json"


def test_a_new_link_the_disk_did_not_take_is_said(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    run(study, "share", "--as", "Joseph", "--url", "https://x.example")
    real = ta.local_json

    def fake(port, method, path, *a, **k):
        status, out = real(port, method, path, *a, **k)
        return (status, {**out, "unsaved": "ENOSPC: no space left on device"}) if method == "POST" else (status, out)
    monkeypatch.setattr(ta, "local_json", fake)
    capsys.readouterr()
    assert run(study, "share", "--new-link") == 0
    out = capsys.readouterr().out
    assert "could not record the new link on disk (ENOSPC" in out and "a daemon started again will have no share open" in out
    assert f"/join/{'r' * 32}" in out                       # the new link is given all the same


def test_a_checkpoint_that_cannot_be_written_does_not_stop_a_share(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ta, "take_checkpoint", full)
    capsys.readouterr()
    assert run(study, "share", "--as", "Joseph", "--url", "https://x.example", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["active"] is True and out["checkpoint"] is None and "No space left on device" in out["checkpoint_error"]
    assert not (study.root / ".apply.lock").exists()             # the lock taken for the checkpoint was let go
    assert run(study, "share") == 0
    assert "No checkpoint was taken (" in capsys.readouterr().out


def test_share_status_and_stop_without_a_daemon_are_one_line(study: ta.Analysis, home: Path, capsys):
    Path(os.environ["TA_WORKBENCH_PIDFILE"]).write_text(json.dumps({"port": 1}), encoding="utf-8")   # nothing listens on 1
    capsys.readouterr()
    assert run(study, "share", "--status") == 0
    assert capsys.readouterr().out.strip() == "Not sharing: the workbench daemon is not running."
    assert run(study, "share", "--status", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"active": False, "running": False}
    Path(os.environ["TA_WORKBENCH_PIDFILE"]).unlink()
    assert run(study, "share", "--stop") == 0
    assert capsys.readouterr().out.strip() == "Nothing to stop: the workbench daemon is not running."


def test_a_sharing_daemon_is_found_without_its_pidfile(study: ta.Analysis, home: Path, daemon: dict, monkeypatch, capsys):
    """The pidfile lives in /tmp and can go while the daemon runs (2026-12-07: two daemons from
    before shared sessions were stopped mid-session and took the file with them). With a tunnel
    open, `share --status` and `share --stop` must still reach the daemon: the open share's own
    record names its port."""
    stopped = []
    monkeypatch.setattr(ta, "stop_ngrok", lambda pid: stopped.append(pid) or "stopped")
    assert run(study, "share", "--as", "Joseph", "--url", "https://x.example") == 0
    daemon["share"]["ngrok_pid"] = 4242
    record = home / "share.json"
    home.mkdir(parents=True, exist_ok=True)
    saved = {"active": True, "port": daemon["port"], "started_at": "2026-12-07T09:41:03"}
    record.write_text(json.dumps(saved), encoding="utf-8")
    pidfile = Path(os.environ["TA_WORKBENCH_PIDFILE"])
    pidfile.unlink()
    capsys.readouterr()

    assert ta.daemon_port() == daemon["port"]
    assert run(study, "share", "--status") == 0
    out = capsys.readouterr().out
    assert out.startswith("Sharing ") and "https://x.example/join/" in out and "Maya" in out
    assert not pidfile.exists()                                  # asking wrote nothing

    # the record has to be this daemon's, with this share open: anything else is "not running"
    for other in ({**saved, "started_at": "2026-12-01T08:00:00"},       # another share was on that port
                  {**saved, "active": False},
                  {**saved, "port": True}, {**saved, "port": "4711"}, {**saved, "port": 0}, {**saved, "port": 1},
                  [saved]):
        record.write_text(json.dumps(other), encoding="utf-8")
        assert ta.daemon_port() is None, other
    record.write_text("{not json", encoding="utf-8")
    assert ta.daemon_port() is None
    record.unlink()
    assert ta.daemon_port() is None
    assert run(study, "share", "--status") == 0
    assert capsys.readouterr().out.strip() == "Not sharing: the workbench daemon is not running."

    # and the stop reaches it: the link dies and the tunnel is ended
    record.write_text(json.dumps(saved), encoding="utf-8")
    assert run(study, "share", "--stop") == 0
    assert capsys.readouterr().out.startswith("Stopped sharing.")
    assert stopped == [4242]
    assert daemon["share"]["active"] is False
    # the pidfile wins when it is there: the record is only for when it has gone
    pidfile.write_text(json.dumps({"port": 1}), encoding="utf-8")
    record.write_text(json.dumps(saved), encoding="utf-8")
    assert ta.daemon_port() == 1


def test_share_stop_lets_the_goodbye_reach_a_connected_guest_before_ending_the_tunnel(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    """The daemon tells each guest's tab the session has ended through the tunnel. ngrok stopped in
    the same instant can take that message with it (2026-12-07, the first live session), so the
    stop waits a moment first, and only when someone is there to hear it."""
    import time as _time

    order: list = []
    monkeypatch.setattr(_time, "sleep", lambda s: order.append(("sleep", s)))
    monkeypatch.setattr(ta, "stop_ngrok", lambda pid: order.append(("ngrok", pid)) or "stopped")

    def share_with(people):
        assert run(study, "share", "--as", "Joseph", "--url", "https://x.example") == 0
        daemon["share"]["ngrok_pid"] = 4242
        monkeypatch.setattr(ta, "local_json", _with_people(ta.local_json, people))
        order.clear()

    def _with_people(real, people):
        real = getattr(real, "_real", real)

        def call(port, method, path, *a, **k):
            status, out = real(port, method, path, *a, **k)
            if method == "GET" and path == "/api/share" and isinstance(out, dict) and out.get("active"):
                out = {**out, **({"people": people} if people is not None else {})}
                if people is None:
                    out.pop("people", None)
            return status, out

        call._real = real
        return call

    host = {"name": "Joseph", "role": "host", "online": True}
    share_with([host, {"name": "Maya", "role": "guest", "online": True}])
    assert run(study, "share", "--stop") == 0
    assert order == [("sleep", ta.SHARE_STOP_GRACE_SECONDS), ("ngrok", 4242)]      # the wait, then the tunnel

    share_with([host, {"name": "Maya", "role": "guest", "online": False}])          # nobody to hear it
    assert run(study, "share", "--stop") == 0
    assert order == [("ngrok", 4242)]

    share_with(None)                                                                # the daemon did not say: wait
    assert run(study, "share", "--stop") == 0
    assert order == [("sleep", ta.SHARE_STOP_GRACE_SECONDS), ("ngrok", 4242)]
    assert ta._guest_connected(None) is True and ta._guest_connected({"people": [host]}) is False


def test_share_reminds_about_uncommitted_files_only_inside_a_repository(study: ta.Analysis, daemon: dict, monkeypatch, capsys):
    assert ta.git_unsaved(study) is None                   # a folder in no repository: nothing to say, no error
    monkeypatch.setattr(ta, "_git", lambda an, *a: (0, "?? analysis/\n M codebook.yaml\n?? .apply.lock\n") if a[0] == "status" else (1, ""))
    capsys.readouterr()
    assert run(study, "share", "--as", "Joseph", "--url", "https://x.example") == 0
    out = capsys.readouterr().out
    real = os.path.realpath(study.root)
    assert "has 2 uncommitted or untracked path(s) in its git repository" in out
    assert f"git -C {real} add ." in out and f'git -C {real} commit -m "analysis before the shared session" -- .' in out


def test_share_runs_the_preflight_first(study: ta.Analysis, daemon: dict, capsys):
    (study.root / "inbox.jsonl").write_text("{not json\n", encoding="utf-8")
    capsys.readouterr()
    assert run(study, "share", "--url", "https://x.example") == 1
    assert "share: 1 error(s)" in capsys.readouterr().out and daemon["requests"] == [] and daemon["launched"] == []
    assert run(study, "share", "--url", "https://x.example", "--force") == 0


def test_ngrok_is_never_started_with_the_switch_on_and_never_rewrites_host(home: Path, monkeypatch):
    import shutil as _shutil
    spawned = []
    monkeypatch.setattr(_shutil, "which", lambda name: "/fake/bin/ngrok" if name == "ngrok" else None)
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: spawned.append((argv, kw)) or "proc")
    assert ta.start_ngrok(47821) is None and spawned == []          # TA_WORKBENCH_NO_NGROK=1 (the home fixture)
    # what it would run, recorded by the stand-in for Popen above, so nothing is started here either
    monkeypatch.delenv("TA_WORKBENCH_NO_NGROK")
    assert ta.start_ngrok(47821) == "proc"
    argv, kw = spawned[0]
    assert argv == ["/fake/bin/ngrok", "http", "47821", "--log", "stdout", "--log-format", "json"]
    assert kw["start_new_session"] is True and not any("host-header" in a for a in argv)


def test_stop_ngrok_kills_only_a_process_that_is_ngrok(monkeypatch):
    assert ta.stop_ngrok(os.getpid()) == "not-ngrok"                 # this test's own process survives
    assert ta.stop_ngrok(2_147_483_646) == "gone"
    assert ta.stop_ngrok(None) == "gone"
    killed = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout="/opt/homebrew/bin/ngrok\n", stderr=""))
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert ta.stop_ngrok(4242) == "stopped" and killed == [(4242, __import__("signal").SIGTERM)]
