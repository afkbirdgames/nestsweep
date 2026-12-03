"""Recoverable removal for uninstall leftovers.

Instead of deleting a leftover folder or shortcut, Nestsweep moves it into a quarantine folder on
the same drive (a rename through a handle to the reviewed object: instant, nothing copied, nothing
half-deleted, nothing swapped in between) and records where it came from. The user can put it back
from the Uninstaller page, or delete it for good when they're sure.

  per-user items (inside the signed-in user's profile)  ->  %LOCALAPPDATA%\\Nestsweep\\Quarantine
  everything else (Program Files, ProgramData, ...)     ->  %ProgramData%\\Nestsweep\\Quarantine
                                                             (administrators and SYSTEM only)

A record is trusted only as far as it can be checked: its id must name its own slot, the stored
item must sit directly in that slot and be the same object that was moved in (file identity,
recorded before the move), and a restore destination must be a place this root could have taken
it from. Every move is done through a handle to the checked object, into a destination folder
that is held open and checked to have no junction or link on its path. The machine quarantine is only used while its folder and manifest are
verifiably administrators-only.

If the item is on a drive with no quarantine folder (D:\\Games\\...), it can't be moved somewhere
recoverable, so it is left in place and reported; the Recycle Bin is not used as a fallback
because Windows silently deletes items that are too big for it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import common, safety

MANIFEST = "manifest.json"
_ID = re.compile(r"^[0-9a-f]{12}$")


def user_root() -> Path:
    return common.APP_DIR / "Quarantine"


def machine_root() -> Path:
    return Path(os.environ.get("ProgramData") or r"C:\ProgramData") / common.APP_NAME / "Quarantine"


def _in_profile(path: str) -> bool:
    prof = os.environ.get("USERPROFILE") or ""
    return bool(prof) and safety.is_under(path, prof)


def _is_machine(root: Path) -> bool:
    return os.path.normcase(os.path.abspath(root)) == os.path.normcase(os.path.abspath(machine_root()))


def _require_machine_trust() -> None:
    if not common.is_admin():
        raise PermissionError("This needs administrator rights.")
    if not safety.quarantine_area_trusted():
        raise PermissionError("Nestsweep's quarantine folder can be changed by non-administrators, so it "
                              "wasn't used. Nothing was moved or deleted.")


def _root_for(path: str, create: bool) -> Path:
    if _in_profile(path):
        root = user_root()
        if create:
            root.mkdir(parents=True, exist_ok=True)
        return root
    if create:
        if not common.is_admin():
            raise PermissionError("Moving this needs administrator rights.")
        safety.secure_machine_root()
        machine_root().mkdir(exist_ok=True)
        _require_machine_trust()
    return machine_root()


def _drive(path: str) -> str:
    return os.path.splitdrive(os.path.abspath(path))[0].lower()


def _load(root: Path) -> list[dict]:
    try:
        data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(root: Path, entries: list[dict]) -> None:
    tmp = root / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    os.replace(tmp, root / MANIFEST)


def move_in(path: str, program: str, kind: str, size: int = 0, expect=None) -> dict:
    """Move `path` into quarantine. With `expect` (a file identity), only if it is still that
    object. Raises, leaving it in place, if that isn't possible."""
    if safety.is_reparse(path) or safety.is_protected_dir(path) or safety.is_inside_windows(path):
        raise PermissionError("protected location")
    root = _root_for(path, create=True)
    if _drive(str(root)) != _drive(path):
        raise OSError("it's on a different drive from Nestsweep's quarantine, so it couldn't be moved "
                      "somewhere it can be restored from. It was left in place.")
    is_dir = kind == "folder"
    pre = list(safety.file_identity(path, is_dir=is_dir))
    if expect is not None and not safety.same_identity(expect, pre, is_dir):
        raise safety.ChangedSinceScan(f"{path} changed since it was reviewed, so it was left alone")
    entry = {"id": uuid.uuid4().hex[:12], "original": os.path.abspath(path), "program": program, "kind": kind,
             "size": size, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "ident": pre[:2]}
    slot = root / entry["id"]
    slot.mkdir()
    stored = slot / os.path.basename(entry["original"].rstrip("\\/"))
    entry["stored"] = str(stored)
    entries = _prune(root, _load(root))
    # Recorded, identity included, before anything moves: whatever happens next, a moved item
    # always has a record that Put back and Delete for good accept.
    _save(root, entries + [entry])
    try:
        safety.move_by_handle(path, str(stored), expect=pre, is_dir=is_dir)
    except Exception:
        if not os.path.lexists(stored):
            _save(root, entries)
            try:
                slot.rmdir()
            except OSError:
                pass
        raise
    return entry


def _prune(root: Path, entries: list) -> list:
    """Drop records of moves that never happened (crash before the rename). The only folder ever
    removed is this record's own slot, rebuilt from the quarantine root and a valid record id
    (never a path taken from the record), and only if it is a plain, empty folder."""
    out = []
    for e in entries:
        if isinstance(e, dict) and e.get("stored") and not os.path.lexists(str(e["stored"])):
            rid = e.get("id")
            if isinstance(rid, str) and _ID.match(rid):
                slot = root / rid
                try:
                    if slot.is_dir() and not safety.is_reparse(str(slot)) and not any(slot.iterdir()):
                        slot.rmdir()
                except OSError:
                    pass
            continue
        out.append(e)
    return out


def list_items() -> list[dict]:
    out = []
    for root, where in ((user_root(), "user"), (machine_root(), "machine")):
        for e in _load(root):
            if isinstance(e, dict) and os.path.lexists(str(e.get("stored", ""))):
                out.append({k: e.get(k) for k in ("id", "original", "program", "kind", "size", "time")} | {"where": where})
    return out


def _find(entry_id: str) -> tuple[Path, list[dict], dict]:
    if not isinstance(entry_id, str) or not _ID.match(entry_id):
        raise FileNotFoundError("That item isn't in quarantine any more.")
    for root in (user_root(), machine_root()):
        entries = _load(root)
        for e in entries:
            if isinstance(e, dict) and e.get("id") == entry_id:
                if _is_machine(root):
                    _require_machine_trust()
                return root, entries, e
    raise FileNotFoundError("That item isn't in quarantine any more.")


def _checked_stored(root: Path, e: dict) -> Path:
    """The stored item must sit directly in this record's own slot and be the object moved in."""
    original = str(e.get("original") or "")
    slot = root / e["id"]
    stored = Path(str(e.get("stored") or ""))
    expected = slot / os.path.basename(original.rstrip("\\/"))
    if not original or os.path.normcase(os.path.abspath(stored)) != os.path.normcase(os.path.abspath(expected)):
        raise PermissionError("the quarantine record doesn't match its own slot, so it was left alone")
    if safety.is_reparse(str(slot)) or safety.is_reparse(str(stored)) or not os.path.lexists(stored):
        raise PermissionError("the quarantined item isn't a plain file or folder any more")
    ident = e.get("ident")
    try:
        now = list(safety.file_identity(str(stored), is_dir=e.get("kind") == "folder")[:2])
    except OSError:
        now = None
    if not ident or now != list(ident):
        raise PermissionError("the quarantined item isn't the one that was moved in, so it was left alone")
    return stored


def _check_destination(root: Path, original: str) -> None:
    """A restore may only go where this root could have taken things from, through plain folders."""
    if not os.path.isabs(original) or (os.name == "nt" and not re.match(r"^[A-Za-z]:[\\/]", original)):
        raise PermissionError("the record's original location isn't a local path")
    if _in_profile(original) != (not _is_machine(root)):
        raise PermissionError("the record's original location doesn't belong to this quarantine")
    if safety.is_protected_dir(original) or safety.is_inside_windows(original):
        raise PermissionError("the record points at a protected location")
    parent = os.path.dirname(os.path.abspath(original))
    while parent and not os.path.exists(parent):
        parent = os.path.dirname(parent)
    # The deepest existing folder on the way must resolve to itself: no junction or link redirects it.
    if not parent or os.path.normcase(safety.norm(parent)) != os.path.normcase(os.path.abspath(safety.long_path(parent))).rstrip("\\/") \
            or safety.is_reparse(parent):
        raise PermissionError("a folder on the way back is a link, so nothing was put back")


def restore(entry_id: str) -> str:
    """Put an item back where it was. Refuses if something already exists there."""
    root, entries, e = _find(entry_id)
    stored = _checked_stored(root, e)
    original = e["original"]
    _check_destination(root, original)
    if os.path.lexists(original):
        raise FileExistsError(f"{original} exists again, so the old copy wasn't put back over it.")
    os.makedirs(os.path.dirname(original), exist_ok=True)
    _check_destination(root, original)        # again, now that the folders exist
    safety.move_by_handle(str(stored), original, expect=e["ident"], is_dir=e.get("kind") == "folder")
    try:
        stored.parent.rmdir()
    except OSError:
        pass
    _save(root, [x for x in entries if not (isinstance(x, dict) and x.get("id") == entry_id)])
    common.journal_add("quarantine", entry_id, "restore", e)
    return original


def purge(entry_id: str) -> None:
    """Delete a quarantined item for good: only this record's own slot, after checking it."""
    root, entries, e = _find(entry_id)
    stored = _checked_stored(root, e)
    # Deleted where it is, after the slot and identity checks. The quarantine folders are the
    # user's own (per-user) or verified administrators-only (machine), so nobody else can swap the
    # slot's contents. If deletion stops part-way (a locked file), the item stays at the same path
    # with the same identity, still listed, so it can be retried.
    if e.get("kind") == "folder":
        shutil.rmtree(stored)                  # Python 3.8+ removes junctions without following them
    else:
        stored.unlink()
    try:
        stored.parent.rmdir()
    except OSError:
        pass
    _save(root, [x for x in entries if not (isinstance(x, dict) and x.get("id") == entry_id)])
    common.journal_add("quarantine", entry_id, "purge", e)
