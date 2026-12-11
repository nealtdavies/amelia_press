Press Digest update, build 2026-12-11
=====================================

What it fixes
- The website stopped updating on 26 November and never recovered. Updates now
  retry by themselves (after 5, 15, 30 and 60 minutes, then every hour) until
  they work, however long an outage lasts.
- A sign-in window left open on the control page could block every update.
  It now closes itself after 15 minutes.
- If Press Digest ever gets stuck, it restarts itself and sends a phone alert.
- Phone alerts when updates have failed for about two hours, and again when
  they recover.
- On the website: earlier days show "Go to latest", Refresh opens the newest
  day, and a bar offers newer stories when they arrive. The page never moves
  or reloads by itself.

How to install (about 2 minutes)
1. Put this whole folder inside the PressDigest folder, next to "Check setup.bat".
2. Double-click "Update.bat".
3. Wait for the green "Done" message.

It backs up the current version first, into the PressDigest\backup folder.
Your sign-ins, keys and stories are in the data folder and are not touched.

If anything goes wrong
- Double-click "Undo update.bat" to put the previous version back.
