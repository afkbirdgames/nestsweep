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
  Nestsweep.exe.old and the new file takes its place. The update is a recorded transaction
  (update_pending, with a random id) written *before* the swap. The new copy is started with a
  fresh PyInstaller environment, and if it can't be started the swap is undone on the spot. Once
  the new version has fully started and checked its own bundle (Api.app_ready) it writes a health
  acknowledgement naming the transaction it was started for. The old process waits in the
  background (watch_new_version); it alone commits the update (removes the old copy) once that
  acknowledgement arrives from the process it launched, and puts the previous version back if it
  doesn't. If the old process dies first, the next healthy start of the new version finishes the
  update after every deadline has passed (reconcile_stale). The single-instance lock is handed
  directly to the new process, so no other copy can slip in between.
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


def swap(current_exe: Path, new_exe: Path) -> Path:
    """Replace the running exe with the new one. Returns the path of the kept old copy."""
    old = old_path(current_exe)
    if old.exists():
        old.unlink()
    os.replace(current_exe, old)          # renaming a running exe is allowed on Windows
    try:
        os.replace(new_exe, current_exe)
    except OSError:
        os.replace(old, current_exe)      # put the working copy back
        raise
    return old


def install(info: dict, progress=None, state: State | None = None) -> str:
    """Download, verify and swap in the new version. Returns the path to start."""
    state = state or State()
    if not common.FROZEN:
        raise RuntimeError("Running from source: update with git pull instead.")
    if common.is_admin():
        raise PermissionError("Nestsweep updates itself only when it isn't running as administrator. Close it "
                              "and open it normally, then install the update.")
    # One update at a time per install: a second one can't start while another is unfinished.
    reconcile_stale(state)
    if state.get("update_pending"):
        raise RuntimeError("The previous update is still being finished. Restart Nestsweep in a few minutes, then "
                           "try again.")
    if not (info.get("available") and info.get("verified") and _release_file(info.get("exe_url"))
            and re.fullmatch(r"[0-9a-f]{64}", str(info.get("sha256") or ""))
            and isinstance(info.get("size"), int) and MIN_EXE_BYTES < info["size"] <= MAX_EXE_BYTES):
        raise RuntimeError("No verified update is available.")
    current = Path(sys.executable)
    if progress:
        progress(f"Downloading Nestsweep {info['latest']}")
    data = _get(info["exe_url"], 300, MAX_EXE_BYTES)
    if len(data) != info["size"] or hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise ValueError("the download doesn't match the signed release, so it wasn't installed")
    # Write next to the running exe so the final swap is a same-folder rename.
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
        # The transaction is on disk before anything is renamed, so a crash at any point leaves a
        # record of which copy is the previous one.
        me = os.getpid()
        state.set("update_pending", {"txn": uuid.uuid4().hex, "from": __version__, "to": info["latest"],
                                     "exe": str(current), "old": str(old_path(current)), "time": time.time(),
                                     # the process that will watch this update (this one), exactly
                                     "watcher": {"pid": me, "created": common.process_created(me)}})
        try:
            swap(current, tmp_path)
        except Exception:
            state.set("update_pending", None)
            raise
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
    pending = state.get("update_pending") or {}
    try:
        return relaunch(exe, txn=pending.get("txn"))
    except Exception:
        if pending:
            rollback(pending, None, state, launch=False)
            state.set("update_failed", None)    # reported right now, not again at the next start
        raise


TXN_ENV = "NESTSWEEP_UPDATE_TXN"


def relaunch(exe: str, txn: str | None = None):
    """Start `exe` as an independent Nestsweep (fresh PyInstaller environment, so it extracts its
    own files instead of reusing this process's). The single-instance lock is handed straight to
    the new process (an inherited handle), so no other copy can start in between; with `txn` the
    new process is also told which update it is the result of. Returns the Popen."""
    from .__main__ import fresh_env
    if common.is_admin():
        raise PermissionError("not restarting across accounts from an elevated copy")
    env = fresh_env()
    env.pop(TXN_ENV, None)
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


# ---------------------------------------------------------------- health check and rollback

def health_file() -> Path:
    return common.APP_DIR / "update-health.json"


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def acknowledge(state: State | None = None, exe: str | None = None) -> bool:
    """Called by the new copy once it has fully started and checked itself. It writes the health
    acknowledgement for the transaction it was started for (its NESTSWEEP_UPDATE_TXN), nothing
    else: committing the update and removing the previous copy is the waiting old process's job,
    after it has checked the acknowledgement came from the process it launched. A copy opened
    any other way doesn't acknowledge anything."""
    state = state or State()
    exe = exe or sys.executable
    txn = os.environ.pop(TXN_ENV, None)
    pending = state.get("update_pending")
    if not (txn and pending and pending.get("txn") == txn and pending.get("to") == __version__
            and _same_path(pending.get("exe", ""), exe)):
        return False
    ack = {"txn": txn, "version": __version__, "pid": os.getpid(), "ppid": os.getppid(), "time": time.time()}
    try:
        tmp = health_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(ack), encoding="utf-8")
        os.replace(tmp, health_file())
    except OSError:
        return False               # no acknowledgement: the old process will roll back
    return True


def _owns(pending: dict, state: State) -> bool:
    """`pending` is still the install's active transaction (checked before touching any file)."""
    cur = state.get("update_pending") or {}
    return bool(pending.get("txn")) and cur.get("txn") == pending.get("txn")


def commit(pending: dict, state: State | None = None) -> None:
    """Make the update final: remove the previous copy and the record. Only while `pending` is
    still the active transaction, and only for a record this code wrote for `pending['exe']`."""
    state = state or State()
    cur = Path(pending["exe"])
    if not _owns(pending, state) or not _same_path(pending.get("old", ""), str(old_path(cur))):
        return
    for leftover in (old_path(cur), cur.with_name(cur.name + ".failed")):
        try:
            if leftover.exists():
                leftover.unlink()
        except OSError:
            pass
    state.set("update_pending", None)


def reconcile_stale(state: State | None = None, exe: str | None = None, now=time.time) -> bool:
    """If the old process died before finishing (reboot, killed), its record outlives it. A copy of
    the new version that has itself fully started and passed its self-check then finishes the
    update, but only with evidence the watcher is gone (its exact process, id plus creation time,
    no longer runs), not just because time passed (a suspended PC or a clock change). Returns True
    if it committed."""
    state = state or State()
    exe = exe or sys.executable
    pending = state.get("update_pending")
    if not pending or now() - float(pending.get("time", now())) < HEALTH_TIMEOUT + 120:
        return False               # the watcher may still be deciding
    w = pending.get("watcher") or {}
    if common.process_alive(w.get("pid"), w.get("created")):
        return False               # still running: it decides
    if pending.get("to") != __version__ or not _same_path(pending.get("exe", ""), exe):
        return False
    commit(pending, state)
    return True


def retire_legacy_old(state: State | None = None, exe: str | None = None) -> bool:
    """Versions 1.0.2-1.0.4 updated without a transaction record and left Nestsweep.exe.old for the
    new version to remove once it had started. With no transaction recorded, a copy that has fully
    started and passed its self-check removes that leftover, as those versions expected."""
    state = state or State()
    exe = exe or sys.executable
    if not common.FROZEN or state.get("update_pending"):
        return False
    old = old_path(Path(exe))
    try:
        if old.is_file() and not _same_path(str(old), sys.executable):
            old.unlink()
            return True
    except OSError:
        pass
    return False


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


def watch_new_version(proc=None, state: State | None = None, timeout: float = HEALTH_TIMEOUT,
                      sleep=time.sleep, now=time.time, pending: dict | None = None) -> str:
    """Run by the old process after its window has closed, with its own copy of the transaction it
    started (`pending`). Returns "ok" once the new version reports healthy, or puts the previous
    version back and returns "rolled_back". Commit and rollback both re-check that this is still
    the install's active transaction before touching any file."""
    state = state or State()
    pending = dict(pending) if pending else state.get("update_pending")
    if not pending:
        return "ok"
    deadline = now() + timeout
    while now() < deadline:
        if _acknowledged(pending, proc):
            commit(pending, state)          # the watcher alone makes the update final
            return "ok"
        if proc is not None and proc.poll() is not None and not _acknowledged(pending, proc):
            break                 # the new copy exited without ever starting properly
        sleep(1)
    rollback(pending, proc, state)
    return "rolled_back"


def rollback(pending: dict, proc=None, state: State | None = None, launch=True) -> None:
    """Put the kept previous version back in place and start it."""
    state = state or State()
    cur, old = Path(pending["exe"]), Path(pending["old"])
    if not _owns(pending, state):
        return                   # another transaction is active now; its files aren't ours
    if not _same_path(str(old), str(old_path(cur))):
        state.set("update_pending", None)
        return                   # not a record this code wrote; touch nothing
    if proc is not None and proc.poll() is None:
        common.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], timeout=30)
    if not old.exists():
        state.set("update_pending", None)
        return                   # nothing to put back (removed by hand)
    failed = cur.with_name(cur.name + ".failed")
    try:
        if failed.exists():
            failed.unlink()
    except OSError:
        pass
    if cur.exists():
        os.replace(cur, failed)  # works even if the broken copy is somehow still running
    os.replace(old, cur)
    state.set("update_failed", {"version": pending["to"], "time": time.time()})
    state.set("update_pending", None)
    if launch:
        relaunch(str(cur))
