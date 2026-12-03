"""Self-update from GitHub Releases, trusted only through a signed release manifest.

Trust model (1.0.5 onward)
  Every release carries Nestsweep.release.json: a manifest naming the app, channel, version, tag,
  the exe's SHA-256 and size, the minimum safe version and the release notes, signed with Ed25519
  by a key that only exists on the maintainer's PC (tools/release_sign.py). This copy ships the
  public half (PUBLIC_KEYS). GitHub is only the delivery channel: a release whose manifest doesn't
  verify is ignored, and the downloaded exe must match the manifest's hash and size exactly. Someone
  who gets into the GitHub account or the build pipeline still can't get an exe installed.

Downgrades and stale releases
  Only a manifest newer than the running version can be installed, and never one older than the
  newest manifest this PC has already verified (update_highest_seen), so an old signed release
  can't be replayed as "the latest".

Mandatory safety updates
  The highest min_safe_version ever verified is remembered (update_min_safe). While the running
  version is below it, changes stay locked in the backend (Api._gate), even offline and even after a
  failed install; scans and undo/recovery features keep working.

Replacing the running copy
  A running exe can't be overwritten, but Windows lets it be renamed: the running copy becomes
  Nestsweep.exe.old and the new file takes its place. The whole update is a small durable state
  machine (staged -> swapped -> launched -> committed), described where it is implemented below,
  with one recovery function that every start runs. Every crash point resolves without blocking
  updates for good or removing the last working executable.
  In-app updates run only without administrator rights, so the old and new copies always share
  the same profile (and the new one is never started across accounts).

Nestsweep.exe.sha256 is still published, but only for copies older than 1.0.5, which can't check
signatures. This version never uses it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

from . import __version__, common

REPO = "afkbirdgames/nestsweep"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
# Downloads must start at this repo's own release files; GitHub then redirects to its file hosts.
RELEASE_DOWNLOAD = f"https://github.com/{REPO}/releases/download/"
ALLOWED_REDIRECT_HOSTS = ("https://github.com/", "https://objects.githubusercontent.com/",
                          "https://release-assets.githubusercontent.com/")
EXE_ASSET = "Nestsweep.exe"
SUM_ASSET = "Nestsweep.exe.sha256"          # legacy: for pre-1.0.5 copies only
MANIFEST_ASSET = "Nestsweep.release.json"
CHANNEL = "stable"
MAX_EXE_BYTES = 200 * 1024 * 1024
MIN_EXE_BYTES = 1_000_000
MAX_MANIFEST_BYTES = 64 * 1024
HEALTH_TIMEOUT = 180                         # seconds the old copy waits for the new one to start

# Ed25519 public keys allowed to sign releases: {key id: base64 of the raw 32-byte key}.
# Generate with `python tools/release_sign.py keygen` and paste its output line here.
# While this is empty no update is ever offered, and the release build refuses to run.
PUBLIC_KEYS: dict[str, str] = {}


class ManifestError(ValueError):
    """The release manifest is missing, unsigned, signed by an unknown key, or malformed."""


class UpdateRequired(RuntimeError):
    """A mandatory safety update is known and not installed; changes are locked until it is."""


def parse_version(tag: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (tag or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def key_id(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()[:16]


def _release_file(url: str | None) -> bool:
    # GitHub owner/repo names aren't case-sensitive, so neither is this check.
    return isinstance(url, str) and url.lower().startswith(RELEASE_DOWNLOAD.lower()) and ".." not in url


# ---------------------------------------------------------------- downloads

class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Check every redirect target before it is followed, not just the final address."""
    def __init__(self, allowed: tuple[str, ...]):
        super().__init__()
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(self.allowed):
            raise ValueError(f"update download tried to redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _get(url: str, timeout: float, limit: int) -> bytes:
    if url != LATEST_API and not _release_file(url):
        raise ValueError(f"unexpected update URL {url}")
    allowed = ("https://api.github.com/",) if url == LATEST_API else ALLOWED_REDIRECT_HOSTS
    opener = urllib.request.build_opener(_CheckedRedirects(allowed))
    req = urllib.request.Request(url, headers={"User-Agent": f"Nestsweep/{__version__}",
                                               "Accept": "application/vnd.github+json, application/octet-stream"})
    with opener.open(req, timeout=timeout) as r:
        if not r.geturl().startswith(allowed):
            raise ValueError(f"update download was redirected to {r.geturl()}")
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("update download is larger than expected")
    return data


# ---------------------------------------------------------------- persisted state

class State:
    """Update facts remembered between launches (in the settings table). Tests pass a dict."""
    def __init__(self, store: dict | None = None):
        self.store = store

    def get(self, key, default=None):
        if self.store is not None:
            return self.store.get(key, default)
        return common.setting_get(key, default)

    def set(self, key, value) -> None:
        if self.store is not None:
            self.store[key] = value
        else:
            common.setting_set(key, value)

    def raise_version(self, key: str, version: str) -> None:
        """Remember `version` only if it is higher than what is stored (these never go down)."""
        cur = parse_version(self.get(key) or "")
        new = parse_version(version)
        if new and (cur is None or new > cur):
            self.set(key, ".".join(map(str, new)))


# ---------------------------------------------------------------- manifest

def verify_manifest(data: bytes, keys: dict[str, str] | None = None) -> dict:
    """Check the signature over the manifest's exact payload bytes, then its contents.
    Returns the payload. Raises ManifestError for anything unexpected."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    keys = PUBLIC_KEYS if keys is None else keys
    if not keys:
        raise ManifestError("this copy of Nestsweep has no release key, so it can't verify updates")
    try:
        env = json.loads(data)
        payload_bytes = base64.b64decode(env["payload"], validate=True)
        sig = base64.b64decode(env["signature"], validate=True)
        kid = env["key_id"]
        fmt = env["format"]
    except (ValueError, KeyError, TypeError) as e:
        raise ManifestError(f"the release manifest is unreadable ({e})")
    if fmt != 1:
        raise ManifestError("the release manifest uses an unknown format")
    if kid not in keys:
        raise ManifestError("the release is signed with a key this copy doesn't trust")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[kid])).verify(sig, payload_bytes)
    except (InvalidSignature, ValueError):
        raise ManifestError("the release manifest's signature doesn't verify")
    try:
        p = json.loads(payload_bytes)
        exe = p["exe"]
        ok = (p["format"] == 1 and p["app"] == "nestsweep" and p["channel"] == CHANNEL
              and parse_version(p["version"]) and p["tag"] == "v" + p["version"]
              and parse_version(p["min_safe_version"])
              and parse_version(p["min_safe_version"]) <= parse_version(p["version"])
              and exe["name"] == EXE_ASSET and re.fullmatch(r"[0-9a-f]{64}", exe["sha256"])
              and isinstance(exe["size"], int) and MIN_EXE_BYTES < exe["size"] <= MAX_EXE_BYTES
              and isinstance(p.get("notes", ""), str))
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise ManifestError("the signed release manifest has unexpected contents")
    return p


def release_info(release: dict, current: str = __version__, fetch=None, state: State | None = None) -> dict:
    """Turn a GitHub release (plus its signed manifest, fetched with `fetch(url)`) into what the
    UI needs. Raises ManifestError when the release can't be trusted."""
    state = state or State()
    cur = parse_version(current)
    if release.get("draft") or release.get("prerelease"):
        raise ManifestError("the latest release is a draft or pre-release")
    # Only this repo's own release files count (a release can't point the updater anywhere else).
    assets = {a.get("name"): a.get("browser_download_url") for a in release.get("assets", [])
              if _release_file(a.get("browser_download_url"))}
    if not assets.get(MANIFEST_ASSET):
        raise ManifestError("the latest release isn't signed, so it was ignored")
    p = verify_manifest((fetch or (lambda u: _get(u, 30, MAX_MANIFEST_BYTES)))(assets[MANIFEST_ASSET]))
    if p["tag"] != release.get("tag_name"):
        raise ManifestError("the signed manifest belongs to a different release")
    if not assets.get(EXE_ASSET):
        raise ManifestError("the release has no Nestsweep.exe")
    latest = parse_version(p["version"])
    seen = parse_version(state.get("update_highest_seen") or "")
    if seen and latest < seen:
        raise ManifestError(f"GitHub is offering {p['version']}, older than {'.'.join(map(str, seen))} "
                            "which this PC has already seen, so it was ignored")
    state.raise_version("update_highest_seen", p["version"])
    state.raise_version("update_min_safe", p["min_safe_version"])
    available = bool(cur and latest > cur)
    return {
        "current": current,
        "latest": p["version"],
        "available": available,
        "required": known_requirement(current, state) is not None,
        "verified": True,
        "notes": p.get("notes", "")[:4000],
        "page": release.get("html_url") or f"https://github.com/{REPO}/releases/latest",
        "exe_url": assets[EXE_ASSET],
        "sha256": p["exe"]["sha256"],
        "size": p["exe"]["size"],
        "can_install": common.FROZEN,
    }


def known_requirement(current: str = __version__, state: State | None = None) -> str | None:
    """The minimum safe version this PC knows about, if the running copy is below it."""
    state = state or State()
    need = parse_version(state.get("update_min_safe") or "")
    cur = parse_version(current)
    return ".".join(map(str, need)) if need and cur and cur < need else None


def check(timeout: float = 8, state: State | None = None) -> dict:
    """Never raises. Offline or an untrustworthy release means nothing new is offered, but a
    mandatory update this PC already verified stays required."""
    state = state or State()
    try:
        rel = json.loads(_get(LATEST_API, timeout, 1_000_000))
        return release_info(rel, __version__, lambda u: _get(u, timeout, MAX_MANIFEST_BYTES), state)
    except Exception as e:
        need = known_requirement(__version__, state)
        return {"current": __version__, "latest": need, "available": False, "verified": False,
                "required": need is not None, "error": str(e),
                "page": f"https://github.com/{REPO}/releases/latest", "can_install": False}


# ---------------------------------------------------------------- verification

def _signer(path: str) -> tuple[str, str]:
    """(status, signer subject) from Windows' own Authenticode check."""
    out = common.powershell(
        "$s = Get-AuthenticodeSignature -LiteralPath $env:NS_P;"
        " [pscustomobject]@{ S = [string]$s.Status; N = [string]$s.SignerCertificate.Subject } | ConvertTo-Json -Compress",
        args={"p": path}, timeout=60)
    d = json.loads(out.strip() or "{}")
    return d.get("S", ""), d.get("N", "")


def verify(new_exe: Path, sha256: str, size: int, current_exe: str | None) -> None:
    """Raise unless the file on disk is exactly the exe the signed manifest describes. If the
    running copy is Authenticode-signed, the new one must be signed by the same publisher too."""
    data = new_exe.read_bytes()
    if len(data) != size or data[:2] != b"MZ":
        raise ValueError("the download isn't the Windows program the release describes")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("the download doesn't match the signed release, so it wasn't installed")
    if current_exe:
        cur_status, cur_signer = _signer(current_exe)
        if cur_status == "Valid":
            new_status, new_signer = _signer(str(new_exe))
            if new_status != "Valid" or new_signer != cur_signer:
                raise ValueError("the download isn't signed by the same publisher, so it wasn't installed")


# ---------------------------------------------------------------- install

def old_path(exe: Path) -> Path:
    return exe.with_name(exe.name + ".old")


def failed_path(exe: Path) -> Path:
    return exe.with_name(exe.name + ".failed")


# ================================================================ the update transaction
#
# One durable record, State key "update_pending", written with synchronous SQLite commits:
#   {txn, from, to, exe, old, tmp, phase, watcher: {pid, created}, time}
#
# Phases, in order (every arrow is "file operation, then record write", or the reverse, chosen so
# that a crash between the two is resolved by recover() below):
#
#   staged     the verified download is at `tmp`; nothing renamed yet
#   swapped    exe -> exe.old, then tmp -> exe        (the running old copy keeps working)
#   launched   the new copy was started, told its txn, and handed the instance lock
#   committed  the watcher saw the new copy's acknowledgement; exe.old may now be removed
#   (cleared)  exe.old removed, record deleted
#
#   rollback, from swapped/launched: the new copy is stopped, exe.old replaces exe in one atomic
#   rename, the record is deleted and "update_failed" set.
#
# Invariants (round 6), enforced below and tested in tests/test_interruption.py:
#   1. The record is never deleted until the previous version is verifiably back at the main path
#      (the file there hashes to the previous exe's SHA-256, recorded at install time:
#      _previous_in_place), or a new build running from the main path has passed its self-check.
#      Which version is *running* is never taken as proof of what is on disk.
#   2. exe.old is never removed before the build at the main path has passed its self-check
#      (Api.app_ready). Nothing before that point (install preflight included) removes it.
#   3. A rollback moves no file without holding the single-instance lock; if it can't get the
#      lock it stops and leaves files and record as they are.
#   4. A watcher whose state can't be read stays "unknown": it is never assumed gone, however long
#      ago the update started.
#
# recover() looks only at the record, the version that is running and the path it runs from:
#   * previous version running from the main path AND the file there is the previous exe
#     (_previous_in_place): the update never took effect or was undone. Clear the record.
#   * new version at the main path, self-checked (healthy=True), watcher verifiably gone: remove
#     exe.old, then the record. If exe.old can't be removed the record stays for the next start.
#   * exe.old running and exe missing (crash between the renames): rename itself back, then clear.
#   * anything else is left as it is; a new update is refused meanwhile.
# Failures before Python or the window can run can't be recovered automatically: docs/RECOVERY.md
# is the tested manual procedure, starting from a broken shortcut.

TXN_ENV = "NESTSWEEP_UPDATE_TXN"


def _same_path(a: str, b: str) -> bool:
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _record(state: State) -> dict | None:
    r = state.get("update_pending")
    return r if isinstance(r, dict) and r.get("txn") and r.get("exe") and r.get("old") else None


def _set_phase(state: State, txn: str, phase: str) -> bool:
    r = _record(state)
    if not r or r["txn"] != txn:
        return False
    r["phase"] = phase
    state.set("update_pending", r)
    return True


def _owns(pending: dict, state: State) -> bool:
    """`pending` is still the install's active transaction (checked before touching any file)."""
    r = _record(state)
    return bool(r) and bool(pending.get("txn")) and r["txn"] == pending.get("txn")


def _remove_download(r: dict) -> None:
    """The record's own leftover download, only if it looks like one of ours, next to the exe."""
    tmp = r.get("tmp") or ""
    if tmp and os.path.basename(tmp).startswith(".nestsweep-update-") and \
            _same_path(os.path.dirname(tmp), os.path.dirname(r["exe"])):
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _watcher_gone(r: dict) -> bool:
    """Only a verified "gone" counts. "unknown" stays unknown (invariant 4)."""
    w = r.get("watcher") or {}
    return common.process_state(w.get("pid"), w.get("created")) == "gone"


def _previous_in_place(r: dict) -> bool:
    """Positive proof that the previous version is back: the file at the main path hashes to the
    SHA-256 recorded for it before the swap. The only test any code uses before clearing the
    record on that ground (invariant 1)."""
    cur = Path(str(r.get("exe") or ""))
    want = r.get("from_sha256")
    return bool(want) and cur.is_file() and not cur.is_symlink() and _sha256_file(cur) == want


def _old_is_previous(r: dict) -> bool:
    """exe.old is verifiably the previous exe: same SHA-256 as recorded before the swap. Checked
    before anything acts on it (rollback, self-restore, finishing)."""
    old = Path(str(r.get("old") or ""))
    want = r.get("from_sha256")
    return bool(want) and old.is_file() and not old.is_symlink() and _sha256_file(old) == want


def _retire_failed(state: State, exe: str) -> None:
    """Remove Nestsweep.exe.failed only if a rollback recorded it (its path and hash) before moving
    the failed build there. Any other .failed is left alone: it may be someone's only copy."""
    info = state.get("update_failed_file")
    failed = failed_path(Path(exe))
    if not isinstance(info, dict) or not _same_path(str(info.get("path") or ""), str(failed)):
        return
    try:
        if not failed.exists():
            state.set("update_failed_file", None)
        elif failed.is_file() and not failed.is_symlink() and info.get("sha256") and \
                _sha256_file(failed) == info["sha256"]:
            failed.unlink()
            state.set("update_failed_file", None)
    except OSError:
        pass


def _remove_stray_downloads(folder: Path, keep: str = "") -> None:
    """Our own temporary download names, left by a crash before the record was written. Never the
    working exe (that is Nestsweep.exe or Nestsweep.exe.old)."""
    try:
        for f in folder.glob(".nestsweep-update-*.exe"):
            if f.is_file() and not f.is_symlink() and not _same_path(str(f), keep):
                try:
                    f.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def swap(current_exe: Path, new_exe: Path) -> Path:
    """exe -> exe.old, then new -> exe. If the second rename fails the first is undone."""
    old = old_path(current_exe)
    os.replace(current_exe, old)          # renaming a running exe is allowed on Windows
    try:
        os.replace(new_exe, current_exe)
    except OSError:
        os.replace(old, current_exe)      # put the working copy back
        raise
    return old


def install(info: dict, progress=None, state: State | None = None) -> str:
    """Download, verify, stage and swap in the new version. Returns the path to start."""
    state = state or State()
    if not common.FROZEN:
        raise RuntimeError("Running from source: update with git pull instead.")
    if common.is_admin():
        raise PermissionError("Nestsweep updates itself only when it isn't running as administrator. Close it "
                              "and open it normally, then install the update.")
    # One update at a time. Nothing destructive happens here (invariant 2): a leftover record is
    # only cleared when the previous version is plainly back at the main path.
    left = recover(state, healthy=False)
    if left is not None:
        if not _same_path(str(left.get("exe") or sys.executable), sys.executable):
            raise RuntimeError(f"An update of the Nestsweep at {left.get('exe')} hasn't finished. Start that copy once, "
                               "then try again.")
        raise RuntimeError(f"The previous update of the Nestsweep in {Path(sys.executable).parent} is still being "
                           "finished. Restart Nestsweep, then try again. If this keeps happening, see \"If Nestsweep "
                           "won't start or update\" on its GitHub page.")
    me = os.getpid()
    me_created = common.process_created(me)
    if me_created is None:
        raise RuntimeError("Nestsweep couldn't identify its own process, so it can't safely watch an update. "
                           "Download the new version from its GitHub page instead.")
    if not (info.get("available") and info.get("verified") and _release_file(info.get("exe_url"))
            and re.fullmatch(r"[0-9a-f]{64}", str(info.get("sha256") or ""))
            and isinstance(info.get("size"), int) and MIN_EXE_BYTES < info["size"] <= MAX_EXE_BYTES):
        raise RuntimeError("No verified update is available.")
    current = Path(sys.executable)
    old = old_path(current)
    if old.exists() or failed_path(current).exists():
        name = old.name if old.exists() else failed_path(current).name
        raise RuntimeError(f"{name} is next to Nestsweep in {current.parent}. It may be a previous working copy, so "
                           "Nestsweep won't replace it. Move it to another folder to keep it, then try again.")
    from_sha = _sha256_file(current)
    if not from_sha:
        raise RuntimeError("Nestsweep couldn't read its own file, so it couldn't check later that it was put back. "
                           "Download the new version from its GitHub page instead.")
    _remove_stray_downloads(current.parent)
    if progress:
        progress(f"Downloading Nestsweep {info['latest']}")
    data = _get(info["exe_url"], 300, MAX_EXE_BYTES)
    if len(data) != info["size"] or hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise ValueError("the download doesn't match the signed release, so it wasn't installed")
    # Written next to the running exe so the swap is a same-folder rename.
    try:
        fd, tmp = tempfile.mkstemp(prefix=".nestsweep-update-", suffix=".exe", dir=current.parent)
    except OSError:
        raise PermissionError(f"Nestsweep can't write to {current.parent}. Download the new version from "
                              f"{info.get('page')} instead.")
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if progress:
            progress("Checking the download")
        verify(tmp_path, info["sha256"], info["size"], str(current))
        txn = uuid.uuid4().hex
        state.set("update_pending", {"txn": txn, "from": __version__, "to": info["latest"], "exe": str(current),
                                     "old": str(old), "tmp": str(tmp_path), "phase": "staged", "time": time.time(),
                                     "sha256": info["sha256"], "from_sha256": from_sha,
                                     # the process that will watch this update (this one), exactly
                                     "watcher": {"pid": me, "created": me_created}})
        try:
            swap(current, tmp_path)
        except Exception:
            # Clear the record only if the previous exe is verifiably back (invariant 1). If both
            # the second rename and its undo failed, the record stays for recovery.
            if _previous_in_place(state.get("update_pending") or {}) and not old.exists():
                state.set("update_pending", None)
            raise
        _set_phase(state, txn, "swapped")
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    return str(current)


def start_new_version(exe: str, state: State | None = None):
    """Start the swapped-in copy for the pending transaction. If that fails, put the previous
    version back right away and raise, so the update never ends with nobody watching it."""
    state = state or State()
    pending = _record(state) or {}
    try:
        proc = relaunch(exe, txn=pending.get("txn"))
    except Exception:
        if pending:
            rollback(pending, None, state, launch=False)
            state.set("update_failed", None)    # reported right now, not again at the next start
        raise
    if pending:
        _set_phase(state, pending["txn"], "launched")
    return proc


def relaunch(exe: str, txn: str | None = None):
    """Start `exe` as an independent Nestsweep (fresh PyInstaller environment, so it extracts its
    own files instead of reusing this process's). If this process holds the single-instance lock it
    is handed straight to the new process (an inherited handle), so no other copy can start in
    between; with `txn` the new process is told which update it is the result of."""
    from .__main__ import fresh_env
    if common.is_admin():
        raise PermissionError("not restarting across accounts from an elevated copy")
    env = fresh_env()
    env.pop(TXN_ENV, None)
    env.pop(common.LOCK_ENV, None)
    if txn:
        env[TXN_ENV] = txn
    flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    lock = common.instance_lock_handle()
    kw = {}
    if lock:
        os.set_handle_inheritable(lock, True)
        env[common.LOCK_ENV] = str(lock)
        kw["startupinfo"] = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [lock]})
    proc = subprocess.Popen([exe], close_fds=True, creationflags=flags, cwd=os.path.dirname(exe), env=env, **kw)
    common.release_instance_lock()            # the new process holds its own copy of the lock now
    return proc


# ---------------------------------------------------------------- recovery

def recover(state: State | None = None, healthy: bool = False, exe: str | None = None, version: str | None = None,
            now=time.time) -> dict | None:
    """Resolve the update record from (record, running version, running path). Returns the record
    if it must stay, else None. healthy=True only after this copy passed its self-check; only then
    can exe.old be removed (invariant 2). See the invariants above."""
    state = state or State()
    exe = exe or sys.executable
    version = version or __version__
    raw = state.get("update_pending")
    r = _record(state)
    if raw is not None and not r:
        # Unusable record: kept unless this is a self-checked build with no fallback file beside it.
        if healthy and not old_path(Path(exe)).exists() and not failed_path(Path(exe)).exists():
            state.set("update_pending", None)
            return None
        return raw if isinstance(raw, dict) else {"exe": exe}
    if not r:
        if healthy:
            _retire_failed(state, exe)
        return None
    cur, old = Path(r["exe"]), Path(r["old"])
    if not _same_path(exe, str(cur)):
        if _same_path(exe, str(old)) and version == r.get("from") and not cur.exists():
            # A crash between the two renames left only exe.old: it puts itself back, then clears.
            if common.instance_lock_handle() is None or not _old_is_previous(r):
                return r
            os.replace(old, cur)
            if not _previous_in_place(r):
                return r
            _remove_download(r)
            state.set("update_pending", None)
            return None
        if healthy and not any(f.exists() for f in (cur, old, failed_path(cur))):
            state.set("update_pending", None)          # that install was moved or deleted: nothing there to restore
            return None
        return r                                       # another install's update: started there, finished there
    if version == r.get("from"):
        # The previous version is running; the record goes only if the file at the main path is
        # verifiably the previous exe (the running process may be an image that was renamed away).
        if not _previous_in_place(r):
            return r
        _remove_download(r)
        state.set("update_pending", None)
        return None
    if version == r.get("to") and healthy and _watcher_gone(r):
        return _finish(r, state)
    if version not in (r.get("from"), r.get("to")) and healthy:
        state.set("update_pending", None)              # a self-checked build installed by hand: files left alone
        return None
    return r


def _finish(r: dict, state: State) -> dict | None:
    """Remove the previous copy, then the record. If any file can't be removed the record stays
    and the next start tries again. Returns the record if it stayed."""
    if not _owns(r, state):
        return _record(state)
    cur = Path(r["exe"])
    if not _same_path(r["old"], str(old_path(cur))):
        return r                                       # not a record this code wrote: leave it
    # Only the verified previous exe is removed. Anything else named exe.old is left in place (the
    # record can go: a self-checked build is running); a later update asks for it to be moved.
    try:
        if old_path(cur).exists() and _old_is_previous(r):
            old_path(cur).unlink()
    except OSError:
        return r
    _remove_download(r)
    state.set("update_pending", None)
    return None


def recover_unhealthy(state: State | None = None, exe: str | None = None, version: str | None = None,
                      now=time.time, launch=True) -> bool:
    """Called when this copy failed its self-check (or never finished starting). If it is the new
    version of an unfinished update and the watcher is verifiably gone, put the previous version
    back now. Returns True if it did (the caller should then close its window)."""
    state = state or State()
    exe = exe or sys.executable
    version = version or __version__
    r = _record(state)
    if not r or version != r.get("to") or not _same_path(exe, r["exe"]) or r.get("phase") == "committed":
        return False
    if not old_path(Path(r["exe"])).exists() or not _watcher_gone(r):
        return False
    return rollback(r, None, state, launch=launch)


# The published Nestsweep.exe of every release whose updater left an unrecorded exe.old behind
# (SHA-256 as GitHub records it for the release asset). v1.0.0-v1.0.2 are no longer published.
LEGACY_OLD_SHA256 = {
    "bb7547955f0f870d5b7f575af31cec4bf9a2c9299eec9042be7dcfb6d65f8eb3",   # v1.0.3
    "54e40f25e190ac85350abf51e2e15ab2cd83c54b7d60e467b29b5639b308db78",   # v1.0.4
}


def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def retire_legacy_old(state: State | None = None, exe: str | None = None) -> bool:
    """1.0.3 and 1.0.4 updated without a transaction record and left Nestsweep.exe.old for the new
    version to remove. It is removed only when no transaction is recorded and the file is
    byte-for-byte one of those published releases. Anything else is left alone."""
    state = state or State()
    exe = exe or sys.executable
    if not common.FROZEN or state.get("update_pending") is not None:
        return False
    old = old_path(Path(exe))
    if not old.is_file() or old.is_symlink() or _sha256_file(old) not in LEGACY_OLD_SHA256:
        return False
    try:
        old.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- health check, commit, rollback

def health_file() -> Path:
    return common.APP_DIR / "update-health.json"


def acknowledge(state: State | None = None, exe: str | None = None) -> bool:
    """Called by the new copy once it has fully started and checked itself. It writes the health
    acknowledgement for the transaction it was started for (its NESTSWEEP_UPDATE_TXN), nothing
    else; the waiting old process decides. A copy opened any other way doesn't acknowledge."""
    state = state or State()
    exe = exe or sys.executable
    txn = os.environ.pop(TXN_ENV, None)
    r = _record(state)
    if not (txn and r and r["txn"] == txn and r.get("to") == __version__ and _same_path(r["exe"], exe)):
        return False
    ack = {"txn": txn, "version": __version__, "pid": os.getpid(), "ppid": os.getppid(), "time": time.time()}
    try:
        tmp = health_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(ack), encoding="utf-8")
        os.replace(tmp, health_file())
    except OSError:
        return False               # no acknowledgement: the old process will roll back
    return True


def _acknowledged(pending: dict, proc=None) -> bool:
    """The health file acknowledges exactly this transaction, from the process we launched (a
    one-file exe runs Python in a child of the process Popen started, hence ppid)."""
    try:
        h = json.loads(health_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not pending.get("txn") or h.get("txn") != pending.get("txn") or h.get("version") != pending.get("to"):
        return False
    return proc is None or proc.pid in (h.get("pid"), h.get("ppid"))


def commit(pending: dict, state: State | None = None) -> None:
    """Run by the watcher after a valid acknowledgement. The watcher is running from exe.old, so
    it can't delete that file itself: it marks the update committed, and the next copy to start
    (recover) removes exe.old."""
    state = state or State()
    if _owns(pending, state):
        _set_phase(state, pending["txn"], "committed")


def watch_new_version(proc=None, state: State | None = None, timeout: float = HEALTH_TIMEOUT,
                      sleep=time.sleep, now=time.time, pending: dict | None = None) -> str:
    """Run by the old process after its window has closed, with its own copy of the transaction it
    started. Returns "ok" once the new version acknowledges, or puts the previous version back and
    returns "rolled_back". Commit and rollback both re-check that this is still the install's
    active transaction before doing anything."""
    state = state or State()
    pending = dict(pending) if pending else _record(state)
    if not pending:
        return "ok"
    deadline = now() + timeout
    while now() < deadline:
        if _acknowledged(pending, proc):
            commit(pending, state)
            return "ok"
        if proc is not None and proc.poll() is not None and not _acknowledged(pending, proc):
            break                 # the new copy exited without ever starting properly
        sleep(1)
    return "rolled_back" if rollback(pending, proc, state) else "pending"


def rollback(pending: dict, proc=None, state: State | None = None, launch=True) -> bool:
    """Put the previous version back. Returns True once it is back at the main path.

    The new copy is stopped first, then the single-instance lock is required (invariant 3): if it
    can't be had, nothing is moved and the record stays. exe.old then replaces exe in a single
    rename (if the new copy is somehow still running, it is renamed aside first). The record is
    deleted only once the previous version is at the main path (invariant 1)."""
    state = state or State()
    if not _owns(pending, state):
        return False             # another transaction is active now; its files aren't ours
    cur, old = Path(pending["exe"]), Path(pending["old"])
    if not _same_path(str(old), str(old_path(cur))):
        return False             # not a record this code wrote; touch nothing, keep it
    # Before stopping anything or renaming any file: exe.old must verifiably be the previous exe,
    # or (exe.old already gone) the previous exe must already be at the main path.
    if old.exists() or old.is_symlink():
        if not _old_is_previous(pending):
            return False         # unidentified exe.old: touch nothing, keep the record
    elif not _previous_in_place(pending):
        return False
    if proc is not None and proc.poll() is None:
        common.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], timeout=30)
        try:
            proc.wait(timeout=15)
        except Exception:
            pass
    if common.instance_lock_handle() is None and not common.acquire_instance_lock(wait=30):
        return False             # another Nestsweep is running: leave everything for the next start
    if not _owns(pending, state):
        return False             # someone else resolved it while we waited
    if old.exists() or old.is_symlink():
        # Verified again now that the lock is held, immediately before the replacement: exe.old may
        # have changed while we waited for the new copy to stop or for the lock.
        if not _old_is_previous(pending):
            return False
        try:
            os.replace(old, cur)                 # one step: the previous version is back
        except OSError:
            failed = failed_path(cur)            # the new copy is still running: move it aside first
            if failed.exists():
                return False                     # never overwrite an existing .failed; next start
            if not _old_is_previous(pending):
                return False
            # Provenance first, so a later healthy start can tell this .failed is ours to remove.
            state.set("update_failed_file", {"path": str(failed), "sha256": pending.get("sha256")})
            os.replace(cur, failed)
            if not _old_is_previous(pending):
                os.replace(failed, cur)          # undo: the new exe goes back where it was
                return False
            os.replace(old, cur)
    elif not _previous_in_place(pending):
        return False
    if not _previous_in_place(pending):
        return False                             # the previous exe isn't verifiably back: keep the record
    _remove_download(pending)
    state.set("update_failed", {"version": pending.get("to"), "time": time.time()})
    state.set("update_pending", None)
    if launch:
        relaunch(str(cur))       # hands over the lock
    return True
