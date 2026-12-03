"""Recoverable removal for uninstall leftovers.

Instead of deleting a leftover folder or shortcut, Nestsweep moves it into a quarantine folder on
the same drive (a rename: instant, nothing is copied, nothing can be half-deleted) and records
where it came from. The user can put it back from the Uninstaller page, or delete it for good
when they're sure.

  per-user items (inside the signed-in user's profile)  ->  %LOCALAPPDATA%\\Nestsweep\\Quarantine
  everything else (Program Files, ProgramData, ...)     ->  %ProgramData%\\Nestsweep\\Quarantine
                                                             (administrators and SYSTEM only, so a
                                                             standard user can't plant files that a
                                                             later restore would put into Program Files)

If the item is on a drive with no quarantine folder (D:\\Games\\...), it can't be moved somewhere
recoverable, so it is left in place and reported; the Recycle Bin is not used as a fallback
because Windows silently deletes items that are too big for it.
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path

from . import common, safety

MANIFEST = "manifest.json"


def user_root() -> Path:
    return common.APP_DIR / "Quarantine"


def machine_root() -> Path:
    return Path(os.environ.get("ProgramData") or r"C:\ProgramData") / common.APP_NAME / "Quarantine"


def _in_profile(path: str) -> bool:
    prof = os.environ.get("USERPROFILE") or ""
    return bool(prof) and safety.is_under(path, prof)


def _root_for(path: str, create: bool) -> Path:
    if _in_profile(path):
        root = user_root()
        if create:
            root.mkdir(parents=True, exist_ok=True)
        return root
    if not common.is_admin():
        raise PermissionError("Moving this needs administrator rights.")
    if create:
        safety.secure_machine_root()
        root = machine_root()
        root.mkdir(exist_ok=True)
        if safety.is_reparse(str(root)):
            raise PermissionError("the quarantine folder isn't a plain folder")
        return root
    return machine_root()


def _drive(path: str) -> str:
    return os.path.splitdrive(os.path.abspath(path))[0].lower()


def _load(root: Path) -> list[dict]:
    try:
        return json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(root: Path, entries: list[dict]) -> None:
    tmp = root / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    os.replace(tmp, root / MANIFEST)


def move_in(path: str, program: str, kind: str, size: int = 0) -> dict:
    """Move `path` into quarantine. Raises (leaving it in place) if that isn't possible."""
    if safety.is_reparse(path) or safety.is_protected_dir(path) or safety.is_inside_windows(path):
        raise PermissionError("protected location")
    root = _root_for(path, create=True)
    if _drive(str(root)) != _drive(path):
        raise OSError("it's on a different drive from Nestsweep's quarantine, so it couldn't be moved "
                      "somewhere it can be restored from. It was left in place.")
    entry = {"id": uuid.uuid4().hex[:12], "original": os.path.abspath(path), "program": program, "kind": kind,
             "size": size, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    slot = root / entry["id"]
    slot.mkdir()
    stored = slot / os.path.basename(entry["original"].rstrip("\\/"))
    entries = _load(root)
    entry["stored"] = str(stored)
    _save(root, entries + [entry])            # recorded first: a crash mid-move still leaves a trail
    try:
        os.rename(path, stored)                # same drive: a rename, nothing is copied
    except OSError:
        _save(root, entries)
        try:
            slot.rmdir()
        except OSError:
            pass
        raise
    return entry


def list_items() -> list[dict]:
    out = []
    for root, where in ((user_root(), "user"), (machine_root(), "machine")):
        for e in _load(root):
            if os.path.lexists(e.get("stored", "")):
                out.append({**e, "where": where})
    return out


def _find(entry_id: str) -> tuple[Path, list[dict], dict]:
    for root in (user_root(), machine_root()):
        entries = _load(root)
        for e in entries:
            if e.get("id") == entry_id:
                return root, entries, e
    raise FileNotFoundError("That item isn't in quarantine any more.")


def _check_stored(root: Path, e: dict) -> Path:
    stored = Path(e["stored"])
    if not safety.is_under(str(stored), str(root)) or safety.is_reparse(str(stored)):
        raise PermissionError("the quarantine record doesn't point inside the quarantine folder")
    return stored


def restore(entry_id: str) -> str:
    """Put an item back where it was. Refuses if something already exists there."""
    root, entries, e = _find(entry_id)
    if root == machine_root() and not common.is_admin():
        raise PermissionError("Putting this back needs administrator rights.")
    stored = _check_stored(root, e)
    original = e["original"]
    if os.path.lexists(original):
        raise FileExistsError(f"{original} exists again, so the old copy wasn't put back over it.")
    os.makedirs(os.path.dirname(original), exist_ok=True)
    os.rename(stored, original)
    try:
        stored.parent.rmdir()
    except OSError:
        pass
    _save(root, [x for x in entries if x.get("id") != entry_id])
    common.journal_add("quarantine", entry_id, "restore", e)
    return original


def purge(entry_id: str) -> None:
    """Delete a quarantined item for good (only what is inside its own quarantine slot)."""
    root, entries, e = _find(entry_id)
    if root == machine_root() and not common.is_admin():
        raise PermissionError("Deleting this needs administrator rights.")
    stored = _check_stored(root, e)
    slot = stored.parent
    if stored.is_dir():
        shutil.rmtree(stored)                  # Python 3.8+ removes junctions without following them
    elif stored.exists():
        stored.unlink()
    try:
        slot.rmdir()
    except OSError:
        pass
    _save(root, [x for x in entries if x.get("id") != entry_id])
    common.journal_add("quarantine", entry_id, "purge", e)
