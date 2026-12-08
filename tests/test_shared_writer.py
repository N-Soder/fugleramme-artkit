import json
import sqlite3

import pytest
from PIL import Image

from fugart import imports, revisions, shared_writer, upstream
from fugart.shared_writer import DUPLICATES, GEOMETRY, MANIFEST, STYLE

BASE = "birds/turdus-merula.webp"
SECOND = "birds/turdus-merula-2.webp"
THIRD = "birds/turdus-merula-3.webp"
FOURTH = "birds/turdus-merula-4.png"
UNRELATED = "birds/larus-californicus.webp"
PAIR = [SECOND, UNRELATED]
RETAINED = 'frozenset({"birds/larus-californicus.webp", "birds/larus-occidentalis.webp"})'
RENAMED = f'frozenset({{"{THIRD}", "birds/larus-occidentalis.webp"}})'
ADD = "birds/hirundo-neoxena.webp"
REPLACE = "birds/coloeus-monedula.webp"
DROP = {"action": "drop", "key": "turdus-merula", "target": SECOND}


@pytest.fixture
def plates(checkout, tmp_path, monkeypatch):
    tracked = (BASE, SECOND, THIRD, FOURTH, UNRELATED, REPLACE)
    workspace = tmp_path.resolve() / "companion"
    root = checkout.resolve()
    workspace.mkdir()
    for index, key in enumerate(tracked):
        Image.new("RGBA", (40 + index, 50), (index, 20, 30, 150)).save(root / STYLE / key)
    (root / MANIFEST).write_text(
        json.dumps(
            {key: {"source": "gould", "url": f"https://example.invalid/{key}"} for key in tracked}
        )
    )
    (root / GEOMETRY).write_text(
        json.dumps(
            {
                key: {"box": [0.1, 0.2, 0.8, 0.9], "cut": [40 + i, 50]}
                for i, key in enumerate(tracked)
            }
        )
    )
    (root / DUPLICATES).write_text(
        "SHARED = {\n"
        f'    frozenset({{"{SECOND}", "{UNRELATED}"}}),\n'
        f"    {RETAINED},\n"
        f"    {RENAMED},\n"
        "}\n\n# A comment outside SHARED\n"
    )
    upstream.run(["git", "add", "."], root)
    upstream.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "shipped variants",
        ],
        root,
    )

    def encode(_root, _workspace, folder):
        with Image.open(folder / "final.png") as image:
            image.save(folder / "shipped.webp", lossless=True)
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(revisions, "prepare", encode)
    return root, workspace


def art(workspace, kind, target):
    image = workspace / f"{kind}.png"
    Image.new("RGBA", (80, 90), "green").save(image)
    return {
        "action": kind,
        "key": target.removeprefix("birds/").removesuffix(".webp"),
        "target": target,
        "image": image.name,
        "image_sha256": upstream.file_hash(image),
        "manifest_entry": {"source": "gould", "url": "https://example.invalid/plate"},
    }


def test_writer_stages_and_applies_only_planned_paths(plates):
    root, workspace = plates
    manifest = json.loads((root / MANIFEST).read_text())
    geometry = json.loads((root / GEOMETRY).read_text())
    unaffected = {name: upstream.file_hash(root / STYLE / name) for name in (BASE, UNRELATED)}
    first_survivor = (root / STYLE / THIRD).read_bytes()
    second_survivor = (root / STYLE / FOURTH).read_bytes()
    actions = [art(workspace, "add", ADD), art(workspace, "replace", REPLACE), DROP]
    record = shared_writer.prepare(root, workspace, actions, [PAIR], {})
    assert upstream.changed_paths(root) == []
    assert record["actions"][2]["renumber"] == {THIRD: SECOND, FOURTH: "birds/turdus-merula-3.png"}
    for path, item in record["changes"].items():
        assert upstream.file_hash(root / path) == item["before"]
        if item["preimage"]:
            assert upstream.file_hash(workspace / item["preimage"]) == item["before"]
    shared_writer.verify(root, workspace, record, resume=False)
    shared_writer.apply(root, workspace, record)
    shared_writer.apply(root, workspace, record)
    assert set(upstream.changed_paths(root)) == set(record["changes"])
    assert (root / STYLE / SECOND).read_bytes() == first_survivor
    assert (root / STYLE / "birds/turdus-merula-3.png").read_bytes() == second_survivor
    assert not (root / STYLE / THIRD).exists()
    assert not (root / STYLE / FOURTH).exists()
    assert all(upstream.file_hash(root / STYLE / key) == value for key, value in unaffected.items())

    written_manifest = json.loads((root / MANIFEST).read_text())
    for old, new in [(THIRD, SECOND), (FOURTH, "birds/turdus-merula-3.png")]:
        manifest[new] = manifest.pop(old)
        geometry[new] = geometry.pop(old)
    manifest[ADD] = actions[0]["manifest_entry"]
    manifest[REPLACE] = actions[1]["manifest_entry"]
    geometry.pop(REPLACE)
    assert written_manifest == manifest
    assert json.loads((root / GEOMETRY).read_text()) == geometry
    assert (root / DUPLICATES).read_text() == (
        f"SHARED = {{\n    {RETAINED},\n"
        f'    frozenset({{"birds/larus-occidentalis.webp", "{SECOND}"}}),\n'
        "}\n\n# A comment outside SHARED\n"
    )


def test_writer_resumes_partial_files_but_refuses_conflicts(plates, monkeypatch):
    root, workspace = plates
    record = shared_writer.prepare(root, workspace, [DROP], [PAIR], {})
    manifest = (root / MANIFEST).read_bytes()
    writer = shared_writer._write
    stopped = []

    def interrupt(root, path, temporary, data):
        if stopped:
            (root / temporary).write_bytes(data[:3])
            raise OSError("interrupted")
        writer(root, path, temporary, data)
        stopped.append(path)

    monkeypatch.setattr(shared_writer, "_write", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        shared_writer.apply(root, workspace, record)
    assert (root / stopped[0]).is_file()
    assert any(
        (root / name).exists() for name in upstream.changed_paths(root) if ".fugart-" in name
    )
    monkeypatch.setattr(shared_writer, "_write", writer)
    (root / MANIFEST).write_bytes(manifest + b" ")
    with pytest.raises(ValueError, match="neither the shared plate journal"):
        shared_writer.apply(root, workspace, record)
    assert (root / MANIFEST).read_bytes() == manifest + b" "
    (root / MANIFEST).write_bytes(manifest)
    shared_writer.apply(root, workspace, record)
    assert set(upstream.changed_paths(root)) == set(record["changes"])


def test_writer_refuses_unknown_shared_pair_and_corrupt_stage(plates):
    root, workspace = plates
    with pytest.raises(ValueError, match="requires removing its exact pair"):
        shared_writer.prepare(root, workspace, [DROP], [], {})
    with pytest.raises(ValueError, match="match existing pairs"):
        shared_writer.prepare(root, workspace, [DROP], [[SECOND, BASE]], {})
    record = shared_writer.prepare(root, workspace, [DROP], [PAIR], {})
    staged = workspace / record["changes"][DUPLICATES]["postimage"]
    staged.chmod(0o644)
    staged.write_bytes(b"changed stage")
    with pytest.raises(ValueError, match="staged postimage changed"):
        shared_writer.apply(root, workspace, record)
    assert upstream.changed_paths(root) == []


def test_writer_checkout_accounting_keeps_deletions_through_later_box(plates):
    root, workspace = plates
    record = shared_writer.prepare(root, workspace, [DROP], [PAIR], {})
    shared_writer.apply(root, workspace, record)
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE operations(id INTEGER PRIMARY KEY, kind, state, record_json)")
        db.execute(
            "INSERT INTO operations VALUES (1,'shared-apply','started',?)",
            (json.dumps({"writer": record}),),
        )
        with pytest.raises(ValueError, match="pending shared plate apply"):
            imports.accounted_changes(db, root)
        db.execute("UPDATE operations SET state='complete' WHERE id=1")
        baseline = imports.accounted_changes(db, root)
        assert baseline[f"{STYLE}/{THIRD}"] is None
        assert baseline[f"{STYLE}/{FOURTH}"] is None
        geometry = json.loads((root / GEOMETRY).read_text())
        entry = geometry[BASE] | {"box": [0.1, 0.2, 0.7, 0.9]}
        (root / GEOMETRY).write_text(json.dumps(geometry | {BASE: entry}))
        db.execute(
            "INSERT INTO operations VALUES (2,'box','complete',?)",
            (json.dumps({"geometry": GEOMETRY, "geometry_key": BASE, "geometry_entry": entry}),),
        )
        assert imports.accounted_changes(db, root) == baseline | {
            GEOMETRY: upstream.file_hash(root / GEOMETRY),
        }
        (root / STYLE / THIRD).write_bytes(b"unrelated changes")
        with pytest.raises(ValueError, match="journaled file changed"):
            imports.accounted_changes(db, root)

        upstream.run(["git", "restore", "--", "."], root)
        for path in upstream.changed_paths(root):
            (root / path).unlink()
        assert not upstream.changed_paths(root)
        with pytest.raises(ValueError, match="journaled file changed"):
            imports.accounted_changes(db, root)


def test_writer_adds_a_variant_only_at_the_next_free_number(plates):
    root, workspace = plates
    wrong = art(workspace, "add", SECOND) | {"key": "turdus-merula"}
    with pytest.raises(ValueError, match="next free variant"):
        shared_writer.prepare(root, workspace, [wrong], [], {})
    fifth = "birds/turdus-merula-5.webp"
    action = art(workspace, "add", fifth) | {"key": "turdus-merula"}
    record = shared_writer.prepare(root, workspace, [action], [], {})
    assert set(record["changes"]) == {f"{STYLE}/{fifth}", MANIFEST}
    shared_writer.apply(root, workspace, record)
    assert (root / STYLE / fifth).exists()
    assert json.loads((root / MANIFEST).read_text())[fifth] == action["manifest_entry"]
