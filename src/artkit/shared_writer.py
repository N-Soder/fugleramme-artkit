"""Plan and reconcile the exact checkout changes for a shared plate batch."""

import ast
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from PIL import Image

from . import revisions, upstream

STYLE = "assets/artwork/classic"
MANIFEST = f"{STYLE}/manifest.json"
GEOMETRY = f"{STYLE}/geometry.json"
DUPLICATES = "tests/test_artwork_duplicates.py"


def _checkout_file(root: Path, name: str) -> Path:
    path = root / name
    if not path.is_relative_to(root) or ".." in path.parts:
        raise ValueError(f"invalid checkout path: {name}")
    if path.resolve() != path:
        raise ValueError(f"symlink in checkout path: {name}")
    return path


def _read(path: Path) -> bytes | None:
    if upstream.file_hash(path) is None:
        return None
    return path.read_bytes()


def _json(raw: bytes | None, name: str) -> dict:
    result = json.loads(raw) if raw is not None else {}
    if not isinstance(result, dict):
        raise TypeError(f"{name} must contain a JSON object")
    return result


def _hash(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _pattern(key: str) -> re.Pattern:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key):
        raise ValueError(f"invalid species key: {key}")
    return re.compile(rf"{re.escape(key)}(?:-([0-9]+))?(\.webp|\.png)")


def _variant(key: str, number: int, suffix: str) -> str:
    stem = key if number == 1 else f"{key}-{number}"
    return f"birds/{stem}{suffix}"


def _variants(root: Path, key: str) -> list[str]:
    found = {}
    pattern = _pattern(key)
    for path in _checkout_file(root, f"{STYLE}/birds").iterdir():
        match = pattern.fullmatch(path.name)
        if not match:
            continue
        number = int(match[1]) if match[1] else 1
        variant = f"birds/{path.name}"
        if variant != _variant(key, number, path.suffix) or number < 1 or number in found:
            raise ValueError(f"ambiguous variant numbering for {key}: {variant}")
        found[number] = variant
    if sorted(found) != list(range(1, len(found) + 1)):
        raise ValueError(f"variant numbering for {key} already has gaps")
    return [found[i] for i in sorted(found)]


def _pair(node: ast.expr) -> frozenset[str]:
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != "frozenset"
        or len(node.args) != 1
        or node.keywords
    ):
        raise ValueError(f"unrecognized SHARED pair in {DUPLICATES}")
    values = ast.literal_eval(node.args[0])
    if (
        not isinstance(values, set)
        or len(values) != 2
        or not all(isinstance(name, str) for name in values)
    ):
        raise ValueError(f"expected two artwork keys in a SHARED pair in {DUPLICATES}")
    return frozenset(values)


def _shared_edits(
    raw: bytes, removed: list[list[str]], drops: set[str], moves: dict[str, str], targets: set[str]
) -> bytes:
    """Edit the literal SHARED assignment, leaving its other entries and code alone."""
    requested = {frozenset(pair) for pair in removed}
    if len(requested) != len(removed) or any(
        len(pair) != 2 or not pair & targets for pair in requested
    ):
        raise ValueError("each SHARED removal must be a distinct pair naming a batch target")
    assignments = [
        statement.value
        for statement in ast.parse(raw).body
        if isinstance(statement, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "SHARED" for target in statement.targets
        )
    ]
    if not assignments and not requested:
        return raw
    if len(assignments) != 1 or not isinstance(assignments[0], ast.Set):
        if assignments and not requested and isinstance(assignments[0], ast.Call):
            # An empty SHARED set after the last explicit removal.
            node = assignments[0]
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "set"
                and not (node.args or node.keywords)
            ):
                return raw
        raise ValueError(f"expected a literal SHARED set in {DUPLICATES}")

    node = assignments[0]
    pairs = {_pair(member): member for member in node.elts}
    if len(pairs) != len(node.elts) or not requested <= pairs.keys():
        raise ValueError(f"SHARED removals must match existing pairs in {DUPLICATES}")
    edits = []
    resulting = set()
    lines = raw.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    for pair, member in pairs.items():
        start = offsets[member.lineno - 1] + member.col_offset
        end = offsets[member.end_lineno - 1] + member.end_col_offset
        if pair in requested:
            if not pairs.keys() - requested:
                start = offsets[node.lineno - 1] + node.col_offset
                end = offsets[node.end_lineno - 1] + node.end_col_offset
                return raw[:start] + b"set()" + raw[end:]
            # Remove a standalone line (upstream's layout) and preserve adjacent comments.
            line_start, line_end = offsets[member.lineno - 1], offsets[member.end_lineno]
            if not raw[line_start:start].strip() and raw[end:line_end].strip() == b",":
                edits.append((line_start, line_end, b""))
            elif comma := re.match(rb"[ \t]*,", raw[end:]):
                edits.append((start, end + comma.end(), b""))
            elif comma := re.search(rb",[ \t]*$", raw[:start]):
                edits.append((comma.start(), end, b""))
            else:
                raise ValueError(f"cannot remove the SHARED pair safely in {DUPLICATES}")
            continue
        if pair & drops:
            raise ValueError(
                f"dropping a SHARED plate requires removing its exact pair: {sorted(pair)}"
            )
        after = frozenset(moves.get(key, key) for key in pair)
        if len(after) != 2 or after in resulting:
            raise ValueError(f"renumbering collides with another SHARED reference: {sorted(after)}")
        resulting.add(after)
        if pair != after:
            values = ", ".join(json.dumps(value) for value in sorted(after))
            edits.append((start, end, f"frozenset({{{values}}})".encode()))
    for start, end, replacement in sorted(edits, reverse=True):
        raw = raw[:start] + replacement + raw[end:]
    ast.parse(raw)
    return raw


def _check_checkout(root: Path, record: dict) -> dict:
    if upstream.run(["git", "rev-parse", "HEAD"], root) != record["upstream_revision"]:
        raise ValueError("upstream HEAD changed during shared plate preparation or apply")
    if upstream.run(["git", "diff", "--cached", "--name-only"], root):
        raise ValueError("the upstream index has staged changes")
    planned = record["changes"]
    baseline = {
        path: digest for path, digest in record["changed_before"].items() if path not in planned
    }
    temps = {item["temporary"] for item in planned.values() if item["temporary"] is not None}
    seen = set(upstream.changed_paths(root)) - planned.keys() - temps
    if seen != baseline.keys():
        raise ValueError(
            f"unrelated checkout changes during shared plate apply: {sorted(seen ^ baseline.keys())}"
        )
    for path, digest in baseline.items():
        if upstream.file_hash(_checkout_file(root, path)) != digest:
            raise ValueError(f"previously journaled file changed during shared plate apply: {path}")
    observed = {}
    for path, item in planned.items():
        if item["temporary"] is not None:
            upstream.file_hash(_checkout_file(root, item["temporary"]))
        observed[path] = upstream.file_hash(_checkout_file(root, path))
        if observed[path] not in (item["before"], item["after"]):
            raise ValueError(
                f"{path} is neither the shared plate journal preimage nor its postimage"
            )
    return observed


def _object_edit(before: dict, after: dict) -> dict:
    return {
        key: after.get(key)
        for key in before.keys() | after.keys()
        if before.get(key) != after.get(key)
    }


def _stage_image(
    root: Path, workspace: Path, folder: Path, action: dict
) -> tuple[bytes, list, dict]:
    folder.mkdir()
    image = folder / "final.png"
    shutil.copyfile(workspace / action["image"], image)
    if upstream.file_hash(image) != action["image_sha256"]:
        raise ValueError(f"the reviewed cut image changed: {action['target']}")
    command = revisions.prepare(root, workspace, folder)
    plate = folder / "shipped.webp"
    with Image.open(plate) as shipped:
        shipped.load()
        size = list(shipped.size)
    return plate.read_bytes(), size, command


def prepare(
    root: Path, workspace: Path, actions: list[dict], remove_shared: list[list[str]], baseline: dict
) -> dict:
    """Stage verified preimages and postimages without writing to the checkout."""
    record = {
        "upstream_revision": upstream.run(["git", "rev-parse", "HEAD"], root),
        "changed_before": baseline,
        "changes": {},
        "actions": [],
        "entries": {},
    }
    _check_checkout(root, record)
    tracked = set(
        upstream.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD", "--", f"{STYLE}/birds"], root
        ).splitlines()
    )
    manifest_bytes = _read(_checkout_file(root, MANIFEST))
    geometry_bytes = _read(_checkout_file(root, GEOMETRY))
    manifest_before = _json(manifest_bytes, MANIFEST)
    geometry_before = _json(geometry_bytes, GEOMETRY)
    manifest, geometry = manifest_before.copy(), geometry_before.copy()
    originals = {MANIFEST: manifest_bytes, GEOMETRY: geometry_bytes}
    content = {}
    drops = set()
    moves = {}
    targets = set()
    keys = set()
    stage = workspace / "work/shared-plates"
    stage.mkdir(parents=True, exist_ok=True)
    if stage.resolve() != stage:
        raise ValueError("shared plate staging must stay inside the workspace")
    folder = Path(tempfile.mkdtemp(prefix="write-", dir=stage))
    for index, action in enumerate(actions):
        kind, key, target = action["action"], action["key"], action["target"]
        if key in keys:
            raise ValueError(f"only one shared plate action per species: {key}")
        keys.add(key)
        targets.add(target)
        path = f"{STYLE}/{target}"
        perch = target.startswith("perches/")
        variants = [] if perch else _variants(root, key)
        if perch:
            # A perch is named for its plant, not numbered: it is new or it is refused.
            if kind != "add" or target != f"perches/{key}.webp":
                raise ValueError(f"a perch is only added, as perches/{key}.webp: {target}")
            if "region" not in action["manifest_entry"]:
                raise ValueError(f"a perch's manifest entry needs its region: {target}")
            if _read(_checkout_file(root, path)) is not None or target in manifest:
                raise ValueError(f"{target} already exists upstream")
            originals[path] = None
        elif kind == "add":
            if target != _variant(key, len(variants) + 1, ".webp"):
                raise ValueError(f"add files the next free variant of {key}, not {target}")
            if target in manifest or target in geometry:
                raise ValueError(f"metadata already names new target {target}")
            originals[path] = None
        elif kind in ("drop", "replace"):
            if target not in variants:
                raise ValueError(f"{kind} requires an existing exact variant of {key}: {target}")
        else:
            raise ValueError(f"unknown shared plate action: {kind}")

        outcome = {"action": kind, "key": key, "target": target}
        if kind == "drop":
            drops.add(target)
            renumber = {}
            for old in variants[variants.index(target) :]:
                original = f"{STYLE}/{old}"
                if original not in tracked or original in baseline or old not in manifest:
                    raise ValueError(
                        f"drop requires unchanged shipped artwork and attribution: {old}"
                    )
                originals[original] = _read(_checkout_file(root, original))
                content[original] = None
            manifest.pop(target)
            geometry.pop(target, None)
            remaining = [name for name in variants if name != target]
            for number, old in enumerate(remaining, 1):
                new = _variant(key, number, Path(old).suffix)
                if old == new:
                    continue
                renumber[old] = new
                old_path, new_path = f"{STYLE}/{old}", f"{STYLE}/{new}"
                if new_path not in originals:
                    originals[new_path] = _read(_checkout_file(root, new_path))
                    if originals[new_path] is not None or new in manifest or new in geometry:
                        raise ValueError(f"renumbering would overwrite {new}")
                content[new_path] = originals[old_path]
                manifest[new] = manifest.pop(old)
                if old in geometry:
                    geometry[new] = geometry.pop(old)
            moves.update(renumber)
            outcome["renumber"] = renumber
        else:
            if kind == "replace":
                if (
                    not target.endswith(".webp")
                    or path not in tracked
                    or path in baseline
                    or target not in manifest
                ):
                    raise ValueError(
                        f"replace requires unchanged shipped WebP artwork and attribution: {target}"
                    )
                originals[path] = _read(_checkout_file(root, path))
                geometry.pop(target, None)
            encoded, size, command = _stage_image(root, workspace, folder / str(index), action)
            content[path] = encoded
            manifest[target] = action["manifest_entry"]
            outcome.update(
                plate=path,
                size=size,
                manifest=MANIFEST,
                manifest_key=target,
                manifest_entry=manifest[target],
                plate_sha256=_hash(encoded),
                commands=[command],
            )
        record["actions"].append(outcome)

    for name, before, after, indent in (
        (MANIFEST, manifest_before, manifest, 2),
        (GEOMETRY, geometry_before, geometry, 1),
    ):
        if before != after:
            record["entries"][name] = _object_edit(before, after)
            content[name] = json.dumps(after, indent=indent, sort_keys=True).encode() + b"\n"
    if drops or remove_shared:
        originals[DUPLICATES] = _read(_checkout_file(root, DUPLICATES))
        if originals[DUPLICATES] is None:
            raise ValueError(f"missing {DUPLICATES}")
        content[DUPLICATES] = _shared_edits(
            originals[DUPLICATES], remove_shared, drops, moves, targets
        )

    for index, (name, after) in enumerate(content.items()):
        before = originals[name]
        if before == after:
            continue
        item = {"before": _hash(before), "after": _hash(after)}
        for label, data in (("preimage", before), ("postimage", after)):
            if data is None:
                item[label] = None
                continue
            staged = folder / f"{index}.{label}"
            staged.write_bytes(data)
            staged.chmod(0o444)
            item[label] = staged.relative_to(workspace).as_posix()
        item["temporary"] = (
            Path(name).with_name(f".fugart-{folder.name}-{index}").as_posix()
            if after is not None
            else None
        )
        if (
            item["temporary"]
            and upstream.file_hash(_checkout_file(root, item["temporary"])) is not None
        ):
            raise ValueError(f"shared plate temporary path already exists: {item['temporary']}")
        record["changes"][name] = item
    now = _check_checkout(root, record)
    if any(digest != record["changes"][path]["before"] for path, digest in now.items()):
        raise ValueError("checkout changed while staging the shared plate batch")
    return record


def _write(root: Path, path: str, temporary: str, data: bytes) -> None:
    """Publish a complete file from an adjacent, journaled temporary path."""
    destination, temp = (_checkout_file(root, name) for name in (path, temporary))
    if upstream.file_hash(temp) is not None:
        temp.unlink()
    with temp.open("xb") as file:
        file.write(data)
    temp.chmod(0o644)
    os.replace(temp, destination)


def verify(root: Path, workspace: Path, record: dict, *, resume: bool) -> tuple[dict, dict]:
    """Check checkout and staged bytes before journaling or resuming an apply."""
    present = _check_checkout(root, record)
    staged = {}
    for path, item in record["changes"].items():
        if not resume:
            if present[path] != item["before"]:
                raise ValueError(f"{path} changed since shared plate preparation")
            if (
                item["temporary"] is not None
                and upstream.file_hash(_checkout_file(root, item["temporary"])) is not None
            ):
                raise ValueError(f"shared plate temporary path already exists: {item['temporary']}")
        if (
            item["preimage"] is not None
            and _hash(_read(_checkout_file(workspace, item["preimage"]))) != item["before"]
        ):
            raise ValueError(f"shared plate staged preimage changed: {path}")
        if item["postimage"] is not None:
            data = _read(_checkout_file(workspace, item["postimage"]))
            if _hash(data) != item["after"]:
                raise ValueError(f"shared plate staged postimage changed: {path}")
            staged[path] = data
    return present, staged


def apply(root: Path, workspace: Path, record: dict) -> None:
    """Finish a committed shared-apply journal, refusing any conflicting file."""
    present, staged = verify(root, workspace, record, resume=True)
    for path, item in record["changes"].items():
        current = upstream.file_hash(_checkout_file(root, path))
        if current != present[path]:
            raise ValueError(f"{path} changed while applying the shared plate journal")
        if current == item["after"]:
            if item["temporary"] is not None:
                _checkout_file(root, item["temporary"]).unlink(missing_ok=True)
        elif item["after"] is None:
            _checkout_file(root, path).unlink()
        else:
            _write(root, path, item["temporary"], staged[path])
    observed = _check_checkout(root, record)
    if any(digest != record["changes"][path]["after"] for path, digest in observed.items()):
        raise ValueError("the shared plate checkout changes could not be verified")
