"""What check_script.py must get right: the grammar Puppeteer's parser reads, and the mistakes
that make a script parse cleanly into something you didn't mean."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_script as cs  # noqa: E402

MINIMAL = """\
# A talk

Preamble that is not part of the script.

# The script (steps 1-2)

## 1. Open

▸ Stand up, click **Start**.

> Hi, I'm here to show you a teleprompter that listens.
>
> It follows you by what you say.

A note the speaker reads but never says.

## 2. Close

*Wait line (about 20 s):*

> While that runs, here is something to fill the gap.

> Thanks, that's the demo.

# Notes

### Clock checkpoints

| When you finish | Expected | Cut if later than |
| --- | --- | --- |
| Step 1, the intro | 0:40 | 1:00 |
| Close | 1:30 | 2:00 |

### If you are running late

1. Cut the fill line in step 2.
2. Say the close over the slide
   instead of switching windows.
"""


def parse(text, tmp_path=None):
    return cs.parse(text, base_dir=tmp_path or Path("."))


def levels(findings, level):
    return [f for f in findings if f.level == level]


def messages(findings):
    return " | ".join(f.message for f in findings)


# --- the grammar ------------------------------------------------------------------


def test_steps_come_from_numbered_headings():
    s = parse(MINIMAL)
    assert [st.number for st in s.steps] == [1, 2]
    assert [st.title for st in s.steps] == ["Open", "Close"]


def test_quoted_lines_are_what_you_say_one_line_at_a_time():
    s = parse(MINIMAL)
    assert s.steps[0].says == [
        "Hi, I'm here to show you a teleprompter that listens.",
        "It follows you by what you say.",
    ]


def test_a_bare_quote_is_a_paragraph_break_not_a_line():
    s = parse(MINIMAL)
    assert all(line.strip() for line in s.steps[0].says)
    assert s.items_of("say")[1].paragraph_start is True


def test_everything_above_the_script_heading_is_ignored():
    s = parse(MINIMAL)
    assert not any("Preamble" in i.text for i in s.items)


def test_everything_below_the_next_top_level_heading_is_ignored():
    s = parse(MINIMAL)
    assert len(s.steps) == 2  # "# Notes" ends the script; its ## headings aren't steps


def test_actions_notes_and_waits_are_told_apart():
    s = parse(MINIMAL)
    assert s.items_of("action")[0].text == "Stand up, click **Start**."
    assert s.items_of("note")[0].text.startswith("A note")
    assert len(s.items_of("wait")) == 1


def test_lines_after_a_wait_line_are_filler():
    s = parse(MINIMAL)
    said = s.items_of("say")
    assert [i.during_wait for i in said] == [False, False, True, False]


def test_an_image_resolves_against_the_scripts_own_folder(tmp_path):
    (tmp_path / "shots").mkdir()
    (tmp_path / "shots" / "a.png").write_bytes(b"x")
    text = '# The script\n\n## 1. Open\n\n<img src="shots/a.png" alt="A shot">\n\n> One line to say here.\n'
    s = parse(text, tmp_path)
    img = s.items_of("image")[0]
    assert img.text == "A shot"
    assert img.path == tmp_path / "shots" / "a.png"


def test_checkpoints_and_late_cuts_come_out_of_the_notes():
    s = parse(MINIMAL)
    assert [(c.step_number, c.expected, c.cut_after) for c in s.checkpoints] == [
        (1, 40, 60),
        (None, 90, 120),  # "Close" means the last step
    ]
    assert len(s.late_cuts) == 2
    assert s.late_cuts[1].endswith("instead of switching windows.")


def test_an_indented_line_continues_the_action_above_it():
    text = (
        "# The script\n\n## 1. Open\n\n▸ Click **Start**,\n  then wait for the panel.\n\n"
        "> A line with several real words in it.\n"
    )
    s = parse(text)
    assert s.items_of("action")[0].text == "Click **Start**, then wait for the panel."


# --- what it catches --------------------------------------------------------------


def test_a_clean_script_has_nothing_to_report(tmp_path):
    assert levels(cs.check(parse(MINIMAL)), "error") == []


def test_lines_before_the_first_step_are_never_shown():
    text = "# The script\n\n> This line is above every step, so it is dropped.\n\n## 1. Open\n\n> A real line to say.\n"
    found = levels(cs.check(parse(text)), "error")
    assert found and "before the first step" in messages(found)


def test_without_a_script_heading_the_notes_become_steps():
    text = MINIMAL.replace("# The script (steps 1-2)", "## 0. Stray")
    found = cs.check(parse(text))
    assert "# The script" in messages(found)


def test_step_numbers_with_a_gap_break_the_checkpoints():
    text = MINIMAL.replace("## 2. Close", "## 3. Close")
    found = levels(cs.check(parse(text)), "error")
    assert "numbered" in messages(found)


def test_a_screenshot_that_is_not_there_is_an_error(tmp_path):
    text = '# The script\n\n## 1. Open\n\n<img src="shots/gone.png" alt="A shot">\n\n> A real line to say.\n'
    found = levels(cs.check(parse(text, tmp_path)), "error")
    assert "gone.png" in messages(found)


def test_one_checkpoint_row_the_app_cannot_read_among_good_ones():
    # The dangerous case: the table looks fine, the app quietly keeps one fewer checkpoint.
    text = MINIMAL.replace("| Step 1, the intro | 0:40 | 1:00 |", "| Step 1, the intro | 40s | 1m |")
    s = parse(text)
    assert len(s.checkpoints) == 1
    found = levels(cs.check(s), "error")
    assert "checkpoint" in messages(found).lower()


def test_a_checkpoint_table_with_no_readable_row_at_all():
    text = MINIMAL.replace("| Step 1, the intro | 0:40 | 1:00 |", "| Step 1, the intro | 40s | 1m |")
    text = text.replace("| Close | 1:30 | 2:00 |", "| Close | 90s | 120s |")
    found = levels(cs.check(parse(text)), "error")
    assert "checkpoint" in messages(found).lower()


def test_a_checkpoint_for_a_step_that_does_not_exist():
    text = MINIMAL.replace("| Step 1, the intro | 0:40 | 1:00 |", "| Step 9, the intro | 0:40 | 1:00 |")
    found = levels(cs.check(parse(text)), "error")
    assert "step 9" in messages(found).lower()


def test_a_checkpoint_that_cuts_before_it_is_due():
    text = MINIMAL.replace("| Step 1, the intro | 0:40 | 1:00 |", "| Step 1, the intro | 1:40 | 1:00 |")
    found = levels(cs.check(parse(text)), "error")
    assert "cut" in messages(found).lower()


def test_checkpoints_that_go_backwards():
    text = MINIMAL.replace("| Close | 1:30 | 2:00 |", "| Close | 0:20 | 2:00 |")
    found = cs.check(parse(text))
    assert "backwards" in messages(found).lower() or "earlier" in messages(found).lower()


def test_a_wait_line_with_nothing_to_say_into_the_gap():
    text = (
        "# The script\n\n## 1. Open\n\n"
        "> A line with plenty of distinctive content words in it.\n\n"
        "*Wait line (about 20 s):*\n\n"
        "▸ Click the panel when it lands.\n\n"
        "## 2. Close\n\n> Thank you very much for listening today.\n"
    )
    found = cs.check(parse(text))
    assert "wait" in messages(found).lower()


def test_a_line_the_tracker_cannot_move_to_on_its_own():
    text = "# The script\n\n## 1. Open\n\n> So, you know, it is like that.\n\n> A second line with distinctive content words.\n"
    found = cs.check(parse(text))
    assert "two" in messages(found) or "content" in messages(found)


def test_two_neighbouring_lines_that_say_the_same_thing():
    text = (
        "# The script\n\n## 1. Open\n\n"
        "> The agent reads every extracted triple in the graph.\n"
        "> The agent reads every extracted triple in the graph, really.\n"
    )
    found = cs.check(parse(text))
    assert "same words" in messages(found).lower()


def test_a_step_with_nothing_to_say():
    text = "# The script\n\n## 1. Open\n\n▸ Click Start.\n\n## 2. Close\n\n> Thanks for listening, everyone.\n"
    found = cs.check(parse(text))
    assert "nothing to say" in messages(found).lower()


# --- timing -----------------------------------------------------------------------


def test_timing_counts_words_and_scales_them_by_how_much_you_add():
    s = parse(MINIMAL)
    t = cs.timing(s, wpm=150, expansion=1.0)
    assert t.steps[0].words == len(
        "Hi, I'm here to show you a teleprompter that listens. It follows you by what you say.".split()
    )
    doubled = cs.timing(s, wpm=150, expansion=2.0)
    assert doubled.total_seconds == pytest.approx(t.total_seconds * 2)


def test_a_checkpoint_you_cannot_reach_at_that_pace():
    # Three seconds of script before a checkpoint that expects it at 0:40 is fine; 40 words at
    # 1 word a minute is not.
    s = parse(MINIMAL)
    t = cs.timing(s, wpm=1, expansion=1.0)
    assert any(c.over for c in t.checkpoints)
    assert not any(c.over for c in cs.timing(s, wpm=150, expansion=1.0).checkpoints)


# --- the command line -------------------------------------------------------------


def test_it_exits_nonzero_only_when_something_is_an_error(tmp_path, capsys):
    good = tmp_path / "good.md"
    good.write_text(MINIMAL, encoding="utf-8")
    assert cs.main([str(good)]) == 0
    bad = tmp_path / "bad.md"
    bad.write_text(MINIMAL.replace("## 2. Close", "## 3. Close"), encoding="utf-8")
    assert cs.main([str(bad)]) == 1
    assert "3" in capsys.readouterr().out


def test_the_report_lists_every_step_with_its_time(tmp_path, capsys):
    path = tmp_path / "s.md"
    path.write_text(MINIMAL, encoding="utf-8")
    cs.main([str(path)])
    out = capsys.readouterr().out
    assert "1. Open" in out and "2. Close" in out
    assert "0:" in out  # a m:ss estimate per step


def test_a_file_that_is_not_there_is_reported_not_raised(tmp_path, capsys):
    assert cs.main([str(tmp_path / "nope.md")]) == 1
    assert "nope.md" in capsys.readouterr().out


# --- staying in step with the app -------------------------------------------------


def test_content_words_mean_what_the_tracker_means_by_them():
    """The stopword list is copied from TextNorm.swift; if the app's changes, this fails."""
    swift = Path(__file__).resolve().parents[2] / "apps/puppeteer/Sources/PrompterCore/TextNorm.swift"
    if not swift.exists():
        pytest.skip("the app isn't in this checkout")
    text = swift.read_text(encoding="utf-8")
    start = text.index("public static let stopwords")
    body = text[text.index("[", start) : text.index("]", start)]
    in_swift = set(w.strip().strip('"') for w in body.strip("[").split(",") if w.strip())
    assert in_swift == cs.STOPWORDS
