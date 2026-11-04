# Press Digest

A small always-on server that reads the trade press each morning with your boss's own subscriptions, summarises every story with AI, and publishes a private, password-protected web page:

- **Top stories**: the day's most important stories across all publications, with every outlet that covered each one.
- **One tab per publication**: every story found that day, each with a short summary and a link to the original.
- **Watchlist**: names and keywords she adds; any story mentioning them is flagged everywhere on the site.
- **Status**: what was read, what was not, and when the last run finished.

Nothing is silently dropped. A story that could not be read (expired sign-in, site refusal, error) is still listed under **Not read**, with its link.

## How it works

1. **Find stories.** At the scheduled time, the server checks each publication's feed for new stories. It uses a feed address from `config.yaml`, or the feed the site advertises on its homepage.
2. **Read articles.** It opens each new article in its own browser, where she has signed in once. Pages load one at a time, with a pause between them.
3. **Summarise.** The article text goes to Claude, which writes a one- or two-sentence summary and picks a theme. A final call picks the top stories.
4. **Publish.** Everything is stored in a local database, and the web page shows it.

**Rules the app always follows:**
- If a site refuses access or shows a "verify you are human" page, the app stops reading that publication for the day and says so on the Status tab. It never tries to get past such checks.
- Only links on each publication's own domains are opened.
- The AI never sees passwords, cookies or browser data. It has no tools, so text inside an article cannot make the app do anything.
- Links, publication names and counts come from the app's own records, never from the AI.
- Watchlist flags come from exact text matching, not AI guesses.

## What you need

- An always-on computer (Linux or macOS is simplest; Windows works with the equivalent commands) with Python 3.11 or newer.
- An Anthropic API key for Claude.
- Her logins for each publication.
- For access from outside the office or home: a free Cloudflare account and a domain (see [Making the site reachable](#making-the-site-reachable)).

## Setup

```bash
git clone <this repository> press-digest && cd press-digest
python3 -m venv .venv
. .venv/bin/activate                 # Windows: .venv\Scripts\activate
pip install -e .
playwright install chromium          # downloads the browser the app uses

cp config.example.yaml config.yaml   # then edit config.yaml if needed
pressdigest set-api-key              # paste the Anthropic API key (stored readable only by you)
pressdigest set-password             # the password she will use for the site (12+ characters)
```

### 1. Sign her in to each publication (once)

Do this at the machine itself, with her present, because it opens a visible browser window:

```bash
pressdigest login                    # all publications
pressdigest login variety deadline   # or just some
```

The command opens a browser window with a tab per publication. She signs in to each one, ticking "remember me" where offered. When she has finished, close the window, and the sign-ins are saved in `data/browser-profile/`.

Sign-ins do expire eventually; how often depends on each publication. When one expires, the site shows a notice, and you run `pressdigest login <publication>` again.

### 2. Check every publication

```bash
pressdigest check-sources
```

For each publication this prints `OK` with the number of stories found, or `FAIL` with the reason and any feeds the site advertises. **Fix every FAIL before relying on the digest**:

- **The site advertises a feed:** set `discovery: feed` and paste one of the listed addresses as `feed_url` in `config.yaml`.
- **The site has no feed:** use `discovery: page` with a `listing_url` (for example the site's "Latest news" page) and a `link_pattern` that article links match. Look at a few real article addresses to write the pattern.

**Note:** none of the feed addresses in `config.example.yaml` could be tested while this was written, so `check-sources` is the real test.

### 3. Teach it each site's paywall wording

1. Open an article from each publication in a private (signed-out) browser window.
2. Copy a phrase that only appears when you're **not** signed in, such as "Subscribe to continue reading".
3. Add it to that publication's `paywall_phrases` in `config.yaml`.

Without this step, a sign-in wall can only be detected by the article being unusually short.

### 4. Try a run

```bash
pressdigest run
```

The first run reads every story from roughly the last two days, so it takes longer than later runs.

### 5. Start the server

```bash
pressdigest serve
```

The site is now available at <http://127.0.0.1:8080> on that machine. For testing over plain `http://`, set `secure_cookies: false` in `config.yaml`, and set it back to `true` before going live.

The daily run happens automatically at `schedule.run_time`. If the machine was off at that time, the run happens as soon as the server starts. The Status tab has a **Run now** button.

## Keep it running (Linux, systemd)

Create `/etc/systemd/system/pressdigest.service`, replacing the user and paths:

```ini
[Unit]
Description=Press Digest
After=network-online.target
Wants=network-online.target

[Service]
User=pressdigest
WorkingDirectory=/home/pressdigest/press-digest
ExecStart=/home/pressdigest/press-digest/.venv/bin/pressdigest serve
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
```

Then run `sudo systemctl enable --now pressdigest`. On macOS use a LaunchAgent, and on Windows use Task Scheduler "at startup", both running the same `pressdigest serve` command from the project folder.

## Making the site reachable

The app listens only on the machine itself (`127.0.0.1`), so it is never directly exposed. To reach it from her phone or laptop, publish it through **Cloudflare Tunnel**:
- The machine makes an outbound connection to Cloudflare, so no ports are opened on the router.
- A named tunnel needs a free Cloudflare account and a domain whose DNS is managed by Cloudflare.
- Point the tunnel's public hostname at `http://localhost:8080`.
- The "quick tunnel" (`trycloudflare.com`) is for testing only.
- Follow Cloudflare's current "Cloudflare Tunnel" setup guide on <https://developers.cloudflare.com/>. Exact menu steps change, so use their page rather than a copy here.

Keep `secure_cookies: true`, because the tunnel serves the site over HTTPS. For a second lock on the door, Cloudflare Access can require an email code before the password page is even shown.

## Day-to-day operation

| Situation | What to do |
|---|---|
| Site shows "sign-in has expired" for a publication | Run `pressdigest login <key>` at the machine with her. |
| Status tab shows "the site refused access" | That publication is skipped for the day. If it keeps happening, the publication is not workable with this approach. Remove it, or switch it to `mode: headlines`. |
| A publication shows `could not list stories` | Run `pressdigest check-sources` and fix its feed settings. |
| Add a publication | Add a block to `config.yaml`, run `check-sources`, then `login <key>`. |
| Logs | `data/pressdigest.log` |

## Data and security

- **Everything lives in `data/`.** That covers the database, the browser profile holding her sign-ins, the logs, the hashed site password and the API key. Treat the folder as sensitive, because anyone with a copy could use her publication sign-ins.
- **Not in Git.** `data/` and `config.yaml` are excluded.
- **Back up** `config.yaml` and `data/pressdigest.sqlite3` if you want to keep history. Don't back up `data/browser-profile/`, because signing in again is the recovery.
- **Site protection:**
  - a password stored as a salted scrypt hash;
  - 5 failed attempts lock an address out for 15 minutes;
  - CSRF protection on every form;
  - strict security headers.
- **AI data.** Article text is sent to Anthropic's API for summarising.

## Development

```bash
pip install -e ".[dev]"
python -m pytest
```

The tests include an end-to-end run with a real headless browser against a local test site. It is skipped if no Chromium is found; set `PRESSDIGEST_TEST_CHROME` to a Chromium binary to run it.

## Project history

[`docs/`](docs/) and [`power-automate/`](power-automate/) hold earlier designs: a Power Automate flow, then a larger Microsoft 365 integrated application. Both were superseded by this simpler server. They are kept for reference only.
