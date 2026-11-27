# dmarc-watch

Polls a mailbox for DMARC aggregate reports and opens one mikoshi chat per run that found any. One file, `dmarc_watch.py`.

Every 30 minutes it searches INBOX over IMAP (read-only: mails stay where they are and stay unread) for mails to `REPORT_ADDRESS` or with a report subject, unpacks the attachment, and rates each report against what it has learned so far: the domains, the policy receivers see, and the sender networks and DKIM selectors that have produced a passing record. It writes the reports to the "DMARC" workspace and posts a summary there, where the `dmarc_analyst` agent says whether a reason is a real problem.

## What gets flagged

| Reason | When |
|---|---|
| `new_domain` | First report for a domain |
| `new_sender` | A network not seen passing before got mail delivered |
| `policy_changed` | A receiver sees a different policy than the one learned |
| `own_mail_rejected` | Mail from a known sender network was quarantined or rejected |
| `signature_broken` | Mail with a known DKIM selector failed verification and was not delivered |
| `unreadable` | A mail that looked like a report could not be parsed |

Strangers' mail that receivers quarantine or reject is the policy working, so it is not flagged. The first three fire once per domain or network; the others every time.

State is `data/state.json` (gitignored): seen mails, stored reports, what was learned, and chats still to open. Delete it to start over.

## Setup

1. Create a `.env` file:
   ```sh
   # Mailbox that receives the reports. Port 993 with implicit TLS; use an app password.
   IMAP_HOST=
   IMAP_PORT=993
   IMAP_USERNAME=
   IMAP_PASSWORD=
   IMAP_MAILBOX=INBOX

   # The address reports are sent to (the rua address). Mails to it are always checked.
   REPORT_ADDRESS=postmaster@example.com

   MIKOSHI_BASE_URL=http://localhost:9002
   MIKOSHI_WORKSPACE_NAME=DMARC
   DMARC_AGENT=dmarc_analyst
   ```
2. `uv sync`
3. Restart mikoshi once, so the `dmarc_analyst` plugin is registered: `just mikoshi restart`.
4. `uv run dmarc-watch check --dry-run` to see what the first run would do, then `just dmarc-watch start`.

## Usage

```sh
uv run dmarc-watch check            # one poll now
uv run dmarc-watch check --dry-run  # poll and rate, but save nothing and open no chat
uv run dmarc-watch replay FILE      # rate a saved report attachment (gzip, zip or XML); --fresh ignores what was learned
```

`just dmarc-watch` lists the service commands: `start`, `stop`, `restart`, `check`, `log`.

If mikoshi is unreachable, the run still records the reports. The chat and the workspace files follow on the next run.
