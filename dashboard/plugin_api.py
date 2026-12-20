"""Desktop Wallpaper — dashboard backend for the desktop-wallpaper pane.

Serves images from the user's wallpaper folder plus base64 data-URIs for
arbitrary user-picked files, so the pane can paint the app background
without ever touching `file://` (Electron blocks it in the renderer).

Mounted at /api/plugins/desktop-wallpaper/ by the dashboard web server.
Trust gate: folder name must be in config.yaml `plugins.enabled`.
"""

from __future__ import annotations

import base64
import io
import json
import os
import random
import re
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

def _default_folder() -> Path:
    """`<HERMES_HOME>/backgrounds`.

    Hermes sets HERMES_HOME in every process it spawns (the directory that
    holds config.yaml — e.g. D:\\hermes on a D:-drive install, ~/.hermes on
    a stock install), so the wallpaper folder follows the install location
    instead of being hardcoded to one machine's path.
    """
    home = os.environ.get("HERMES_HOME", "").strip()
    if home:
        return Path(home) / "backgrounds"
    return Path.home() / ".hermes" / "backgrounds"


def _folder() -> Path:
    override = os.environ.get("HERMES_WALLPAPER_FOLDER", "").strip()
    p = Path(override) if override else _default_folder()
    p.mkdir(parents=True, exist_ok=True)
    return p

_MIME: Dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}

MAX_IMAGE_BYTES = 12 * 1024 * 1024  # 12 MB cap on streamed images
SELECTION_FILE = ".wallpaper-selection.json"

router = APIRouter()


def _valid_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and not re.search(r"[/\\]", name)


def _resolve_folder_image(name: str) -> Path:
    if not _valid_name(name):
        raise HTTPException(400, "bad image name")
    p = _folder() / name
    if not p.is_file() or p.suffix.lower() not in _MIME:
        raise HTTPException(404, f"image not found in wallpaper folder: {name}")
    return p


def _data_uri(path: Path) -> dict:
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise HTTPException(413, f"image too large (>12 MB): {path.name}")
    mime = _MIME.get(path.suffix.lower(), "application/octet-stream")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return {
        "ok": True,
        "name": path.name,
        "mime": mime,
        "lum": _luminance(path),
        "dataUri": f"data:{mime};base64,{b64}",
    }


_LUM_CACHE: Dict[str, object] = {}
_LUM_MISS = object()  # sentinel: image could not be decoded (cached so we don't retry)


def _luminance(path: Path) -> Optional[float]:
    """Mean brightness 0..1 of the image (16x16 grayscale), cached by mtime+size.

    The pane picks a dark or light UI scheme from this, so text stays readable
    over any wallpaper. None when PIL cannot decode the file.
    """
    try:
        st = path.stat()
        key = f"{path}:{int(st.st_mtime)}:{st.st_size}"
        hit = _LUM_CACHE.get(key)
        if hit is not None:
            return None if hit is _LUM_MISS else hit
        from PIL import Image as PILImage

        with PILImage.open(path) as im:
            small = im.convert("L").resize((16, 16))
            total = sum(small.getdata())
        lum: object = round(total / (16 * 16 * 255.0), 3)
        _LUM_CACHE[key] = lum
        return lum  # type: ignore[return-value]
    except Exception:
        # `key` is unbound when path.stat() itself failed — only cache misses
        # for keys we actually built, otherwise the except handler would raise
        # a NameError into the caller (e.g. the /images listing loop).
        try:
            _LUM_CACHE[key] = _LUM_MISS  # noqa: F821 — set on the success path above
        except NameError:
            pass
        return None


@router.get("/folder")
def folder() -> dict:
    return {"folder": str(_folder())}


@router.get("/images")
def images() -> dict:
    out: List[dict] = []
    for p in sorted(_folder().iterdir()):
        if p.is_file() and p.suffix.lower() in _MIME:
            out.append({"name": p.name, "size": p.stat().st_size, "lum": _luminance(p)})
    return {"folder": str(_folder()), "images": out}


@router.get("/image")
def image(name: str = Query(...)) -> dict:
    return _data_uri(_resolve_folder_image(name))


@router.get("/thumb")
def thumb(name: str = Query(...)) -> dict:
    """Small preview for the picker grid (max 480 px, JPEG/PNG bytes)."""
    from PIL import Image as PILImage  # local import: keep module import light

    p = _resolve_folder_image(name)
    try:
        im = PILImage.open(p)
        im.thumbnail((480, 480))
        buf = io.BytesIO()
        fmt = "JPEG" if im.mode in ("RGB", "L") else "PNG"
        if fmt == "JPEG" and im.mode != "RGB":
            im = im.convert("RGB")
        im.save(buf, format=fmt, quality=82)
    except Exception:
        raise HTTPException(422, f"cannot decode image: {name}")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    mime = "image/jpeg" if fmt == "JPEG" else "image/png"
    return {"ok": True, "name": p.name, "mime": mime, "dataUri": f"data:{mime};base64,{b64}"}


class ImportReq(BaseModel):
    path: str


@router.post("/import")
def import_image(req: ImportReq) -> dict:
    """Copy a user-picked file into the wallpaper folder (deduped name)."""
    src = Path(req.path).expanduser()
    if not src.is_file():
        raise HTTPException(400, f"file not found: {req.path}")
    if src.suffix.lower() not in _MIME:
        raise HTTPException(400, "unsupported image type")
    if src.stat().st_size > MAX_IMAGE_BYTES:
        raise HTTPException(413, "image too large (>12 MB)")
    # Content check: extension alone is not proof this is a real image —
    # reject early so /images, /thumb and /image never 500 on it later.
    try:
        from PIL import Image as PILImage

        with PILImage.open(src) as im:
            im.verify()
    except Exception:
        raise HTTPException(415, "file is not a decodable image")
    # Race-safe dedupe: exclusive-creation (O_EXCL) so two concurrent imports
    # can never overwrite each other — shutil.copy2 silently OVERWRITES an
    # existing destination on Windows, so a plain exists()/copy2 pair loses
    # the race and clobbers the first file.
    i = 0
    while True:
        cand = _folder() / (src.name if i == 0 else f"{src.stem}-{i}{src.suffix}")
        try:
            fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, "wb") as out, open(src, "rb") as f_in:
                shutil.copyfileobj(f_in, out)
            shutil.copystat(src, cand)  # best-effort metadata, like copy2
            return {"ok": True, "name": cand.name}
        except FileExistsError:
            i += 1


@router.get("/file")
def file(path: str = Query(...)) -> dict:
    """Data-URI for an arbitrary absolute path (fallback when /import unavailable)."""
    p = Path(path).expanduser()
    if not p.is_absolute() or not p.is_file():
        raise HTTPException(400, "path must be an absolute, existing file")
    if p.suffix.lower() not in _MIME:
        raise HTTPException(400, "unsupported image type")
    return _data_uri(p)


# ---------------------------------------------------------------------------
# Upgrades (additive endpoints; the pane's existing calls are untouched)
# ---------------------------------------------------------------------------


@router.get("/random")
def random_image() -> dict:
    """Pick one random wallpaper from the folder (name + lum for scheme choice)."""
    names = [
        p.name
        for p in _folder().iterdir()
        if p.is_file() and p.suffix.lower() in _MIME
    ]
    if not names:
        raise HTTPException(404, "wallpaper folder is empty")
    pick = random.choice(names)
    return {"ok": True, "name": pick, "lum": _luminance(_folder() / pick)}


@router.get("/selection")
def get_selection() -> dict:
    """Last wallpaper the pane applied (restored on app start, if any)."""
    f = _folder() / SELECTION_FILE
    if not f.is_file():
        return {"name": None}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return {"ok": True, "name": data.get("name"), "ts": data.get("ts")}
    except Exception:
        return {"name": None}


class SelectionReq(BaseModel):
    name: str


@router.post("/selection")
def set_selection(req: SelectionReq) -> dict:
    """Remember a folder image as the user's wallpaper choice."""
    p = _resolve_folder_image(req.name)  # must exist in the folder
    (_folder() / SELECTION_FILE).write_text(
        json.dumps({"name": p.name, "ts": time.time()}), encoding="utf-8"
    )
    return {"ok": True, "name": p.name}


@router.get("/current")
def current_desktop() -> dict:
    """The image Windows currently uses as its desktop wallpaper (registry read)."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0, winreg.KEY_READ
        ) as k:
            path, _ = winreg.QueryValueEx(k, "Wallpaper")
        return {"ok": True, "path": path or None}
    except Exception as e:
        raise HTTPException(500, f"cannot read current desktop wallpaper: {e}")


@router.post("/apply")
def apply_desktop(name: str = Query(...)) -> dict:
    """Set the given folder image as the Windows desktop wallpaper."""
    p = _resolve_folder_image(name)
    try:
        import ctypes

        SPI_SETDESKWALLPAPER = 0x0014
        SPCF_SENDCHANGE = 2
        r = ctypes.windll.user32.SystemParametersInfoW(
            SPI_SETDESKWALLPAPER, 0, str(p), SPCF_SENDCHANGE
        )
    except Exception as e:
        raise HTTPException(500, f"failed to set desktop wallpaper: {e}")
    if not r:
        raise HTTPException(
            500,
            "SystemParametersInfoW returned non-zero; the file may be locked "
            "or the format unsupported by Windows",
        )
    return {"ok": True, "name": p.name, "path": str(p)}
