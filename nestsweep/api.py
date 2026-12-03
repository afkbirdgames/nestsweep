"""Bridge between the web UI (nestsweep/ui) and the cleaning engine.

pywebview exposes every public method of `Api` to JavaScript as
`window.pywebview.api.<name>(...)`, each returning a Promise. Calls run on their own
thread, so long scans don't freeze the window. Every method returns plain JSON:
`{"ok": true, "data": ...}` or `{"ok": false, "error": "...", "kind": "PermissionError"}`.

Changes to the PC go through @_changes, enforced here rather than only in the UI:
  * A known mandatory safety update locks every change except undo/recovery (waking programs,
    restoring a driver backup, switching back on what Nestsweep switched off, putting quarantined
    leftovers back). Before the first change of a session the update check is finished first, so
    a slow connection can't let a change slip through before the answer arrives.
  * One change at a time: a second one is refused while the first is still running.
"""
from __future__ import annotations

import ctypes
import functools
import json
import os
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import __version__, common, custom_clean, driver_updater, performance_optimizer as po, quarantine, \
    software_updater, startup_manager, uninstaller, updater, windows_update

GITHUB_URL = "https://github.com/afkbirdgames/nestsweep"
PLAN_LIFETIME = 15 * 60        # an approved cleanup plan must be used within 15 minutes


class BusyError(RuntimeError):
    pass


def self_check() -> None:
    """Everything a working build must have. Raises with what is missing."""
    here = Path(__file__).resolve().parent
    if not custom_clean.load_rules():
        raise FileNotFoundError("the cleaning rules are missing")
    for rel in ("ui/index.html", "ui/app.js", "ui/styles.css", "ui/icons.js"):
        if not (here / rel).is_file():
            raise FileNotFoundError(f"{rel} is missing from this copy")
    if common.FROZEN:
        import sys
        from .__main__ import bundle_mismatch
        if bundle_mismatch(getattr(sys, "_MEIPASS", None), __version__):
            raise RuntimeError("this copy is running on another version's files")


def _endpoint(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        try:
            return {"ok": True, "data": fn(self, *args, **kwargs)}
        except Exception as e:  # surfaced to the UI as a readable message
            traceback.print_exc()
            return {"ok": False, "error": str(e) or type(e).__name__, "kind": type(e).__name__}
    return wrapper


def _changes(recovery: bool = False):
    """Mark an endpoint that changes the PC. See the module docstring."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            self._gate(recovery)
            if not self._change_lock.acquire(blocking=False):
                raise BusyError("Nestsweep is still finishing another change. Try again when it's done.")
            try:
                return fn(self, *args, **kwargs)
            finally:
                self._change_lock.release()
        wrapper._changes = "recovery" if recovery else "change"
        return wrapper
    return deco


def _explorer() -> str:
    """Explorer by absolute path from the real Windows folder (GetSystemWindowsDirectoryW), never a bare
    name that Windows would search for in the app's own and current folders first."""
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buf, 260)
    if not n or n >= 260:
        raise OSError("couldn't find the Windows folder")
    exe = os.path.join(buf.value, "explorer.exe")
    if not os.path.isfile(exe):
        raise OSError("couldn't find Explorer")
    return exe


class Api:
    def __init__(self):
        self._window = None
        self._change_lock = threading.Lock()
        self._update: dict | None = None
        self._update_lock = threading.Lock()
        self._ready = False
        self._closing = False
        self._plans: dict[str, dict] = {}
        self.after_close = None          # run by app.main once the window has closed (update watch)
        self._cache: dict[str, dict] = {"un": {}, "lo": {}, "po": {}, "sm": {}, "su": {}, "du": {}}
        self._counts: dict[str, int | None] = {"startup_enabled": None, "updates": None, "asleep": None, "drivers": None}

    # ------------------------------------------------------------- plumbing

    def _attach(self, window) -> None:
        self._window = window

    def _progress(self, feature: str, text: str, pct: float | None = None) -> None:
        if self._window is None:
            return
        payload = json.dumps({"feature": feature, "text": text, "pct": pct})
        try:
            self._window.evaluate_js(f"window.nestsweep && window.nestsweep.onProgress({payload})")
        except Exception:
            pass

    # ------------------------------------------------------------- app

    @_endpoint
    def app_info(self):
        failed = common.setting_get("update_failed")
        if failed:
            common.setting_set("update_failed", None)       # shown once
        return {"name": "Nestsweep", "version": __version__, "admin": common.is_admin(),
                "other_user": common.is_admin() and common.elevated_as_other_user(),
                "data_dir": str(common.APP_DIR), "backup_dir": str(common.BACKUP_DIR),
                "frozen": common.FROZEN, "github": GITHUB_URL, "update_failed": failed}

    @_endpoint
    def app_ready(self):
        """The UI has fully started (data loaded, page drawn). This copy checks its own bundle and
        only then acknowledges a pending update; the waiting old process does the rest. If the check
        fails, no acknowledgement is written (the watcher rolls back), and if no watcher is left this
        copy puts the previous version back itself."""
        if not self._ready:
            try:
                self_check()
            except Exception:
                if updater.recover_unhealthy():
                    self._close_window()
                raise
            self._ready = True
            updater.acknowledge()                  # only for the transaction this process was started for
            updater.recover(healthy=True)          # finish an update whose watcher is gone
            updater.retire_legacy_old()            # the unrecorded exe.old a 1.0.3/1.0.4 update left
        return True

    def _close_window(self) -> None:
        threading.Timer(0.5, lambda: self._window and self._window.destroy()).start()

    # ------------------------------------------------------------- self-update and the safety gate

    def _update_info(self, refresh: bool = False) -> dict:
        """The latest check. A check that failed (offline) is retried after a minute, so a known
        required update becomes installable as soon as the connection is back."""
        with self._update_lock:
            stale = self._update is not None and self._update.get("error") and \
                time.time() - self._update.get("_at", 0) > 60
            if refresh or self._update is None or stale:
                self._update = dict(updater.check(), _at=time.time())
            return self._update

    def _gate(self, recovery: bool) -> None:
        if recovery or not common.FROZEN:     # from source: developers update with git
            return
        info = self._update_info()
        if info.get("required"):
            raise updater.UpdateRequired(
                f"Nestsweep {info.get('latest') or 'update'} is a required safety update. Install it to use this "
                "feature; scans and undo (waking programs, restoring backups) still work.")

    @_endpoint
    def update_status(self, refresh: bool = False):
        """Latest-release check, done once per launch unless refresh is asked for."""
        info = self._update_info(refresh)
        return {k: v for k, v in info.items() if k not in ("exe_url", "sha256", "_at")}

    @_endpoint
    def update_install(self):
        with self._update_lock:
            info = self._update if self._update and self._update.get("available") else dict(updater.check(), _at=time.time())
            self._update = info
        if not self._change_lock.acquire(blocking=False):
            raise BusyError("Wait for the current change to finish, then update.")
        try:
            exe = updater.install(info, progress=lambda m: self._progress("update", m))
            record = updater.State().get("update_pending")  # the watcher keeps its own copy
            proc = updater.start_new_version(exe)       # rolls back on the spot if it can't start
            # This process stays alive (window closed) until the new version acknowledges this
            # update, and puts this version back if it doesn't. The change lock is held until
            # the window closes, so nothing else can start in between.
            self.after_close = lambda: updater.watch_new_version(proc, pending=record)
            self._closing = True
        finally:
            if not getattr(self, "_closing", False):
                self._change_lock.release()
        threading.Timer(0.5, lambda: self._window and self._window.destroy()).start()
        return True

    @_endpoint
    def restart_as_admin(self):
        if common.relaunch_as_admin():
            threading.Timer(0.3, lambda: self._window and self._window.destroy()).start()
            return True
        return False

    @_endpoint
    def open_path(self, which: str):
        target = {"data": common.APP_DIR, "backups": common.BACKUP_DIR,
                  "drivers": driver_updater.BACKUP_DIR}.get(which)
        if target is None:
            raise ValueError(f"unknown folder {which!r}")
        if not os.path.isdir(target):
            raise FileNotFoundError("Nothing has been backed up there yet.")
        os.startfile(str(target))
        return True

    @_endpoint
    def licenses(self):
        """Nestsweep's license and the third-party notices bundled into the exe (see nestsweep.spec)."""
        here = Path(__file__).resolve().parent
        out = []
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES.txt"):
            for folder in (here, here.parent, here.parent / "generated"):
                f = folder / name
                if f.is_file():
                    out.append(f.read_text(encoding="utf-8", errors="replace"))
                    break
            else:
                raise FileNotFoundError(f"{name} is missing from this build")
        return "\n\n".join(out)

    @_endpoint
    def open_url(self, url: str):
        if url not in (GITHUB_URL, GITHUB_URL + "/releases", GITHUB_URL + "/issues") and \
                not url.startswith(GITHUB_URL + "/releases/"):
            raise ValueError("unknown link")
        os.startfile(url)
        return True

    @_endpoint
    def overview(self):
        drive = os.environ.get("SystemDrive", "C:") + "\\"
        du = shutil.disk_usage(drive)
        cleaned = 0
        last_clean = None
        with common.db() as c:
            for row in c.execute("SELECT data, time FROM journal WHERE feature='custom_clean' AND action='clean' ORDER BY id"):
                cleaned += json.loads(row["data"]).get("bytes", 0)
                last_clean = row["time"]
        return {"drive": drive.rstrip("\\"), "total": du.total, "used": du.used, "free": du.free,
                "cleaned_total": cleaned, "last_clean": last_clean,
                "last_analysis": common.setting_get("last_analysis"), "counts": self._counts,
                "admin": common.is_admin()}

    # ------------------------------------------------------------- cleanup

    @_endpoint
    def cc_rules(self):
        return [{"id": r.id, "name": r.name, "tags": r.tags, "default": r.default, "warning": r.warning,
                 "processes": r.active_processes}
                for r in custom_clean.load_rules() if custom_clean.is_applicable(r)]

    @_endpoint
    def cc_analyse(self, ids: list[str]):
        """Scan and return a plan: exactly these items, identified, are what Clean may delete."""
        if not ids:
            raise ValueError("Pick at least one category to analyze.")

        def prog(i, n, name):
            self._progress("cleanup", f"Checking {name}", i / max(n, 1))
        findings = custom_clean.analyse(ids, progress=prog)
        summ = custom_clean.summarize(findings)
        total = sum(s["bytes"] for s in summ.values())
        plan = uuid.uuid4().hex
        now = time.time()
        self._plans = {k: v for k, v in self._plans.items() if now - v["time"] < PLAN_LIFETIME}
        self._plans[plan] = {"findings": findings, "ids": list(ids), "time": now}
        result = {"plan": plan, "ids": list(ids), "rules": summ, "total_bytes": total,
                  "total_items": sum(s["items"] for s in summ.values()),
                  "blockers": custom_clean.running_blockers(ids), "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        common.setting_set("last_analysis", {"bytes": total, "time": result["time"]})
        return result

    @_endpoint
    def cc_blockers(self, ids: list[str]):
        return custom_clean.running_blockers(ids)

    @_endpoint
    @_changes()
    def cc_clean(self, plan: str, ids: list[str]):
        """Delete only what the approved plan lists, for the approved categories. Nothing is
        re-scanned: a file created after the scan is never touched, and each planned item is
        checked to be the very same, unchanged object right before it is deleted."""
        p = self._plans.pop(plan, None) if isinstance(plan, str) else None
        if p is None or time.time() - p["time"] > PLAN_LIFETIME:
            raise custom_clean.ChangedError("That cleanup preview has expired. Analyze again, then clean.")
        ids = [i for i in (ids or []) if i in p["ids"]]
        if not ids:
            raise ValueError("Pick at least one category to clean.")
        blocked = set(custom_clean.running_blockers(ids))        # can only remove categories, never add
        findings = [f for f in p["findings"] if f.rule_id in ids and f.rule_id not in blocked]
        stats = custom_clean.clean(findings, progress=lambda i, n, t: self._progress(
            "cleanup", f"Removing {os.path.basename(t) or t}", i / max(n, 1)))
        stats["skipped_rules"] = sorted(blocked)
        common.setting_set("last_analysis", {"bytes": 0, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
        return stats

    @_endpoint
    def rb_info(self):
        return custom_clean.recycle_bin_info()

    @_endpoint
    @_changes()
    def rb_empty(self, items: int, size: int):
        """Its own operation, never part of a bulk cleanup; only empties what the user saw."""
        return custom_clean.empty_recycle_bin(int(items), int(size))

    # ------------------------------------------------------------- uninstaller

    @_endpoint
    def un_scan(self):
        items = uninstaller.scan()
        self._cache["un"] = {s.id: s for s in items}
        return [{"id": s.id, "name": s.name, "publisher": s.publisher, "version": s.version,
                 "installed": s.install_date, "size": s.size_bytes, "store": s.is_store_app,
                 "location": s.install_location, "command": "" if s.is_store_app else s.uninstall_string,
                 "per_user": s.reg_path.startswith("HKCU")} for s in items]

    @_endpoint
    @_changes()
    def un_uninstall(self, ids: list[str]):
        """Run each uninstaller. Leftovers are only looked for when the uninstaller reported
        success and the program is verifiably gone, so a cancelled, failed or still-running
        uninstall never leads to its files being swept."""
        leftovers, kept = [], []
        self._cache["lo"] = {}
        for n, sid in enumerate(ids):
            sw = self._cache["un"].get(sid)
            if sw is None:
                kept.append(f"{sid}: no longer in the list; scan again")
                continue
            self._progress("uninstaller", f"Waiting for the {sw.name} uninstaller to finish", n / len(ids))
            try:
                result = uninstaller.run_uninstaller(sw)
            except Exception as e:
                kept.append(f"{sw.name}: {e}")
                continue
            why = uninstaller.outcome(sw, result)
            if why:
                kept.append(why)
                continue
            self._progress("uninstaller", f"Looking for anything {sw.name} left behind", (n + 0.5) / len(ids))
            try:
                everything = uninstaller.scan(include_store_apps=False)    # fresh: earlier uninstalls changed it
                found = uninstaller.find_leftovers(sw, everything)
            except Exception as e:
                kept.append(f"{sw.name} was uninstalled, but leftovers couldn't be checked: {e}")
                continue
            for k, lo in enumerate(found):
                lid = f"{n}:{k}"
                self._cache["lo"][lid] = lo
                leftovers.append({"id": lid, "program": sw.name, "kind": lo.kind, "target": lo.target,
                                  "size": lo.detail.get("size", 0) if lo.kind == "folder" else 0,
                                  "suggested": bool(lo.detail.get("suggested"))})
        return {"leftovers": leftovers, "kept": kept}

    @_endpoint
    @_changes()
    def un_remove_leftovers(self, ids: list[str]):
        picks = [self._cache["lo"][i] for i in ids if i in self._cache["lo"]]
        return uninstaller.remove_leftovers(picks)

    @_endpoint
    def qu_list(self):
        return quarantine.list_items()

    @_endpoint
    @_changes(recovery=True)
    def qu_restore(self, entry_id: str):
        return quarantine.restore(entry_id)

    @_endpoint
    @_changes()
    def qu_purge(self, entry_id: str):
        quarantine.purge(entry_id)
        return True

    @_endpoint
    @_changes(recovery=True)
    def qu_forget(self, entry_id: str):
        quarantine.forget(entry_id)            # drops a record whose item is no longer stored; deletes nothing
        return True

    @_endpoint
    def qu_show(self, entry_id: str):
        """Open Explorer with the quarantined item selected (read-only: nothing is changed)."""
        path = quarantine.location(entry_id)           # personal quarantine only, this record's own slot
        subprocess.Popen([_explorer(), "/select,", path], close_fds=True)
        return True

    # ------------------------------------------------------------- performance (sleep mode)

    def _po_json(self, p):
        return {"id": p.id, "name": p.name, "state": p.state, "impact": p.impact, "location": p.install_location,
                "exes": len(p.exes), "entries": [{"type": e.entry_type, "name": e.name, "path": e.path} for e in p.entries]}

    @_endpoint
    def po_scan(self):
        progs = po.scan()
        self._cache["po"] = {p.id: p for p in progs}
        self._counts["asleep"] = sum(p.state == "deactivated" for p in progs)
        return [self._po_json(p) for p in progs]

    @_endpoint
    @_changes()
    def po_sleep(self, ids: list[str]):
        res = []
        for pid in ids:
            p = self._cache["po"].get(pid)
            if p is not None and p.state == "found":
                self._progress("performance", f"Putting {p.name} to sleep")
                res.append(po.sleep(p))
        return {"programs": len(res), "entries": sum(r["disabled"] for r in res),
                "failed": [f for r in res for f in r["failed"]]}

    @_endpoint
    @_changes(recovery=True)
    def po_wake(self, ids: list[str]):
        out = {"restored": 0, "failed": []}
        for pid in ids:
            r = po.wake(pid)
            out["restored"] += r["restored"]
            out["failed"] += r["failed"]
        return out

    @_endpoint
    @_changes(recovery=True)
    def po_wake_all(self):
        return po.revert_all()

    @_endpoint
    def po_ignore(self, ids: list[str], on: bool = True):
        for pid in ids:
            po.ignore(pid, on)
        return True

    # ------------------------------------------------------------- startup

    @_endpoint
    def sm_scan(self):
        items = startup_manager.scan()
        self._cache["sm"] = {i.id: i for i in items}
        self._counts["startup_enabled"] = sum(1 for i in items if i.item_type == "startup_app" and i.enabled)
        return [{"id": i.id, "type": i.item_type, "name": i.name, "command": i.command, "publisher": i.publisher,
                 "location": i.location, "enabled": i.enabled, "can_toggle": i.can_toggle,
                 "care": i.item_type != "error" and startup_manager.needs_care(i)} for i in items]

    @_endpoint
    def sm_set_enabled(self, item_id: str, on: bool, confirmed: bool = False):
        """Switching back on something Nestsweep switched off is an undo and stays allowed under a
        required update; anything else is a change. Switching off a security, audio, input or
        accessibility helper needs the user's explicit confirmation.

        Everything happens under the change lock: the entry is read from Windows again, classified
        (undo or change), gated, and changed, and set_enabled re-checks right before writing that
        the entry still has the command that was read."""
        cached = self._cache["sm"][item_id]
        if not self._change_lock.acquire(blocking=False):
            raise BusyError("Nestsweep is still finishing another change. Try again when it's done.")
        try:
            now = startup_manager.live(cached)
            if now is None or now.command != cached.command:
                raise RuntimeError(f"{cached.name} changed since the list was loaded. Scan again.")
            # Judged on what Windows has now (and on what the user was shown), not the list alone.
            if not on and not confirmed and (startup_manager.needs_care(now) or startup_manager.needs_care(cached)):
                raise PermissionError(f"Switching off {now.name} could turn off protection, sound, input or "
                                      "accessibility. Confirm to continue.")
            undo = bool(on) and not now.enabled and startup_manager.disabled_by_nestsweep(now)
            self._gate(recovery=undo)
            startup_manager.set_enabled(now, bool(on), expect_command=cached.command)
            now.enabled = bool(on)
            self._cache["sm"][item_id] = now
            return True
        finally:
            self._change_lock.release()

    # ------------------------------------------------------------- software updates

    def _su_json(self, p):
        return {"id": p.id, "name": p.name, "current": p.current_version, "available": p.available_version,
                "source": p.source, "category": p.category, "severity": p.severity, "size": p.size_bytes,
                "status": p.status}

    @_endpoint
    def su_scan(self, include_patches: bool = True):
        items, problems = [], []
        if software_updater.winget_available():
            self._progress("updates", "Asking winget which apps have newer versions")
            try:
                items += software_updater.scan_apps(problems)
            except Exception as e:           # never shown as "everything is up to date"
                problems.append(f"App updates couldn't be checked: {e}")
        else:
            problems.append("winget (App Installer) isn't installed, so only Windows patches were checked.")
        if include_patches:
            self._progress("updates", "Checking Windows Update for missing patches")
            try:
                items += software_updater.scan_patches()
                if windows_update.managed_by_organization():
                    problems.append("Windows Update on this PC is managed by an organization's server, so the "
                                    "patch list comes from there.")
            except Exception as e:
                problems.append(f"Windows Update couldn't be checked: {e}")
        items = [p for p in items if not p.ignored]
        self._cache["su"] = {p.id: p for p in items}
        self._counts["updates"] = len(items)
        return {"items": [self._su_json(p) for p in items], "notes": problems}

    @_endpoint
    @_changes()
    def su_update(self, ids: list[str]):
        picks = [self._cache["su"][i] for i in ids if i in self._cache["su"]]
        res = software_updater.update(picks, progress=lambda i, n, name: self._progress(
            "updates", f"Updating {name}", i / max(n, 1)))
        return [self._su_json(p) for p in res]

    @_endpoint
    def su_skip(self, item_id: str):
        p = self._cache["su"].pop(item_id)
        software_updater.skip_update(p.id, p.available_version)
        return True

    # ------------------------------------------------------------- drivers

    def _du_json(self, d):
        u = d.update or {}
        return {"id": d.id, "name": d.name, "category": d.category, "manufacturer": d.manufacturer,
                "version": d.driver_version, "date": d.driver_date, "problem": d.problem_code,
                "problem_text": driver_updater.problem_text(d.problem_code),
                "attention": bool(d.update) or driver_updater.needs_attention(d.problem_code),
                "update": {"title": u.get("Title", ""), "date": (u.get("DriverVerDate") or "")[:10]} if d.update else None,
                "backups": list(d.backups), "can_backup": d.inf_name.lower().startswith("oem"),
                "affected": self._affected_json(d)}

    def _affected_json(self, d):
        """Every device the offered package would install on, one entry per device instance
        (identical devices share a name, so each gets its instance ID as a label)."""
        out = []
        for a in d.affected:
            dev = self._cache["du"].get(a)
            name = dev.name if dev else a
            out.append({"id": a, "name": name, "label": a})       # the full instance ID, unambiguous
        names = [o["name"] for o in out]
        for o in out:
            if names.count(o["name"]) == 1:
                o["label"] = ""
        return out

    @_endpoint
    def du_scan(self):
        notes: list[str] = []
        devs = driver_updater.scan(progress=lambda m: self._progress("drivers", m), notes=notes)
        self._cache["du"] = {d.id: d for d in devs}
        self._counts["drivers"] = sum(1 for d in devs if d.update or driver_updater.needs_attention(d.problem_code))
        return {"devices": [self._du_json(d) for d in devs], "notes": notes}

    @_endpoint
    @_changes()
    def du_update(self, ids: list[str], restore_point: bool = True):
        """restore_point=False is only sent after the user saw a RestorePointError and chose to go on."""
        picks = [self._cache["du"][i] for i in ids if i in self._cache["du"] and self._cache["du"][i].update]
        return driver_updater.update(picks, restore_point, progress=lambda m: self._progress("drivers", m))

    @_endpoint
    @_changes(recovery=True)            # makes a backup; changes nothing that needs undoing
    def du_backup(self, ids: list[str]):
        made = []
        for i in ids:
            d = self._cache["du"].get(i)
            if d is not None:
                self._progress("drivers", f"Backing up {d.name}")
                name = driver_updater.backup(d)
                if name:
                    made.append(name)
                    d.backups.append(name)
        return made

    @_endpoint
    @_changes(recovery=True)
    def du_restore(self, item_id: str, file_name: str):
        return driver_updater.restore(self._cache["du"][item_id], file_name)
