"""One immutable selection and one journaled checkout update for shared plates."""

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from . import crops, cutout, imports, review, sources, store, upstream


def operation(
    db: sqlite3.Connection, batch: str, kind: str, operation_id: int | None = None
) -> dict | None:
    row = db.execute(
        """SELECT id, state, record_json FROM operations
        WHERE kind=? AND json_extract(record_json, '$.batch')=?
        AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",
        (kind, batch, operation_id, operation_id),
    ).fetchone()
    return row and {
        "id": row["id"],
        "state": row["state"],
        "record": json.loads(row["record_json"]),
    }


def selection(db: sqlite3.Connection, batch: str) -> dict | None:
    selected = operation(db, batch, "shared-plan")
    return selected and selected["record"]


def verify_applied(db: sqlite3.Connection, applied: dict, reading: review.Reading) -> None:
    root = Path(store.config(db)["upstream_path"])
    expected = applied["record"]["writer"]["upstream_revision"]
    if reading.revision(root) != expected:
        raise ValueError("upstream HEAD moved since this shared plate batch was applied")


def summary(db: sqlite3.Connection, batch: str, plan: dict, reading: review.Reading) -> dict:
    prepared = operation(db, batch, "shared-prepare")
    applied = operation(db, batch, "shared-apply")
    report = None
    if applied:
        report = {
            "id": applied["id"],
            "state": applied["state"],
            "prepare_operation": applied["record"]["prepare_operation"],
            "upstream_revision": applied["record"]["writer"]["upstream_revision"],
            "valid": False,
        }
        if applied["state"] == "complete":
            try:
                verify_applied(db, applied, reading)
            except (OSError, ValueError) as error:
                report["problem"] = str(error)
            else:
                report["valid"] = True
    return {"plan": plan, "prepared": prepared and prepared["id"], "apply": report}


def save(db: sqlite3.Connection, key: str, kind: str, state: str, record: dict) -> int:
    now = datetime.now(UTC).isoformat()
    return db.execute(
        "INSERT INTO operations (species_key,kind,state,record_json,created_at,updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (key, kind, state, json.dumps(record), now, now),
    ).lastrowid


def read_plan(path: Path) -> tuple[list[dict], list[list[str]]]:
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or set(data) - {"actions", "remove_shared"}:
        raise ValueError("shared plate plan needs actions and may specify remove_shared")
    actions = data.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 5:
        raise ValueError("a shared plate batch needs one to five species actions")
    for item in actions:
        if (
            not isinstance(item, dict)
            or set(item) - {"species", "action", "target"}
            or not isinstance(item.get("species"), str)
            or not item["species"].strip()
            or item.get("action") not in ("add", "replace", "drop")
        ):
            raise ValueError("each action needs a species and add, replace or drop")
        if item["action"] == "add" and "target" in item:
            raise ValueError("add has no target; it files the species' next free plate")
        if item["action"] != "add" and (
            not isinstance(item.get("target"), str) or not item["target"]
        ):
            raise ValueError("replace and drop need an exact target such as birds/example.webp")
    pairs = data.get("remove_shared", [])
    if not isinstance(pairs, list) or any(
        not isinstance(pair, list)
        or len(pair) != 2
        or any(not isinstance(key, str) for key in pair)
        or pair[0] == pair[1]
        for pair in pairs
    ):
        raise ValueError("remove_shared must contain pairs of distinct artwork keys")
    normalized = sorted(sorted(pair) for pair in pairs)
    if len({tuple(pair) for pair in normalized}) != len(normalized):
        raise ValueError("remove_shared pairs must be unique")
    return actions, normalized


def next_variant(key: str, plates: list[str]) -> str:
    """The plate an `add` files: the species' first, or after a covered bird's last variant.

    Numbering matches upstream's add_bird.py: "<key>.webp", then "-2", "-3", with no gaps.
    The writer checks the checkout agrees before it stages anything.
    """
    return f"birds/{key}.webp" if not plates else f"birds/{key}-{len(plates) + 1}.webp"


def action_target(key: str, item: dict, plates: list[str]) -> str:
    target = item.get("target") or next_variant(key, plates)
    extensions = r"webp|png" if item["action"] == "drop" else "webp"
    if not re.fullmatch(
        rf"birds/{re.escape(key)}(?:-(?:[2-9]|[1-9]\d+))?\.(?:{extensions})", target
    ):
        raise ValueError(f"{target} is not a canonical classic plate key for {key}")
    return target


def create(workspace: Path, batch: str, path: Path) -> dict:
    selected, pairs = read_plan(path)
    return _create(workspace, batch, selected, pairs)


def variant(workspace: Path, species: str, batch: str | None = None) -> dict:
    """A one-action batch filing another plate for a bird that already has one (#23).

    It is an `add` like any other, so the bird goes through source approval, crop, cut,
    `batch prepare`, `batch apply`, box and review. A species is in one batch per
    workspace, so this files one variant per bird.
    """
    return _create(workspace, batch, [{"species": species, "action": "add"}], [], variant=True)


def _create(
    workspace: Path,
    batch: str | None,
    selected: list[dict],
    pairs: list[list[str]],
    *,
    variant: bool = False,
) -> dict:
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        settings = store.config(db)
        root = Path(settings["upstream_path"])
        upstream.validate_checkout(root, workspace)
        snapshot = upstream.inventory(root, [a["species"] for a in selected], identifiers=True)
        normalized = {}
        native_rows = {}
        for item, native in zip(selected, snapshot["rows"], strict=True):
            key = native["key"]
            if variant:
                if not classic_plates(native):
                    raise ValueError(
                        f"{key} has no plate yet; select it with fugart batch create instead"
                    )
                batch = batch or f"{key}-variant"
            if key in normalized:
                raise ValueError("shared batch species must be unique (including aliases)")
            normalized[key] = {
                "key": key,
                "action": item["action"],
                "target": action_target(key, item, classic_plates(native)),
            }
            native_rows[key] = native
        store.validate_batch_id(batch)
        actions = sorted(normalized.values(), key=lambda item: item["key"])
        plan = {"batch": batch, "actions": actions, "remove_shared": pairs}
        if db.execute("SELECT 1 FROM batches WHERE id=?", (batch,)).fetchone():
            if selection(db, batch) != plan:
                raise ValueError(f"batch {batch} already has a different selection")
            return store.show_batch(db, batch) | {"created": False}
        imports.accounted_changes(db, root)
        now = datetime.now(UTC).isoformat()
        provenance = {
            "scope": "Explicit shared plate batch selection from the native BirdNET catalog",
            "batch": batch,
            "species": [native["row"]["name"] for native in native_rows.values()],
        }
        covered = sum(bool(classic_plates(native)) for native in native_rows.values())
        run = db.execute(
            """INSERT INTO inventory_runs (fingerprint, checklist_json, checklist_sha256,
            upstream_revision, upstream_dirty, upstream_fingerprint, created_at,
            total, covered, missing) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                review.fingerprint({"plan": plan, "upstream": snapshot["fingerprint"]}),
                json.dumps(provenance),
                review.fingerprint(provenance),
                snapshot["revision"],
                snapshot["dirty"],
                snapshot["fingerprint"],
                now,
                len(actions),
                covered,
                len(actions) - covered,
            ),
        ).lastrowid
        db.execute("INSERT INTO batches VALUES (?, ?, ?)", (batch, snapshot["revision"], now))
        for item in actions:
            key = item["key"]
            if member := db.execute(
                "SELECT batch_id FROM batch_members WHERE species_key=?", (key,)
            ).fetchone():
                raise ValueError(f"{key} is already in batch {member[0]}")
            previous = db.execute(
                "SELECT state,blocked_reason FROM species WHERE key=?", (key,)
            ).fetchone()
            prior_state = previous["state"] if previous else None
            reusable = (None, "missing")
            if item["action"] != "drop":
                reusable = (None,) + sources.BEFORE_CUT + sources.AFTER_CUT
            if prior_state not in reusable or (previous and previous["blocked_reason"]):
                raise ValueError(f"{key} is blocked or has incompatible artwork work in progress")
            native = native_rows[key]
            plates = classic_plates(native)
            if item["action"] == "add":
                if item["target"] != next_variant(key, plates):
                    raise ValueError(f"{item['target']} is not the next free plate of {key}")
            elif f"classic/{item['target']}" not in plates:
                raise ValueError(f"{item['target']} is not an existing classic plate of {key}")
            row = native["row"]
            state = None if item["action"] == "drop" else (prior_state or "missing")
            db.execute(
                """INSERT INTO species (key,scientific_name,common_name,label_names,records,
                artwork,state,inventory_run) VALUES (?,?,?,?,0,?,?,?)
                ON CONFLICT(key) DO UPDATE SET scientific_name=excluded.scientific_name,
                common_name=excluded.common_name,label_names=excluded.label_names,
                artwork=excluded.artwork,state=excluded.state,active=1,
                inventory_run=excluded.inventory_run""",
                (
                    key,
                    row["name"],
                    row["common"],
                    json.dumps(native["label_names"]),
                    json.dumps(plates),
                    state,
                    run,
                ),
            )
            db.execute("INSERT INTO batch_members VALUES (?, ?)", (batch, key))
            db.execute(
                "INSERT INTO events (species_key,batch_id,action,created_at,notes) "
                "VALUES (?, ?, 'shared-batch-selected', ?, ?)",
                (key, batch, now, json.dumps(item)),
            )
        save(db, actions[0]["key"], "shared-plan", "complete", plan)
        return store.show_batch(db, batch) | {"created": True}


PERCH_NAME = re.compile(r"[a-z]+(?:-[a-z]+)*")


def is_perch(action: dict) -> bool:
    return action["target"].startswith("perches/")


def perch(
    workspace: Path,
    name: str,
    plant: str,
    region: str,
    *,
    common: str | None = None,
    batch: str | None = None,
) -> dict:
    """A one-action batch adding a bare perch, `perches/<name>.webp` (#22).

    A perch is named for its plant and part, as upstream's are ("banksia-branch"), and
    carries the region its plant is native to. It goes through the same source approval,
    crop, cut, `batch prepare`, `batch apply` and review as a bird, without a box.
    """
    name = name.strip()
    if not PERCH_NAME.fullmatch(name) or "-" not in name:
        raise ValueError(
            "a perch name is the plant and part in lowercase words with hyphens, "
            "such as banksia-branch"
        )
    if not plant.strip():
        raise ValueError("a perch needs the plant's scientific name")
    batch = batch or f"{name}-perch"
    store.validate_batch_id(batch)
    target = f"perches/{name}.webp"
    item = {"key": name, "action": "add", "target": target}
    plan = {"batch": batch, "actions": [item], "remove_shared": []}
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        store.require_perches(db)
        root = Path(store.config(db)["upstream_path"])
        upstream.validate_checkout(root, workspace)
        regions = upstream.perch_regions(root)
        if region not in regions:
            raise ValueError(f"unknown perch region {region}; one of {', '.join(regions)}")
        if db.execute("SELECT 1 FROM batches WHERE id=?", (batch,)).fetchone():
            if selection(db, batch) != plan:
                raise ValueError(f"batch {batch} already has a different selection")
            return store.show_batch(db, batch) | {"created": False}
        if db.execute("SELECT 1 FROM species WHERE key=?", (name,)).fetchone():
            raise ValueError(f"{name} already names a bird or perch in this workspace")
        if (root / "assets/artwork/classic" / target).exists():
            raise ValueError(f"{target} already exists upstream; choose another name")
        imports.accounted_changes(db, root)
        snapshot_revision = upstream.run(["git", "rev-parse", "HEAD"], root)
        now = datetime.now(UTC).isoformat()
        provenance = {
            "scope": "Explicit perch selection",
            "batch": batch,
            "perch": {"name": name, "plant": plant.strip(), "region": region},
        }
        run = db.execute(
            """INSERT INTO inventory_runs (fingerprint, checklist_json, checklist_sha256,
            upstream_revision, upstream_dirty, upstream_fingerprint, created_at,
            total, covered, missing) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, 1)""",
            (
                review.fingerprint({"plan": plan, "upstream": snapshot_revision}),
                json.dumps(provenance),
                review.fingerprint(provenance),
                snapshot_revision,
                bool(upstream.changed_paths(root)),
                snapshot_revision,
                now,
            ),
        ).lastrowid
        db.execute(
            """INSERT INTO species (key, scientific_name, common_name, label_names, records,
            artwork, state, inventory_run, kind, region)
            VALUES (?, ?, ?, '[]', 0, '[]', 'missing', ?, 'perch', ?)""",
            (name, plant.strip(), (common or name.replace("-", " ")).strip(), run, region),
        )
        db.execute("INSERT INTO batches VALUES (?, ?, ?)", (batch, snapshot_revision, now))
        db.execute("INSERT INTO batch_members VALUES (?, ?)", (batch, name))
        db.execute(
            "INSERT INTO events (species_key,batch_id,action,created_at,notes) "
            "VALUES (?, ?, 'shared-batch-selected', ?, ?)",
            (name, batch, now, json.dumps(item)),
        )
        save(db, name, "shared-plan", "complete", plan)
        return store.show_batch(db, batch) | {"created": True}


def classic_plates(native: dict) -> list[str]:
    return [plate for plate in native["row"]["plates"] if plate.startswith("classic/birds/")]


def inputs(db: sqlite3.Connection, workspace: Path, plan: dict) -> tuple[list[dict], dict]:
    prepared = []
    evidence = {}
    for action in plan["actions"]:
        key = action["key"]
        bird = store.find_species(db, key)
        if not bird["active"] or bird["blocked_reason"]:
            raise ValueError(f"{key} is inactive or blocked")
        if action["action"] == "drop":
            prepared.append(action)
            continue
        if bird["state"] != "needs-review":
            raise ValueError(f"{key} needs a current cut before preparing the shared plan")
        source, scan = cutout.approved_scan(db, workspace, bird)
        sources.verify_evidence(workspace, source)
        current = cutout.show(db, workspace, key)["current"]
        if (
            not current
            or not current["intact"]
            or current["superseded"]
            or current["source_revision"] != source["revision"]
        ):
            raise ValueError(f"{key} needs an intact cut of the current approved source")
        files = {item["kind"]: item for item in current["artifacts"]}
        accepted = crops.accepted(db, key)
        spec = crops.spec_of_cut(db, workspace, key)
        if (
            not accepted
            or not spec
            or not crops.same_crop(spec[1], accepted)
            or not {"crop", "cut", "final"} <= files.keys()
        ):
            raise ValueError(f"{key} needs comparison files from its current human-accepted crop")
        image = files["final"]
        entry = {
            "source": source["record"]["source_key"],
            "url": source["record"]["plate_url"],
        }
        if bird.get("kind") == "perch":
            entry["region"] = bird["region"]
        prepared.append(
            action
            | {
                "image": image["path"],
                "image_sha256": image["sha256"],
                "manifest_entry": entry,
            }
        )
        evidence[key] = {
            "cut_revision": current["revision"],
            "source_revision": source["revision"],
            "source_approval": source["approval"],
            "scan_sha256": scan["sha256"],
            "crop_acceptance": accepted["id"],
            "files": {item["path"]: item["sha256"] for item in current["artifacts"]},
        }
    return prepared, evidence


def require_plan(db: sqlite3.Connection, batch: str) -> dict:
    store.require_operations(db)
    plan = selection(db, batch)
    if not plan:
        raise ValueError(f"{batch} is not a shared plate batch")
    return plan


def prepare(workspace: Path, batch: str) -> dict:
    from . import shared_writer

    with store.mutation_lock(workspace), store.connect(workspace) as db:
        plan = require_plan(db, batch)
        if operation(db, batch, "shared-apply"):
            raise ValueError("this shared batch already has an apply journal")
        root = Path(store.config(db)["upstream_path"])
        upstream.validate_checkout(root, workspace)
        baseline = imports.accounted_changes(db, root)
        if db.execute(
            "SELECT 1 FROM operations WHERE kind IN ('import','box') AND state='started'"
        ).fetchone():
            raise ValueError("reconcile pending imports and boxes before preparing the batch")
        actions, evidence = inputs(db, workspace, plan)
        birds = [action for action in actions if not is_perch(action)]
        rows = (
            upstream.inventory(root, [a["key"] for a in birds], identifiers=True)["rows"]
            if birds
            else []
        )
        for action, row in zip(birds, rows, strict=True):
            plates = classic_plates(row)
            if row["key"] != action["key"]:
                raise ValueError(f"native species key changed for {action['key']}")
            if action["action"] == "add" and action["target"] != next_variant(
                action["key"], plates
            ):
                raise ValueError(
                    f"{action['key']}'s plates changed upstream; "
                    f"{action['target']} is no longer its next free plate"
                )
            if action["action"] != "add" and f"classic/{action['target']}" not in plates:
                raise ValueError(f"native catalog no longer has {action['target']}")
        writer = shared_writer.prepare(root, workspace, actions, plan["remove_shared"], baseline)
        if inputs(db, workspace, plan) != (actions, evidence):
            raise ValueError("shared plate evidence changed during preparation")
        record = {
            "batch": batch,
            "evidence": evidence,
            "writer": writer,
            "remove_shared": plan["remove_shared"],
        }
        identifier = save(db, actions[0]["key"], "shared-prepare", "complete", record)
        return {"batch": batch, "operation": identifier, "record": record}


def apply(workspace: Path, batch: str, operation_id: int) -> dict:
    from . import shared_writer

    with store.mutation_lock(workspace), store.connect(workspace) as db:
        plan = require_plan(db, batch)
        prepared = operation(db, batch, "shared-prepare", operation_id)
        if not prepared:
            raise ValueError("apply must name a prepared operation for this shared batch")
        existing = operation(db, batch, "shared-apply")
        if existing:
            if existing["record"]["prepare_operation"] != operation_id:
                raise ValueError("this batch's apply journal names another prepared operation")
            if existing["state"] == "complete":
                verify_applied(db, existing, review.Reading(db))
                return {"batch": batch, "operation": existing["id"], "state": "complete"}
        root = Path(store.config(db)["upstream_path"])
        upstream.validate_checkout(root, workspace)
        writer = prepared["record"]["writer"]
        _, evidence = inputs(db, workspace, plan)
        if evidence != prepared["record"]["evidence"]:
            if existing:
                raise ValueError("restore the recorded shared plate evidence before resuming apply")
            raise ValueError("shared plate evidence changed; prepare and inspect a new operation")
        if existing:
            applying = existing["id"]
        else:
            if db.execute(
                "SELECT 1 FROM operations WHERE kind IN ('import','box') AND state='started'"
            ).fetchone():
                raise ValueError("reconcile pending imports and boxes before applying the batch")
            if imports.accounted_changes(db, root) != writer["changed_before"]:
                raise ValueError("checkout changed since preparation; prepare a new operation")
            shared_writer.verify(root, workspace, writer, resume=False)
            record = {"batch": batch, "prepare_operation": operation_id, "writer": writer}
            applying = save(db, plan["actions"][0]["key"], "shared-apply", "started", record)
            db.commit()
        shared_writer.apply(root, workspace, writer)
        for action in writer["actions"]:
            key = action["key"]
            if action["action"] != "drop":
                save(
                    db,
                    key,
                    "shared-import",
                    "complete",
                    action
                    | {
                        "cut_revision": evidence[key]["cut_revision"],
                        "source_revision": evidence[key]["source_revision"],
                        "shared_apply": applying,
                    },
                )
                db.execute("UPDATE species SET state='imported' WHERE key=?", (key,))
            sources.event(
                db,
                key,
                "shared-action-applied",
                f"{action['action']} in batch {batch}; operation {applying}",
            )
        db.execute(
            "UPDATE operations SET state='complete',updated_at=? WHERE id=?",
            (datetime.now(UTC).isoformat(), applying),
        )
        return {"batch": batch, "operation": applying, "state": "complete"}
