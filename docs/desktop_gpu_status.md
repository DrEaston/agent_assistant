# Studio Now GPU messages on Windows

The Studio website, desktop tracker and Lab companion update separately.
The desktop reads the companion's local summary. A GPU client count can include
the Windows desktop. One high utilization reading can delay a start without
establishing that another job is running.

## Update the desktop tracker

From an up-to-date main checkout under the account that owns Studio Now, run
`python scripts/update_desktop_gpu_status.py` to preview. If the installed
version is recognized, run `python scripts/update_desktop_gpu_status.py --apply`.
Close and reopen the Studio Now window. The updater backs up the affected files
in a new `backup-desktop-gpu-*` folder beside the app. To undo the change,
restore those files and reopen the window.

The tracker now describes the last high load sample. A blocked reservation
check can also mean the lock was inaccessible. If the companion sends only
a count without a reason, the cause remains unknown. The alert delay, stale
reading checks and launch rules stay in place.

## Refresh the Studio reading

The scheduled Lab sync deliberately skips the hardware probe. For an older
probe, follow the [manual Lab sync instructions](lab_campaigns_plan.md#companion-setup)
when Lab and the companion are idle. Preview first, keep the idle checks and
allow for a companion restart. Check the next fresh Studio reading against the
local summary. The resource sample alone never grants permission to launch.
