"""Self-contained end-to-end test for the desktop-wallpaper dashboard API.

Run with the Python environment that hosts the Hermes dashboard (has
fastapi, pydantic, Pillow):

    python tests/test_wp.py

It works in a temporary folder and never touches the real wallpaper folder
or the Windows desktop.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

# --- isolated folder -------------------------------------------------------
TMP = Path(tempfile.mkdtemp(prefix="wp_test_"))
os.environ["HERMES_WALLPAPER_FOLDER"] = str(TMP)

from PIL import Image  # noqa: E402

# real images
Image.new("RGB", (64, 64), "red").save(TMP / "red.png")
Image.new("RGB", (64, 64), "blue").save(TMP / "blue.png")
# corrupt image with a valid extension
(TMP / "corrupt.png").write_bytes(b"not a real png" + b"x" * 32)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import importlib  # noqa: E402

api = importlib.import_module("plugin_api")
from fastapi import HTTPException  # noqa: E402


def expect_http(status: int, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except HTTPException as e:
        assert e.status_code == status, f"expected {status}, got {e.status_code}"
        return e.detail
    raise AssertionError(f"expected HTTP {status} but no exception was raised")


# /images lists real + corrupt (lum None for corrupt)
r = api.images()
names = {i["name"] for i in r["images"]}
assert {"red.png", "blue.png", "corrupt.png"} <= names, names
lum = {i["name"]: i["lum"] for i in r["images"]}
assert lum["red.png"] is not None and lum["corrupt.png"] is None, lum

# /thumb: corrupt -> 422 (not 500), good image -> ok
expect_http(422, api.thumb, "corrupt.png")
t = api.thumb("red.png")
assert t["ok"] and t["mime"] in ("image/jpeg", "image/png"), t

# /import: dedupe + content check + concurrency
assert api.import_image(api.ImportReq(path=str(TMP / "red.png")))["name"] == "red-1.png"
assert api.import_image(api.ImportReq(path=str(TMP / "red.png")))["name"] == "red-2.png"
expect_http(415, api.import_image, api.ImportReq(path=str(TMP / "corrupt.png")))

results: list[str] = []
def worker():
    results.append(api.import_image(api.ImportReq(path=str(TMP / "blue.png")))["name"])
threads = [threading.Thread(target=worker) for _ in range(8)]
[x.start() for x in threads]
[x.join() for x in threads]
assert len(results) == 8 and len(set(results)) == 8, results

# /selection round-trip
assert api.set_selection(api.SelectionReq(name="red.png"))["ok"]
sel = api.get_selection()
assert sel["name"] == "red.png" and sel.get("ts"), sel

# /random
assert api.random_image()["ok"]

# /file: absolute path ok, relative rejected
assert api.file(path=str(TMP / "blue.png"))["ok"]
expect_http(400, api.file, path="relative.png")
expect_http(400, api.image, name="..\\secrets")

# /current: read-only registry lookup (Windows only)
if os.name == "nt":
    assert api.current_desktop()["ok"]
# the plugin has no desktop-writing path: /apply was removed
names = [r.path for r in api.router.routes]
assert "/apply" not in names, names

print("ALL TESTS PASSED")
