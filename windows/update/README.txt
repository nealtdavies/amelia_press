Press Digest update, build 2026-12-14
=====================================

What it fixes
- Old stories showing as today's news. Broadcast, Senal News and Televisual are
  read from listing pages that carry no dates, so after the freeze everything
  still on those pages was treated as new. Each story's real publish date is
  now read from its page, and anything published more than two days before it
  was found is left out. Stories already collected in the last week are checked
  the same way straight after installing, and old ones are removed.
- The website stopped updating on 26 November and never recovered. Updates now
  retry by themselves (after 5, 15, 30 and 60 minutes, then every hour) until
  they work, however long an outage lasts.
- A sign-in window left open on the control page could block every update.
  It now closes itself after 15 minutes.
- If Press Digest ever gets stuck, it restarts itself and sends a phone alert.
- On the website: earlier days show "Go to latest", Refresh opens the newest
  day, and a bar offers newer stories when they arrive. The page never moves
  or reloads by itself.

How to install (about 2 minutes)
1. Put this whole folder inside the PressDigest folder, next to "Check setup.bat".
2. Double-click "Update.bat".
3. Wait for the green "Done" message.
4. Give it 20 to 30 minutes to re-check recent stories and upload the website,
   then open the site.

It backs up the current version first, into the PressDigest\backup folder.
Your sign-ins, keys and stories are in the data folder and are not touched.

If anything goes wrong
- Double-click "Undo update.bat" to put the previous version back.
