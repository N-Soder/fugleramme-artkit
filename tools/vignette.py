"""Retone-don't-cut vignette cutter: vignette.py <candidate dir> [--cache]  (see CUTTING.md)

Reads <dir>/crop.png (plate.py's crop of the approved scan) and <dir>/params.json, writes
<dir>/cut.png in plate.py's format (RGBA, crop coordinates, halo-toned soft edge) plus
check.jpg and debug images. finish.py then makes final.png as usual.

`--cache` is for trying `tailoff` values quickly: it keeps the background field (step 1) in
<dir>/.vignette-bg-cache.npz and reuses it while the crop, this script and every parameter
the field depends on are unchanged. cut-stats.json then says `"cached_bg": true`, and
`fugart replace` refuses that candidate: the cut that is filed comes from a run without
`--cache`, which also removes the cache file.

Why not plate.py's paper flood: it decides paper by one brightness threshold, so pale
leaves, blossom and white tail tips are "paper" and get eaten, and a painted sky cannot be
dropped at all without a hand trace. Here nothing drawn is cut:

1. The page (or a painted sky, inside `zone`) is estimated as a smooth field from the
   pixels that look like it, interpolated under the ink, and divided out, so it lands on
   the halo tone wherever it is. That is a per-pixel white balance, not a mask.
2. What still differs from the halo tone is the drawing. Faint residue (paper grain,
   show-through text) fades out through a soft matte; anything enclosed by ink is left raw.
3. The outline is that drawing plus a margin, then plate.py's own halo.

params: seeds (crop px, one per detached part), balance (paper RGB, used outside zone),
zone (polygons where the background is flattened; default everywhere), protect (polygons
never sampled as background and never matted: pale washes that are subject; their
corners are rounded `round` times), drop
(polygons removed outright: caption, signatures), fade ([polygon, px] as in plate.py),
tailoff (a stroke clipped by the scan's trimmed page edge, thinned out along its own
brush texture: see `tailoff` below),
sky (painted sky retoned on purpose: ignored here, read by qa.py),
enclosed pockets always kept and page-toned (PR #322),
t0/t1 (matte thresholds), reach (px from ink within which faint tone joined to it is
kept), tol (final background tolerance), sigma, margin, close.
"""

import hashlib
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

PAPER = np.array([0xF0, 0xEC, 0xE5], dtype=np.float32)
HALO_SHIPPED = 17
SCALE = 8  # the background field is smooth, so it is solved at 1/8 size


def region(polygons, size):
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for polygon in polygons:
        draw.polygon([tuple(p) for p in polygon], fill=255)
    return np.asarray(mask) > 0


def rounded(polygon, times):
    """Chaikin corner cutting: a hand polygon's facets would show in the halo's outline."""
    for _ in range(times):
        pairs = zip(polygon, polygon[1:] + polygon[:1], strict=True)
        polygon = [
            [a[0] * (1 - t) + b[0] * t, a[1] * (1 - t) + b[1] * t]
            for a, b in pairs
            for t in (0.25, 0.75)
        ]
    return polygon


def as_mask(mask):
    return Image.fromarray((mask * 255).astype(np.uint8), "L")


def grow(mask, r):
    return np.asarray(as_mask(mask).filter(ImageFilter.MaxFilter(2 * r + 1))) > 0 if r else mask


def shrink(mask, r):
    return np.asarray(as_mask(mask).filter(ImageFilter.MinFilter(2 * r + 1))) > 0 if r else mask


def soften(mask, sigma):
    return np.asarray(as_mask(mask).filter(ImageFilter.GaussianBlur(sigma)), np.float32) / 255


def flood(mask, seed):
    if not mask[seed[1], seed[0]]:
        print(f"  ! seed {list(seed)} is not inside the mask, skipped")
        return np.zeros_like(mask)
    image = as_mask(mask).copy()
    ImageDraw.floodfill(image, tuple(seed), 128)
    return np.asarray(image) == 128


def reduce(a):
    h, w = a.shape[:2]
    H, W = -(-h // SCALE), -(-w // SCALE)
    pad = [(0, H * SCALE - h), (0, W * SCALE - w)] + [(0, 0)] * (a.ndim - 2)
    a = np.pad(a, pad, mode="edge")
    return a.reshape(H, SCALE, W, SCALE, *a.shape[2:]).mean(axis=(1, 3))


def gblur(a, sigma):
    r = max(1, int(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    for axis in (0, 1):
        pad = [(r, r) if i == axis else (0, 0) for i in range(a.ndim)]
        p = np.pad(a, pad, mode="reflect" if a.shape[axis] > r else "edge")
        out = np.zeros_like(a)
        for i, weight in enumerate(k):
            out += weight * np.take(p, range(i, i + a.shape[axis]), axis=axis)
        a = out
    return a


def field(px, mask, sigma):
    """Normalized convolution: the mean of masked pixels, wider where few are near."""
    values, weight = reduce(px * mask[..., None]), reduce(mask.astype(np.float32))
    out, have = None, None
    for s in (sigma, sigma * 2, sigma * 4, sigma * 10):
        w = gblur(weight, s / SCALE)
        est = gblur(values, s / SCALE) / np.maximum(w, 1e-6)[..., None]
        ok = np.clip((w - 0.02) / 0.08, 0, 1)[..., None]
        if out is None:
            out, have = est * ok, ok
        else:
            out, have = out + est * ok * (1 - have), have + ok * (1 - have)
    out = out / np.maximum(have, 1e-6)
    h, w_ = px.shape[:2]
    full = [
        np.asarray(
            Image.fromarray(out[..., c].astype(np.float32), "F").resize(
                (w_, h), Image.Resampling.BICUBIC
            )
        )
        for c in range(3)
    ]
    return np.stack(full, axis=-1)


def run(entry):
    """A tailoff's geometry: unit vectors along and across the stroke, run length, corridor.

    `start` is on the stroke's axis where thinning begins, `end` where the stroke meets the
    clip; `width` is the stroke's width across. The corridor is 1.5 times that wide and runs
    from `start` to `past` px (default the run's length) beyond `end`.
    """
    (sx, sy), (ex, ey) = entry["start"], entry["end"]
    length = float(np.hypot(ex - sx, ey - sy))
    u = np.array([ex - sx, ey - sy]) / length
    v = np.array([-u[1], u[0]])
    side = 0.75 * entry["width"]
    far = length + entry.get("past", length)
    s = np.array([sx, sy], float)
    corners = [s + v * side, s + u * far + v * side, s + u * far - v * side, s - v * side]
    return u, v, length, [[float(x), float(y)] for x, y in corners]


def tailoff(entry, D, k=0):
    """Pixels to remove so a clipped stroke thins out along its own brush texture.

    Along the run a pixel stays only while its darkness against the page (D, scaled to the
    stroke's own ink at the start of the run) beats a threshold rising from 0 at `start` to
    1 at the end of its strand, so the lighter grain goes first and the end breaks up the
    way a dry brush does.
    The stroke is split across into strands `strand` px wide, each with its own length,
    shorter toward the sides, so the end breaks into streaks that stop at different points
    instead of a geometric point or a blunt front. Past a strand's length everything goes.
    The jitter is a fixed hash of the strand and entry number, so a recut is identical.
    Nothing outside the corridor changes. Removed pixels are treated as `drop`.
    """
    h, w = D.shape
    u, v, length, corners = run(entry)
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    x0, y0 = max(0, int(min(xs)) - 2), max(0, int(min(ys)) - 2)
    x1, y1 = min(w, int(max(xs)) + 3), min(h, int(max(ys)) + 3)
    removed = np.zeros((h, w), bool)
    if x0 >= x1 or y0 >= y1:
        return removed
    inside = region([corners], (w, h))[y0:y1, x0:x1]
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    dx, dy = xx - entry["start"][0], yy - entry["start"][1]
    t = dx * u[0] + dy * u[1]  # px along the stroke from start
    a = dx * v[0] + dy * v[1]  # signed px across it
    half = entry["width"] / 2
    dark = D[y0:y1, x0:x1]  # unblurred: the scan's own grain is the brush texture
    head = inside & (t >= 0) & (t < 0.2 * length) & (np.abs(a) < 0.8 * half)
    ink = float(np.percentile(dark[head], 97)) if head.any() else float(dark.max())
    d = np.clip(dark / max(ink, 1.0), 0, 1)
    step = entry.get("strand", 3)
    centres = np.arange(-1.5 * half, 1.5 * half + step, step)
    i = np.arange(len(centres))
    jitter = np.modf(np.abs(np.sin((i + 1) * 12.9898 + k * 78.233) * 43758.5453))[0]
    reach = np.convolve(0.35 + 0.65 * jitter, [0.25, 0.5, 0.25], mode="same")
    reach *= np.clip(1 - 0.7 * (centres / half) ** 2, 0.15, 1)
    tt = np.clip(t, 0, None) / (np.interp(a, centres, reach) * length)
    keep = (tt < 1) & (d > tt)
    removed[y0:y1, x0:x1] = inside & (t > 0) & ~keep
    return removed


# Everything the background field is made from besides the crop and this script. `drop`
# belongs here: dropped pixels are not sampled, so the field beside them changes with it.
FIELD_PARAMS = ("zone", "protect", "round", "drop", "balance", "sigma", "tol")
CACHE = ".vignette-bg-cache.npz"


def field_key(crop_path, p):
    inputs = {k: p.get(k) for k in FIELD_PARAMS} | {"numpy": np.__version__}
    digest = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode())
    for path in (crop_path, Path(__file__)):
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main(folder, *, use_cache=False):
    p = json.loads((folder / "params.json").read_text())
    crop_path = folder / "crop.png"
    px = np.asarray(Image.open(crop_path).convert("RGB"), np.float32)
    h, w = px.shape[:2]
    size = (w, h)
    zone = region(p["zone"], size) if "zone" in p else np.ones((h, w), bool)
    protect = region([rounded(poly, p.get("round", 3)) for poly in p.get("protect", [])], size)
    dropped = region(p.get("drop", []), size)
    balance = np.array(p["balance"], np.float32)

    # 1. the background field, by sigma-clipping toward what the page looks like locally
    cache_path = folder / CACHE
    cached_bg = False
    flat = None
    background = None
    if not use_cache:
        cache_path.unlink(missing_ok=True)  # a full run leaves no cache beside the cut
    elif cache_path.is_file():
        try:
            with np.load(cache_path, allow_pickle=False) as cached:
                if str(cached["key"]) == field_key(crop_path, p):
                    kept_flat, kept_background = cached["flat"], cached["background"]
                    if kept_flat.shape == px.shape and kept_background.shape == (h, w):
                        flat, background, cached_bg = kept_flat, kept_background, True
                        print("using the cached background field; run without --cache to file")
        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
            flat = None  # unreadable or cut short: made again below
    if flat is None:
        sample = zone & ~protect & ~dropped
        B = np.broadcast_to(np.median(px[sample], axis=0), px.shape)
        sigma = p.get("sigma", 40)
        steps = (45, 5 * sigma), (28, 2.5 * sigma), (18, 1.5 * sigma), (p.get("tol", 12), sigma)
        for tol, s in steps:
            near = np.abs(px - B).max(axis=2) < tol
            B = field(px, near & sample, s)
        background = near & sample
        gain = np.broadcast_to(PAPER / balance, px.shape).copy()
        local = np.clip(PAPER / np.maximum(B, 1), 0.7, 1.6)
        blend = soften(zone, 2)[..., None]
        gain = gain * (1 - blend) + local * blend
        flat = np.clip(px * gain, 0, 255)
        if use_cache:
            key = np.array(field_key(crop_path, p))
            np.savez(cache_path, key=key, flat=flat, background=background)

    # 2. the drawing: whatever is not page tone now
    D = np.abs(flat - PAPER).max(axis=2)
    # A stroke clipped by the scan's trimmed page edge thins out along its own texture; the
    # removed pixels are declared like `drop` (never painted toward page tone, rule 13).
    tail = np.zeros((h, w), bool)
    for k, entry in enumerate(p.get("tailoff", [])):
        tail |= tailoff(entry, D, k)
    dropped = dropped | tail
    noise = float(np.percentile(D[background], 95))
    t0 = p.get("t0", noise + 1)
    t1 = p.get("t1", t0 + 10)
    print(f"background {background.mean():.0%} of crop, residue p95 {noise:.1f}", end="")
    print(f", matte {t0:.1f}-{t1:.1f}")
    ink = (D > t1) & ~dropped
    # a speck of foxing is not drawing: ink has to be dense over a few px to count
    ink &= soften(ink, p.get("speck", 2.5)) > 0.45
    # Enclosed by ink and not page-coloured (a white belly, a pale cheek) is left raw. Enclosed
    # page between leaves still goes through the matte, or show-through text prints there.
    sealed = grow(ink | protect, p.get("seal", 2))
    outside = flood(np.pad(~sealed, 1, constant_values=True), (0, 0))[1:-1, 1:-1]
    solid = (~outside | ink | protect) & ~dropped
    raw = ((~outside & ~background) | ink | protect) & ~dropped
    # Faint tone joined to the drawing is drawing: a white throat's edge, the pale rim of a
    # blossom, a dry-brush stroke running past a twig's end. Only weak tone with no path to
    # ink (foxing, show-through) still fades (maintainer, PR #348).
    weak = (soften((D > t0) & ~dropped, 1) > 0.5) & grow(ink, p.get("reach", 48))
    attached = np.zeros((h, w), bool)
    for seed in p["seeds"]:
        attached |= flood(weak | ink, seed)
    attached &= weak & ~ink
    raw |= attached
    solid |= attached
    matte = np.clip((D - t0) / (t1 - t0), 0, 1)
    matte = np.maximum(matte, soften(shrink(raw, 1), 1.5))
    matte[dropped] = 0

    # 3. the outline: the drawing reachable from the seeds, with a margin
    close = p.get("close", 12)
    joined = shrink(grow(solid, close), close) | solid
    subject = np.zeros((h, w), bool)
    for seed in p["seeds"]:
        subject |= flood(joined, seed)
    lost = int((solid & ~subject).sum())
    kept = solid & subject
    print(f"drawing {int(kept.sum())} px of {w * h}; {lost} px not connected to a seed")
    envelope = grow(kept, p.get("margin", 4))
    envelope |= shrink(grow(envelope, close), close)  # no notches between neighbouring leaves
    envelope = (
        soften(envelope, p.get("smooth", 5)) > 0.45
    )  # a calm outline; the halo hides the rest
    # Every pocket the outline encloses is kept and page-toned, never cut open: the maintainer
    # page-toned an open pocket himself on PR #322 ("so the twig is whole"), and upstream's
    # plate.py keeps enclosed paper too. The page there is already retoned to the halo tone.
    # Filled at full size, so a pocket's edge is the drawing's own, never a staircase.

    def filled(mask):
        return ~flood(np.pad(~mask, 1, constant_values=True), (0, 0))[1:-1, 1:-1]

    envelope = filled(envelope)

    rows, cols = np.flatnonzero(envelope.any(1)), np.flatnonzero(envelope.any(0))
    longest = max(rows[-1] - rows[0], cols[-1] - cols[0])
    halo_px = float(HALO_SHIPPED * max(1.0, longest / 1200))
    soft = as_mask(envelope).filter(ImageFilter.GaussianBlur(1.5))
    for polygon, fpx in p.get("fade", []):
        faded = as_mask(envelope).filter(ImageFilter.MinFilter(2 * fpx + 1))
        faded = faded.filter(ImageFilter.GaussianBlur(fpx / 2))
        fzone = as_mask(region([polygon], size)).filter(ImageFilter.GaussianBlur(2 * fpx))
        soft = Image.composite(faded, soft, fzone)
    show = (np.asarray(soft, np.float32) / 255 * matte)[..., None]
    rgb = PAPER + show * (flat - PAPER)
    grown = np.asarray(as_mask(envelope).filter(ImageFilter.GaussianBlur(halo_px / 2))) > 6
    grown = filled(grown)  # the halo can close a pocket's mouth and leave the pocket
    alpha = as_mask(grown).filter(ImageFilter.GaussianBlur(0.8))

    result = Image.fromarray(rgb.round().astype(np.uint8), "RGB").convert("RGBA")
    result.putalpha(alpha)
    result.save(folder / "cut.png")
    alpha_arr = np.asarray(alpha)
    arows, acols = np.flatnonzero(alpha_arr.any(1)), np.flatnonzero(alpha_arr.any(0))
    trim_bbox = (
        [int(acols[0]), int(arows[0]), int(acols[-1] + 1), int(arows[-1] + 1)]
        if arows.size and acols.size
        else [0, 0, w, h]
    )
    check = Image.new("RGB", size, (70, 110, 160))
    check.paste(result, (0, 0), result)
    check.save(folder / "check.png")
    small = check.copy()
    small.thumbnail((1500, 1500))
    small.save(folder / "check.jpg", quality=90)
    # debug: the flattened scan, and what was judged drawing (white), dropped ink (red)
    Image.fromarray(flat.round().astype(np.uint8), "RGB").save(
        folder / "debug-flat.jpg", quality=88
    )
    debug = np.zeros((h, w, 3), np.uint8)
    debug[envelope] = (60, 60, 60)
    debug[kept] = (255, 255, 255)
    debug[solid & ~subject] = (255, 0, 0)
    debug[background & ~envelope] = (0, 60, 0)
    debug[tail & (D > t1)] = (255, 0, 255)
    Image.fromarray(debug).save(folder / "debug-mask.png")
    spec_base = Image.fromarray(px.round().astype(np.uint8), "RGB").convert("RGBA")
    spec_overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    spec_draw = ImageDraw.Draw(spec_overlay)
    for poly in p.get("drop", []):
        pts = [tuple(pt) for pt in poly]
        if len(pts) >= 3:
            spec_draw.polygon(pts, fill=(255, 0, 0, 55))
            spec_draw.line(pts + [pts[0]], fill=(255, 0, 0, 230), width=3)
    for poly in [rounded(poly, p.get("round", 3)) for poly in p.get("protect", [])]:
        pts = [tuple(pt) for pt in poly]
        if len(pts) >= 3:
            spec_draw.polygon(pts, fill=(0, 100, 255, 55))
            spec_draw.line(pts + [pts[0]], fill=(0, 100, 255, 230), width=3)
    for k, entry in enumerate(p.get("tailoff", [])):
        _, _, _, corners = run(entry)
        pts = [tuple(pt) for pt in corners]
        spec_draw.polygon(pts, fill=(0, 200, 0, 55))
        spec_draw.line(pts + [pts[0]], fill=(0, 200, 0, 230), width=3)
        spec_draw.line([tuple(entry["start"]), tuple(entry["end"])], fill=(0, 255, 0, 255), width=2)
        spec_draw.text(tuple(entry["start"]), f"t{k}", fill=(0, 180, 0, 255))
    Image.alpha_composite(spec_base, spec_overlay).convert("RGB").save(folder / "debug-spec.png")
    stats = {
        "background_fraction": float(background.mean()),
        "residue_p95": noise,
        "matte": [float(t0), float(t1)],
        "drawing_px": int(kept.sum()),
        "unconnected_px": lost,
        "halo_px": halo_px,
        "tailoff_px": int(tail.sum()),
        "crop_size": [w, h],
        "trim_bbox": trim_bbox,
        "cached_bg": cached_bg,
    }
    (folder / "cut-stats.json").write_text(json.dumps(stats, indent=2))


if __name__ == "__main__":
    if unknown := [arg for arg in sys.argv[2:] if arg != "--cache"]:
        sys.exit(f"vignette.py <candidate dir> [--cache]; unknown: {' '.join(unknown)}")
    main(Path(sys.argv[1]), use_cache="--cache" in sys.argv[2:])
