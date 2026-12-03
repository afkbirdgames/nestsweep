# If Nestsweep won't start or update

Use this if, after an update:

- the Nestsweep shortcut says it can't find `Nestsweep.exe`, or
- Nestsweep closes straight away or shows an error every time you start it, or
- **Update now** keeps refusing, even after a restart. The message names the folder Nestsweep is in.

None of these steps needs administrator rights. **Don't delete anything** until Nestsweep starts
again.

## 1. Close Nestsweep

Open Task Manager (Ctrl+Shift+Esc). End any task named **Nestsweep**.

## 2. Open the folder Nestsweep is in

- **If Nestsweep showed a message naming a folder,** copy that folder path into the address bar of
  a File Explorer window and press Enter.
- **Otherwise,** right-click the Nestsweep shortcut, choose **Properties**, and look at the
  **Target** box. The folder is everything before `\Nestsweep.exe`. Paste that into the address bar
  of a File Explorer window and press Enter.
- **No shortcut?** It's the folder you saved Nestsweep.exe into, often **Downloads**.

## 3. Show file name extensions

- **Windows 11:** in File Explorer, **View** > **Show** > **File name extensions**.
- **Windows 10:** in File Explorer, the **View** tab > tick **File name extensions**.

You'll now see the full names, such as `Nestsweep.exe` and `Nestsweep.exe.old`.

## 4. Put the previous version back

| You see | Do this |
|---|---|
| `Nestsweep.exe.old` but **no** `Nestsweep.exe` | Rename `Nestsweep.exe.old` to `Nestsweep.exe`. Answer **Yes** if Windows warns about changing the extension. |
| **Both** `Nestsweep.exe` and `Nestsweep.exe.old` | First rename `Nestsweep.exe` to `Nestsweep-broken.exe`. Then rename `Nestsweep.exe.old` to `Nestsweep.exe`. |
| `Nestsweep.exe` but no `Nestsweep.exe.old`, and it won't start | There's no previous copy to go back to. Download Nestsweep again from https://github.com/afkbirdgames/nestsweep/releases/latest into this folder. |
| Neither | Download Nestsweep again from https://github.com/afkbirdgames/nestsweep/releases/latest. |

To check you put back the right file, right-click `Nestsweep.exe` > **Properties** > **Details**.
**Product version** should be the version you had before the update.

## 5. Start Nestsweep

Double-click `Nestsweep.exe`. Nestsweep checks that this file really is the previous version.
Once it has, it clears the unfinished update and **Update now** works again. You can delete
`Nestsweep-broken.exe` yourself once Nestsweep is working.

## Still stuck?

- **"Move it to another folder".** **Update now** says this if a file such as
  `Nestsweep.exe.old` or `Nestsweep.exe.failed` is in the folder and Nestsweep can't prove where it
  came from. Move that file to another folder rather than deleting it: it may be your only working
  copy. Nestsweep removes a `.failed` file by itself only when it put it there.
- **"Still being finished", even after a restart.** Restart the computer and start Nestsweep once.
  Nestsweep finishes an update only when it can tell that the old copy has stopped. A restart
  usually makes that readable, but not always. If it still refuses after a restart, it won't sort
  itself out. Open an issue (below) and include the message.
- **Report it.** Open an issue at https://github.com/afkbirdgames/nestsweep/issues with the names of
  the files you see in the folder and the exact message.

## Quarantine records can't be read

The Uninstaller page may say Nestsweep can't read its quarantine records. That happens if the
records file is damaged, can't be opened, or is missing while quarantined items are still there.
In every case, nothing in quarantine has been changed or lost, and Nestsweep moves nothing into
quarantine until the records are fixed.

Each quarantined item is in its own numbered folder (12 letters and digits) inside the quarantine
folder, under its original name.

**If the message says the file "can't be opened",** another program (backup, antivirus, sync) may be
holding it. Restart the computer and open Nestsweep again before doing anything else.

### Personal quarantine (`%LOCALAPPDATA%\Nestsweep\Quarantine`)

1. Close Nestsweep. Type `%LOCALAPPDATA%\Nestsweep\Quarantine` into File Explorer's address bar.
2. If `manifest.json.bak` is there, keep everything already there and **copy** the backup into place:
   - if `manifest.json` exists, rename it to `manifest.json.damaged` (don't delete it);
   - copy `manifest.json.bak` (Ctrl+C, Ctrl+V) and rename the copy to `manifest.json`.

   You now have `manifest.json`, `manifest.json.bak` and `manifest.json.damaged`.
3. If there is **no** `manifest.json.bak`, Nestsweep has no list of what it quarantined. Your items
   are still in the numbered folders. To get Nestsweep working again:
   - move each item back where it came from yourself (the name inside each numbered folder is its
     original name);
   - once every numbered folder is empty, rename `manifest.json` (if there is one) to
     `manifest.json.damaged`.

   Nestsweep then starts with an empty quarantine.
4. Start Nestsweep. Items moved into quarantine in the last change before the problem may not be
   listed. They are still in their numbered folders, and you can move them back by hand.

### Machine-wide quarantine (`%ProgramData%\Nestsweep\Quarantine`)

This folder is for administrators only, on purpose. **Don't open it in File Explorer**: Explorer
offers to "Continue" and permanently give your account access. Nestsweep would then refuse to use
the folder, because non-administrators could change it. Use an administrator Command Prompt
instead. Search for **cmd**, right-click it, choose **Run as administrator**, and then:

```
cd /d "%ProgramData%\Nestsweep\Quarantine"
dir
```

- If `manifest.json.bak` is listed:
  ```
  if exist manifest.json ren manifest.json manifest.json.damaged
  copy manifest.json.bak manifest.json
  ```
- If there is no `manifest.json.bak`, open an issue (above) before changing anything. Moving items
  back by hand needs administrator rights.

Then start Nestsweep as administrator.
