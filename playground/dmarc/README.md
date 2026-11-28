# dmarc-watch

Polls a mailbox for DMARC aggregate reports, flags anything unusual, and posts the new ones to a mikoshi chat.

## Setup

1. Create a `.env` file:
   ```sh
   IMAP_HOST=
   IMAP_PORT=993
   IMAP_USERNAME=
   IMAP_PASSWORD=
   IMAP_MAILBOX=INBOX

   REPORT_ADDRESS=postmaster@example.com  # the rua address

   MIKOSHI_BASE_URL=http://localhost:9002
   MIKOSHI_WORKSPACE_NAME=DMARC
   DMARC_AGENT=dmarc_analyst
   ```
2. `uv sync`
3. `just mikoshi restart`, which registers the `dmarc_analyst` plugin.
4. `just dmarc-watch check --dry-run`, then `just dmarc-watch start`.

`just dmarc-watch` lists the service commands. State is in `data/state.json`; delete it to start over.
