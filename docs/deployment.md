[Back to main README](../README.md)

# Deployment notes

This repository is a sanitized reference for the RI Executive Assistant production layout. It is not a copy-paste production deployment.

## Services

- `ri-assistant-core` runs from `ri-assistant-core/compose.yaml` with no published port.
- n8n runs separately and owns Telegram, Google Calendar, Gmail/IMAP and OpenAI credentials.
- Mail state is stored in n8n Data Tables; Google Sheets is not required by the active assistant workflows.
- The IMAP status tracker is an isolated component.

## Safe setup order

1. Deploy `ri-assistant-core` with a generated `RI_ASSISTANT_CORE_KEY` and a project-scoped OpenAI API key in a private `.env` file.
2. Configure private n8n credentials for Telegram, Google Calendar, Gmail, IMAP and OpenAI.
3. Import the three sanitized snapshots in `n8n/`.
4. Configure Data Tables for mail classification, source health and awaiting replies.
5. Set 08:00 and 08:05 Moscow schedules.
6. Validate Telegram text, Telegram voice, calendar read/create/update/cancel, and each available mail source before activation.

## Operational rule

If Gmail or an IMAP source becomes unavailable, reconnect only its credential and keep the remaining brief sources running. A source failure must be visible in the brief; it must not be reported as an empty inbox.

Do not publish `.env`, n8n credentials, calendar IDs, mailbox identifiers, webhook URLs, chat IDs, execution records, private backups or email data.
