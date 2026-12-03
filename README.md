<img src="./assets/banner.svg" alt="inboxctl: many Gmail accounts, one command line" width="100%" />

**inboxctl** drives several Gmail accounts from one terminal: read, reply, send now or
schedule for later. A scheduled follow up can carry an **unless replied** guard: if
anyone answers the thread before the send time, the follow up quietly stands down.

One Python file, standard library only, JSON output, so it works the same for a human, a
cron job or an AI agent.

```bash
inboxctl send work --thread 18c2f0a1b --at "2026-12-08 09:00" --unless-replied \
  --body "Hi Anna, just bringing this back to the top of your inbox."
```

## Why

- **No embarrassing follow ups.** The guard checks the thread right before sending, so a
  nudge never lands after the client already said yes.
- **Many inboxes, one tool.** Each account gets an alias (`work`, `sales`, `support`) and its
  own token. No browser tabs, no copy and paste between profiles.
- **Safe to run twice.** The queue file is locked, every job is sent at most once, one
  failing job never blocks the rest.
- **Private by default.** Tokens live in files with mode 600, only the refresh token is kept,
  OAuth uses PKCE on a loopback port. Nothing leaves your machine except calls to Google.

## Setup

0. `install -m 755 inboxctl.py ~/.local/bin/inboxctl` (Python 3.9 or newer).
1. In Google Cloud, enable the Gmail API and create an OAuth client of type **Desktop app**.
2. Save its JSON as `~/.config/inboxctl/client.json`.
3. Connect each account once:

```bash
inboxctl auth work
inboxctl auth sales
```

## Commands

| Command | What it does |
|---|---|
| `inboxctl accounts` | Connected aliases and addresses |
| `inboxctl inbox work -q "is:unread" -n 20` | Messages as JSON: id, thread, from, subject, snippet |
| `inboxctl send work --to a@b.com --subject Hi --body @note.txt` | Send now |
| `inboxctl send work --thread ID --body "..."` | Reply in thread, recipient picked from the thread |
| `... --at "2026-12-08 09:00"` | Schedule instead of sending |
| `... --unless-replied` | Skip if someone answered after you scheduled |
| `inboxctl queue` / `inboxctl cancel ID` | See or cancel scheduled mail |
| `inboxctl run` | Send what is due. Put it in cron or a systemd timer |

Cron example, every five minutes:

```
*/5 * * * * /usr/bin/python3 /path/to/inboxctl.py run >> ~/.local/state/inboxctl.log 2>&1
```

## Test

```bash
python3 test_inboxctl.py
```

Runs offline against a fake Gmail: the reply guard, threading headers, the queue and the
"never send twice" rule.

## Scope

Gmail only, plain text bodies, scopes `gmail.send` and `gmail.readonly`. Attachments and
HTML are easy to add in `build_raw` when you need them.

MIT license.
