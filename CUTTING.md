# Cutting rules

What a cut has to get right before it goes upstream. Every rule here was paid for: the first
five plates made with this tool (PR [#261](https://github.com/arnegiacomo/fugleramme/pull/261))
passed its own checks and the operator's sign-off, and the maintainer sent all five back on
2026-10-11. The recut was approved on the second pass. Read this
before writing a spec, and again before showing anyone a cut.

Upstream's own rules are in its `.claude/skills/plate-review/SKILL.md`,
`docs/adding-artwork.md` and `tools/platereview/README.md`. They win over anything here.

## Every rule and what enforces it

`tools/recut.sh` ends with `tools/qa.py`, which fails the cut on any automated check. The
rest are gates a person passes. Nothing goes upstream with a failing check or a skipped gate.

| Rule | Enforced by |
| --- | --- |
| 1. Keep the drawn vignette; remove, never add | `qa.py` *lost*; full-size scan/cut flip in the review page |
| 2. Box holds the whole printed image | `qa.py` *box*; the operator accepts every box on the Crop step of `fugart ui` before cutting; `cutout` and `replace` refuse any other |
| 3. Never trace from a painted scene | Plate choice (rule 7); `vignette.py` has no trace mode |
| 4. Retone the page, don't threshold | `vignette.py` is the only cutter; `qa.py` *lost* (pale wash) |
| 5. Hold colour to the scan | `tone.py`; `qa.py` *colour* (ratio <= 1.08) |
| 6. Look where damage hides | Agent's full-size close-ups before showing; the operator's review page (`fugart ui`) |
| 7. Choose plates that cut well | Source research report; the operator approves the plate gallery |
| 8. Say what was retouched | `qa.py` writes `disclosure.md`, copied into the PR body |
| 9. Page-tone every pocket | `vignette.py` fills all pockets; `qa.py` *pockets* |
| 10. No floating parts, straight cuts, sharp corners | `qa.py` *floating* and *lost* (a stub at a drop edge fails); review page |
| 11. Box the bird short of long tips | Upstream `bird_box.py`; checked at the operator's final sign-off |
| 12. At most five birds per PR | `fugart batch create` (one to five birds); PR prep |
| 13. Painted over is lost too | `qa.py` *erased* and `erased.jpg` |
| 14. Weak tone touching ink is drawing | `vignette.py` `reach`; `qa.py` *erased* foxing split |
| 15. Pale washes inside a body are not paper | `protect` by hand; `qa.py` *erased* |
| 16. Protect polygons sit inside an open edge | `qa.py` *protect*; `outline.jpg`; spec review |
| 17. A wider outline brings back foxing | Old against new cut before showing; `qa.py` *lost* specks |
| 18. Check at the size the maintainer sees | `outline.jpg`; `erased.jpg` shipped column; agent's close-ups; review page |
| 19. Circles say where, not everything | Agent's whole-plate pass after each review |
| 20. A clipped stroke is thinned, never pointed | `vignette.py` `tailoff`; `qa.py` declares it in `disclosure.md`; review page |
| 21. Browning toward the gutter is page | `qa.py` page estimate follows a smooth gradient; *box*, *lost*, *erased* |
| 22. Retoned sky is declared, and never over drawing | `qa.py` *sky*, `erased.jpg` and `disclosure.md`; operator's look at each outlined area |
| 23. A pale bird is judged on the panel preview | Agent's look at `panel.png` before showing; review page |
| 24. A wash with no edge is never outlined by hand | `qa.py` *protect*; the operator chooses before filing |
| 25. A passing check is not a verdict | Agent's handover (`AGENTS.md`); review page |
| 26. Separate species when the birds can be cut cleanly | Source and crop review, disclosed removals, final panel review |

Also not optional:
- Seeds are in **working-crop** px: `plate.py` shrinks a crop to 2400 px on its long side, so
  a seed is `(scan point - box corner) * 2400 / longest side of the box`.
  Draw the seeds on `crop.png` and look before cutting.
- A changed rule goes in this file and, where it can, into `qa.py` with a test.

## What the review said

| Plate | Maintainer's comment | What the first pass did | Fix |
| --- | --- | --- | --- |
| Maned Duck | Rough edges from background removal; use the whole plate and strip only the sky | Traced the pair and the log out of a painted scene | Whole plate, sky retoned to the page |
| Black Swan | Same, rough on neck and head; use the whole plate | Traced the swan out of painted water and reeds | Whole plate, sky retoned to the page |
| Welcome Swallow | Cut and editing good; include more of the original subject | Trimmed the trunk to a compact pair-and-nest | Whole trunk and leaves back |
| Spotted Pardalote | Flowers, leaves and a bit of tail accidentally cut | Removed the overhead spray; pale blossom eaten by the paper threshold | Whole vignette, nothing thresholded |
| Eastern Rosella | Tail feathers and leaves eaten into; stripper too aggressive; oversaturated | Paper threshold lowered to 166/172, which is paler than the leaves and tail tips | Whole vignette retoned, colour held to the scan |

On [#348](https://github.com/arnegiacomo/fugleramme/pull/348) (2026-10) the same fault came
back in a quieter form, past `qa.py`:

| Plate | Maintainer's comment | What the cut did | Fix |
| --- | --- | --- | --- |
| Grey Shrike-thrush | White plumage and perch ends removed by the background remover | Faded the white chin by the bill and the dry branch end to page tone; also whitened the streaked breast of the lower bird | Cutter keeps faint tone joined to ink; `protect` over the throats and breast |
| Golden Whistler | White plumage, flowers and perch ends removed | Faded both chins, the lower wattle blossom and two dry twig ends to page tone | Same cutter change; `protect` over the white chin and the pale bud; two foxing specks dropped |

The cutter never made these transparent. It painted them in page colour and kept them
opaque, so the *lost* check, which only reads transparency, passed them. Rule 13 and the
*erased* check close that gap. The recut was approved and merged on 2026-10-31, and both
merged plates pass *erased*.

His summary on #261: recut all five, less aggressively. And: LLM cuts work best on birds drawn on
white paper, where there is an outline to follow.

On [#446](https://github.com/arnegiacomo/fugleramme/pull/446), Arnie removed the stems
we had kept behind the Green Warbler’s back after his request for more stalk. He also
removed the pale fringe on its left. On the Greenish Warbler, he extended the perch so
its end ran out naturally. Where removing a bird leaves a wash with no edge of its own,
follow rule 24. Check where each remaining perch ends on the original plate.

## Rules

1. **Keep the drawn vignette; remove, never add.** Keep every bird of the species, its perch
   or ground, and the drawn scenery: ground, water, hills and rocks. The page, caption,
   signatures, plate numbers and sex marks go, and so does another species (rule 26).
   Upstream's [plants, objects and background](https://github.com/arnegiacomo/fugleramme/blob/main/docs/adding-artwork.md#plants-objects-and-background)
   rule, settled on [#398](https://github.com/arnegiacomo/fugleramme/issues/398) (2026-12-08),
   allows more than that, all of it removal:
   - **Plants may be trimmed**, not only to separate species. How much stays depends on the
     composition and how easily it edits. Keep at least what the bird sits on: a bird cut
     off its perch looks amputated. Many American plates need it, or the bird renders tiny
     beside the plants; Gould's Australian plates usually do not.
   - **A plain sky, tint or wash behind the bird is best removed**, but it is not required.
     Keep it where removing it would damage the drawing (rule 24 for one with no edge).
   - **Drawn scenery stays.** Trim it only where it is several times the bird's size, and
     only so it still looks natural (rules 10 and 20 for the cut ends).
   - **Add nothing the plate did not have**, and it must still look like the original plate.
     Repairing damage follows upstream `CONTRIBUTING.md`.

   A trim is a choice about the composition, not a tidy-up. #261 sent back trims that lost
   subject: a trunk cut to a compact pair-and-nest, an overhead spray, foliage eaten by the
   threshold. Before trimming plants, say what goes and why (bird too small, plants swamp
   it), show the person the plate both ways, and disclose the removal in the PR (rule 8).

2. **The crop box holds the whole printed image.** Draw the box on the full scan and look.
   The duck and swan boxes clipped the stump, reeds, bulrush and the water's own soft ends,
   which is half of why those plates then needed tracing.

3. **Never trace a bird out of a painted scene.** There is no drawn edge between plumage and
   painted water, so any outline is rough, and it shows most on a neck or head against open
   ground. Keep the plate and remove only the sky.

4. **Retone the page, do not cut into it.** `plate.py` decides paper by one brightness
   threshold. Pale leaves, blossom, white tail tips and faint stalks are brighter than an aged
   page, so they are "paper" and vanish, and lowering `paper_min`/`paper_clean` for a dark
   gutter makes it worse. `tools/vignette.py` instead estimates the page (or sky) as a smooth
   field, divides it out so it lands on the halo tone, and keeps everything that is left. If
   a spec needs `paper_min` under about 220, or more than a couple of `keep` polygons, stop
   and use `vignette.py`.

5. **Hold colour to the scan.** `finish.py` deepens a faded scan, and that stretches colour
   too: the rosella came out 30% more saturated than its plate. `tools/tone.py` scales colour
   back so the mean saturation matches the balanced scan and keeps the deepened darks. Run it
   on every plate and put the finished cut beside the scan before judging colour.

6. **Look where the damage hides.** Thumbnails and contact sheets hid every one of these
   faults. Before showing a cut, zoom scan against cut at full size on: every tail tip, every
   pale leaf and blossom, every thin stalk and every perch or twig end, the head and neck
   edge, the chin and throat beside the bill, every white or pale breast, and the whole
   outline once round. A fade to page tone is invisible on the paper view: flip to the scan. Check `N px not connected to a seed` in the cut's output and find what it was.

7. **Choose plates that cut well.** A bird on white paper with its plants is a clean cut. A
   full painted scene is a whole-plate job: fine, but budget for it and expect a wide plate.

8. **Say what was retouched.** The PR names any retoned sky (rule 22), any colour correction and any
   occlusion. An undisclosed edit reads as a defect.

9. **Page-tone every pocket; never cut one open.** Paper enclosed by drawing (between
   leaves, a twig and a body, toes and a perch) stays, toned to the halo. The maintainer did
   this himself on [#322](https://github.com/arnegiacomo/fugleramme/pull/322) ("the pocket is
   now page-toned instead of cut open, so the twig is whole"), flagged pockets left in the old
   paper colour on [#270](https://github.com/arnegiacomo/fugleramme/pull/270) and
   [#286](https://github.com/arnegiacomo/fugleramme/pull/286), and upstream's `plate.py` keeps
   enclosed paper. `vignette.py` fills every pocket at full size; `qa.py` fails any left open.
   An early version left square-cornered open pockets from a quarter-size fill.

10. **No straight cuts, sharp corners or floating parts.** From the maintainer's reviews of
    other contributors' PRs ([#124](https://github.com/arnegiacomo/fugleramme/pull/124) and
    others): no floating leaves, twigs or perches; no gaps in a bird's body; no straight cut
    across a perch or leaf (keep the whole leaf or drop it); no outline at too sharp an angle.

11. **Box the bird short of long tips.** Upstream (`2cf70e5`, `docs/adding-artwork.md`): a long
    bill, tail, legs or outstretched wings make the bird render too small, so the bird box
    leaves out their outer part, but not all of it, or the bird renders oversized.

12. **At most five birds per PR, one PR open at a time.** Upstream `CONTRIBUTING.md`: keep
    artwork PRs to around five birds, and open the next once the last has merged. Small PRs
    review faster and need fewer passes (the maintainer on issue #236). One batch is one PR.
    Claim the species in an upstream issue first.

13. **Painted over is lost too.** A cut can erase without cutting. `vignette.py` fades faint
    drawing toward the page colour and keeps it opaque, and the halo is a fixed cream, so
    anything that ends up that colour disappears into it. White plumage, pale blossom and
    dry-brush ends sit within a few levels of the page, so any step that treats "near page
    tone" as page flattens them, whether that is the background estimate or the matte: a chin
    under the bill (the gape lets the page in), a white breast, a dry twig or perch end.
    `qa.py` *erased* measures each pixel's contrast against the scan's local page tone
    (which follows smooth browning, rule 21) and fails any drawing the cut kept at under
    half that contrast. A faded spot with no path to ink is reported as *foxing* and
    does not fail. `erased.jpg` shows every spot, foxing included, as scan, cut and final
    at shipped size: look at each one. A dry-brush end can be too faint to count as ink and
    land under *foxing*, and fine bristles at the bill can be too thin to flag at all, so
    the full-size look in rule 6 still stands. Fix each loss with `protect` (rule 16) or a
    larger `reach` (rule 14), then recut. Foxing that should go gets a `drop` polygon,
    which the PR discloses. Painted sky that the cut retones on purpose is declared (rule 22). Never raise the limits to pass.

14. **Weak tone touching ink is drawing; weak tone on its own is foxing.** Feather edges,
    bristles by the bill and the tails of brush strokes are faint but joined to real ink, so
    they stay. Faint marks with no path to ink are foxing or show-through and may go. Judge
    every faint spot by this before keeping or dropping it. `vignette.py` applies it: faint
    tone that a seed reaches through ink, within `reach` px (default 48) of ink, is kept as
    painted. That change is what got #348 approved.

15. **Pale washes inside a body are not paper.** A cream or white breast close to page tone
    gets sampled into the page estimate and white-balanced to a blotchy white (the lower
    Shrike-thrush on #348). Nothing enclosed by the drawing should be sampled as page. Until
    `vignette.py` does that itself, cover every pale body area with `protect`.

16. **Protect polygons sit inside an open edge.** Inside a body, draw `protect` just outside
    the paint. Where a pale area meets open page, keep the polygon a few px inside the drawn
    edge: the halo follows a polygon that reaches into the page, and leaves a straight edge in
    the outline (rule 10). `qa.py` *protect* fails where a polygon's edge sets the outline with
    no drawn edge near it, and `outline.jpg` marks every such stretch in red. A short stretch
    is listed under `look` without failing: look at it.

17. **A wider outline brings back foxing.** Keeping more faint detail widens the outline and
    its halo, and specks that sat outside it now show. After any change that widens the
    outline, compare the new cut against the old one for marks that were not visible before.

18. **Check at the size the maintainer sees.** On #348 full-size crops of scan and cut looked
    fine; the losses showed in the shipped 1200 px image on the app's background. At every
    flagged spot, compare scan, shipped and new cut side by side, on paper and on a
    contrasting background.

19. **A reviewer's circles say where, not everything that is wrong.** Map each circle to its
    cause, then look for that cause across the whole plate. Every circle on #348 had one
    cause, and looking for it found a fault nobody circled (rule 15).

20. **A clipped stroke is thinned along its own texture, never
    shaped into a point.** Where the trimmed page or the area of a removed bird clips a branch or stalk,
    the cut must not end it with a straight front (rule 10), and a wedge-shaped `drop` with
    a `fade` reads as a sharpened pencil point. Fading it is no answer either: `fade`
    paints the drawing toward page tone, which the *erased* check rightly fails (rule 13).
    Give the end a `tailoff` instead: over a run back from the clip the stroke's lighter
    grain goes first and the strands toward its sides stop sooner, so it breaks up the way
    a dry brush does. Compare it at full and shipped size with an uncut copy of the same
    plate where one exists. `qa.py` counts the run as a declared removal and writes one
    line for each into `disclosure.md`, which goes in the PR.

21. **Browning toward the gutter is page.** A scan can brown steeply toward the book's
    gutter or the page edge: on the Singing Honeyeater (perth-01) the top 430 px run 40 to
    55 levels below the page in blue. `vignette.py` flattens that, but `qa.py` used to
    judge every pixel against one page tone, so it read the browning as drawing and failed
    *box*, *lost* and *erased* along that edge. `qa.py` now follows a smooth page gradient:
    its page estimate also samples page joined to the crop's edge through gradual change
    (under 3 levels per 8 px), and stops at any step: an outline, a drawn edge, the rim of
    a wash. Nothing enclosed by the drawing is walked into, and the limits are unchanged.
    A wash round the drawing that differs from the page beyond it still counts as drawing:
    the Honeyeater's pale green-white background wash, whitened by the cut, still fails
    *erased*. Decide that by looking, never by raising a limit.
    A `drop` region sets neither the page tone nor the estimate's first pass: a dropped
    facing page is another page, and it drags the estimate beside it. The second pass takes
    a dropped pixel only where it fits the estimate made without it.

22. **Retoned sky is declared, and never over drawing.** On a painted-scene plate the cut
    retones the sky on purpose, and pale sky between a deeper band and drawn hills can read
    to *erased* as faded drawing joined to ink. After looking at that spot on the scan,
    outline it in `sky`. Only *erased* skips those pixels; every other check still reads
    them. `qa.py` reports them under `sky` in `qa.json` (areas, px, and the px that would
    have failed), outlines each area in green in `erased.jpg` with a row for every spot it
    excuses, and writes a line in `disclosure.md`, which goes in the PR. The *sky* check
    fails, and nothing is excused, when a polygon
    - covers drawing: ink or pale wash as the other checks measure it, or any mark more than
      6 levels off the sky's own tone round it, over 40 px in all. The 40 px are for paper
      specks; draw round a larger one;
    - overlaps `protect`;
    - has under 100 px outside the kept outline: declared sky runs out to the open, so an
      area inside a body or an enclosed pocket cannot be declared;
    - is malformed or leaves the crop.

    What is left outside the polygons is judged whole, so a fade cut into small pieces, or
    cut off from its ink, still fails. Draw the polygon by hand along the sky, 2 or 3 px
    clear of every drawn edge: further off and the strip of sky left between still fails.
    The check cannot tell everything. Pale plumage or a pale ground wash with no line in it,
    within about 10 levels of the page, looks like sky if the polygon comes in from outside
    the outline; so does an edge that fades out gradually, and a polygon traced exactly round
    a faint part has no other tone to compare it with. Put `protect` over every pale part
    near sky first, and look at each green outline on the scan at full size (rule 6). A
    declaration that hides a doubt is worse than a failing check.

23. **A pale bird is judged on the panel preview.** The frame shows a plate dithered to a
    few colours, and a line that is faint but readable on the web can vanish there. On the
    Australian Pelican (perth-02) the front of the breast, very pale in Gould's plate, read
    on `web.png` and was all but gone on `panel.png`, so the bird looked open between the
    pouch and the wing. Every `qa.py` check passed: none of them dithers. For any white or
    pale bird, or pale edge on open page, look at `preview/panel.png` from `review build`
    beside `preview/web.png`, at full size, round the whole outline, before showing the cut.
    If an edge is lost, show the person both and let them choose: leave it as the plate has
    it, or deepen the pale marks with one conventional tone curve over the whole plate. No
    masks, and nothing drawn in. The curve takes pale marks past the scan (up to 2x the
    contrast on the pelican) and `qa.py` *colour* does not measure that, so say so in the PR
    (rule 8). Keep its script in the candidate folder, run `qa.py` on the new `final.png`,
    and look at the panel again.

24. **A wash with no edge is never outlined by hand.** Some plates have a faint wash of sky
    behind the birds that fades into the page. Upstream would rather it went (rule 1), but
    there is no edge to cut along. On Gilbert's Honeyeater (perth-03) a `protect` oval kept the
    middle of one: the halo followed the oval, the wash was cut off on the right, paper specks
    inside it stayed, and the panel dithered it into a ragged cloud. Every check passed and it
    was filed, because it looked subdued on paper. Keep such a wash only if all of it fits
    with an edge of its own. Otherwise retone it and disclose it (rule 8), as merged
    [#424](https://github.com/arnegiacomo/fugleramme/pull/424) did. Either way, show the person
    both versions on blue, on paper and on the panel, and let them choose before filing.
    The limits in *protect* were set on the cuts filed up to perth-03: the oval has 6,900 px of
    bare edge in one piece, and the most on an approved plate is 1,900 (a white trunk on a
    white page). Between those, nothing has been seen yet.

25. **A passing check is not a verdict.** A rule broken in plain sight holds the plate, even
    with every check passing and even if it looks subdued on paper. The agent that made the
    Honeyeater cut saw the oval on blue and filed it. Hold it and show the person.

26. **Separate species when they can be cut cleanly.** Several birds of the same species
    can stay together. If separating the species would cut through a bird, keep the whole
    plate under each name and box each copy around its own bird. When the birds interact
    meaningfully, keep the scene under the species it depicts, as with a cuckoo being fed
    by its host. Follow upstream’s [one species per image rule](https://github.com/arnegiacomo/fugleramme/blob/main/docs/adding-artwork.md#one-species-per-image).
    On the Barbary Partridge, cutting the ground along the removed bird left a straight
    edge. The fade used the plate’s own ragged ground edge as a mask. Only the existing
    paint faded toward the page. Disclose the removed bird and the fade.
    A shared plate is a stopgap: upstream lists it as a temporary exception in
    `tests/test_artwork_duplicates.py` until a single-species plate turns up. The Western
    and California Gull plate stays shared, and its sky could go (rule 1) but has not yet.

## Perches

Upstream has no written rules for perches yet. These follow the perches it ships and TN-1's
cut of a Curtis banksia (#22), and the rules above still apply.

- The plant is the subject. Keep the whole spray as drawn: stem, leaves, flowers and fruit,
  so the branch ends where the artist ended it (rules 1 and 10).
- Botanical plates add numbered dissections, a plate number, a caption and the name in
  print. `drop` each one; they are not part of the plant on the page.
- Text printed on the back of the page can show through, as it did on TN-1's Curtis plate.
  Raise `t0` and `t1` rather than drawing around it; `20` and `32` cleared it there.

## How to recut with vignette.py

`fugart crop start <species> <folder>` starts a candidate from the accepted crop: its
`spec.json`, its `crop.png` and a `params.json` with the accepted seed.

A candidate is a folder holding `crop.png` (from `plate.py crop`), `spec.json` (the approved
scan, the box, `rotate` if any) and `params.json`:

```bash
tools/recut.sh /path/to/fugleramme work/experiments/<topic>/<species>/v001
```

That runs `vignette.py` (writes `cut.png`, `check.jpg`, `debug-mask.png`, `debug-spec.png`,
`cut-stats.json`), upstream's `finish.py` (writes `final-finish.png`), `tone.py` (writes
`final.png`, `tone.json`) and `qa.py`. Then `fugart replace <species> --candidate <folder>
--notes "..."` files it as a new immutable revision, re-running the crop natively when the
box changed, and the bird needs a fresh review and sign-off.

A stray smudge left with no seed, or show-through text the matte fades to page, fails *lost*
or *erased*, and should: nothing is removed without a declaration. Put a small `drop` over
each one. The check then passes and `disclosure.md` counts the removal.

While trying `tailoff` values, `tools/recut.sh <upstream> <folder> --fast` skips the slow
part: `vignette.py --cache` keeps the background field in `.vignette-bg-cache.npz` and
reuses it while the crop, the script and every parameter the field is made from (`zone`,
`protect`, `round`, `drop`, `balance`, `sigma`, `tol`, `wash_fade`) are unchanged, so the cut is the
same as a full run's. `cut-stats.json` then says `"cached_bg": true` and `fugart replace`
refuses the candidate. Before filing, run `recut.sh` once more without `--fast`: that cuts
in full and removes the cache file.

`params.json`:

- `seeds`: a point inside the drawing, crop px. One more for each detached part.
- `balance`: the scan's paper RGB. Only used outside `zone`.
- `protect`: polygons over pale washes that are subject (a tree trunk, painted water, a white
  chin or breast, blossom, a dry twig end) and would otherwise be read as page. They are never sampled as background and never faded.
  Draw them just outside the paint, or a few px inside where the area meets open page (rule 16).
- `drop`: polygons removed outright: caption, signatures, an ink speck or a separated
  species (rule 26).
- `sky`: a list of polygons over painted sky that the cut retones to the page on purpose
  (rule 22), crop px. `vignette.py` ignores it and cuts the same; `qa.py` leaves those pixels
  out of *erased* only, and fails if a polygon covers drawing or `protect`.
- `fade`: `[polygon, px]` as in `plate.py`, where a wash has no edge of its own.
- `wash_fade`: painted ground beside a removed bird (rule 26). Each entry gives a new
  right-hand `contour` as `[x, y]` points in increasing row order, the unbroken left edge's
  `source_rows` as `[first, end)`, and a `depth` in px inside the contour. All coordinates
  are working-crop pixels. Use `source_limit` to stop the left-edge search before other
  marks, and `phase` to set the row where the source texture starts repeating (default
  the contour's first row). Optional `contour_smooth`, `source_smooth` and `outer_depth`
  default to 14, 8 and 55 px. An optional `grass` object with `end` (a crop row) and
  `depth` fades upright blades by their contrast before handing over to the horizontal
  texture. An optional `feather` gives a wash excision's `polygon` and `depth`, with
  `bounds` to limit where the feather applies and `keep_stroke` (`points`, `width`) to
  retain a blade's ink near its edge.
  Existing paint is reduced toward the local page colour. Source rows supply a mask only.
  The native `crop.png` stays intact. *Erased* excuses the pixels the fade changes. *Lost*
  excuses only what the fade clears to page tone entirely, beyond `outer_depth` outside the
  contour, and `disclosure.md` names that area with its size. Any overlap with `protect`
  fails the declaration. Use a separate `drop` for the
  removed bird. Name the painted area in `what` for `disclosure.md`.
- `tailoff`: clipped strokes (rule 20), each
  `{"what": "Branch end", "start": [x, y], "end": [x, y], "width": px}`. `start` is on the
  stroke's axis where thinning begins, `end` on the axis where the stroke meets the clip,
  and `width` the stroke's width across. Along the run a pixel stays only while its
  darkness against the page beats a threshold that rises from nothing at `start`; the
  stroke is split across into strands (`strand` px, default 3), each with its own fixed
  length, shorter toward the sides, and everything is gone by `end`. The corridor is 1.5 x
  `width` across and runs on `past` px beyond `end` (default the run's length); nothing
  outside it is removed. Removed pixels are treated as `drop`: `qa.py` excludes the
  corridor from *lost* and *erased*, lists it under `tailoff` in `qa.json`, and adds one
  line per entry to `disclosure.md`. `what` names the stroke in that line (default
  "Stroke end"). Optional `reason` names what clipped it, for example
  `"the removed bird"`. 60 px was enough for a 45 to 55 px branch. `debug-mask.png` shows
  removed ink in magenta.
- `zone`: polygons to flatten in, when the page should not be estimated everywhere.
- `t0`, `t1`: the matte thresholds, as a difference from the page. Below `t0` is page, above
  `t1` is drawing, and the soft edge runs between them. The default `t0` is the scan's
  noise plus 1 and `t1` is `t0` plus 10. `vignette.py` prints the values it used. Raise
  both when text printed on the back shows through and the default keeps it: `20` and
  `32` cleared it on a Curtis botanical plate (#22).
- `reach`: px from ink within which faint tone joined to the drawing is kept (default 48).

Read `debug-mask.png` after every run: white is kept drawing, grey the margin, red is ink
that was not connected to a seed and got dropped. `debug-spec.png` draws `params.json` on the
crop: `drop` in red, `protect` (as rounded) in blue, each `tailoff` corridor and its axis in
green, and the `wash_fade` in brown. Look at it before trusting a polygon's coordinates.

`qa.py` writes `edge-crops.png`, the scan beside the cut at full size round every `tailoff`
corridor and `drop` polygon, and a `spec` entry in `qa.json` for polygons that work against
each other: `protect` crossed by a `tailoff` corridor (the tailoff wins there), two
overlapping corridors, and a `drop` whose edge runs through ink, which is a straight cut
(rule 10). `spec` only warns (`warn spec` in the output, "look" on the review page) and
never fails the cut. Look at each one in `edge-crops.png`, then fix the polygon or leave it
knowing why.

Keep each candidate's `params.json` with its cut: `fugart replace` files the recipe with the
revision, so the next plate can start from one that worked. That includes every `.py` and
`.md` file at the top of the candidate folder, so a step done outside `recut.sh` belongs
there as a script, and what you tried in `NOTES.md`.

### Cutting outside fugart

`tools/recut.sh` also works on a candidate made by hand, such as a perch, which `fugart`
does not track (#22). Make the folder yourself:

- `crop.png`, at most 2400 px on its long side. `vignette.py` refuses anything bigger: a
  48 MP scan runs for minutes at several GB of memory. Shrink it before drawing anything,
  since seeds and polygons are in the shrunk crop's px:
  `python -c "from PIL import Image; i = Image.open('big.png'); i.thumbnail((2400, 2400), Image.Resampling.LANCZOS); i.save('crop.png')"`.
- `params.json`, with at least `seeds` and `balance`.

Without a fugart workspace there is no `.fugart/upstream-env`. Point `RECUT_PYTHON` at a
Python with numpy and Pillow, such as upstream's own environment after `uv sync` there:

```bash
RECUT_PYTHON=/path/to/fugleramme/.venv/bin/python tools/recut.sh /path/to/fugleramme FOLDER
```

The same rules and checks apply. Only the record is missing: no source approval, accepted
crop or review in `fugart`, so write down the source and licence yourself.
