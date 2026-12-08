"""Pre-flight checks on a recut candidate: qa.py <candidate dir>

Each check is one way a PR #261 plate was sent back (see CUTTING.md). It judges the drawing
from crop.png on its own terms, not from the cutter's mask, so a cutter fault cannot hide
itself. Drawing is whatever differs from the local page tone, which follows smooth
browning toward a gutter (page_estimate):

- box: drawing touching the crop's edge, meaning the box clipped the printed image (rule 2).
- lost: drawing in the crop that the cut left transparent: eaten leaves, blossom, tail tips
  (rules 1 and 4). Strong ink and pale wash are reported apart, and `drop` polygons in
  params.json are intended removals, not losses. So is each `tailoff` corridor, where a
  stroke clipped by the scan's trimmed page edge was thinned out on purpose; each is
  disclosed. lost.jpg marks every blob.
- erased: drawing the cut kept opaque but painted over in page tone. vignette.py fades faint
  drawing toward the page colour rather than making it transparent, so `lost` cannot see it:
  a white chin by the bill, pale blossom, a dry twig end, a pale breast whitened by the
  retone (maintainer, PR #348). A faded spot with no path to ink is foxing, reported apart
  without failing. erased.jpg sets each spot's scan beside its cut and beside
  the final at the shipped size.
- sky: only when params.json declares `sky`, polygons over painted sky the cut retones to
  the page. Erased skips those pixels; no other check does. It fails, and erased then skips
  nothing, if a polygon is malformed, covers drawing (`sky_drawing`), overlaps `protect`, or
  lies wholly inside the kept outline. What erased skipped is counted here and drawn in
  erased.jpg.
- wash_fade: a painted ground edge faded using the scan's own texture. Erased skips pixels
  that the declaration changes, after checking that it leaves protected paint alone. Lost
  skips only what it cleared to page tone entirely (beyond `outer_depth` outside the
  contour); a cut left transparent inside the fading band is still a loss. Both are
  disclosed.
- protect: only when params.json has `protect`. vignette.py keeps those pixels raw, so no
  other check sees a polygon that itself made the outline. It fails where a polygon's edge
  sets the silhouette with no drawn edge near it: a shape cut out of open page or through a
  wash that has no edge (rules 16 and 24). A shorter bare stretch is only reported (`look`).
- colour: mean saturation of the final against the scan (rule 5).
- pockets: transparent holes inside the outline of final.png. An enclosed pocket is page-toned,
  never cut open (maintainer, PR #322; upstream plate.py keeps enclosed paper too).
- floating: more than one opaque piece in final.png, a leaf or twig left as its own island
  (maintainer, PR #124: "no floating leaves, twigs or perches").
- fringe: dark pixels under the soft edge of final.png, as upstream's ringscan (must be 0).
  Small spots well clear of the outline are foxing, reported as `specks` without failing; a
  loss touching the outline (a clipped tail tip, an eaten leaf edge) always fails.
- unconnected: drawing vignette.py did not reach from a seed (rule 6). A warning only: the
  lost check judges what those pixels were.
- spec: params.json polygons that work against each other. A warning only, printed as
  `warn`: a `protect` polygon that a `tailoff` corridor crosses (the tailoff wins there),
  two `tailoff` corridors that overlap, and a `drop` polygon whose edge runs through ink
  (a straight cut, rule 10). The other checks judge what the cut did with them.

Writes qa.json, lost.jpg, erased.jpg, outline.jpg (the whole plate as scan, cut and shipped on
blue, bare protect edges in red), edge-crops.png (scan beside cut at full size round every
`tailoff` corridor and `drop` polygon) and disclosure.md (the retouching a PR must name,
rule 8). Exits 1 if any check fails. The checks back up a full-size look; they never replace
one.
"""

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

LIMITS = {
    "box_run_px": 12,  # drawing along one edge for longer than this means a clipped box
    "lost_strong_px": 40,  # a lost blob of ink bigger than this fails
    "lost_pale_px": 400,  # pale wash is noisier; a blob this big is a lost leaf or blossom
    "erased_rise": 4,  # faint drawing: this far above the page's own noise
    "erased_keep": 0.5,  # the cut must keep at least this share of the drawing's contrast
    "erased_px": 100,  # an erased blob this big fails: a chin, a blossom, a twig end
    "erased_ink": 20,  # drawing an erased spot must touch to count; on its own it is foxing
    "sky_line": 6,  # a mark this many levels off a declared sky's own local tone is drawn
    "sky_drawn_px": 40,  # drawing inside all declared sky; over this fails (less is paper specks)
    "sky_open_px": 100,  # each declared sky must hold this much that the cut left transparent
    "protect_edge": 4,  # levels between fine and broad tone that make a drawn edge
    "protect_clear_px": 24,  # a protect edge this far from any drawn edge is bare
    "protect_px": 3000,  # bare protect edge in one piece (the edge is about 4 px thick)
    "protect_total_px": 8000,  # bare protect edge in all
    "protect_look_px": 300,  # a piece this big is listed for a look, without failing
    "saturation_ratio": 1.08,
    "fringe_dark_px": 0,
    "pocket_px": 0,
    "speck_px": 1500,  # foxing: smaller than this and well clear of the drawing
    "speck_clear_px": 40,  # how far a spot must sit from the kept outline to count as foxing
}


def region(polygons, size):
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for polygon in polygons:
        draw.polygon([tuple(p) for p in polygon], fill=255)
    return np.asarray(mask) > 0


def tailoff_corridor(entry):
    """The corridor vignette.py's `tailoff` works in: 1.5 x `width` across, from `start` to
    `past` px (default the run's length) beyond `end`. Pixels in it are declared removals."""
    (sx, sy), (ex, ey) = entry["start"], entry["end"]
    length = float(np.hypot(ex - sx, ey - sy))
    u = np.array([ex - sx, ey - sy]) / length
    v = np.array([-u[1], u[0]]) * 0.75 * entry["width"]
    far = u * (length + entry.get("past", length))
    s = np.array([sx, sy], float)
    return [[float(x), float(y)] for x, y in (s + v, s + far + v, s + far - v, s - v)], length


def as_mask(mask):
    return Image.fromarray((mask * 255).astype(np.uint8), "L")


def gblur(a, sigma):
    r = max(1, int(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    for axis in (0, 1):
        pad = [(r, r) if i == axis else (0, 0) for i in range(a.ndim)]
        p = np.pad(a, pad, mode="edge")
        a = sum(
            weight * np.take(p, range(i, i + a.shape[axis]), axis=axis)
            for i, weight in enumerate(k)
        )
    return a


def reached(small, ref, seed_tol=14, step=3):
    """Page joined to the crop's edge through smooth change, at 1/8 size.

    Starts from pixels within `seed_tol` of the page tone and grows across neighbours that
    differ by under `step` levels (8 px apart). Browning toward a gutter changes by a level
    or two per step and is followed; an outline, a drawn edge or the rim of a wash is a
    step and stops it. Only what connects to the crop's edge counts, so nothing enclosed by
    the drawing is walked into (rule 15). A wash round the drawing that differs from the
    page beyond it stays drawing for the checks.
    """
    grown = np.abs(small - ref).max(axis=2) < seed_tol
    down = np.abs(small[1:] - small[:-1]).max(axis=2) < step
    across = np.abs(small[:, 1:] - small[:, :-1]).max(axis=2) < step
    while True:
        more = grown.copy()
        more[1:] |= grown[:-1] & down
        more[:-1] |= grown[1:] & down
        more[:, 1:] |= grown[:, :-1] & across
        more[:, :-1] |= grown[:, 1:] & across
        if (more == grown).all():
            break
        grown = more
    edge = as_mask(np.pad(grown, 1, constant_values=True)).copy()
    ImageDraw.floodfill(edge, (0, 0), 128)
    return (np.asarray(edge) == 128)[1:-1, 1:-1]


def page_estimate(px, page=None, skip=None):
    """The local page tone, from pixels that look like page only (normalized convolution).

    A plain blur or max filter is dragged dark beside a large dark bird and then reports the
    clean page next to it as lost wash. Paper is sampled, interpolated under the drawing,
    and re-sampled once against that estimate, so a darker gutter is still page.

    Page that browns steeply toward a gutter falls outside the first pass's tolerance of
    the page tone and would read as drawing along the crop's edge, so the first pass also
    samples page reached from the crop's edge through smooth change (`reached`): the
    estimate follows the browning, with the same tolerances.

    `page` fixes where to sample instead, such as where the scan had page. `skip` (the `drop`
    regions) is left out of the page tone and of the first pass: a dropped facing page is not
    this page and drags the estimate beside it. The second pass samples a dropped pixel only
    if it fits the estimate made without it, so a browned gutter inside a `drop` still counts.
    """
    h, w = px.shape[:2]
    small = np.asarray(Image.fromarray(px.astype(np.uint8), "RGB").reduce(8), np.float32)
    if page is not None:
        page = np.asarray(as_mask(page).reduce(8)) > 230
    luma = small.mean(axis=2)
    clear = np.ones(luma.shape, bool)
    if skip is not None:
        clear = np.asarray(as_mask(skip).reduce(8)) < 26
        if not clear.any():
            clear[:] = True
    bright = clear & (luma >= np.percentile(luma[clear], 70))
    ref = np.median(small[page if page is not None else bright], axis=0)
    est = np.broadcast_to(ref, small.shape)
    smooth = None if page is not None else reached(small, ref)
    for tol, sigma in ((30, 12), (14, 6)):
        if page is not None:
            near = page.astype(np.float32)
        else:
            near = np.abs(small - est).max(axis=2) < tol
            if smooth is not None:
                near = (near | smooth) & clear
                smooth = None  # first pass only; the second re-samples against the estimate
            near = near.astype(np.float32)
        weight = gblur(near, sigma)
        local = gblur(small * near[..., None], sigma) / np.maximum(weight, 1e-6)[..., None]
        trust = np.clip(weight / 0.1, 0, 1)[..., None]
        est = local * trust + est * (1 - trust)
    full = [
        np.asarray(
            Image.fromarray(est[..., c].astype(np.float32), "F").resize(
                (w, h), Image.Resampling.BICUBIC
            )
        )
        for c in range(3)
    ]
    return np.stack(full, axis=-1)


def dense(mask, sigma=2.0, share=0.45):
    """Paper grain and foxing are specks; drawing is dense over a few px."""
    return np.asarray(as_mask(mask).filter(ImageFilter.GaussianBlur(sigma))) > 255 * share


def blobs(mask, minimum):
    """Connected blobs at quarter size (PIL's flood is pure Python): [(px, bbox), ...]."""
    q = 4
    h, w = mask.shape
    small = np.pad(mask, [(0, -h % q), (0, -w % q)]).reshape(-(-h // q), q, -(-w // q), q)
    count = small.sum(axis=(1, 3))
    image = as_mask(count > 0).copy()
    found = []
    for y, x in zip(*np.nonzero(count), strict=True):
        if image.getpixel((int(x), int(y))) != 255:
            continue
        ImageDraw.floodfill(image, (int(x), int(y)), 100)
        part = np.asarray(image) == 100
        size = int(count[part].sum())
        if size >= minimum:
            ys, xs = np.nonzero(part)
            found.append(
                (
                    size,
                    [
                        int(xs.min()) * q,
                        int(ys.min()) * q,
                        int(xs.max() + 1) * q,
                        int(ys.max() + 1) * q,
                    ],
                )
            )
        image.paste(50, mask=as_mask(part))
    return sorted(found, reverse=True)


def polygon_area(points):
    xs, ys = np.array(points, float).T
    return abs(float((xs * np.roll(ys, -1) - ys * np.roll(xs, -1)).sum())) / 2


def sky_polygons(value, size):
    """params.json's `sky`, checked: ({number: polygon}, problems)."""
    if not isinstance(value, list):
        return {}, ["sky must be a list of polygons"]
    polygons, problems = {}, []
    for n, polygon in enumerate(value, 1):
        points = polygon if isinstance(polygon, list) else []
        if len(points) < 3 or not all(
            isinstance(p, list) and len(p) == 2 and all(type(v) in (int, float) for v in p)
            for p in points
        ):
            problems.append(f"polygon {n} must be three or more [x, y] points")
        elif not all(0 <= v <= m for p in points for v, m in zip(p, size, strict=True)):
            problems.append(f"polygon {n} has a point outside the {size[0]}x{size[1]} crop")
        elif not region([points], size).any() or polygon_area(points) < 1:
            problems.append(f"polygon {n} has no area")
        else:
            polygons[n] = points
    return polygons, problems


def sky_drawing(crop, sky):
    """Marks inside one declared sky: pixels off its own local tone by `sky_line` levels.

    Sky is a smooth wash; a drawn line, a bristle or a faint outline steps away from the tone
    beside it however pale it is. Only pixels inside the polygon set that tone, so dark
    drawing just outside is not smeared in and nearby sky is not flagged.
    """
    ys, xs = np.nonzero(sky)
    part = (slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))
    inside = sky[part].astype(np.float32)

    def tone(sigma):
        weight = np.maximum(gblur(inside, sigma), 1e-3)[..., None]
        return gblur(crop[part] * inside[..., None], sigma) / weight

    drawn = np.zeros(sky.shape, bool)
    drawn[part] = sky[part] & (np.abs(tone(8) - tone(1)).max(axis=2) > LIMITS["sky_line"])
    return drawn


def within(mask, px):
    """Pixels within `px` of the mask, worked at half size."""
    small = as_mask(mask).reduce(2).point(lambda v: 255 if v else 0)
    small = small.filter(ImageFilter.MaxFilter(2 * (px // 2) + 1))
    return np.asarray(small.resize(mask.shape[::-1])) > 0


def bare_protect(crop, kept, dropped, protect, strong, halo):
    """The protect edge that sets the outline with no drawn edge near it.

    An edge sets the outline where open page starts within the halo's reach of it. A drawn
    edge, however pale, is a step between fine and broad tone; a wash that fades out has none.
    """
    edge = protect & within(~protect, 3)
    edge &= within(~kept & ~dropped, int(halo * 1.5 + 8))
    step = np.abs(gblur(crop, 16) - gblur(crop, 1.5)).max(axis=2) > LIMITS["protect_edge"]
    drawn = dense(step, sigma=1.5, share=0.4) | strong
    return edge & ~within(drawn, LIMITS["protect_clear_px"])


def outline_sheet(folder, crop, cut, bare, tall=1000):
    """The whole plate as scan, cut and final at shipped size, on a colour the halo shows on."""
    blue = (70, 110, 160)
    tiles = [Image.fromarray(crop.astype(np.uint8), "RGB")]
    layers = [Image.fromarray(cut, "RGBA")]
    if (folder / "final.png").exists():
        final = Image.open(folder / "final.png").convert("RGBA")
        final.thumbnail((SHIPPED_PX, SHIPPED_PX))
        layers.append(final)
    for layer in layers:
        tile = Image.new("RGB", layer.size, blue)
        tile.paste(layer, (0, 0), layer)
        tiles.append(tile)
    if bare.any():
        for tile in tiles[:2]:
            tile.paste((230, 0, 0), mask=as_mask(within(bare, 4)))
    tiles = [t.resize((max(1, round(t.width * tall / t.height)), tall)) for t in tiles]
    sheet = Image.new("RGB", (sum(t.width + 10 for t in tiles), tall), "white")
    x = 0
    for tile in tiles:
        sheet.paste(tile, (x, 0))
        x += tile.width + 10
    sheet.save(folder / "outline.jpg", quality=88)


def longest_run(values):
    best = run = 0
    for v in values:
        run = run + 1 if v else 0
        best = max(best, run)
    return best


SHIPPED_PX = 1200  # the long side of the image the app shows, and the maintainer reviews


def erased_sheet(folder, crop, cut, boxes, sky=(), excused=(), fades=(), pad=60, tile=360):
    """Each erased spot: the scan and the cut on blue at full size, then the final as shipped.

    The third column is final.png shrunk to SHIPPED_PX on the page tone and blown back up, so
    a fade shows as the maintainer sees it (CUTTING.md rule 18).

    Declared sky is outlined in green on the scan and the cut, with a row for each area and
    one for each spot in it (`excused`) that fails without the declaration.
    """
    scan = Image.fromarray(crop.astype(np.uint8), "RGB")
    cut_image = Image.fromarray(cut, "RGBA")
    shipped = None
    final_path = folder / "final.png"
    box = cut_image.getchannel("A").getbbox()
    if final_path.exists() and box:
        final = Image.open(final_path).convert("RGBA")
        scale = SHIPPED_PX / max(final.size)
        small = final.resize(
            (round(final.width * scale), round(final.height * scale)), Image.Resampling.LANCZOS
        )
        shipped = Image.new("RGB", small.size, (0xF0, 0xEC, 0xE5))
        shipped.paste(small, (0, 0), small)
        to_shipped = small.width / (box[2] - box[0])
    for polygon in sky:
        loop = [tuple(p) for p in polygon] + [tuple(polygon[0])]
        ImageDraw.Draw(scan).line(loop, fill=(0, 150, 60), width=1)
        ImageDraw.Draw(cut_image).line(loop, fill=(0, 150, 60, 255), width=1)
    listed = [(str(n), box) for n, box in enumerate(boxes, 1)]
    listed += [(f"in declared sky {n}", box) for n, box in enumerate(excused, 1)]
    listed += [(f"in declared wash fade {n}", box) for n, box in enumerate(fades, 1)]
    for n, polygon in enumerate(sky, 1):
        xs, ys = zip(*polygon, strict=True)
        area = [int(min(xs)), int(min(ys)), int(max(xs)) + 1, int(max(ys)) + 1]
        listed.append((f"declared sky {n}", area))
    rows = []
    for n, (x0, y0, x1, y1) in listed:
        area = (max(0, x0 - pad), max(0, y0 - pad), x1 + pad, y1 + pad)
        tiles = [scan.crop(area)]
        piece = cut_image.crop(area)
        tiles.append(Image.new("RGB", piece.size, (70, 110, 160)))
        tiles[1].paste(piece, (0, 0), piece)
        if shipped is not None:
            spot = [
                round((v - o) * to_shipped)
                for v, o in zip(area, (box[0], box[1], box[0], box[1]), strict=True)
            ]
            tiles.append(shipped.crop(spot).resize(piece.size, Image.Resampling.NEAREST))
        for image in tiles:
            image.thumbnail((tile, tile))
        width = tiles[0].width
        row = Image.new("RGB", (max(len(tiles) * (width + 10), 300), tiles[0].height + 20), "white")
        for i, image in enumerate(tiles):
            row.paste(image, (i * (width + 10), 20))
        label = "scan | cut | shipped" if shipped is not None else "scan | cut"
        ImageDraw.Draw(row).text((4, 4), f"{n}  {label}  {area}", fill=(200, 0, 0))
        rows.append(row)
    if not rows:
        rows.append(Image.new("RGB", (2 * tile + 10, 40), "white"))
        ImageDraw.Draw(rows[0]).text((4, 12), "nothing erased", fill=(0, 120, 0))
    sheet = Image.new("RGB", (max(r.width for r in rows), sum(r.height for r in rows)), "white")
    y = 0
    for row in rows:
        sheet.paste(row, (0, y))
        y += row.height
    sheet.save(folder / "erased.jpg", quality=88)


def edge_crops_sheet(folder, crop, cut, params, tails, pad=48):
    """1:1 pixel-resolution scan | cut montage around every tailoff corridor and drop polygon."""
    h, w = crop.shape[:2]
    scan = Image.fromarray(crop.astype(np.uint8), "RGB")
    cut_image = Image.fromarray(cut, "RGBA")
    regions = [
        (f"tailoff #{i} ({entry.get('what', 'Stroke end')})", corners)
        for i, (entry, (corners, _)) in enumerate(
            zip(params.get("tailoff", []), tails, strict=True)
        )
    ]
    regions += [(f"drop #{i}", poly) for i, poly in enumerate(params.get("drop", []))]
    rows = []
    for label, poly in regions:
        if not poly:
            continue
        xs, ys = [p[0] for p in poly], [p[1] for p in poly]
        x0, y0 = max(0, int(min(xs)) - pad), max(0, int(min(ys)) - pad)
        x1, y1 = min(w, int(max(xs)) + pad), min(h, int(max(ys)) + pad)
        if x1 <= x0 or y1 <= y0:
            continue
        area = (x0, y0, x1, y1)
        scan_tile = scan.crop(area)
        piece = cut_image.crop(area)
        cut_tile = Image.new("RGB", piece.size, (70, 110, 160))
        cut_tile.paste(piece, (0, 0), piece)
        row = Image.new("RGB", (max(2 * scan_tile.width + 10, 360), scan_tile.height + 22), "white")
        row.paste(scan_tile, (0, 22))
        row.paste(cut_tile, (scan_tile.width + 10, 22))
        ImageDraw.Draw(row).text((4, 4), f"{label}  scan | cut  {area}", fill=(20, 20, 20))
        rows.append(row)
    if not rows:
        rows.append(Image.new("RGB", (360, 40), "white"))
        ImageDraw.Draw(rows[0]).text((4, 12), "no tailoff or drop regions", fill=(0, 120, 0))
    sheet = Image.new("RGB", (max(r.width for r in rows), sum(r.height for r in rows)), "white")
    y = 0
    for row in rows:
        sheet.paste(row, (0, y))
        y += row.height
    sheet.save(folder / "edge-crops.png")


def spec_conflicts(params, tails, ink_raw, size):
    """Preflight geometric conflict checks for protect, tailoff, and drop in params.json."""
    w, h = size
    t_masks = [region([c], size) for c, _ in tails]
    protect_tailoff = []
    for pi, poly in enumerate(params.get("protect", [])):
        p_mask = region([poly], size)
        for ti, t_mask in enumerate(t_masks):
            overlap = int((p_mask & t_mask).sum())
            if overlap > 0:
                protect_tailoff.append({"protect": pi, "tailoff": ti, "px": overlap})
    tailoff_overlap = []
    for i in range(len(t_masks)):
        for j in range(i + 1, len(t_masks)):
            overlap = int((t_masks[i] & t_masks[j]).sum())
            if overlap > 0:
                tailoff_overlap.append({"tailoff_a": i, "tailoff_b": j, "px": overlap})
    tail_union = np.zeros((h, w), bool)
    for t_mask in t_masks:
        tail_union |= t_mask
    inner = np.zeros((h, w), bool)
    if w > 4 and h > 4:
        inner[2:-2, 2:-2] = True
    drop_on_ink = []
    for di, poly in enumerate(params.get("drop", [])):
        d_mask = region([poly], size)
        d_grow = np.asarray(as_mask(d_mask).filter(ImageFilter.MaxFilter(3))) > 0
        d_shrink = np.asarray(as_mask(d_mask).filter(ImageFilter.MinFilter(3))) > 0
        edge = d_grow & ~d_shrink & inner
        hits = int((edge & ink_raw & ~tail_union).sum())
        if hits >= 5:
            drop_on_ink.append({"drop": di, "px": hits})
    warn = bool(protect_tailoff or tailoff_overlap or drop_on_ink)
    return {
        "ok": True,
        "warn": warn,
        "protect_tailoff": protect_tailoff,
        "tailoff_overlap": tailoff_overlap,
        "drop_on_ink": drop_on_ink,
    }


def saturation(rgb):
    return (rgb.max(axis=1) - rgb.min(axis=1)) / np.maximum(rgb.max(axis=1), 1)


def declared_wash_fades(crop, params, dropped):
    """What each fade changes, and what it clears to page tone entirely (weight 0).

    Returns the changed and cleared masks, the report, and each area's changed mask so
    *erased* can count its own pixels later. A failed declaration clears nothing.
    """
    # Import only for this feature, so a standalone qa.py can still check an older cut.
    from vignette import wash_fades

    h, w = crop.shape[:2]
    fade = np.zeros((h, w), bool)
    cleared = np.zeros((h, w), bool)
    protect = region(params.get("protect", []), (w, h))
    report = {"ok": True, "problems": [], "areas": []}
    masks = []
    try:
        for entry, _, changed, weight in wash_fades(crop, params):
            changed = changed & ~dropped
            gone = changed & (weight <= 0.01)
            protect_px = int((changed & protect).sum())
            n = len(report["areas"]) + 1
            if protect_px:
                report["problems"].append(f"fade #{n} overlaps protect by {protect_px} px")
            if not changed.any():
                report["problems"].append(f"fade #{n} does not change the crop")
            fade |= changed
            cleared |= gone
            masks.append((changed, gone))
            report["areas"].append(
                {
                    "what": entry.get("what", "Painted wash"),
                    "depth_px": entry["depth"],
                    "changed_px": int(changed.sum()),
                }
            )
    except (KeyError, TypeError, ValueError) as exc:
        report["problems"].append(str(exc))
    report["ok"] = not report["problems"]
    if not report["ok"]:
        cleared[:] = False
    return fade, cleared, report, masks


def main(folder):
    spec = folder / "params.json"
    params = json.loads(spec.read_text()) if spec.exists() else {}
    crop = np.asarray(Image.open(folder / "crop.png").convert("RGB"), np.float32)
    cut = np.asarray(Image.open(folder / "cut.png").convert("RGBA"))
    h, w = crop.shape[:2]
    if cut.shape[:2] != (h, w):
        sys.exit(f"cut.png {cut.shape[1]}x{cut.shape[0]} is not crop-sized {w}x{h}")
    kept = cut[..., 3] > 128
    tails = [tailoff_corridor(entry) for entry in params.get("tailoff", [])]
    dropped = region(params.get("drop", []) + [c for c, _ in tails], (w, h))

    skip = region(params.get("drop", []), (w, h))
    D = np.abs(page_estimate(crop, skip=skip) - crop).max(axis=2)
    noise = float(np.percentile(D[~kept & ~dropped], 90)) if (~kept & ~dropped).any() else 8.0
    ink_raw = dense(D > noise + 30)
    strong = ink_raw & ~dropped
    pale = dense(D > noise + 10, sigma=3, share=0.6) & ~strong & ~dropped

    # A declared fade is judged once, before *lost*: what it cleared to page tone entirely is
    # a declared removal there, the way a `drop` is. Its partial band is not.
    fade = cleared = None
    if params.get("wash_fade", []) != []:
        fade, cleared, fade_report, fade_masks = declared_wash_fades(crop, params, dropped)
        for area, (_, gone) in zip(fade_report["areas"], fade_masks, strict=True):
            # Paint the fade cleared, not the paper beside it that it barely touched.
            area["cleared_paint_px"] = (
                int((gone & (strong | pale)).sum()) if fade_report["ok"] else 0
            )
        strong = strong & ~cleared
        pale = pale & ~cleared

    results = {}
    edge = 3
    sides = {
        "top": strong[:edge].any(0),
        "bottom": strong[-edge:].any(0),
        "left": strong[:, :edge].any(1),
        "right": strong[:, -edge:].any(1),
    }
    runs = {side: longest_run(v) for side, v in sides.items()}
    results["box"] = {"ok": max(runs.values()) <= LIMITS["box_run_px"], "longest_run_px": runs}

    # "lost" is drawing well outside the kept outline; the outline's own margin is not a loss
    outside = ~np.asarray(as_mask(kept).filter(ImageFilter.MaxFilter(5))).astype(bool)
    q = 4
    small_kept = (
        as_mask(kept)
        .reduce(q)
        .filter(ImageFilter.MaxFilter(2 * (LIMITS["speck_clear_px"] // q) + 1))
    )
    near = np.asarray(small_kept.resize((w, h))) > 0

    def split(found, mask):
        losses, specks = [], []
        for size, (x0, y0, x1, y1) in found:
            touches = bool((mask[y0:y1, x0:x1] & near[y0:y1, x0:x1]).any())
            (losses if touches or size >= LIMITS["speck_px"] else specks).append(
                (size, [x0, y0, x1, y1])
            )
        return losses, specks

    lost_strong, specks_strong = split(
        blobs(strong & outside, LIMITS["lost_strong_px"]), strong & outside
    )
    lost_pale, specks_pale = split(blobs(pale & outside, LIMITS["lost_pale_px"]), pale & outside)
    specks = sorted(specks_strong + specks_pale, reverse=True)
    results["lost"] = {
        "ok": not lost_strong and not lost_pale,
        "strong": [{"px": s, "bbox": b} for s, b in lost_strong[:12]],
        "pale": [{"px": s, "bbox": b} for s, b in lost_pale[:12]],
        "specks": [{"px": s, "bbox": b} for s, b in specks[:24]],
        "noise_p90": round(noise, 1),
    }

    view = Image.fromarray(crop.astype(np.uint8), "RGB")
    view = Image.blend(view, Image.new("RGB", view.size, (255, 255, 255)), 0.45)
    shade = np.zeros((h, w, 4), np.uint8)
    shade[strong & outside] = (230, 0, 160, 255)
    shade[pale & outside] = (255, 140, 0, 255)
    view.paste(Image.fromarray(shade, "RGBA"), (0, 0), Image.fromarray(shade, "RGBA"))
    draw = ImageDraw.Draw(view)
    for n, (_, (x0, y0, x1, y1)) in enumerate(lost_strong[:12] + lost_pale[:12], 1):
        draw.rectangle([x0 - 8, y0 - 8, x1 + 8, y1 + 8], outline=(200, 0, 0), width=4)
        draw.text((x0 - 8, y0 - 22), str(n), fill=(200, 0, 0))
    view.thumbnail((2000, 2000))
    view.save(folder / "lost.jpg", quality=88)

    # "erased" is drawing still inside the outline that the cut painted over in page tone.
    # A spot with no path to ink is foxing and may go; one joined to ink is drawing (#348).
    cut_rgb = cut[..., :3].astype(np.float32)
    # Judged against two page estimates, and erased only if both agree: the cut's own page
    # takes in a pale breast near page tone, while the scan's page positions run thin
    # between dense blossom.
    page = (D < noise) & ~dropped
    kept_contrast = np.maximum(
        np.abs(page_estimate(cut_rgb) - cut_rgb).max(axis=2),
        np.abs(page_estimate(cut_rgb, page) - cut_rgb).max(axis=2),
    )
    rise = noise + LIMITS["erased_rise"]
    faint = dense(D > rise, sigma=3, share=0.3) & ~dropped
    weak = faint & kept & (kept_contrast < LIMITS["erased_keep"] * D)
    erased = dense(weak, sigma=2, share=0.5)
    ink = dense(D > noise + LIMITS["erased_ink"])

    def judge(mask):
        found, foxing = [], []
        for size, (x0, y0, x1, y1) in blobs(mask, LIMITS["erased_px"]):
            spot = mask[y0:y1, x0:x1]
            if D[y0:y1, x0:x1][spot].mean() < rise:
                continue  # paper grain at the edge of a stroke, not a faded part
            ring = (slice(max(0, y0 - 6), y1 + 6), slice(max(0, x0 - 6), x1 + 6))
            joined = bool((ink[ring] & ~erased[ring]).any())
            (found if joined else foxing).append((size, [x0, y0, x1, y1]))
        return found, foxing

    found, foxing = judge(erased)
    remaining_erased = erased

    def preserve_losses(original, rest):
        remaining, foxing = judge(rest)
        # A faded part crossing a declaration's edge still counts once, even when its
        # remaining pixels now look detached from the ink.
        for _, (x0, y0, x1, y1) in original:
            left = int(rest[y0:y1, x0:x1].sum())
            met = any(a < x1 and b < y1 and c > x0 and d > y0 for _, (a, b, c, d) in remaining)
            if left >= LIMITS["erased_px"] and not met:
                remaining.append((left, [x0, y0, x1, y1]))
        return sorted(remaining, reverse=True), foxing

    # Declared sky: what the polygons must not cover is judged first, and only a declaration
    # with nothing wrong takes any pixel out of the erased check.
    skies, excused = {}, []
    if params.get("sky", []) != []:
        skies, problems = sky_polygons(params["sky"], (w, h))
        areas = {n: region([polygon], (w, h)) for n, polygon in skies.items()}
        drawn = np.zeros((h, w), bool)
        for n, area in areas.items():
            drawn |= sky_drawing(crop, area) | (area & (ink | pale))
            open_px = int((area & ~kept & ~dropped).sum())
            if open_px < LIMITS["sky_open_px"]:
                problems.append(f"polygon {n} lies inside the kept outline, not over open sky")
        sky = np.any(list(areas.values()), axis=0) if areas else np.zeros((h, w), bool)
        drawn_px = int(drawn.sum())
        if drawn_px > LIMITS["sky_drawn_px"]:
            problems.append(f"covers {drawn_px} px of drawing")
        protect_px = int((sky & region(params.get("protect", []), (w, h))).sum())
        if protect_px:
            problems.append(f"overlaps protect by {protect_px} px")
        # What is left beside the sky has to be dense on its own, as any erased spot does: the
        # sliver between a polygon and a drawn edge is judged as it would be beside clean page.
        whole, rest = found, dense(weak & ~sky, sigma=2, share=0.5) & ~sky
        if not problems:
            found, foxing = preserve_losses(whole, rest)
            remaining_erased = rest
        failing = np.zeros((h, w), bool)
        for _, (x0, y0, x1, y1) in whole:
            failing[y0:y1, x0:x1] |= (erased & sky)[y0:y1, x0:x1]
            size = int((erased & sky)[y0:y1, x0:x1].sum())
            if size:
                excused.append((size, [x0, y0, x1, y1]))
        results["sky"] = {
            "ok": not problems,
            "problems": problems,
            "polygons": len(params["sky"]) if isinstance(params["sky"], list) else 0,
            "px": int(sky.sum()),
            "drawn_px": drawn_px,
            "erased_px": int((erased & sky).sum()),
            "would_fail_px": int(failing.sum()),
            "would_fail": [{"px": s, "bbox": b} for s, b in excused[:12]],
        }
    faded = []
    if fade is not None:
        report = fade_report
        for area, (changed, _) in zip(report["areas"], fade_masks, strict=True):
            area["erased_px"] = int((changed & remaining_erased).sum())
        if report["ok"]:
            for _, (x0, y0, x1, y1) in found:
                size = int((remaining_erased & fade)[y0:y1, x0:x1].sum())
                if size:
                    faded.append((size, [x0, y0, x1, y1]))
            found, foxing = preserve_losses(found, remaining_erased & ~fade)
        report["would_fail"] = [{"px": s, "bbox": b} for s, b in faded[:12]]
        results["wash_fade"] = report
    results["erased"] = {
        "ok": not found,
        "blobs": [{"px": s, "bbox": b} for s, b in found[:12]],
        "foxing": [{"px": s, "bbox": b} for s, b in foxing[:12]],
    }
    erased_sheet(
        folder,
        crop,
        cut,
        [b for _, b in (found + foxing)[:12]],
        sky=list(skies.values()),
        excused=[b for _, b in excused[:12]],
        fades=[b for _, b in faded[:12]],
    )
    edge_crops_sheet(folder, crop, cut, params, tails)
    results["spec"] = spec_conflicts(params, tails, ink_raw, (w, h))

    bare = np.zeros((h, w), bool)
    if params.get("protect"):
        stats = folder / "cut-stats.json"
        halo = json.loads(stats.read_text()).get("halo_px", 34) if stats.exists() else 34
        protect = region(params["protect"], (w, h))
        bare = bare_protect(crop, kept, dropped, protect, strong, halo)
        pieces = blobs(bare, LIMITS["protect_look_px"])
        total = int(bare.sum())
        longest = pieces[0][0] if pieces else 0
        results["protect"] = {
            "ok": longest <= LIMITS["protect_px"] and total <= LIMITS["protect_total_px"],
            "bare_px": total,
            "longest_px": longest,
            "look": [{"px": s, "bbox": b} for s, b in pieces[:12]],
        }
    outline_sheet(folder, crop, cut, bare)

    final_path = folder / "final.png"
    if final_path.exists():
        final = np.asarray(Image.open(final_path).convert("RGBA")).astype(np.float64)
        box = Image.fromarray(cut).getchannel("A").getbbox()
        scan = np.asarray(
            Image.fromarray(cut).crop(box).resize(final.shape[1::-1], Image.Resampling.BOX)
        ).astype(np.float64)
        paper = np.array([0xF0, 0xEC, 0xE5])
        drawn = (final[..., 3] == 255) & (scan[..., 3] == 255)
        drawn &= np.abs(scan[..., :3] - paper).max(axis=2) > 12
        after = saturation(final[..., :3][drawn]).mean()
        ratio = float(after / saturation(scan[..., :3][drawn]).mean())
        results["colour"] = {
            "ok": ratio <= LIMITS["saturation_ratio"],
            "saturation_ratio": round(ratio, 3),
        }
        a = final.astype(int)
        soft = (a[..., 3] >= 25) & (a[..., 3] < 255)
        dark = int((a[..., :3][soft].max(1) < 200).sum())
        results["fringe"] = {"ok": dark <= LIMITS["fringe_dark_px"], "dark_px": dark}
        clear = np.pad(a[..., 3] < 128, 1, constant_values=True)
        reach = as_mask(clear).copy()
        ImageDraw.floodfill(reach, (0, 0), 128)
        pocket = (np.asarray(reach) == 255)[1:-1, 1:-1]
        pieces = blobs(np.asarray(Image.fromarray(a[..., 3].astype(np.uint8))) >= 128, 64)
        results["floating"] = {
            "ok": len(pieces) <= 1,
            "pieces": len(pieces),
            "bbox": [b for _, b in pieces[1:6]],
        }
        results["pockets"] = {
            "ok": int(pocket.sum()) <= LIMITS["pocket_px"],
            "px": int(pocket.sum()),
        }
    else:
        missing = {"ok": False, "missing": "final.png"}
        results["colour"] = results["fringe"] = results["pockets"] = missing
        results["floating"] = missing

    stats_path = folder / "cut-stats.json"
    if stats_path.exists():
        lost = json.loads(stats_path.read_text()).get("unconnected_px", 0)
        results["unconnected"] = {"ok": True, "warn": lost > 0, "px": lost}

    tone_path = folder / "tone.json"
    tone = json.loads(tone_path.read_text()) if tone_path.exists() else {}
    notes = []
    if "zone" in params:
        notes.append(
            "Background (sky or painted ground) inside the marked zone retoned to the page"
            " tone; no subject traced."
        )
    else:
        notes.append(
            "Page retoned to the frame's paper tone by a smooth per-pixel white balance;"
            " nothing thresholded away."
        )
    if params.get("drop"):
        notes.append(f"Removed {len(params['drop'])} region(s) marked in the cut specification.")
    if skies:
        notes.append(
            f"Painted sky retoned to the page tone in {len(skies)} declared"
            f" area{'s' if len(skies) > 1 else ''}."
        )
    for entry, (_, length) in zip(params.get("tailoff", []), tails, strict=True):
        reason = f" clipped by {entry['reason']}" if entry.get("reason") else ""
        notes.append(
            f"{entry.get('what', 'Stroke end')}{reason} thinned"
            f" out along its brush strokes over {round(length)} px."
        )
    if tone.get("factor", 1) < 1:
        notes.append(
            f"Colour held to the scan: finish.py's saturation scaled by {tone['factor']:.2f}."
        )
    if params.get("fade"):
        notes.append("Edge faded where a painted wash has no drawn outline.")
    if "wash_fade" in results and results["wash_fade"]["ok"]:
        for area in results["wash_fade"]["areas"]:
            cleared_note = (
                f", and removed entirely beyond its outer edge ({area['cleared_paint_px']} px "
                "of paint)"
                if area["cleared_paint_px"]
                else ""
            )
            notes.append(
                f"{area['what']} faded toward the page tone using a mask from the scan's own "
                f"painted edge ({area['depth_px']} px inward){cleared_note}."
            )
    (folder / "disclosure.md").write_text("".join(f"- {n}\n" for n in notes))

    ok = all(r["ok"] for r in results.values())
    declared = [
        {"what": e.get("what", "Stroke end"), "length_px": round(n), "corridor": c}
        for e, (c, n) in zip(params.get("tailoff", []), tails, strict=True)
    ]
    report = {"ok": ok, "limits": LIMITS, **results, "tailoff": declared}
    (folder / "qa.json").write_text(json.dumps(report, indent=2))
    for name, r in results.items():
        hidden = ("ok", "strong", "pale", "specks", "bbox", "blobs", "foxing", "would_fail", "look")
        detail = {k: v for k, v in r.items() if k not in hidden}
        if name == "erased":
            detail = {"blobs": len(r["blobs"]), "foxing": len(r["foxing"])}
        if name == "lost":
            detail = {k: len(r[k]) for k in ("strong", "pale", "specks")}
        if name == "spec":
            detail = {
                "warn": r["warn"],
                "protect_tailoff": len(r["protect_tailoff"]),
                "tailoff_overlap": len(r["tailoff_overlap"]),
                "drop_on_ink": len(r["drop_on_ink"]),
            }
        label = "FAIL" if not r["ok"] else "warn" if r.get("warn") else "ok  "
        print(f"  {label} {name:12} {json.dumps(detail)}")
    print(f"{'PASS' if ok else 'FAIL'} {folder}  (see outline.jpg, lost.jpg, erased.jpg, qa.json)")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main(Path(sys.argv[1])) else 1)
