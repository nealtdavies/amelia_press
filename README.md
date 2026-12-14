# Press Digest

Reads the trade press each morning with the reader's own subscriptions, summarises every story
with AI, and publishes a private website behind a Cloudflare Access login:

- **Top stories**: the day's most important stories across all publications, with every outlet
  that covered each one.
- **One tab per publication**: every story found that day, each with a short summary and a link
  to the original.
- **Watchlist**: names and keywords; any story mentioning them is flagged across the site.
- **Status**: what was read, what was not, and why.

Nothing is silently dropped. A story that could not be read (expired sign-in, site refusal, error)
is still listed under **Not read**, with its link.

## How it runs

A Windows PC runs the server from a portable folder (`PressDigest`) that carries its own Python,
Node.js, wrangler and Chromium.

1. **Find stories.** From 06:30 (London time), and every 3 hours until 20:00, the server checks
   each publication's feed for new stories.
2. **Read articles.** It opens each new article in its own browser profile, where the reader has
   signed in once. Pages load one at a time, with a pause between them.
3. **Summarise.** The article text goes to OpenAI, which writes a one- or two-sentence summary and
   picks a theme. A final call picks the top stories.
4. **Publish.** It builds the site as plain pages and uploads them to Cloudflare Pages with
   wrangler. Cloudflare Access asks readers to sign in by email.

A control page at `http://localhost:8081` on the server PC shows each publication's sign-in
state, runs, settings and logs. Phone alerts are sent through [ntfy](https://ntfy.sh).

**Rules the app always follows:**
- If a site refuses access or shows a "verify you are human" page, the app stops reading that
  publication for the day and says so on the Status tab. It never tries to get past such checks.
- Only links on each publication's own domains are opened.
- The AI never sees passwords, cookies or browser data. It has no tools, so text inside an article
  cannot make the app do anything.
- Links, publication names and counts come from the app's own records, never from the AI.
- Watchlist flags come from exact text matching, not AI guesses.

## Recovering from problems by itself

| Problem | What happens |
|---|---|
| A run or upload fails (for example a Cloudflare, OpenAI or internet outage) | Tried again after 5, 15, 30 and 60 minutes, then every hour until it works. It never gives up. |
| Only the upload failed | Only the upload is repeated; stories are not read or summarised again. |
| No publication could be reached | The whole run is repeated on the same schedule. |
| Article pages failed to load | Tried again on the next run. Sites that refused access are not retried. |
| Summaries missed while the AI was down | Filled in on the next run from the stored text. |
| A story found without a date (listing pages, undated feeds) | Its page's own publish date is read; if it was published more than two days earlier it is old news and not shown. Stories collected before this check existed are checked once, up to a week back. |
| A sign-in window left open on the control page | Closes itself after 15 minutes, so it cannot hold up the updates. |
| The server stops making progress for 45 minutes | It restarts itself; `Start Press Digest.bat` brings it back in 15 seconds. |
| Updates failing for about two hours | One phone alert, and another when they recover. |

On the website, earlier days show **Go to latest**, and **Refresh** opens the newest day. When
newer stories are published while a page is open, a bar offers them at the bottom of the screen.
The page never reloads, scrolls or moves by itself.

## Installing an update

Updates are a folder containing `Update.bat`, `Undo update.bat` and the app's code
(source: [`windows/update/`](windows/update/)). Put the folder inside `PressDigest`, next to
`Check setup.bat`, and double-click `Update.bat`. It:

1. backs up the installed code to `PressDigest\backup\`;
2. copies in the update and checks every file arrived intact;
3. restarts Press Digest and confirms the new build is the one running.

`Undo update.bat` puts the previous version back. The `data` folder is never touched.

## Moving to another PC

See [`docs/MOVING.md`](docs/MOVING.md). The build script it mentions (`scripts/build-portable.ps1`)
was not recovered from the original PC and is not in this repository; copy an existing
`PressDigest` folder instead, without its `data` folder.

## Repository layout

| Path | Contents |
|---|---|
| `src/pressdigest/` | The app (installed on the server under `runtime\python\Lib\site-packages\pressdigest`) |
| `windows/` | The batch files from the portable folder |
| `windows/update/` | The update installer |
| `config.example.yaml` | Settings, with comments. The real `config.yaml` is not in Git. |
| `tests/` | Automated tests |

## Data and security

- **Everything sensitive lives in `data/`**: the database, the browser profile holding the
  reader's sign-ins, logs, the OpenAI key and the Cloudflare token. Anyone with a copy could use
  the publication sign-ins. It is never in Git, in updates, or in backups made by `Update.bat`.
- **`config.yaml` is not in Git.** It holds the private ntfy topic.
- **AI data.** Article text is sent to OpenAI's API for summarising.

## Development

```bash
pip install -e ".[dev]"
xvfb-run -a python -m pytest   # xvfb-run lets the sign-in window test open a visible browser
```

The browser tests use Chromium at `/opt/pw-browsers/chromium` and are skipped without it.

## Project history

[`docs/`](docs/) and [`power-automate/`](power-automate/) hold earlier designs: a Power Automate
flow, then a larger Microsoft 365 integrated application. Both were superseded. The first version
of this app (Claude summaries, served from the PC through a Cloudflare Tunnel) is in the Git
history before commit `9c55631`, which imported the version actually deployed.
