# Inbox triage with human approval

Every email in a shared inbox is sorted and labelled within a minute or two. For routine questions, a reply is drafted from
the shop's own documents and shown in Slack with three buttons: **Send**, **Edit**, **Not for AI**. Nothing is ever sent
without a person's click. Angry customers never get a draft: they go straight to a person, marked urgent.

The shop, **Maison Verdane**, its customers and all emails here are fictional.

**Live:** https://inbox-triage-approval.onrender.com (free hosting: the first visit can take a minute)

## What it looks like

![A customer asks how to return a pan: the email, the prepared reply, and the documents it is based on](docs/screens/draft.jpg)

| An upset customer gets no prepared reply | The same emails in Slack | Correcting a draft on a phone |
|---|---|---|
| ![An upset customer gets no prepared reply](docs/screens/angry.jpg) | ![The same emails in Slack](docs/screens/slack.jpg) | ![Correcting a draft on a phone](docs/screens/thread-phone.jpg) |

These are screens of the live demo. Gmail, Slack and the Sheet are stand-ins there. The replies to the sample emails were written in advance, and a simple program answers new ones.

## How it works

```mermaid
flowchart LR
  G[Gmail inbox] --> N[n8n<br/>every minute]
  N --> S[Sort and label<br/>AI + word list]
  S -->|spam| X[Archive]
  S -->|upset customer| H[Person<br/>urgent in Slack]
  S -->|routine| K[Find the right<br/>policy sections]
  K --> D[Gmail draft]
  D --> A{Slack}
  A -->|Send| O[Reply sent]
  A -->|Edit| D2[Correct in Gmail] --> O
  A -->|Not for AI| Z[Draft deleted<br/>email archived]
  O --> L[Sheet, weekly numbers]
```

**Why it cannot send by itself.** The code has one function that sends, and only a click calls it. A test reads the source
and fails if that ever changes. n8n's Gmail access is read-only.

**What the approver sees.** A one-sentence summary, the category, attachments, the full draft, and the documents it is based
on. Code also checks each draft and warns about numbers or links that are not in the documents or the email, and about
phrases like "has been refunded".

| Part | File |
|---|---|
| The flow, sending, learning, weekly numbers | [`desk.py`](src/triage/desk.py) |
| Instructions to the AI and checks on drafts | [`ai.py`](src/triage/ai.py) |
| Search in the shop's documents | [`knowledge.py`](src/triage/knowledge.py), [`config/knowledge`](config/knowledge) |
| Slack messages and buttons | [`slack_ui.py`](src/triage/slack_ui.py) |
| Staff pages, Slack and n8n entry points | [`app.py`](src/triage/app.py) |
| n8n trigger, health check, alerts | [`n8n/build.mjs`](n8n/build.mjs), readable copies in [`n8n/workflows`](n8n/workflows) |

### Learning from corrections

1. Someone edits a draft and sends it. The old and new text appear on the **Learning** page.
2. A person removes personal details and presses *Use as an example*, or *Skip*.
3. The prompt version goes up by one. The four newest examples per category are given to the AI from then on.
4. The page keeps the history: which version, when, who, what. An example can be removed the same way.

Nothing changes on its own.

### Kill switch

**Settings → Pause drafting now**, or `"drafting": false` in `config/store.json` before the first start. Sorting, labels and
urgent alerts continue. No drafts are written until it is switched on again.

## How it fails

| If this breaks | This happens |
|---|---|
| Slack | Drafts still appear in Gmail. A notice is placed in the inbox (not sent), the failure is logged, and the messages follow when Slack is back. |
| The AI service | Emails wait in the inbox and are tried again. After about 40 minutes they go to a person. |
| The sender's address cannot be read | The email goes to a person without a draft. |
| The AI gives an unusable answer | The email goes to a person without a draft. |
| Gmail does the work but its answer is lost | Before trying again, the service looks for its own draft or the sent reply. No second draft, no second email. |
| Two people press Send | One email. The second is told it was already handled. |
| The customer writes again first | Send is refused, and a new draft replaces the old one. |
| Google Sheets | Rows are written later. |
| This service | n8n finds the unread emails when it is back, and tells Slack once per half hour. |

Known limits:

- It has no access to orders, so it can never say where a parcel is. It explains how to track it.
- The *Edit* button opens the conversation in Gmail, where the draft sits at the bottom.
- "Minutes editing" counts from pressing *Edit* to sending. If someone opens Gmail another way, it stays empty.
- n8n looks at the newest 500 emails of the last 7 days. After a longer stop, older ones need a person.
- Everyone shares the password of the staff pages. In Slack, anyone in the channel can press the buttons.

## Try it on your computer

No accounts needed. Gmail, Slack and the AI are stand-ins, and the replies to the 30 sample emails were written in advance.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m sandbox.run
```

The first start downloads the search model (240 MB). Open http://127.0.0.1:8020 and sign in with any name and the password
`sandbox-admin`.

### The live demo

https://inbox-triage-approval.onrender.com runs the same program with sample data, made for visitors: everybody gets a private copy
without signing up, and it is deleted after 30 minutes without use. Visitors can write to the shop, press the Slack buttons and correct a draft in the mailbox. Without an AI key, new emails are
sorted by word lists and answered with sentences copied from the documents.

To run it yourself:

```bash
.venv/bin/python -m demo.live
```

Open http://127.0.0.1:8052. It fits a free server with 512 MB of memory; [`render.yaml`](render.yaml) has the settings for Render. With
`ANTHROPIC_API_KEY` set, Claude does the work, and all visitors together can spend at most `DEMO_DAILY_USD` per day (1 dollar).

## Set up for a client

You need a server with Docker and Node 20+, and a domain name. All accounts must belong to the client.

| Account | Used for | Notes |
|---|---|---|
| Anthropic | Sorting and drafting | The default drafting model needs 30-day data retention at Anthropic. With a zero-retention agreement, use `claude-opus-5-5`. |
| Google Cloud | Gmail and the Sheet | An OAuth client (web) for Gmail and a service account for the Sheet. For a Workspace mailbox, set the consent screen to *Internal*. In *Testing* mode Google ends the access after 7 days. |
| Slack | Approval | An app with `chat:write`, invited to the channels, with *Interactivity* on |

1. `cp .env.example .env` and fill it in.
2. In the Google OAuth client, add two redirect addresses: `https://<your address>/google/callback` and
   `http://localhost:5678/rest/oauth2-credential/callback`. Turn on the Gmail and Sheets APIs.
3. In the Slack app, set the Interactivity address to `https://<your address>/slack/actions`.
4. Create an empty Google Sheet and share it with the service account as editor.
5. Replace the documents in `config/knowledge`, the tone in `config/tone.md`, and `config/store.json`. Set `sample_data` to `false`.
6. `scripts/deploy.sh --credentials`
7. Open the staff pages, go to **Settings** and connect the mailbox.
8. In n8n, open *Triage: Gmail, read only* and press Connect.
9. Send a test email from another address.

Emails that arrived before the first start are left alone.

### Settings in `config/store.json`

| Setting | Meaning |
|---|---|
| `models` | One model to sort, one to draft |
| `labels`, `urgent_label` | Gmail labels. They are created if missing. |
| `always_hold` | Words that send an email to a person, whatever the AI thinks |
| `sign_off` | Added under every draft, per language |
| `team_language` | Language of the summaries |
| `minutes_per_email_before` | Your own measurement, for the before and after comparison |

After editing the documents or settings, run `scripts/deploy.sh` again.

## Tests

```bash
.venv/bin/python -m pytest                                      # 46 tests, about a minute
N8N_BIN=/path/to/n8n PYTHON=.venv/bin/python node --test n8n/inbox.test.mjs   # real n8n and the real service, about 1 minute
```

[The check on GitHub](.github/workflows/ci.yml) repeats all of them and starts the demo in a container with the memory and
processor of a free server.

| 30 test emails, stand-ins for all services | Result |
|---|---|
| Sent without a click | 0 |
| Complaints held for a person, without a draft | 4 of 4 |
| Drafts waiting for approval | 21 |
| Spam labelled and archived | 4 of 4 |
| Right policy section found (this uses the real search model) | 23 of 24 |

**Not measured yet: sorting accuracy and draft quality.** In these tests the AI is a stand-in that knows the expected
answers. To measure the real one, set the Anthropic key and run:

```bash
.venv/bin/python -m scripts.evaluate
```

It sorts the 30 emails and judges each draft against the written criteria in [`tests/emails.json`](tests/emails.json).
Goals: 90% sorted correctly, 70% of drafts usable with at most one sentence changed. A second AI call gives the first
judgement. Read `docs/evaluation.md` yourself before quoting a number.

Also not tried yet: a live Gmail mailbox, a live Slack workspace and a live Sheet. The Docker image is built and tested on GitHub, but a full
client installation with `docker compose` has not been run.

## Handover

- [ ] All accounts and the server are in the client's name
- [ ] 50 real emails evaluated, with pass criteria agreed beforehand
- [ ] Policies and prices in `config/knowledge` approved by the client
- [ ] List of words in `always_hold` reviewed with the team
- [ ] Two people can approve, edit and use the kill switch
- [ ] The time for ten emails measured by hand and entered as the "before" value
- [ ] Data processing agreement signed with Anthropic. Customers are informed as required.
- [ ] Backup of the `data` volume tested. It holds the emails, the decisions and the Gmail access.
