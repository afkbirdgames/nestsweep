"""Recoverable removal for uninstall leftovers.

Instead of deleting a leftover folder or shortcut, Nestsweep moves it into a quarantine folder on
the same drive (a rename through a handle to the reviewed object: instant, nothing copied, nothing
half-deleted, nothing swapped in between) and records where it came from. The user can put it back
from the Uninstaller page. A quarantined shortcut or file can also be deleted for good; a
quarantined folder can't be (in 1.0.5): permanently deleting a whole folder tree can't yet be
bound to exactly the reviewed objects, so the user deletes it from Explorer ("Show in folder").

  per-user items (inside the signed-in user's profile)  ->  %LOCALAPPDATA%\\Nestsweep\\Quarantine
  everything else (Program Files, ProgramData, ...)     ->  %ProgramData%\\Nestsweep\\Quarantine
                                                             (administrators and SYSTEM only)

A record is trusted only as far as it can be checked: its id must name its own slot, the stored
item must sit directly in that slot and be the same object that was moved in (file identity,
recorded before the move), and a restore destination must be a place this root could have taken
it from. Every move is done through a handle to the checked object, into a destination folder
that is held open and checked to have no junction or link on its path. The machine quarantine is only used while its folder and manifest are
verifiably administrators-only.

Each record is in exactly one state, shown as such:
  intact        the item sits in its slot and is the object moved in: Put back (and, for a file
                or shortcut, Delete for good)
  changed       something sits in the slot but isn't the object moved in: nothing but Show in folder
  unverifiable  an old record without an identity: nothing but Show in folder
  purging       a folder whose deletion a 1.0.5 test build started; parts may be gone: Show in folder
  pending       recorded but never moved (still at its original place): Forget (record only)
  missing       no longer stored (removed outside Nestsweep): Forget

The manifest is written durably (flushed to disk before it replaces the previous one, which is
kept as manifest.json.bak). A manifest that exists but can't be read is never treated as empty:
every quarantine change is refused and the problem is shown, so no record is lost or overwritten.
Moves into quarantine need a file system with stable file IDs (NTFS or ReFS), so that the moved
object can be recognised later.

If the item is on a drive with no quarantine folder (D:\\Games\\...), it can't be moved somewhere
recoverable, so it is left in place and reported; the Recycle Bin is not used as a fallback
because Windows silently deletes items that are too big for it.
"""
from __future__ import annotations

import json
import os
import re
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


class QuarantineDamaged(OSError):
    """The quarantine's records can't be read, or are missing while quarantined items or a backup
    are still there. Nothing may be written until they are repaired (docs/RECOVERY.md), or records
    of items still in quarantine would be lost."""
    def __init__(self, path: Path, why: str):
        self.path = path
        bak = path.with_name(path.name + ".bak")
        extra = f" A copy of the earlier records is in {bak.name} next to it." if bak.exists() else ""
        super().__init__(f"Nestsweep can't read its quarantine records ({path}: {why}). Nothing in quarantine was "
                         f"changed.{extra}")


def _has_payload(root: Path) -> bool:
    """Something that records could be about is still in this area: a non-empty item folder (named
    by a record id) or a staged folder. An empty item folder (a crash before its record was
    written) holds nothing to lose. If the area can't be listed, assume there is something."""
    try:
        for c in root.iterdir():
            if c.name.endswith(".purging") and _ID.match(c.name[:-8]):
                return True
            if _ID.match(c.name) and (not c.is_dir() or c.is_symlink() or any(c.iterdir())):
                return True
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _load(root: Path) -> list[dict]:
    """The records. [] only when there is no manifest AND nothing else that records could be about
    (no backup, no item folders). Missing-but-items-remain, unreadable or malformed:
    QuarantineDamaged. No access: PermissionError (callers decide, see _load_area)."""
    path = root / MANIFEST
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if path.with_name(MANIFEST + ".bak").exists() or _has_payload(root):
            raise QuarantineDamaged(path, "it is missing, but quarantined items or a backup of it are still there")
        return []
    except PermissionError:
        raise
    except OSError as e:
        raise QuarantineDamaged(path, str(e))
    return _parse(path, raw)


KINDS = ("folder", "shortcut")


def _record_problem(e) -> str | None:
    """Why a record can't be used, or None. The fields every safety decision relies on must be
    there and well formed. Records from earlier builds without an identity are legitimate (shown
    as unverifiable); an identity that is present must be well formed."""
    if not isinstance(e, dict):
        return "an entry isn't a record"
    if not (isinstance(e.get("id"), str) and _ID.match(e["id"])):
        return "a record has no valid id"
    for field in ("original", "stored"):
        if not (isinstance(e.get(field), str) and e[field].strip()):
            return f"a record has no {field} location"
    if not safety.valid_name(safety.leaf(e["original"])):
        return "a record's original location doesn't end in a valid name"
    if e.get("kind") not in KINDS:
        return "a record has an unknown kind"
    ident = e.get("ident")
    if ident is not None and not (isinstance(ident, list) and len(ident) >= 2 and
                                  all(isinstance(x, int) and not isinstance(x, bool) for x in ident)):
        return "a record's identity is malformed"
    if e.get("state") not in (None, "purging"):
        return "a record has an unknown state"
    return None


def _parse(path: Path, raw: bytes) -> list[dict]:
    """Bytes of a manifest -> its records, or QuarantineDamaged. The one check used both to read a
    manifest and before an existing one is copied over the backup."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise QuarantineDamaged(path, f"not valid ({e.__class__.__name__})")
    if not isinstance(data, list):
        raise QuarantineDamaged(path, "not a list of records")
    seen = set()
    for e in data:
        problem = _record_problem(e)
        if problem:
            raise QuarantineDamaged(path, problem)
        if e["id"] in seen:
            raise QuarantineDamaged(path, "two records have the same id")
        seen.add(e["id"])
    return data


def _load_area(root: Path) -> list[dict]:
    """How every operation reads an area. Your own area must be readable: any failure there is
    reported as damage. Only the machine area, when not running as administrator, may be
    unreadable (it is admin-only by design); that raises PermissionError and is skipped."""
    try:
        return _load(root)
    except PermissionError as e:
        if _is_machine(root) and not common.is_admin():
            raise
        raise QuarantineDamaged(root / MANIFEST, f"it can't be opened ({e.strerror or e})")


def _write_durable(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _save(root: Path, entries: list[dict]) -> None:
    """Flushed to disk before it replaces the manifest; the previous manifest is kept as .bak."""
    path = root / MANIFEST
    try:
        prev = path.read_bytes()
    except FileNotFoundError:
        prev = None
    if prev is not None:
        _parse(path, prev)              # never copy a manifest that doesn't validate over the backup
        _write_durable(path.with_name(MANIFEST + ".bak"), prev)
    _write_durable(path, json.dumps(entries, indent=1).encode("utf-8"))


def move_in(path: str, program: str, kind: str, size: int = 0, expect=None) -> dict:
    """Move `path` into quarantine. With `expect` (a file identity), only if it is still that
    object. Raises, leaving it in place, if that isn't possible."""
    if safety.is_reparse(path) or safety.is_protected_dir(path) or safety.is_inside_windows(path):
        raise PermissionError("protected location")
    if not safety.valid_name(safety.leaf(path)):
        raise PermissionError("its name can't be recorded unambiguously, so it was left in place")
    root = _root_for(path, create=True)
    if not safety.ntfs_volume(str(root)):
        raise OSError("Nestsweep only quarantines items on NTFS drives (where a moved item can be recognised "
                      "again), so it was left in place")
    # Exactly the check a later Put back applies: never accept what couldn't be put back.
    _check_destination(root, os.path.abspath(path))
    if _drive(str(root)) != _drive(path):
        raise OSError("it's on a different drive from Nestsweep's quarantine, so it couldn't be moved "
                      "somewhere it can be restored from. It was left in place.")
    is_dir = kind == "folder"
    pre = list(safety.file_identity(path, is_dir=is_dir))
    if expect is not None and not safety.same_identity(expect, pre, is_dir):
        raise safety.ChangedSinceScan(f"{path} changed since it was reviewed, so it was left alone")
    entry = {"id": uuid.uuid4().hex[:12], "original": os.path.abspath(path), "program": program, "kind": kind,
             "size": size, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "ident": pre[:2]}
    entries = _prune(root, _load_area(root))       # read (and refuse if damaged) before anything is created
    slot = root / entry["id"]
    slot.mkdir()
    stored = slot / safety.leaf(entry["original"])
    entry["stored"] = str(stored)
    # Recorded, identity included, before anything moves: whatever happens next, a moved item
    # always has a record that Put back and Delete for good accept.
    _save(root, entries + [entry])
    try:
        safety.move_by_handle(path, str(stored), expect=pre, is_dir=is_dir)
    except safety.MovedButUnverified as moved:
        # It left its place: the record stays, with where Windows says it went, for recovery.
        _save(root, entries + [dict(entry, where=moved.where)])
        raise
    except Exception:
        if not os.path.lexists(stored) and os.path.lexists(path):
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
        # pending (still at its original place) or malformed (no original): never moved, dropped.
        # missing (gone from both places) stays listed so the user sees it; purging always stays.
        if isinstance(e, dict) and e.get("stored") and e.get("state") != "purging" and \
                not os.path.lexists(str(e["stored"])) and \
                (not e.get("original") or os.path.lexists(str(e["original"]))):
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


def _staging(root: Path, entry_id: str) -> Path:
    """Where Delete for good moves an item before deleting it: built from the root and a valid id,
    outside the slot, so it can never be a name the item itself had."""
    return root / f"{entry_id}.purging"


def _slot_path(root: Path, e: dict) -> Path | None:
    """Where this record's item must be: built from the root, a valid id and the original name.
    Never the record's own `stored` text. None if the record can't name a slot."""
    eid, original = e.get("id"), str(e.get("original") or "")
    name = safety.leaf(original)
    if not (isinstance(eid, str) and _ID.match(eid)) or not safety.valid_name(name):
        return None
    return root / eid / name


def _exact_child(parent: Path, child: Path) -> bool:
    """After normalisation, `child` is a direct child of `parent` (nothing like "..", "." or a
    trailing dot can make it resolve anywhere else)."""
    p = os.path.normcase(os.path.abspath(parent))
    c = os.path.normcase(os.path.abspath(child))
    return os.path.dirname(c) == p and safety.valid_name(os.path.basename(c))


def _in_its_slot(root: Path, e: dict, candidate: Path) -> bool:
    """`candidate` is exactly the item inside this record's numbered slot, or exactly the legacy
    staging folder for this record, both directly inside the quarantine root."""
    eid = str(e.get("id") or "")
    if not _ID.match(eid):
        return False
    slot = root / eid
    if os.path.normcase(os.path.abspath(candidate)) == os.path.normcase(os.path.abspath(_staging(root, eid))):
        return _exact_child(root, candidate)
    expected = _slot_path(root, e)
    return expected is not None and _exact_child(root, slot) and _exact_child(slot, candidate) and \
        os.path.normcase(os.path.abspath(candidate)) == os.path.normcase(os.path.abspath(expected))


def _slot_ok(root: Path, e: dict) -> bool:
    expected = _slot_path(root, e)
    stored = str(e.get("stored") or "")
    return expected is not None and bool(stored) and \
        os.path.normcase(os.path.abspath(stored)) == os.path.normcase(os.path.abspath(expected))


def state_of(root: Path, e: dict) -> str:
    """One state per record, from the same checks restore and purge apply (_checked_stored)."""
    if e.get("state") == "purging":
        return "purging" if _show_target(root, e, any_area=True) else "missing"
    stored = str(e.get("stored") or "")
    if stored and os.path.lexists(stored):
        if not e.get("ident"):
            return "unverifiable"
        try:
            _checked_stored(root, e)
            return "intact"
        except PermissionError:
            return "changed"
    if os.path.lexists(str(e.get("original") or "")):
        return "pending"
    return "missing"


def _show_target(root: Path, e: dict, any_area: bool = False) -> str | None:
    """What Show in folder may open: only the personal quarantine (the machine area is admin-only;
    browsing it in Explorer invites a permission change), only this record's own slot item or
    staged folder (both built from root and id), and only through plain folders."""
    if not any_area and _is_machine(root):
        return None
    eid = e.get("id")
    if not (isinstance(eid, str) and _ID.match(eid)) or safety.is_reparse(str(root)):
        return None
    slot = root / eid
    for candidate in (_slot_path(root, e), _staging(root, eid)):
        if candidate is None or not os.path.lexists(candidate) or safety.is_reparse(str(candidate)):
            continue
        if candidate.parent == slot and (not slot.is_dir() or safety.is_reparse(str(slot))):
            continue
        if not _plain_path(str(candidate)) or not _in_its_slot(root, e, candidate):
            continue                     # a link on the way, or not exactly this record's own item
        return str(candidate)
    return None


def _actions(root: Path, e: dict, state: str) -> dict:
    eid = str(e.get("id"))
    return {"restorable": state == "intact",
            "deletable": state == "intact" and e.get("kind") != "folder",
            "showable": _show_target(root, e) is not None,
            "forgettable": state in ("pending", "missing") and not os.path.lexists(_staging(root, eid))}


def list_items() -> dict:
    """{"items": [...], "damaged": [message, ...]}. A damaged manifest is reported, never shown as
    an empty quarantine. Another account's admin-only quarantine that can't be read is skipped."""
    out, damaged = [], []
    for root, where in ((user_root(), "user"), (machine_root(), "machine")):
        try:
            entries = _load_area(root)
        except QuarantineDamaged as e:
            damaged.append(str(e))
            continue
        except PermissionError:
            continue
        for e in entries:
            if not (isinstance(e.get("id"), str) and _ID.match(e["id"])):
                continue
            state = state_of(root, e)
            out.append({k: e.get(k) for k in ("id", "original", "program", "kind", "size", "time", "where")}
                       | {"where_area": where, "state": state} | _actions(root, e, state))
    return {"items": out, "damaged": damaged}


def _find(entry_id: str) -> tuple[Path, list[dict], dict]:
    if not isinstance(entry_id, str) or not _ID.match(entry_id):
        raise FileNotFoundError("That item isn't in quarantine any more.")
    for root in (user_root(), machine_root()):
        try:
            entries = _load_area(root)
        except PermissionError:
            continue
        for e in entries:
            if isinstance(e, dict) and e.get("id") == entry_id:
                if _is_machine(root):
                    _require_machine_trust()
                return root, entries, e
    raise FileNotFoundError("That item isn't in quarantine any more.")


def _checked_stored(root: Path, e: dict) -> Path:
    """The stored item must sit directly in this record's own slot and be the object moved in."""
    expected = _slot_path(root, e)
    if expected is None or not _slot_ok(root, e) or not _in_its_slot(root, e, expected):
        raise PermissionError("the quarantine record doesn't match its own slot, so it was left alone")
    slot, stored = expected.parent, expected
    if safety.is_reparse(str(slot)) or safety.is_reparse(str(stored)) or not os.path.lexists(stored):
        raise PermissionError("the quarantined item isn't a plain file or folder any more")
    ident = e.get("ident")
    try:
        now = list(safety.file_identity(str(stored), is_dir=e.get("kind") == "folder")[:2])
    except OSError:
        now = None
    if not ident or now != list(ident)[:2]:
        raise PermissionError("the quarantined item isn't the one that was moved in, so it was left alone")
    return stored


def _plain_path(path: str) -> bool:
    """The path resolves to itself: no junction or link anywhere on it (above the quarantine root
    included). The rule intake, put back and Show in folder all apply."""
    return bool(path) and os.path.normcase(safety.norm(path)) == \
        os.path.normcase(os.path.abspath(safety.long_path(path))).rstrip("\\/")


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
    if not parent or not _plain_path(parent) or safety.is_reparse(parent):
        raise PermissionError("a folder on the way back is a link, so nothing was put back")


def restore(entry_id: str) -> str:
    """Put an item back where it was. Refuses if something already exists there."""
    root, entries, e = _find(entry_id)
    state = state_of(root, e)
    if state != "intact":
        raise PermissionError({
            "purging": "This item can't be put back: deleting it had already started, so parts of it may be gone.",
            "changed": "What is in quarantine now isn't the item that was moved in, so nothing was put back.",
            "unverifiable": "This record can't be checked against the item, so nothing was put back.",
        }.get(state, "This item isn't in quarantine any more, so there is nothing to put back."))
    stored = _checked_stored(root, e)
    original = e["original"]
    _check_destination(root, original)
    if os.path.lexists(original):
        raise FileExistsError(f"{original} exists again, so the old copy wasn't put back over it.")
    os.makedirs(os.path.dirname(original), exist_ok=True)
    _check_destination(root, original)        # again, now that the folders exist
    safety.move_by_handle(str(stored), original, expect=list(e["ident"])[:2], is_dir=e.get("kind") == "folder")
    try:
        stored.parent.rmdir()
    except OSError:
        pass
    _save(root, [x for x in entries if not (isinstance(x, dict) and x.get("id") == entry_id)])
    common.journal_add("quarantine", entry_id, "restore", e)
    return original


def _delete_record(root: Path, entry_id: str) -> None:
    _save(root, [x for x in _load_area(root) if x.get("id") != entry_id])


def _delete_file_bound(stored: Path, slot: Path, ident) -> None:
    """Delete exactly the checked file: it is opened, its location (inside its own slot) and
    identity are read from that handle, and the delete is set on the same handle."""
    if os.name == "nt":
        safety.delete_inside(str(stored), safety.folder_id(str(slot)), is_dir=False, expect=list(ident)[:2])
        return
    # development and tests off Windows
    if safety.is_reparse(str(stored)) or list(safety.file_identity(str(stored))[:2]) != list(ident)[:2]:
        raise safety.ChangedSinceScan(f"{stored} isn't the item that was moved in, so it was left alone")
    os.remove(stored)


def purge(entry_id: str) -> None:
    """Delete a quarantined file or shortcut for good, in one step bound to the checked object.
    The record exists before the delete and is removed only after it (if a crash comes between,
    the record shows "no longer in quarantine" and can be forgotten). Folders are refused."""
    root, entries, e = _find(entry_id)
    if e.get("kind") == "folder":
        raise PermissionError("Nestsweep 1.0.5 doesn't permanently delete quarantined folders. Use Show in folder "
                              "and delete it in Explorer if you're sure; then Forget its record here.")
    if state_of(root, e) != "intact":
        raise PermissionError("This item isn't the one that was moved in, or isn't in quarantine any more, so "
                              "nothing was deleted.")
    stored = _checked_stored(root, e)
    slot = root / entry_id
    _delete_file_bound(stored, slot, e["ident"])
    try:
        if slot.is_dir() and not safety.is_reparse(str(slot)):
            slot.rmdir()
    except OSError:
        pass
    _delete_record(root, entry_id)
    common.journal_add("quarantine", entry_id, "purge", e)


def forget(entry_id: str) -> None:
    """Drop the record of an item that isn't stored any more (pending or missing). Never deletes
    anything but this record's own empty slot."""
    root, entries, e = _find(entry_id)
    if not _actions(root, e, state_of(root, e))["forgettable"]:
        raise PermissionError("Only records of items that are no longer stored can be forgotten.")
    slot = root / entry_id
    try:
        if slot.is_dir() and not safety.is_reparse(str(slot)) and not any(slot.iterdir()):
            slot.rmdir()
    except OSError:
        pass
    _delete_record(root, entry_id)
    common.journal_add("quarantine", entry_id, "forget", e)


def location(entry_id: str) -> str:
    """What Show in folder opens (see _show_target). Refused for the machine area."""
    root, _, e = _find(entry_id)
    if _is_machine(root):
        raise PermissionError("Show in folder isn't available for items in the protected (machine-wide) quarantine. "
                              "Use Put back.")
    target = _show_target(root, e)
    if not target:
        raise FileNotFoundError("That item isn't in its quarantine folder any more.")
    return target
