# Claude usage and PC worker refresh plan (Studio #192)

1. **Read usage directly.** Use the saved unattended Claude credential for a one-token Haiku request, read Claude's
   five-hour and seven-day allowance headers, convert them to Dieter's existing usage snapshots, and run this from
   the PC worker hourly. The long-lived credential is inference-only, so Claude's separate OAuth usage endpoint is
   not available to this background job.
2. **Keep the worker current.** Between builds only, fetch `main`, replace the installed worker when its source has
   changed, and restart the process. Never update while any worker slot has an active-build marker.
3. **Clean up the old task.** The worker owns usage refresh, so the installer removes the obsolete standalone
   scheduled task whose checkout path could disappear. The worker itself remains in Dieter's stable local folder.
4. **Bootstrap once and verify.** Install this version on the PC once; after that, future worker changes update
   themselves. Verify a fresh five-hour and weekly reading, no legacy refresh task, and a successful worker restart.

The usage monitor remains shared: any app continues to read the same normalized snapshots through `core/`.
