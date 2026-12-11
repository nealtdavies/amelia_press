# Moving Press Digest to another Windows PC

The readers' site lives on Cloudflare, so moving the server changes nothing for them. The server only
has to run somewhere, read the publications, summarise and upload.

The package (`PressDigest.zip`) is self-contained: it carries its own Python, Node.js, wrangler and
Chromium. Nothing needs installing on the new PC.

## Build the package (on a PC with the project)

```
powershell -ExecutionPolicy Bypass -File scripts\build-portable.ps1
```

This creates `dist\PressDigest.zip` (about 500 MB). If the network re-signs HTTPS (Cisco Umbrella) and
the wrangler download fails, point the build at a folder that already holds it:

```
powershell -ExecutionPolicy Bypass -File scripts\build-portable.ps1 -WranglerFrom "%LOCALAPPDATA%\npm-cache\_npx\<folder>"
```

## Move it

1. Copy `PressDigest.zip` to the new PC and unzip it (a few minutes, about 16,000 files).
2. Copy `config.yaml` into the `PressDigest` folder. From the old `data\` folder, copy
   `pressdigest.sqlite3`, `openai-api-key.txt` and `alerts.json` into a `data` folder there.
   Do **not** copy `data\browser-profile`: Windows ties saved cookies to the machine.
3. **Cloudflare token.** In Cloudflare: My Profile, API Tokens, Create Token, Create Custom Token.
   Permission: Account, Cloudflare Pages, Edit. Then double-click `Set Cloudflare token.bat` and paste it.
   It tests the token straight away and prints WORKS or FAILED with the reason.
   In `config.yaml`, under `site:`, add `publish_account_id: <your account id>` (the long code in the
   dashboard address after dash.cloudflare.com/).
4. Double-click `Check setup.bat`. Fix anything marked FAIL (Puck is a known publisher-side 403).
5. Double-click `Install (start at every logon).bat`. It starts the server and makes it start again
   at every logon, restarting if it stops.
6. Open http://localhost:8081/publications on that PC and sign in to every publication again, then click
   Check on each. Saved logins cannot be copied between machines.
7. For restarts with nobody at the PC: Win+R, `netplwiz`, untick "Users must enter a user name and
   password". The server needs a logged-in desktop.
8. Shut the old server down (and run its uninstall) so two machines don't both scrape and upload.

To stop the automatic start later: `Uninstall.bat`.

The token never expires unless you set an expiry; if you delete it in Cloudflare, uploads stop and the
alert says so.

## Network notes

- On a network that re-signs HTTPS (Cisco Umbrella), keep `site.publish_skip_tls_check: true`.
  The proper fix is the root certificate from IT.
- Moving to the same connection keeps the same IP, so publishers should not treat it as a new location.

## Problems `Check setup.bat` reports

| It says | Cause | Fix |
|---|---|---|
| not signed in to Cloudflare | no token on this PC | step 3 |
| project not found | wrong account or token | check `publish_account_id` and the token's account |
| NOT behind the login | Access policy removed | re-enable it in Cloudflare Zero Trust (Access, Applications) |
| a publication: login_required | signed out | sign in again on the control page |
