# RI Executive Assistant

RI Executive Assistant is a production-oriented personal assistant for Telegram. It accepts text and voice messages, reads Google Calendar, prepares daily calendar and mail briefs, and replies with concise actionable results.

The public repository contains sanitized production snapshots. It contains no credentials, mailbox addresses, Telegram chat IDs, OAuth tokens, email content, attachments, or execution data.

## What is implemented

- **Telegram assistant** — one existing bot receives text and voice; voice is transcribed and follows the same intent path as text.
- **Calendar** — creates, updates, cancels and finds events; answers schedule queries; shows free windows from 08:00 to 23:00 Moscow time with a 30-minute meeting buffer.
- **Natural-language planning** — the Python core uses the OpenAI Responses API to interpret normal Russian phrasing and retains short-lived edit and planning context.
- **Morning Calendar Brief** — a compact Telegram schedule for the current day at 08:00 Moscow time.
- **Morning Mail Brief** — a compact summary at 08:05 Moscow time: Important, Medium, Awaiting Reply and aggregate Other counts.
- **Partial source resilience** — an unavailable mail source is reported in the brief instead of preventing the remaining sources from being summarized.
- **No outbound email** — the assistant reads, classifies and reminds; it does not send email.

## Architecture

```text
Telegram text / voice
        │
        ▼
n8n Telegram Intake ──► transcription / normalization ──► Google Calendar context
        │                                                        │
        └────────────────────► ri-assistant-core ────────────────┘
                              Responses API intent interpretation
                                        │
                                        ▼
                          n8n action routing → Calendar → Telegram

08:00 Morning Calendar Brief ───────────────────────────► Telegram
08:05 Mail collection + ledger + executive brief ───────► Telegram
```

`ri-assistant-core` is an isolated FastAPI service with private SQLite state for short-lived conversation context. n8n owns external integrations, schedules and delivery.

## Repository layout

- [`ri-assistant-core/`](ri-assistant-core/) — FastAPI core and tests, synchronized with the production service.
- [`n8n/ri-assistant-telegram-intake.workflow.json`](n8n/ri-assistant-telegram-intake.workflow.json) — sanitized active Telegram intake snapshot.
- [`n8n/morning-calendar-brief.workflow.json`](n8n/morning-calendar-brief.workflow.json) — sanitized active calendar brief snapshot.
- [`n8n/mail-brief.workflow.json`](n8n/mail-brief.workflow.json) — sanitized active mail brief snapshot.
- [`imap-status-tracker/`](imap-status-tracker/) — isolated IMAP status component.
- [`docs/`](docs/) — architecture, deployment, security and current-state notes.

## Using the n8n snapshots

The workflow files document real production topology but are intentionally not one-click deployable:

1. Import a snapshot into a private n8n instance.
2. Create private Google Calendar, Gmail/IMAP, Telegram and OpenAI credentials.
3. Replace credential placeholders and the Telegram chat destination privately.
4. Configure the required n8n Data Tables for the mail ledger.
5. Validate each workflow with a test recipient before activation.

Never commit `.env`, n8n exports containing credentials, production execution data, email bodies or Telegram identifiers. See [Security](docs/security.md) and [Architecture](docs/architecture.md).
