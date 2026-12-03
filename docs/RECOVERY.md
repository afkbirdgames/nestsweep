# If Nestsweep won't start or update

Use this if, after an update:

- the Nestsweep shortcut says it can't find `Nestsweep.exe`, or
- Nestsweep closes straight away or shows an error every time you start it, or
- **Update now** keeps saying the previous update is still being finished, even after a restart.

None of these steps needs administrator rights. **Don't delete anything** until Nestsweep starts
again.

## 1. Close Nestsweep

Open Task Manager (Ctrl+Shift+Esc). End any task named **Nestsweep**.

## 2. Open the folder Nestsweep is in

Right-click the Nestsweep shortcut, choose **Properties**, and look at the **Target** box. The
folder is everything before `\Nestsweep.exe`. Copy that folder path, paste it into the address
bar of a File Explorer window, and press Enter.

If you don't have a shortcut, it's the folder you saved Nestsweep.exe into (often **Downloads**).

## 3. Show file name extensions

- **Windows 11:** in File Explorer, **View** > **Show** > **File name extensions**.
- **Windows 10:** in File Explorer, the **View** tab > tick **File name extensions**.

You'll now see the full names, such as `Nestsweep.exe` and `Nestsweep.exe.old`.

## 4. Put the previous version back

Look at which of these files are in the folder:

| You see | Do this |
|---|---|
| `Nestsweep.exe.old` but **no** `Nestsweep.exe` | Rename `Nestsweep.exe.old` to `Nestsweep.exe`. Answer **Yes** if Windows warns about changing the extension. |
| **Both** `Nestsweep.exe` and `Nestsweep.exe.old` | First rename `Nestsweep.exe` to `Nestsweep.exe.failed` (if that name is already taken, use `Nestsweep-broken.exe`). Then rename `Nestsweep.exe.old` to `Nestsweep.exe`. |
| `Nestsweep.exe` but no `Nestsweep.exe.old`, and it won't start | There's no previous copy to go back to. Download Nestsweep again from https://github.com/afkbirdgames/nestsweep/releases/latest into this folder. |
| Neither | Download Nestsweep again from https://github.com/afkbirdgames/nestsweep/releases/latest. |

To check you put back the right file, right-click `Nestsweep.exe` > **Properties** > **Details**.
**Product version** should be the version you had before the update.

## 5. Start Nestsweep

Double-click `Nestsweep.exe`. When it sees the previous version back in place, it clears the
unfinished update, and **Update now** works again. It removes `Nestsweep.exe.failed` by itself the
next time it starts. You can delete `Nestsweep-broken.exe` yourself.

## Still stuck?

- If **Update now** still says the previous update is being finished, restart the computer and
  start Nestsweep once. Nestsweep waits as long as it can't tell whether the old copy is still
  running; after a restart it can tell.
- If something else named `Nestsweep.exe.old` blocks an update, move it to another folder rather
  than deleting it. It may be your only working copy.
- Open an issue at https://github.com/afkbirdgames/nestsweep/issues with the names of the files you
  see in the folder.

## Quarantine records can't be read

If the Uninstaller page says Nestsweep can't read its quarantine records:

1. Nothing in quarantine has been changed or lost. The items are still in
   `%LOCALAPPDATA%\Nestsweep\Quarantine` (or `%ProgramData%\Nestsweep\Quarantine` for
   machine-wide items), each in its own folder.
2. Next to `manifest.json` there is `manifest.json.bak`, the records as they were before the last
   change. Close Nestsweep, rename `manifest.json` to `manifest.json.damaged`, then rename
   `manifest.json.bak` to `manifest.json`.
3. Start Nestsweep. Items moved into quarantine in the very last change may not be listed. They are
   still in their folders, and you can move them back by hand.
