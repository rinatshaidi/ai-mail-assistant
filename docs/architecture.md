# RI Assistant architecture

RI Executive Assistant is a hybrid system: n8n operates integrations and scheduling; `ri-assistant-core` handles bounded conversational state and natural-language action interpretation.

## Runtime components

| Component | Responsibility |
| --- | --- |
| Existing Telegram bot | Text and voice user interface |
| n8n Telegram Intake | Receives messages, transcribes voice, loads calendar context, routes actions and confirms results |
| Google Calendar | Source of events and destination for calendar actions |
| `ri-assistant-core` | Responses API interpretation, edit target context, plan context and deterministic free-slot calculations |
| Morning Calendar Brief | At 08:00 Moscow time, builds a compact schedule for the day |
| Mail Brief | Collects metadata from Gmail and IMAP, uses an n8n Data Table ledger, and renders the 08:05 executive mail brief |
| IMAP status tracker | Isolated health and reply-status support for IMAP sources |

## Calendar path

1. Telegram text and voice converge into one normalized request.
2. n8n loads a calendar window based on the requested date.
3. The core returns a structured action: create, update, cancel, search, day plan, task proposal or clarify.
4. n8n validates action data and performs the Google Calendar operation.
5. Telegram receives a short confirmation or a list of results.

Explicit Russian dates, numeric dates, today, tomorrow and the day after tomorrow are parsed deterministically. Requests such as “покажи свободное время”, “найди свободный слот” and “выдели свободное окно” return available intervals from 08:00 to 23:00 with a 30-minute buffer around timed events.

## Mail path

1. Gmail and IMAP metadata are collected independently.
2. A failed source is recorded; it does not stop the other source or the brief renderer.
3. Metadata is classified into Important, Medium and Other.
4. The ledger retains reply state for Important and Medium messages.
5. The 08:05 brief reports Awaiting Reply and labels unavailable sources as incomplete data.

No email body or attachment is persisted by the published design. The assistant never sends email.

## Boundaries

The production service runs on an isolated Docker network. Credentials remain in n8n and the private environment; the core receives only task data necessary to resolve a request. The repository snapshots remove credentials, runtime state and personal identifiers.
