"""A page request reads the checkout once, shows the same answers, and keeps nothing."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import cli
from test_boxing import BOX, GEOMETRY, KEY, imported
from test_imports import PLATE, reviewable
from test_review import boxed
from test_ui import call, server

from fugart import imports, review, store, ui

assert imported and reviewable and boxed and server

BIRD = "hirundo-neoxena"
# One status, HEAD's manifest (looked for, then read), its absent geometry (looked for) and
# one rev-parse.
GIT_CALLS = 5


@pytest.fixture
def approved(boxed):
    workspace, root = boxed
    made = review.build(workspace, BIRD)
    review.approve(workspace, BIRD, made["id"], "Reviewer", "Clean")
    with store.connect(workspace) as db:
        db.execute("INSERT INTO batches VALUES ('pilot-01', 'fixture', '2026-10-11')")
        db.execute("INSERT INTO batch_members VALUES ('pilot-01', ?)", (BIRD,))
    return workspace, root, made


@pytest.fixture
def git_calls(monkeypatch):
    calls, run = [], subprocess.run

    def counted(argv, *args, **kwargs):
        if argv[0] == "git":
            calls.append(argv)
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    return calls


def add_journals(workspace, copies):
    """More finished imports and boxes, ahead of the real ones and saying the same thing."""
    with store.connect(workspace) as db:
        for n in range(copies):
            for kind in ("import", "box"):
                db.execute(
                    "INSERT INTO operations SELECT -?, species_key, kind, state, record_json, "
                    "created_at, updated_at FROM operations WHERE kind=? AND id>0",
                    (2 * n + (1 if kind == "import" else 2), kind),
                )


def git(root, *args):
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def damage_checkout(what, workspace, root, made):
    if what == "plate":
        (root / PLATE).write_bytes(b"edited")
    elif what == "geometry":
        (root / GEOMETRY).write_text(json.dumps({KEY: BOX | {"box": [0, 0, 1, 1]}}))
    elif what == "other manifest entry":
        path = root / "assets/artwork/classic/manifest.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"birds/other.webp": {}}))
    elif what == "stray file":
        (root / "stray.txt").write_text("not journaled")
    elif what == "index only":
        path = root / "assets/birdnet_aliases.json"
        before = path.read_text()
        path.write_text('{"edited": true}')
        git(root, "add", str(path))
        path.write_text(before)
    elif what == "head":
        git(root, "commit", "--allow-empty", "-qm", "moved")
    elif what == "preview":
        (workspace / made["record"]["folder"] / "preview/web.png").write_bytes(b"edited")
    elif what == "evidence":
        next((workspace / "work/evidence").glob("*.bin")).write_bytes(b"edited")
    elif what == "scan":
        next(p for p in (workspace / "work/scans").iterdir() if p.is_file()).write_bytes(b"edited")
    elif what == "database":
        with store.connect(workspace) as db:
            db.execute("UPDATE sources SET fingerprint='edited'")
    else:
        raise AssertionError(what)


DAMAGE = (
    "plate",
    "geometry",
    "other manifest entry",
    "stray file",
    "index only",
    "head",
    "preview",
    "evidence",
    "scan",
    "database",
)


def test_git_calls_do_not_grow_with_journals_or_repeats(approved, git_calls):
    workspace, root, _ = approved
    with store.connect(workspace, readonly=True) as db:
        before = imports.accounted_changes(db, root)
    add_journals(workspace, 20)
    with store.connect(workspace, readonly=True) as db:
        assert imports.accounted_changes(db, root) == before

    for request in (ui.overview, lambda w: ui.bird(w, BIRD)):
        git_calls.clear()
        request(workspace)
        assert len(git_calls) == GIT_CALLS, git_calls


def test_one_reading_covers_every_bird_but_checks_each_birds_own_files(
    approved, git_calls, monkeypatch
):
    workspace, root, _ = approved
    with store.connect(workspace, readonly=True) as db:
        bird = store.find_species(db, BIRD)
        record = review.latest(db, BIRD)["record"]
        # an unaccounted checkout is read once, and is invalid for every bird
        with monkeypatch.context() as patch:
            patch.setattr(review, "accounted_revision", refuse := Refuse())
            reading = review.Reading(db)
            assert not review.valid(db, workspace, bird, record, reading)
            assert not review.valid(db, workspace, bird, record, reading)
            assert refuse.calls == 1
        reading = review.Reading(db)
        git_calls.clear()
        assert review.valid(db, workspace, bird, record, reading)
        assert review.valid(db, workspace, bird, record, reading)
        assert len(git_calls) == GIT_CALLS
        # the shared checkout pass does not stand in for a bird's own hash checks
        for path in (root / PLATE, next((workspace / "work/evidence").glob("*.bin"))):
            before = path.read_bytes()
            path.write_bytes(b"edited")
            assert not review.valid(db, workspace, bird, record, reading)
            path.write_bytes(before)
        assert review.valid(db, workspace, bird, record, reading)
        assert len(git_calls) == GIT_CALLS


class Refuse:
    calls = 0

    def __call__(self, *_):
        self.calls += 1
        raise ValueError("unaccounted")


def same_as_unshared(workspace):
    """The page's answers match validity worked out from scratch; returns the phase shown."""
    with store.connect(workspace, readonly=True) as db:
        plain = review.show(db, workspace, BIRD)
        assert review.Reading(db).show(workspace, BIRD) == plain
        status, phase = store.status(db), store.show_species(db, BIRD)["state"]
    page, bird = ui.overview(workspace), ui.bird(workspace, BIRD)
    assert page["status"]["states"] == status["states"]
    assert [m["state"] for m in page["batches"][0]["members"]] == [phase] == [bird["phase"]]
    assert page["batches"][0]["ready"] == (phase == "approved") == plain["approved"]
    for name in ("valid", "approved", "approval"):
        assert bird["review"][name] == plain[name]
    return phase


@pytest.mark.parametrize("what", DAMAGE)
def test_a_change_between_requests_is_seen_by_the_next(approved, what):
    workspace, root, made = approved
    assert same_as_unshared(workspace) == "approved"
    damage_checkout(what, workspace, root, made)
    assert same_as_unshared(workspace) == "boxed"
    with pytest.raises(ValueError, match="stale"):
        review.approve(workspace, BIRD, made["id"], "Reviewer", "Again")


def test_undoing_the_change_is_seen_too(approved):
    workspace, root, _ = approved
    (root / "stray.txt").write_text("not journaled")
    assert same_as_unshared(workspace) == "boxed"
    (root / "stray.txt").unlink()
    assert same_as_unshared(workspace) == "approved"


def test_an_open_server_sees_the_change_and_its_approval_gate_refuses(server):
    workspace, root, base, token = server
    made = review.build(workspace, BIRD)
    assert json.loads(call(base + f"/api/bird/{BIRD}")[1])["review"]["valid"]
    (root / "stray.txt").write_text("not journaled")
    assert not json.loads(call(base + f"/api/bird/{BIRD}")[1])["review"]["valid"]
    body = {"species": BIRD, "review": made["id"], "reviewer": "Reviewer", "confirm": True}
    status, raw = call(base + "/api/review/approve", body, token)
    assert status == 400 and b"stale" in raw


@pytest.mark.parametrize("what", DAMAGE)
def test_gates_ignore_what_an_open_reading_holds(approved, what):
    workspace, root, made = approved
    with store.connect(workspace, readonly=True) as db:
        reading = review.Reading(db)
        assert reading.show(workspace, BIRD)["approved"]
        damage_checkout(what, workspace, root, made)
        with pytest.raises(ValueError, match="stale"):
            review.approve(workspace, BIRD, made["id"], "Reviewer", "Again")


def test_a_reading_starts_over_when_the_database_changes(approved):
    workspace, _, _ = approved
    with store.connect(workspace, readonly=True) as db:
        reading = review.Reading(db)
        assert reading.show(workspace, BIRD)["approved"]
        with store.connect(workspace) as other:
            other.execute(
                "UPDATE species SET blocked_reason='artwork-quality' WHERE key=?", (BIRD,)
            )
        assert not reading.show(workspace, BIRD)["valid"]
    with store.connect(workspace) as db:
        reading = review.Reading(db)
        assert not reading.show(workspace, BIRD)["valid"]
        db.execute("UPDATE species SET blocked_reason=NULL WHERE key=?", (BIRD,))
        assert reading.show(workspace, BIRD)["valid"]


def test_a_database_change_during_a_check_is_not_kept(approved, monkeypatch):
    workspace, root, _ = approved
    check = review.accounted_revision

    def interrupted(db, root):
        revision = check(db, root)
        with store.connect(workspace) as other:
            other.execute(
                "INSERT INTO operations (species_key, kind, state, record_json, created_at, "
                "updated_at) VALUES (?, 'replace', 'started', '{}', '', '')",
                (BIRD,),
            )
        return revision

    with store.connect(workspace, readonly=True) as db:
        reading = review.Reading(db)
        monkeypatch.setattr(review, "accounted_revision", interrupted)
        reading.revision(root)
        monkeypatch.setattr(review, "accounted_revision", check)
        with pytest.raises(ValueError, match="pending replacement"):
            reading.revision(root)
        assert not reading.show(workspace, BIRD)["valid"]


def test_requests_at_once_agree_with_one_alone(approved):
    workspace, _, _ = approved
    server = ui.make_server(workspace, 0)
    with (
        ThreadPoolExecutor(1) as serving,
        ThreadPoolExecutor(4) as pool,
    ):  # under the listen backlog
        serving.submit(server.serve_forever)
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}/api/"
            paths = ["overview", f"bird/{BIRD}"] * 4
            alone = {path: call(base + path) for path in set(paths)}
            assert all(status == 200 for status, _ in alone.values())
            answers = list(pool.map(lambda path: call(base + path), paths))
            assert answers == [alone[path] for path in paths]
        finally:
            server.shutdown()
            server.server_close()


def test_the_command_line_shows_the_same_phase(approved):
    workspace, root, _ = approved
    assert cli(workspace, "list", "--state", "approved", "--json")[0]["key"] == BIRD
    (root / "stray.txt").write_text("not journaled")
    assert cli(workspace, "list", "--state", "approved", "--json") == []
