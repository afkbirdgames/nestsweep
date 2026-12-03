"""Sleep mode: stop an installed program's background parts from running until you need it.

A program's background parts are the services, scheduled tasks and startup entries whose
executable lives inside its install folder. Putting it to sleep disables each part and records
the original state in the journal; waking restores exactly that state.

Safety: install folders that are too broad (Windows, Program Files roots, shared vendor
folders...) are skipped, and Microsoft, svchost-hosted, Windows-folder and protected
(anti-malware) services are never touched.

A part that already belongs to a sleeping program is never claimed by a second one, so waking
programs in any order always restores the true original state.
"""
from __future__ import annotations

import json
import winreg
from dataclasses import dataclass, asdict, field

from . import common, safety, startup_manager, uninstaller

SVC = r"SYSTEM\CurrentControlSet\Services"


@dataclass
class Entry:
    id: str
    entry_type: str     # service | scheduled_task | registry_run | autostart
    name: str
    path: str
    detail: dict = field(default_factory=dict)


@dataclass
class Program:
    id: str
    name: str
    install_location: str
    state: str          # found | deactivated | ignored
    impact: str         # low | medium | high
    entries: list[Entry]
    exes: list[str]


def _all_entries() -> list[Entry]:
    entries = []
    for svc in common.reg_subkeys(winreg.HKEY_LOCAL_MACHINE, SVC):
        v = {k: val for k, (val, _) in common.reg_values(winreg.HKEY_LOCAL_MACHINE, f"{SVC}\\{svc}").items()}
        if v.get("Start") in (2, 3, 4) and "ImagePath" in v and not safety.is_critical_service(svc, v) \
                and not safety.is_sensitive_service(svc, v):
            entries.append(Entry("service:" + svc, "service", svc, common.exe_from_command(str(v["ImagePath"])),
                                 {"start": v["Start"]}))
    for it in startup_manager._startup_apps():
        if it.can_toggle:
            entries.append(Entry("regrun:" + it.id, "registry_run" if it.detail["kind"] == "reg" else "autostart",
                                 it.name, common.exe_from_command(it.command), {"item": asdict(it)}))
    try:
        for it in startup_manager._scheduled_tasks():
            if not safety.is_system_task(it.detail["path"]):
                entries.append(Entry("task:" + it.detail["path"] + it.detail["name"], "scheduled_task", it.name,
                                     common.exe_from_command(it.command), {"item": asdict(it)}))
    except Exception:
        pass
    return [e for e in entries if e.path and not safety.is_inside_windows(e.path)]


def _sleep(seconds: float) -> None:
    import time
    time.sleep(seconds)


def _service_running(svc: str) -> bool:
    return "RUNNING" in common.run(["sc", "query", svc]).stdout


def scan() -> list[Program]:
    ignored = set(common.setting_get("po_ignored", []))
    sleeping = {r["subject"]: json.loads(r["data"]) for r in common.journal_open("performance_optimizer")}
    entries = _all_entries()
    claimed = {e["id"] for data in sleeping.values() for e in data["entries"]}
    programs = []
    installed = uninstaller.scan(include_store_apps=False)
    all_locs = [s.install_location for s in installed if s.install_location]
    for sw in installed:
        if sw.publisher.lower().startswith("microsoft"):
            continue
        if sw.id not in sleeping and safety.is_sensitive_program(sw.name, sw.publisher, sw.install_location):
            continue
        loc = safety.safe_install_location(sw.install_location, all_locs)
        if not loc and sw.id not in sleeping:
            continue
        mine = [e for e in entries if loc and safety.is_under(e.path, loc) and e.id not in claimed]
        if sw.id in sleeping:
            mine = [Entry(**e) for e in sleeping[sw.id]["entries"]]
        if not mine:
            continue
        exes: list[str] = []
        score = sum({"service": 3, "registry_run": 2, "autostart": 2, "scheduled_task": 1}[e.entry_type] for e in mine)
        state = "deactivated" if sw.id in sleeping else "ignored" if sw.id in ignored else "found"
        programs.append(Program(sw.id, sw.name, sw.install_location, state,
                                "high" if score >= 5 else "medium" if score >= 3 else "low", mine, exes))
    return sorted(programs, key=lambda p: ({"high": 0, "medium": 1, "low": 2}[p.impact], p.name.lower()))


# ---------------------------------------------------------------- sleep / wake

def _service_start(name: str):
    return common.reg_get(winreg.HKEY_LOCAL_MACHINE, f"{SVC}\\{name}", "Start")


def _capture(e: Entry) -> dict:
    """The part's live state right now (not the state cached at scan time)."""
    if e.entry_type == "service":
        start = _service_start(e.name)
        if start not in (2, 3, 4):
            raise RuntimeError("the service changed since the scan")
        return {"origStartType": start, "origRunning": _service_running(e.name)}
    item = startup_manager.StartupItem(**e.detail["item"])
    return {"origEnabled": startup_manager.is_enabled_now(item)}


def _disable_entry(e: Entry, orig: dict) -> None:
    if e.entry_type == "service":
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{SVC}\\{e.name}", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Start", 0, winreg.REG_DWORD, 4)
        if orig["origRunning"]:
            cp = common.run(["sc", "stop", e.name])
            if cp.returncode not in (0, 1062):          # 1062: already stopped
                raise RuntimeError(f"disabled, but Windows couldn't stop it now ({cp.returncode}); "
                                   "it won't start again after a restart")
        return
    if orig["origEnabled"]:
        startup_manager.set_enabled(startup_manager.StartupItem(**e.detail["item"]), False)


def _restore_entry(e: Entry, orig: dict) -> None:
    """Put one part back. A part that no longer exists (program uninstalled while asleep) counts
    as restored. Services are re-checked first: the journal lives in the user's profile, so a
    tampered row must never be able to change a Windows or security service. Raises unless the
    part is verifiably back."""
    if e.entry_type == "service":
        key = f"{SVC}\\{e.name}"
        state = common.reg_key_state(winreg.HKEY_LOCAL_MACHINE, key)
        if state == "absent":
            return                                    # service is gone
        if state != "present":
            raise RuntimeError("its settings couldn't be read, so it wasn't counted as restored")
        v = {k: val for k, (val, _) in common.reg_values(winreg.HKEY_LOCAL_MACHINE, key).items()}
        if safety.is_critical_service(e.name, v) or orig.get("origStartType") not in (2, 3, 4):
            raise PermissionError("protected service; left unchanged")
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Start", 0, winreg.REG_DWORD, orig["origStartType"])
        if _service_start(e.name) != orig["origStartType"]:
            raise RuntimeError("Windows didn't keep the service's start setting")
        if orig.get("origRunning"):
            cp = common.run(["sc", "start", e.name])
            if cp.returncode not in (0, 1056):        # 1056: already running
                raise RuntimeError(f"its setting is back, but it didn't start ({cp.returncode})")
            # "Start requested" isn't "running", and running for a moment isn't staying up: it must
            # be seen running, and still running a few seconds later.
            for _ in range(15):
                if _service_running(e.name):
                    break
                _sleep(1)
            else:
                raise RuntimeError("its setting is back, but it didn't start")
            _sleep(3)
            if not _service_running(e.name):
                raise RuntimeError("its setting is back, but it stopped again right after starting")
    elif orig.get("origEnabled"):
        item = startup_manager.StartupItem(**e.detail["item"])
        try:
            startup_manager.set_enabled(item, True)
        except Exception as ex:
            if not startup_manager.exists(item):
                return                                # entry is gone
            raise ex


def sleep(program: Program) -> dict:
    """The journal row (with every part's original state) is written *before* anything changes,
    so a crash or power cut halfway through still leaves Wake a complete record to restore from.
    Restoring a part that was never actually changed puts it back to the state it already has."""
    if not common.is_admin():
        raise PermissionError("Sleep mode changes services and machine-wide settings, so it needs administrator rights.")
    if program.state != "found":
        raise ValueError(f"{program.name} is already asleep or ignored")
    plan, failed = [], []
    for e in program.entries:
        try:
            plan.append({"entry": asdict(e), "orig": _capture(e)})
        except Exception as ex:
            failed.append(f"{e.name}: {ex}")
    if not plan:
        return {"disabled": 0, "failed": failed}
    row = common.journal_add("performance_optimizer", program.id, "sleep",
                             {"name": program.name, "entries": [d["entry"] for d in plan], "orig": plan})
    done = 0
    for d in plan:
        try:
            _disable_entry(Entry(**d["entry"]), d["orig"])
            done += 1
        except Exception as ex:
            failed.append(f'{d["entry"]["name"]}: {ex}')
    common.journal_note(row, {"applied": done})
    return {"disabled": done, "failed": failed}


def wake(program_id: str) -> dict:
    """Restore every part to its recorded state. The journal entry is only closed when all parts
    were restored, so a failed wake can simply be retried."""
    if not common.is_admin():
        raise PermissionError("Waking programs changes services and machine-wide settings, so it needs administrator rights.")
    restored, failed = 0, []
    for row in common.journal_open("performance_optimizer", program_id):
        data = json.loads(row["data"])
        row_failed = []
        for d in data["orig"]:
            if d["orig"] is not None:
                try:
                    _restore_entry(Entry(**d["entry"]), d["orig"])
                    restored += 1
                except Exception as ex:
                    row_failed.append(f'{d["entry"]["name"]}: {ex}')
        if row_failed:
            failed += row_failed
        else:
            common.journal_mark_reverted(row["id"])
    return {"restored": restored, "failed": failed}


def revert_all() -> dict:
    total, failed = 0, []
    for subject in dict.fromkeys(r["subject"] for r in common.journal_open("performance_optimizer")):
        r = wake(subject)
        total += r["restored"]
        failed += r["failed"]
    return {"restored": total, "failed": failed}


def ignore(program_id: str, on: bool = True) -> None:
    s = set(common.setting_get("po_ignored", []))
    s.add(program_id) if on else s.discard(program_id)
    common.setting_set("po_ignored", sorted(s))
