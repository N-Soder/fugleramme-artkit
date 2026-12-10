"""Withdraw a provisional import: put one bird's part of the checkout back as it was.

Only what this bird's completed import, box and replace journals wrote is undone, and only
while the checkout still shows exactly that. The intent is journaled before any write, and
every write is idempotent, so an interrupted withdrawal finishes on the next run.
"""

import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from . import imports, sources, store, upstream
from .revisions import atomic_write

PENDING = "SELECT * FROM operations WHERE species_key=? AND kind='withdraw' AND state='started'"
# Phases with this bird's plate in the checkout and no pull request yet.
PHASES = ("imported", "boxed", "approved", "ready-pr")
# Upstream's own formatting for each file: add_bird.py and bird_box.py.
INDENT = {"manifest.json": 2, "geometry.json": 1}


def read_json(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.exists() else None


def tracked(root: Path, path: str) -> bool:
    return bool(upstream.run(["git", "ls-tree", "--name-only", "HEAD", "--", path], root))


def journals(db: sqlite3.Connection, key: str) -> list[dict]:
    """This bird's completed import, box and replace journals since its last withdrawal."""
    return [
        dict(row) | {"record": json.loads(row["record_json"])}
        for row in db.execute(
            "SELECT * FROM operations WHERE species_key=? AND kind IN ('import','box','replace') "
            "AND state='complete' AND id>? ORDER BY id",
            (key, imports.withdrawn(db, key)),
        )
    ]


def plan(db: sqlite3.Connection, root: Path, bird: dict, notes: str) -> dict:
    if not bird["active"] or bird["blocked_reason"] or bird["state"] not in PHASES:
        raise ValueError(
            "withdraw requires an active, unblocked bird whose plate is in the checkout "
            f"({', '.join(PHASES)}); {bird['key']} is at {bird['state']}"
        )
    pending = db.execute(
        "SELECT kind FROM operations WHERE species_key=? AND kind IN ('import','box','replace') "
        "AND state='started'",
        (bird["key"],),
    ).fetchone()
    if pending:
        raise ValueError(
            f"a {pending['kind']} journal is still pending; rerun artkit {pending['kind']} "
            "to settle it before withdrawing"
        )
    made = journals(db, bird["key"])
    if not made or made[0]["kind"] != "import":
        raise ValueError("no completed import journal to withdraw")
    first = made[0]["record"]
    plated = [row for row in made if row["kind"] in ("import", "replace")][-1]["record"]
    boxes = [row["record"] for row in made if row["kind"] in ("box", "replace")]
    plate, key = plated["plate"], plated["manifest_key"]
    # The journals say what this bird's files hold now; anything else is someone's edit.
    differs = []
    if not (root / plate).is_file():
        differs.append(f"plate {plate} is missing")
    elif sources.sha256(root / plate) != plated["plate_sha256"]:
        differs.append(f"plate {plate} is not the one the last import or replace wrote")
    manifest = read_json(root / plated["manifest"]) or {}
    if manifest.get(key) != plated["manifest_entry"]:
        differs.append(f"{plated['manifest']} entry {key} is not the journaled one")
    geometry = None
    if boxes:
        geometry = read_json(root / boxes[-1]["geometry"]) or {}
        if geometry.get(key) != boxes[-1]["geometry_entry"]:
            differs.append(f"{boxes[-1]['geometry']} entry {key} is not the journaled box")
    if differs:
        raise ValueError(
            "the checkout no longer holds what this bird's journals wrote: "
            f"{'; '.join(differs)}; nothing was changed"
        )
    try:
        changed = imports.accounted_changes(db, root)
    except ValueError as error:
        raise ValueError(f"{error}; nothing was changed") from error
    if tracked(root, plate):
        raise ValueError(f"{plate} is tracked at HEAD; it was not added by this import")
    restores = []
    # Before the import, the manifest held what HEAD holds for this bird (normally nothing).
    before = first.get("manifest_before")
    if before is None:
        before = imports.head_json(root, first["manifest"])
    files = [(plated["manifest"], manifest, before.get(key))]
    if boxes:
        first_box = boxes[0]
        earlier = first_box.get("geometry_before")
        if earlier is None:
            earlier = imports.head_json(root, first_box["geometry"])
        files.append((boxes[-1]["geometry"], geometry, earlier.get(key)))
    for path, now, entry in files:
        if imports.head_json(root, path).get(key) != entry:
            raise ValueError(
                f"HEAD's {path} entry {key} changed since the import; withdraw by hand"
            )
        after = {name: value for name, value in now.items() if name != key}
        if entry is not None:
            after[key] = entry
        restores.append(
            {
                "path": path,
                "key": key,
                "entry": entry,
                "before": now,
                "after": after,
                # A file the box created, absent at HEAD, goes away again once it is empty.
                "remove": not after and not tracked(root, path),
            }
        )
    return {
        "notes": notes,
        "previous_phase": bird["state"],
        "operations": [row["id"] for row in made],
        "cut_revision": plated["cut_revision"],
        "upstream_revision": upstream.run(["git", "rev-parse", "HEAD"], root),
        "plate": plate,
        "plate_sha256": plated["plate_sha256"],
        "restores": restores,
        "changed_before": changed,
    }


def observe(root: Path, record: dict) -> str:
    """ "complete", "partial" (each file before or after), or what conflicts."""
    if upstream.run(["git", "rev-parse", "HEAD"], root) != record["upstream_revision"]:
        return "upstream HEAD moved during the withdrawal"
    ours = {record["plate"], *(item["path"] for item in record["restores"])}
    baseline = {
        path: digest for path, digest in record["changed_before"].items() if path not in ours
    }
    changed = set(upstream.changed_paths(root)) - ours
    if changed != baseline.keys():
        return (
            f"unrelated checkout change during the withdrawal: {sorted(changed ^ baseline.keys())}"
        )
    for path, digest in baseline.items():
        if upstream.file_hash(root / path) != digest:
            return f"previously journaled file changed during the withdrawal: {path}"
    done = []
    plate = root / record["plate"]
    if not plate.exists():
        done.append(True)
    elif sources.sha256(plate) == record["plate_sha256"]:
        done.append(False)
    else:
        return f"{record['plate']} is neither the journaled plate nor removed"
    for item in record["restores"]:
        try:
            now = read_json(root / item["path"])
        except (OSError, ValueError) as error:
            return f"unreadable {item['path']}: {error}"
        if now == item["before"]:
            done.append(False)
        elif now == item["after"] or (now is None and item["remove"]):
            done.append(True)
        else:
            return f"{item['path']} is neither as journaled before nor after the withdrawal"
    return "complete" if all(done) else "partial"


def head_bytes(root: Path, path: str) -> bytes:
    return subprocess.run(
        ["git", "show", f"HEAD:{path}"], cwd=root, capture_output=True, timeout=60, check=True
    ).stdout


def write(root: Path, record: dict) -> None:
    for item in record["restores"]:
        path = root / item["path"]
        if item["remove"]:
            path.unlink(missing_ok=True)
        elif tracked(root, item["path"]) and item["after"] == imports.head_json(root, item["path"]):
            # Back to HEAD exactly, so the file no longer shows as changed.
            atomic_write(path, head_bytes(root, item["path"]))
        else:
            indent = INDENT.get(path.name, 2)
            atomic_write(
                path, json.dumps(item["after"], indent=indent, sort_keys=True).encode() + b"\n"
            )
    (root / record["plate"]).unlink(missing_ok=True)


def settle(db: sqlite3.Connection, root: Path, key: str, operation: int, record: dict) -> dict:
    seen = observe(root, record)
    if seen not in ("complete", "partial"):
        record["outcome"] = seen
        db.execute(
            "UPDATE operations SET record_json=?, updated_at=? WHERE id=?",
            (json.dumps(record), datetime.now(UTC).isoformat(), operation),
        )
        sources.event(db, key, "withdraw-conflict", seen)
        db.commit()
        raise ValueError(
            f"{seen}; put the checkout back as the withdraw journal records it, "
            "then rerun artkit withdraw to finish"
        )
    if seen == "partial":
        write(root, record)
        seen = observe(root, record)
        if seen != "complete":
            raise ValueError(f"withdrawal did not verify: {seen}; rerun artkit withdraw")
    record["outcome"] = seen
    db.execute(
        "UPDATE operations SET state='complete', record_json=?, updated_at=? WHERE id=?",
        (json.dumps(record), datetime.now(UTC).isoformat(), operation),
    )
    db.execute("UPDATE species SET state='needs-review' WHERE key=?", (key,))
    sources.event(
        db,
        key,
        "import-withdrawn",
        f"Operation {operation}; {record['plate']} and its entries taken out of the checkout "
        f"(was {record['previous_phase']}); journals {record['operations']} kept as history. "
        f"{record['notes']}",
    )
    return {
        "species": key,
        "phase": "needs-review",
        "operation": operation,
        "previous_phase": record["previous_phase"],
        "plate": record["plate"],
        "restored": [item["path"] for item in record["restores"]],
        "cut_revision": record["cut_revision"],
    }


def run(workspace: Path, identifier: str, notes: str) -> dict:
    if not notes.strip():
        raise ValueError("withdraw needs notes saying why")
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        store.require_shared_reconciled(db)
        bird = store.find_species(db, identifier)
        if store.shared_action(db, bird["key"]):
            raise ValueError("withdraw applies to standalone provisional imports")
        root = Path(store.config(db)["upstream_path"])
        upstream.validate_checkout(root, workspace)
        if pending := db.execute(PENDING, (bird["key"],)).fetchone():
            return settle(db, root, bird["key"], pending["id"], json.loads(pending["record_json"]))
        record = plan(db, root, bird, notes.strip())
        now = datetime.now(UTC).isoformat()
        operation = db.execute(
            "INSERT INTO operations (species_key,kind,state,record_json,created_at,updated_at) "
            "VALUES (?,'withdraw','started',?,?,?)",
            (bird["key"], json.dumps(record), now, now),
        ).lastrowid
        db.commit()
        return settle(db, root, bird["key"], operation, record)
