"""Proof for pics.py: python3 test_pics.py. Synthetic shots: a 200 px picture where rows are 20 px, clipped and hidden
new text, text over text, a declared 200 px picture cell; a clean shot gives no flag."""
import json, tempfile
from pathlib import Path
import numpy as np
from PIL import Image
import pics

def layout(texts, pictures=(), room="r"):
    return {"frame": [600.0, 400.0], "theme": "dark", "room": room, "plugin": "x", "pictures": list(pictures),
            "texts": [{"t": t, "b": b, "v": v} for t, b, v in texts]}

def save(d, name, arr, lay):
    Image.fromarray(arr).save(d / f"{name}.png")
    (d / f"{name}.layout.json").write_text(json.dumps(lay))

def main():
    d = Path(tempfile.mkdtemp())
    base = np.full((800, 1200, 3), 40, np.uint8)          # scale 2: 600x400 logical
    row = [("hello there", [10, 10, 80, 20], [10, 10, 80, 20])]
    save(d, "baseline-dark", base, layout(row))
    # clean: one small button
    ok = base.copy(); ok[100:140, 100:140] = 200
    save(d, "clean-dark", ok, layout(row + [("Go", [50, 50, 20, 20], [50, 50, 20, 20])]))
    # a 200 px square picture (logical), a clipped text, a hidden text, two texts on top of each other, a declared 200 px cell
    bad = base.copy(); bad[100:500, 300:700] = np.random.randint(0, 255, (400, 400, 3), np.uint8)
    lay = layout(row + [("Clipped", [10, 300, 80, 20], [10, 300, 20, 20]), ("Gone", [10, 340, 80, 20], None),
                        ("Top A", [200, 20, 80, 20], [200, 20, 80, 20]), ("Top B", [205, 22, 80, 20], [205, 22, 80, 20])],
                 [{"where": "slot message.actions", "kind": "image", "id": "pic", "w": 200.0, "h": 200.0}])
    save(d, "bad-dark", bad, lay)
    res = pics.compare_shots(d, None, ["dark"], with_refs=False)
    flags = res["flags"]
    print("\n".join(flags))
    assert not [f for f in flags if f.startswith("clean-dark")], "the clean shot must have no flag"
    for needle in ("picture-like area", "clipped to", "hidden", "text over text", "asks 200.0x200.0"):
        assert any(needle in f and f.startswith("bad-dark") for f in flags), needle
    print("test_pics: ok")

main()
