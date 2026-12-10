"""Replace a boxed plate or an imported perch explicitly, preserving cuts and recovering
partial writes. A perch has no box, so its replacement writes the plate alone."""

import json
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image

from . import crops, cutout, fetch, imports, review, sources, store, upstream

# How a candidate was made, kept beside it: its parameters and reports. Any script or
# Markdown notes at the top of the folder count too, whatever they are called.
RECIPE = (
    "repair-notes.json",
    "qa.json",
    "params.json",
    "tone.json",
    "cut-stats.json",
    "final-finish.png",
    "lost.jpg",
    "erased.jpg",
    "edge-crops.png",
    "debug-spec.png",
    "outline.jpg",
)
RECIPE_SUFFIXES = (".py", ".md")


def recipe(folder: Path) -> dict[str, str]:
    return {
        path.name: sources.sha256(path)
        for path in sorted(folder.iterdir())
        if path.is_file() and (path.name in RECIPE or path.suffix.lower() in RECIPE_SUFFIXES)
    }


def atomic_write(path: Path, data: bytes):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        file.write(data)
    temporary.chmod(0o644)
    os.replace(temporary, path)


def prepare(root: Path, workspace: Path, folder: Path) -> dict:
    result = upstream.native(
        root,
        workspace,
        "-c",
        "import sys; from pathlib import Path; "
        "from tools.add_bird import prepare, write_plate, preview; "
        'p=Path(sys.argv[1]); im=prepare(p/"final.png"); '
        'write_plate(im,p/"shipped.webp"); preview(im,p/"preview.png")',
        str(folder),
    )
    if result["returncode"]:
        raise ValueError(f"native preparation failed: {result['stderr']}")
    return result


def native_crop(root: Path, workspace: Path, spec: Path) -> dict:
    return upstream.native(root, workspace, cutout.PLATE, "crop", str(spec))


def same_pixels(first: Path, second: Path) -> bool:
    with Image.open(first) as a, Image.open(second) as b:
        return a.mode == b.mode and a.size == b.size and a.tobytes() == b.tobytes()


def crop_spec(cut: Path, scan: dict) -> Path | None:
    """The spec a cut's crop was made with, its own or that of the earlier cut it came from.

    A replacement that kept its crop may hold no spec; the crop it kept is an earlier cut's,
    the same pixels of the same scan, so that cut's box and turn are still this one's.
    """
    if not (cut / "crop.png").is_file():
        return None  # a manual export
    earlier = [
        path
        for path in cut.parent.glob("r*")
        if re.fullmatch(r"r\d{3,}", path.name) and int(path.name[1:]) <= int(cut.name[1:])
    ]
    for folder in sorted(earlier, key=lambda path: int(path.name[1:]), reverse=True):
        spec, log, crop = (folder / name for name in ("spec.json", "log.json", "crop.png"))
        if not (spec.is_file() and log.is_file() and crop.is_file()):
            continue
        logged = json.loads(log.read_text())
        if (
            "error" not in logged
            and logged["scan"]["sha256"] == scan["sha256"]
            and same_pixels(crop, cut / "crop.png")
        ):
            return spec
    return None


def scan_spec(candidate: Path, scan_file: Path) -> dict:
    """The candidate's spec.json, which has to name the approved scan."""
    spec = json.loads((candidate / "spec.json").read_text())
    if not isinstance(spec, dict) or spec.get("scan") != str(scan_file):
        raise ValueError(f"recrop spec scan must be the approved scan: {scan_file}")
    return spec


def scan_box(box) -> bool:
    return (
        isinstance(box, list)
        and len(box) == 4
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in box)
        and box[0] < box[2]
        and box[1] < box[3]
    )


def recrop_plan(candidate: Path, made_with: Path | None, scan_file: Path) -> dict:
    """A wider or narrower crop is still the approved scan when plate.py can reproduce it.

    The candidate says how with a spec.json naming the approved scan, a box and the turn
    the previous cut used, so the old bird box can follow through the scan's own pixels.
    """
    if not (candidate / "spec.json").is_file() or made_with is None:
        raise ValueError("replacement must retain the original approved scan crop pixels")
    spec = scan_spec(candidate, scan_file)
    previous = json.loads(made_with.read_text())
    if spec.get("rotate") != previous.get("rotate"):
        raise ValueError("recrop must keep the previous cut's rotate")
    boxes = spec.get("box"), previous.get("box")
    if not all(scan_box(box) for box in boxes):
        raise ValueError("recrop needs a scan box in its spec and in the previous cut's")
    return {"spec": spec, "frames": (boxes[1], boxes[0])}


def first_crop_plan(candidate: Path, scan_file: Path) -> dict:
    """The crop of a bird whose previous cut was a manual export, which has none.

    There is no earlier crop to compare with, so the candidate's spec.json has to name the
    approved scan and a box, and plate.py has to crop it to the candidate's pixels. A manual
    export is in no crop's coordinates, so its bird box cannot follow (`frames` is None).
    """
    if not (candidate / "spec.json").is_file():
        raise ValueError(
            "the previous cut is a manual export with no crop: the candidate needs a "
            "spec.json naming the approved scan and the box its crop.png was made with"
        )
    spec = scan_spec(candidate, scan_file)
    if not scan_box(spec.get("box")):
        raise ValueError("recrop needs a scan box in its spec")
    return {"spec": spec, "frames": None}


def project_box(old_cut: Path, new_cut: Path, box: list, frames=None) -> list:
    """Carry a bird box from one cut to the next.

    Both cuts are in their crop's pixels. `frames` is the scan box of each crop when the
    replacement was cropped differently from the same scan; without it the crops are one.
    """
    with Image.open(old_cut) as old, Image.open(new_cut) as new:
        ox, oy, right, bottom = old.convert("RGBA").getchannel("A").getbbox()
        nx, ny, nr, nb = new.convert("RGBA").getchannel("A").getbbox()
        sizes = old.size, new.size
    if not frames and (ox, oy, right, bottom) == (nx, ny, nr, nb):
        return list(box)  # same outline, so not even rounding may move the box
    corners = [
        ox + box[0] * (right - ox),
        oy + box[1] * (bottom - oy),
        ox + box[2] * (right - ox),
        oy + box[3] * (bottom - oy),
    ]
    if frames:
        (was, now), ((ow, oh), (nw, nh)) = frames, sizes
        for i, (length, old_length, new_length) in enumerate(
            [(0, ow, nw), (1, oh, nh), (0, ow, nw), (1, oh, nh)]
        ):
            scan = was[length] + corners[i] * (was[length + 2] - was[length]) / old_length
            corners[i] = (scan - now[length]) * new_length / (now[length + 2] - now[length])
    projected = [
        (corners[0] - nx) / (nr - nx),
        (corners[1] - ny) / (nb - ny),
        (corners[2] - nx) / (nr - nx),
        (corners[3] - ny) / (nb - ny),
    ]
    projected = [max(0, min(1, v)) for v in projected]
    if not (projected[0] < projected[2] and projected[1] < projected[3]):
        raise ValueError("previous bird box lies outside the replacement")
    return projected


def resume(db, workspace: Path, root: Path, row: dict) -> dict:
    record = json.loads(row["record_json"])
    bird = store.find_species(db, row["species_key"])
    source = sources.current(db, bird["key"])
    if not bird["active"] or bird["blocked_reason"]:
        raise ValueError("replacement requires an active unblocked bird")
    sources.verify_evidence(workspace, source)
    sources.verify_identity(bird, source)
    if (
        source["fingerprint"] != record["source_fingerprint"]
        or not source["approval"]
        or source["approval"]["fingerprint"] != source["fingerprint"]
    ):
        raise ValueError("approved source changed during replacement")
    if (
        sources.sha256(fetch.scan_path(workspace, record["scan"]["path"]))
        != record["scan"]["sha256"]
    ):
        raise ValueError("original scan changed during replacement")
    current = cutout.show(db, workspace, bird["key"])["current"]
    if (
        not current
        or not current["intact"]
        or current["superseded"]
        or current["revision"] != record["cut_revision"]
    ):
        raise ValueError("replacement cut changed")
    if upstream.run(["git", "rev-parse", "HEAD"], root) != record["upstream_revision"]:
        raise ValueError("upstream HEAD moved during replacement")
    perch = record["geometry"] is None
    allowed = {record["plate"]} if perch else {record["plate"], record["geometry"]}
    if set(upstream.changed_paths(root)) - set(record["changed_before"]) - allowed:
        raise ValueError("unrelated changes during replacement")
    for path, digest in record["changed_before"].items():
        if path not in allowed and upstream.file_hash(root / path) != digest:
            raise ValueError(f"previously journaled file changed: {path}")
    if sources.sha256(root / record["plate"]) not in (
        record["previous_plate_sha256"],
        record["plate_sha256"],
    ):
        raise ValueError("plate conflicts with replacement journal")
    if not perch:
        geometry = json.loads((root / record["geometry"]).read_text())
        if geometry not in (record["geometry_before"], record["geometry_after"]):
            raise ValueError("geometry conflicts with replacement journal")
    atomic_write(root / record["plate"], (workspace / record["staged_plate"]).read_bytes())
    if not perch:
        atomic_write(
            root / record["geometry"],
            json.dumps(record["geometry_after"], indent=1, sort_keys=True).encode() + b"\n",
        )
    if sources.sha256(root / record["plate"]) != record["plate_sha256"]:
        raise ValueError("replacement plate verification failed")
    if not perch:
        record["geometry_sha256"] = sources.sha256(root / record["geometry"])
    record["outcome"] = "complete"
    db.execute(
        "UPDATE operations SET state='complete', record_json=?, updated_at=? WHERE id=?",
        (json.dumps(record), datetime.now(UTC).isoformat(), row["id"]),
    )
    phase = "imported" if perch else "boxed"
    db.execute("UPDATE species SET state=? WHERE key=?", (phase, bird["key"]))
    sources.event(
        db,
        bird["key"],
        "artwork-replaced",
        f"Operation {row['id']}; "
        + (
            "a perch has no box"
            if perch
            else "box carried over unchanged from a manual cut, check or redraw it"
            if record.get("box_carried")
            else "box projected from the previous box"
        )
        + "; final sign-off pending",
    )
    return {
        "species": bird["key"],
        "phase": phase,
        "operation": row["id"],
        "cut_revision": record["cut_revision"],
        "geometry_entry": record["geometry_entry"],
    }


def replace(workspace: Path, identifier: str, candidate: Path, notes: str) -> dict:
    if not notes.strip():
        raise ValueError("replacement needs edit notes")
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        store.require_shared_reconciled(db)
        bird = store.find_species(db, identifier)
        root = Path(store.config(db)["upstream_path"])
        upstream.validate_checkout(root, workspace)
        pending = db.execute(
            "SELECT * FROM operations WHERE species_key=? AND kind='replace' AND state='started'",
            (bird["key"],),
        ).fetchone()
        if pending:
            return resume(db, workspace, root, dict(pending))
        perch = bird.get("kind") == "perch"
        if (
            not bird["active"]
            or bird["blocked_reason"]
            or bird["state"] not in (("imported", "approved") if perch else ("boxed", "approved"))
        ):
            raise ValueError(
                "replacement requires an active unblocked imported perch"
                if perch
                else "replacement requires an active unblocked boxed bird"
            )
        before = review.snapshot(db, workspace, bird)
        baseline = imports.accounted_changes(db, root)
        source = sources.current(db, bird["key"])
        scan = json.loads(
            db.execute(
                "SELECT record_json FROM downloads WHERE source_id=?", (source["id"],)
            ).fetchone()[0]
        )
        old = workspace / f"work/cuts/{bird['key']}/r{before['cut_revision']:03d}"
        stats_path = candidate / "cut-stats.json"
        stats = json.loads(stats_path.read_text()) if stats_path.is_file() else {}
        if isinstance(stats, dict) and stats.get("cached_bg"):
            raise ValueError(
                "candidate was cut from vignette.py's cached background field; run "
                "tools/recut.sh <upstream> <candidate> without --fast before replace"
            )
        digests = {
            name: sources.sha256(candidate / name) for name in ("crop.png", "cut.png", "final.png")
        }
        made_by = recipe(candidate)
        made_with = crop_spec(old, scan)
        recrop = None
        scan_file = fetch.scan_path(workspace, scan["path"])
        # A manual export has neither crop.png nor cut.png; a cut by the tools has both.
        manual = not (old / "crop.png").is_file() or not (old / "cut.png").is_file()
        if manual:
            recrop = first_crop_plan(candidate, scan_file)
        elif not same_pixels(candidate / "crop.png", old / "crop.png"):
            recrop = recrop_plan(candidate, made_with, scan_file)
        if recrop:
            crops.require(db, workspace, bird["key"], recrop["spec"])
        with Image.open(candidate / "crop.png") as crop, Image.open(candidate / "cut.png") as cut:
            if crop.size != cut.size or cut.mode != "RGBA" or not cut.getchannel("A").getbbox():
                raise ValueError("replacement cut must be RGBA in original crop coordinates")
        last = imports.show(db, bird["key"])
        if (
            last["kind"] == "replace"
            and last["record"]["candidate_sha256"] == digests
            and recipe(old) == made_by
        ):
            return {
                "unchanged": f"r{before['cut_revision']:03d} already holds these exact files; "
                "nothing filed, and these notes were not recorded",
                "species": bird["key"],
                "phase": bird["state"],
                "operation": last["id"],
                "cut_revision": before["cut_revision"],
                "geometry_entry": before.get("geometry_entry"),
            }
        revision, folder = cutout.allocate(db, workspace, bird["key"])
        if recrop:
            note = cutout.stage_spec(
                recrop["spec"],
                (candidate / "spec.json").read_bytes(),
                fetch.scan_path(workspace, scan["path"]),
                folder,
            )
            made = native_crop(root, workspace, folder / "spec.json")
            if (
                made["returncode"]
                or not (folder / "crop.png").is_file()
                or not same_pixels(folder / "crop.png", candidate / "crop.png")
            ):
                raise ValueError(
                    "candidate crop is not the native crop of the approved scan; "
                    f"see {folder.relative_to(workspace)}"
                )
            recrop["commands"] = [made]
            recrop["note"] = (
                f"Approved scan re-cropped by plate.py to box {recrop['spec']['box']}; "
                "cut outside plate.py, recipe files kept beside it."
            )
            recrop["disclosures"] = [note] if note else []
        elif made_with:
            # The crop is the previous cut's, so the spec that made it still holds.
            shutil.copyfile(made_with, folder / "spec.json")
        # Preserve inputs and edit disclosures alongside the new immutable production files.
        copied = digests | made_by
        for name in copied:
            shutil.copyfile(candidate / name, folder / name)
        if any(sources.sha256(folder / name) != digest for name, digest in copied.items()):
            raise ValueError("candidate changed while copying replacement inputs")
        command = prepare(root, workspace, folder)
        staged = folder / "shipped.webp"
        prepared = candidate / "classic" / ("perches" if perch else "birds") / f"{bird['key']}.webp"
        if prepared.exists() and sources.sha256(prepared) != sources.sha256(staged):
            raise ValueError("native preparation differs from the displayed candidate")
        if (
            imports.accounted_changes(db, root) != baseline
            or review.snapshot(db, workspace, bird) != before
        ):
            raise ValueError("inputs changed during replacement preparation")
        made = last["record"]
        with Image.open(staged) as im:
            size = list(im.size)
        # Native trim (including halo) defines the normalization dimensions.
        from . import boxing

        trimmed = boxing.measure(root, workspace, str(staged))
        geometry_path = geometry_before = geometry_after = entry = drawn_by = None
        if perch:
            # The page sizes a perch itself: there is no box to carry and no geometry entry.
            box_method = "a perch has no box; pending final sign-off"
            box_disclosure = "A perch has no box; new quality sign-off pending."
        elif manual:
            # Nothing to project through: the old box is kept as a placeholder and said to be.
            box = list(before["geometry_entry"]["box"])
            drawn_by = "unknown"  # nobody placed it on this plate, whoever drew it on the old one
            box_method = (
                "carried over unchanged from a manual cut, not projected: a placeholder "
                "to check or redraw; pending final sign-off"
            )
            box_disclosure = (
                "Previous cut was a manual export with no crop to project through: its bird "
                "box is carried over unchanged and may not fit this cut. Check or redraw it "
                "(fugart box) before sign-off."
            )
        else:
            box = project_box(
                old / "cut.png",
                folder / "cut.png",
                before["geometry_entry"]["box"],
                recrop and recrop["frames"],
            )
            drawn_by = boxing.origin(boxing.show(db, bird["key"])["record"])
            previous_box = {
                "human": "a human-drawn box",
                "agent": "an agent-proposed box",
                "unknown": "a box of unknown origin",
            }[drawn_by]
            box_method = f"reprojected from {previous_box}; human sign-off pending"
            box_disclosure = f"Box reprojected from {previous_box}; new quality sign-off pending."
        if not perch:
            geometry_path = str(Path(made["manifest"]).with_name("geometry.json"))
            geometry_before = json.loads((root / geometry_path).read_text())
            entry = {"box": box, "cut": trimmed}
            geometry_after = geometry_before | {made["manifest_key"]: entry}
            shutil.copyfile(root / geometry_path, folder / "previous-geometry.json")
        shutil.copyfile(root / made["plate"], folder / "previous.webp")
        log = {
            "species": bird["key"],
            "revision": revision,
            "source_revision": source["revision"],
            "scan": scan,
            "upstream": {"revision": before["upstream_revision"], "dirty": bool(baseline)},
            "notes": notes.strip(),
            "warnings": [],
            "disclosures": [
                "Explicit replacement, no add_bird CLI/importer invocation.",
                *(
                    [recrop["note"], *recrop["disclosures"]]
                    if recrop
                    else ["Deterministic manual scenery cleanup; original scan crop unchanged."]
                ),
                box_disclosure,
            ],
            "commands": [*(recrop["commands"] if recrop else []), command],
            "candidate_sha256": digests,
            "candidate_path": str(candidate),
        }
        job = {
            "folder": folder,
            "workspace": workspace,
            "key": bird["key"],
            "source_id": source["id"],
            "made": {},
            "log": log,
        }
        cutout.write_log(job)
        cutout.register(db, workspace, job, final=True)
        record = {
            name: made[name] for name in ("plate", "manifest", "manifest_key", "manifest_entry")
        }
        record.update(
            mode="replace",
            source_revision=source["revision"],
            source_fingerprint=source["fingerprint"],
            scan=scan,
            cut_revision=revision,
            upstream_revision=before["upstream_revision"],
            candidate_sha256=digests,
            image={
                "path": str((folder / "final.png").relative_to(workspace)),
                "sha256": digests["final.png"],
            },
            staged_plate=str(staged.relative_to(workspace)),
            size=size,
            plate_sha256=sources.sha256(staged),
            previous_plate_sha256=before["plate_sha256"],
            previous_import_operation=before["import_operation"],
            previous_box_operation=before.get("box_operation"),
            changed_before=baseline,
            geometry=geometry_path,
            geometry_key=None if perch else made["manifest_key"],
            geometry_before=geometry_before,
            geometry_after=geometry_after,
            geometry_entry=entry,
            cut=trimmed,
            box_method=box_method,
            box_carried=manual and not perch,
            box_origin=drawn_by,
            commands=[command],
            notes=notes.strip(),
        )
        now = datetime.now(UTC).isoformat()
        operation = db.execute(
            "INSERT INTO operations (species_key,kind,state,record_json,created_at,updated_at) VALUES (?,'replace','started',?,?,?)",
            (bird["key"], json.dumps(record), now, now),
        ).lastrowid
        record["import_operation"] = operation
        db.execute(
            "UPDATE operations SET record_json=? WHERE id=?", (json.dumps(record), operation)
        )
        db.commit()
        return resume(
            db,
            workspace,
            root,
            {"id": operation, "species_key": bird["key"], "record_json": json.dumps(record)},
        )
