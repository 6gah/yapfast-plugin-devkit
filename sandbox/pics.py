"""yplug pictures: side-by-side with the original, and size / clipping flags.

Imported by bin/yplug (check, watch, settings). Flags are advice, never a failure.

  compare_shots(shots_dir, port_dir, themes) -> {"flags": [...], "sides": [...], "refs": {...}}

What it reads: the PNG of each shot, its `<name>.layout.json` (every text with its layout box and the part
that shows; the plugin's own picture cells with the size they ask for; written by the sandbox) and the
`baseline-<theme>.png` taken before the plugin loaded (same window, same room, same size).
"""
import json
import re
import statistics
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REF_CACHE = HERE / "refs"   # optional: refs/<plugin folder name>/ref-*.png kept outside the plugin folder

THEMES = ("dark", "light")


def font(size=14):
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


# ------------------------------------------------------------------------------------------ refs

def refs_for(port_dir):
    """The original's pictures for a plugin: its own refs/ref-*.png, else sandbox/refs/<name>/."""
    port_dir = Path(port_dir)
    for folder in (port_dir / "refs", REF_CACHE / port_dir.name):
        found = sorted(p for p in folder.glob("ref-*.png")) if folder.is_dir() else []
        if found:
            return found
    return []


def ref_theme(path):
    m = re.search(r"-(dark|light)\.png$", path.name)
    return m.group(1) if m else None


def pick_ref(refs, shot_name, theme):
    """The ref for one shot: named after it, else the port's first picture of this theme (or no theme)."""
    base = shot_name
    for p in refs:
        stem = p.stem
        if stem in (f"ref-{base}-{theme}", f"ref-{base}"):
            return p, "named"
    themed = [p for p in refs if ref_theme(p) == theme]
    plain = [p for p in refs if ref_theme(p) is None]
    if themed:
        return themed[0], "first"
    if plain:
        return plain[0], "first"
    return (refs[0], "first") if refs else (None, None)


# ------------------------------------------------------------------------------------------ analysis

_RGB = {}


def load_rgb(path):
    """The picture as an RGB array; the baseline is read once per change of the file."""
    path = Path(path)
    key = (str(path), path.stat().st_mtime_ns)
    hit = _RGB.get(key)
    if hit is None:
        arr = np.asarray(Image.open(path))
        hit = arr[:, :, :3] if arr.ndim == 3 and arr.shape[2] >= 3 else np.asarray(Image.open(path).convert("RGB"))
        if len(_RGB) > 8:
            _RGB.clear()
        _RGB[key] = hit
    return hit


def load_layout(png):
    p = Path(str(png)[:-4] + ".layout.json")
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def components(mask, block=4, gap=2):
    """Bounding boxes (x, y, w, h) of the connected changed areas of a boolean mask; blocks of `block`
    px, areas within `gap` blocks join."""
    h, w = mask.shape
    bh, bw = (h + block - 1) // block, (w + block - 1) // block
    pad = np.zeros((bh * block, bw * block), bool)
    pad[:h, :w] = mask
    blocks = pad.reshape(bh, block, bw, block).any(axis=(1, 3))
    # grow by `gap` blocks so near pieces (a glyph and its neighbour) are one area
    grown = blocks.copy()
    for dy in range(-gap, gap + 1):
        for dx in range(-gap, gap + 1):
            grown |= np.roll(np.roll(blocks, dy, 0), dx, 1)
    seen = np.zeros_like(grown)
    boxes = []
    ys, xs = np.nonzero(grown)
    for y0, x0 in zip(ys, xs):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        x1 = x2 = x0
        y1 = y2 = y0
        while stack:
            y, x = stack.pop()
            x1, x2, y1, y2 = min(x1, x), max(x2, x), min(y1, y), max(y2, y)
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < bh and 0 <= nx < bw and grown[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        # trim the growth: the real changed pixels inside
        sub = blocks[y1:y2 + 1, x1:x2 + 1]
        if not sub.any():
            continue
        yy, xx = np.nonzero(sub)
        bx1, bx2 = x1 + xx.min(), x1 + xx.max()
        by1, by2 = y1 + yy.min(), y1 + yy.max()
        boxes.append((int(bx1 * block), int(by1 * block), int((bx2 - bx1 + 1) * block), int((by2 - by1 + 1) * block)))
    return boxes


def overlap(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    w = min(ax + aw, bx + bw) - max(ax, bx)
    h = min(ay + ah, by + bh) - max(ay, by)
    return max(0, w) * max(0, h)


def analyse(png, base_png, layout, base_layout):
    """Flags for one shot. Returns (flags, boxes) where boxes are [(x, y, w, h, label)] to outline."""
    flags, boxes = [], []
    if not layout:
        return ["no layout file: the sandbox is older than the picture checks (run yplug rebuild)"], boxes
    W, H = layout["frame"]
    texts = layout["texts"]
    heights = [t["b"][3] for t in texts if 8 <= t["b"][3] <= 40]
    row_h = statistics.median(heights) if heights else 18
    base_texts = set()
    if base_layout:
        base_texts = {t["t"] for t in base_layout["texts"]}
    new_texts = [t for t in texts if t["t"] not in base_texts]
    # 1. pictures the plugin's cells ask for (a settings page or a dialog may hold big ones: only the
    # chat's own surfaces are held to row size), one line per kind of picture
    grouped = {}
    for pic in layout.get("pictures", []):
        if pic["where"] in ("slot settings.page", "slot dialog", "slot profile.section"):
            continue
        side = max(pic.get("w") or 0, pic.get("h") or 0)
        if side >= 96 or (side >= 4 * row_h and side >= 64):
            key = (pic.get("kind"), pic.get("w"), pic.get("h"), pic["where"])
            grouped.setdefault(key, []).append(pic.get("id") or "")
    for (kind, pw, ph, where), ids in grouped.items():
        n = f" x{len(ids)}" if len(ids) > 1 else ""
        flags.append(f"picture {kind}{n} in {where} asks {pw}x{ph} px; text rows here are {row_h:.0f} px, small pictures 16-24 px")
    # 2. pixel diff against the window without the plugin
    shot_rgb = load_rgb(png)
    scale = shot_rgb.shape[1] / W if W else 1.0
    comparable = bool(base_png and Path(base_png).is_file() and base_layout
                      and base_layout.get("room") == layout.get("room") and base_layout.get("frame") == layout.get("frame"))
    diff_boxes = []
    covered = not comparable  # a page or dialog over the chat hides the chat's texts: judge the new ones among themselves
    if comparable:
        a = shot_rgb
        b = load_rgb(base_png)
        if a.shape == b.shape:
            mask = np.abs(a.astype(np.int16) - b).max(axis=2) > 24
            frac = mask.mean()
            if frac > 0.30:
                covered = True
                flags.append(f"{frac * 100:.0f}% of the window differs from the window without the plugin (a dialog, page or layout shift): picture checks skipped")
            else:
                diff_boxes = [(int(x / scale), int(y / scale), int(w / scale), int(h / scale)) for x, y, w, h in components(mask)]
        else:
            flags.append(f"shot is {a.shape[1]}x{a.shape[0]} but the baseline {b.shape[1]}x{b.shape[0]}: not compared")
    for (x, y, w, h) in diff_boxes:
        text_area = sum(overlap((x, y, w, h), tuple(t["b"])) for t in texts)
        text_part = text_area / max(1, w * h)
        ratio = w / max(1, h)
        if w >= 5 * row_h and h >= 5 * row_h and 0.5 <= ratio <= 2.0 and text_part < 0.25 and w * h < 0.25 * W * H:
            flags.append(f"new picture-like area {w}x{h} px at ({x},{y}) (logical px), mostly not text; text rows here are {row_h:.0f} px high")
            boxes.append((x, y, w, h, "large"))

    # 3. the plugin's new text: clipped, hidden, past the window, truncated, over other text
    for t in new_texts:
        bx, by, bw, bh = t["b"]
        v = t.get("v")
        area = max(1, bw * bh)
        label = t["t"][:40]
        if v is None:
            if bw > 0 and bh > 0 and -H < by < 2 * H:
                flags.append(f"text hidden (no visible part): {label!r} box {bw}x{bh} at ({bx},{by})")
                boxes.append((bx, by, bw, bh, "hidden"))
        else:
            vis = (v[2] * v[3]) / area
            if vis < 0.88 and bw >= 8 and bh >= 8:
                flags.append(f"text clipped to {vis * 100:.0f}% of its box: {label!r} at ({bx},{by}) {bw}x{bh}")
                boxes.append((bx, by, bw, bh, "clipped"))
        if bx + bw > W + 1 or bx < -1:
            flags.append(f"text past the window's side: {label!r} box x {bx}..{bx + bw} of {W}")
        if t["t"].rstrip().endswith(("…", "...")) and len(t["t"]) > 3:
            flags.append(f"text cut with an ellipsis: {label!r}")
    seen = set()
    for i, t in enumerate(new_texts):
        for u in (new_texts if covered else texts):
            if u is t or u["t"] == t["t"]:
                continue
            ia = overlap(tuple(t["b"]), tuple(u["b"]))
            small = min(t["b"][2] * t["b"][3], u["b"][2] * u["b"][3])
            if small > 0 and ia / small > 0.30 and t["b"][3] < 80 and u["b"][3] < 80:
                key = tuple(sorted((t["t"], u["t"])))
                if key in seen:
                    continue
                seen.add(key)
                flags.append(f"text over text: {t['t'][:30]!r} and {u['t'][:30]!r} share {ia / small * 100:.0f}% of the smaller box")
                boxes.append((*t["b"], "overlap"))
    return flags, boxes


# ------------------------------------------------------------------------------------------ side by side

LABEL = {"large": (255, 80, 80), "tall": (255, 160, 40), "edge": (255, 80, 200), "hidden": (255, 0, 0),
         "clipped": (255, 200, 0), "overlap": (80, 200, 255)}


def side_by_side(png, ref, boxes, out, layout, base_layout, base_png, note):
    """[ original | ours] 1:1: ours is cropped around what changed against the baseline (else the whole
    frame), the original as it is; flagged boxes outlined on ours."""
    ours = Image.open(png).convert("RGB")
    W, H = ours.size
    scale = W / layout["frame"][0] if layout else 1.0
    theirs = Image.open(ref).convert("RGB") if ref else None
    # everything on the sheet in the window's logical px: the original as it is, ours scaled down
    want_w = theirs.width if theirs else 520
    want_h = theirs.height if theirs else 260
    crop = (0, 0, W, H)
    if base_png and base_layout and layout and base_layout.get("room") == layout.get("room") and base_layout.get("frame") == layout.get("frame"):
        bimg = Image.open(base_png).convert("RGB")
        if bimg.size == ours.size:
            mask = np.abs(np.asarray(ours).astype(np.int16) - np.asarray(bimg).astype(np.int16)).max(axis=2) > 24
            if 0 < mask.mean() <= 0.30:
                ys, xs = np.nonzero(mask)
                pad = int(48 * scale)
                x1, x2 = max(0, xs.min() - pad), min(W, xs.max() + pad)
                y1, y2 = max(0, ys.min() - pad), min(H, ys.max() + pad)
                tw, th = int(want_w * scale), int(want_h * scale)
                if x2 - x1 < tw:
                    cx = (x1 + x2) // 2
                    x1 = min(max(0, cx - tw // 2), max(0, W - tw))
                    x2 = min(W, x1 + tw)
                if y2 - y1 < th:
                    cy = (y1 + y2) // 2
                    y1 = min(max(0, cy - th // 2), max(0, H - th))
                    y2 = min(H, y1 + th)
                crop = (x1, y1, x2, y2)
    mine = ours.copy()
    d = ImageDraw.Draw(mine)
    for (x, y, w, h, kind) in boxes:
        d.rectangle([x * scale, y * scale, (x + w) * scale, (y + h) * scale], outline=LABEL.get(kind, (255, 0, 0)), width=2)
    mine = mine.crop(crop)
    if scale != 1.0:
        mine = mine.resize((max(1, int(mine.width / scale)), max(1, int(mine.height / scale))), Image.LANCZOS)
    head = 26
    pw = (theirs.width if theirs else 0) + mine.width + 30
    ph = max(theirs.height if theirs else 0, mine.height) + head
    sheet = Image.new("RGB", (pw, ph), (40, 40, 44))
    f = font(15)
    dd = ImageDraw.Draw(sheet)
    x = 10
    if theirs is not None:
        dd.text((x, 4), f"original: {Path(ref).name}", fill=(235, 235, 235), font=f)
        sheet.paste(theirs, (x, head))
        x += theirs.width + 10
    dd.text((x, 4), f"ours: {Path(png).name}  (logical px, crop {int(crop[0] / scale)},{int(crop[1] / scale)} {int((crop[2] - crop[0]) / scale)}x{int((crop[3] - crop[1]) / scale)})", fill=(235, 235, 235), font=f)
    sheet.paste(mine, (x, head))
    sheet.save(out)
    return crop


# ------------------------------------------------------------------------------------------ the whole round

def compare_shots(shots_dir, port_dir, themes=None, with_refs=True):
    shots_dir = Path(shots_dir)
    refs = refs_for(port_dir) if (with_refs and port_dir) else []
    res = {"flags": [], "sides": [], "refs": [str(r) for r in refs], "shots": []}
    jobs = []
    for png in sorted(shots_dir.glob("*.png")):
        if png.name.startswith("baseline-") or png.name.endswith(".side.png"):
            continue
        stem = png.name[:-4]
        theme = name = None
        for t in (themes or THEMES):
            if stem.endswith("-" + t):
                theme = t
                name = stem[: -len(t) - 1]
        if theme is not None:
            jobs.append((png, stem, name, theme))

    def one(job):
        png, stem, name, theme = job
        base_png = shots_dir / f"baseline-{theme}.png"
        base_png = base_png if base_png.is_file() else None
        layout = load_layout(png)
        base_layout = load_layout(base_png) if base_png else None
        flags, boxes = analyse(png, base_png, layout, base_layout)
        ref, how = pick_ref(refs, name, theme)
        side = None
        if ref is not None or boxes:
            side = shots_dir / f"{stem}.side.png"
            side_by_side(png, ref, boxes, side, layout, base_layout, base_png, how)
        return png, stem, flags, side

    # the baseline is decoded once, then the shots in parallel (decoding and numpy let go of the GIL)
    for _png, _stem, _name, theme in jobs[:1]:
        b = shots_dir / f"baseline-{theme}.png"
        if b.is_file():
            load_rgb(b)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(jobs)))) as pool:
        for png, stem, flags, side in pool.map(one, jobs):
            res["shots"].append(str(png))
            res["flags"] += [f"{stem}: {fl}" for fl in flags]
            if side:
                res["sides"].append(str(side))
    return res


def render(res, port_dir=None):
    """Lines for the terminal."""
    lines = []
    if res["refs"]:
        lines.append(f"originals: {len(res['refs'])} picture(s), first {Path(res['refs'][0]).name}")
    elif port_dir is not None:
        lines.append("originals: none (put crops in the plugin's refs/ref-NAME[-dark|-light].png): no side-by-side")
    for s in res["sides"]:
        lines.append(f"side-by-side {s}")
    if res["flags"]:
        for fl in res["flags"]:
            lines.append(f"FLAG {fl}")
    else:
        lines.append("flags: none")
    return lines
