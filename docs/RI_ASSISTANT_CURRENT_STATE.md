[Back to main README](../README.md)

# RI Assistant — current implementation state

Updated: 2026-10-02

## In production

- One Telegram bot for calendar and mail interactions.
- A shared text and voice intake path.
- Google Calendar reading, creation, updates, cancellation, event lookup and free-window responses.
- Responses API intent interpretation backed by short-lived edit and plan context.
- Daily Calendar Brief at 08:00 Moscow time.
- Daily Mail Brief at 08:05 Moscow time.
- Gmail and IMAP collection are isolated so one source failure does not suppress the rest of the brief.
- Mail ledger and Awaiting Reply state use n8n Data Tables.
- A common n8n failure alert workflow is attached to the three active assistant workflows.

## Deliberate limits

- Email sending is out of scope.
- Route optimisation, durable personal memory and full travel-time planning remain future work.
- The workflow snapshots in this repository are redacted and require private credentials before import.

## Operational validation still worth repeating after credential changes

- Telegram message delivery after a n8n restart.
- Google Calendar credential refresh.
- Gmail and IMAP source collection independently.
- A full morning sequence across two consecutive days.
