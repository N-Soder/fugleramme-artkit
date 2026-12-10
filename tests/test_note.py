"""artkit note: one line from the agent on the current cut, which never counts as a decision."""

import json
import shutil
import subprocess

import pytest
from conftest import cli
from test_boxing import imported
from test_cutout import cutout, digests, downloaded, write_spec
from test_imports import reviewable
from test_review import boxed
from test_revisions import candidate, replace
from test_source_revision import revise
from test_ui import call, server

from artkit import review, store, ui

assert imported and downloaded and reviewable and boxed and candidate and server

KEY = "hirundo-neoxena"


def note(workspace, *args, ok=True):
    return cli(workspace, "note", "Welcome Swallow", *args, "--json", ok=ok)


def shown(workspace):
    return ui.bird(workspace, KEY)["cut"]["note"]


def test_set_replace_and_clear_only_ever_append(reviewable):
    workspace, _ = reviewable
    assert note(workspace) is None and shown(workspace) is None
    made = note(workspace, "--text", "  Tail tip is faint — look there ")
    assert made["text"] == "Tail tip is faint — look there"
    assert (made["species"], made["cut_revision"], made["by"]) == (KEY, 1, "agent")
    assert made["at"]
    assert note(workspace) == shown(workspace) == made
    second = note(workspace, "--text", "Left foot was patched", "--by", "Claude")
    assert note(workspace) == shown(workspace) == second and second["by"] == "Claude"
    assert note(workspace, "--clear")["cleared"] is True
    assert note(workspace) is None and shown(workspace) is None
    assert "no note" in note(workspace, "--clear", ok=False)
    lines = (workspace / "work/notes.jsonl").read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0]) == made


def test_other_birds_notes_and_feedback_stay_separate(reviewable):
    workspace, _ = reviewable
    note(workspace, "--text", "Look at the bill")
    assert ui.note_on(workspace, "cygnus-atratus", 1) is None
    assert ui.feedback(workspace) == []


@pytest.mark.parametrize(
    "text",
    ["", "   ", "two\nlines", "trailing\n", "a\rb", "a\tb", "a\x1bb", "a\x7fb", "a\u0085b"]
    + ["a\u2028b", "a\u202eb", "x" * 121],
)
def test_a_note_is_one_short_line(reviewable, text):
    workspace, _ = reviewable
    with pytest.raises(ValueError, match="the note"):
        ui.leave_note(workspace, "Welcome Swallow", text)
    assert note(workspace, "--text", text, ok=False).startswith("artkit: the note")
    assert not (workspace / "work/notes.jsonl").exists()


def test_the_limit_is_inclusive_and_the_name_is_checked_too(reviewable):
    workspace, _ = reviewable
    assert note(workspace, "--text", "x" * 120)["text"] == "x" * 120
    for name in (" ", "a\nb"):
        assert "the name" in note(workspace, "--text", "fine", "--by", name, ok=False)
    note(workspace, "--text", "fine", "--clear", ok=False)


def test_a_bird_with_no_current_cut_is_refused(downloaded):
    workspace, _ = downloaded
    assert "no current cut" in note(workspace, "--text", "Look", ok=False)
    assert note(workspace) is None
    assert ui.bird(workspace, KEY)["cut"] is None


def test_a_superseded_cut_hides_its_note_and_takes_no_new_one(reviewable):
    workspace, _ = reviewable
    note(workspace, "--text", "About the old source")
    revise(workspace)
    assert note(workspace) is None
    assert ui.bird(workspace, KEY)["cut"] is None
    assert "no current cut" in note(workspace, "--text", "Look", ok=False)


def test_a_recut_hides_the_old_note(downloaded):
    workspace, scan = downloaded
    spec = str(write_spec(workspace, scan))
    cutout(workspace, "--spec", spec)
    note(workspace, "--text", "About r001")
    cutout(workspace, "--spec", spec)
    assert note(workspace) is None and shown(workspace) is None
    assert note(workspace, "--text", "About r002")["cut_revision"] == 2
    assert shown(workspace)["text"] == "About r002"


def test_a_replace_hides_the_old_note(candidate):
    workspace = candidate[0]
    note(workspace, "--text", "About r001")
    replace(candidate)
    assert note(workspace) is None and shown(workspace) is None


def test_a_note_touches_no_state_evidence_or_approval(boxed):
    workspace, _ = boxed
    made = review.build(workspace, "Welcome Swallow")
    state = workspace / ".fugart/state.sqlite3"

    def everything():
        with store.connect(workspace, readonly=True) as db:
            built = review.show(db, workspace, "Welcome Swallow")
        about = cli(workspace, "show", "Welcome Swallow", "--json")
        return built, about, state.read_bytes(), digests(workspace / f"work/cuts/{KEY}/r001")

    before = everything()
    assert before[0]["valid"] and not before[0]["approved"]
    for args in (["--text", "Approved, looks clean"], ["--text", "Again"], ["--clear"]):
        note(workspace, *args)
        assert everything() == before
    review.approve(workspace, "Welcome Swallow", made["id"], "Reviewer", "Clean")
    before = everything()
    assert before[0]["approved"]
    note(workspace, "--text", "Left after the approval")
    assert everything() == before


# Draws both steps with the page's own script; the DOM is a stand-in that keeps what is set.
DRAW = """
const fs = require("fs");
const [page, bird] = JSON.parse(fs.readFileSync(0, "utf8"));
const thing = () => ({ value: "", classList: { toggle() {} }, addEventListener() {} });
globalThis.document = { querySelector: thing, querySelectorAll: () => [], addEventListener() {} };
globalThis.window = { addEventListener() {} };
const script = page.split("<script>")[1].split("// --- start")[0];
const draw = new Function(script + "; return { gateCut, gateFinal };")();
const out = {};
for (const gate of ["gateCut", "gateFinal"]) {
  const el = thing();
  draw[gate](el, bird);
  out[gate] = el.innerHTML;
}
console.log(JSON.stringify(out));
"""


def drawn(bird):
    # The viewer needs a real canvas; the note sits above it.
    bird["review"]["files"] = {}
    result = subprocess.run(
        ["node", "-e", DRAW],
        input=json.dumps([ui.PAGE.read_text(), bird]),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node draws the page's script")
def test_both_steps_show_the_note_as_text_before_the_decision(server):
    workspace, _, base, _ = server
    review.build(workspace, "Welcome Swallow")

    def steps():
        return drawn(json.loads(call(f"{base}/api/bird/{KEY}")[1]))

    for html in steps().values():
        assert "agentnote" not in html and "Agent note" not in html
    text = "<img src=x onerror=\"alert(1)\"> & 'tail'"
    note(workspace, "--text", text, "--by", '"><b>x')
    escaped = "&lt;img src=x onerror=&quot;alert(1)&quot;&gt; &amp; &#39;tail&#39;"
    pages = steps()
    for html in pages.values():
        assert f"<b>Agent note</b><span>{escaped}</span>" in html
        assert "Left by &quot;&gt;&lt;b&gt;x," in html and "not an approval" in html
        assert "<img src=x" not in html
        assert html.index("Agent note") < html.index('id="decide"')
    assert pages["gateFinal"].index("Agent note") < pages["gateFinal"].index('id="approve"')


def test_the_page_payload_carries_the_note_for_both_steps(server):
    workspace, _, base, _ = server
    made = note(workspace, "--text", "<b>Bill</b> & tail")
    # the cut and final steps are drawn from this one payload
    assert json.loads(call(f"{base}/api/bird/{KEY}")[1])["cut"]["note"] == made
    assert made["text"] == "<b>Bill</b> & tail"
    page = ui.PAGE.read_text()
    assert "<span>${esc(n.text)}</span>" in page
    assert page.count("agentNote(b) + ") == 2
