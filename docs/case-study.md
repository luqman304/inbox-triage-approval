# Case study: "I answer the same ten questions all day"

*Demonstration project. Maison Verdane is a fictional shop and all emails are sample data.*

**The problem, in the owner's words.** "Sixty emails a day, and most ask the same things. The angry ones get lost between
the others. But I will not let a robot write to my customers on its own."

**Before.** Two people read every email in order of arrival. Replies were copied from older ones.

**What was built.** Each email is sorted and labelled when it arrives. Spam is put away. For routine questions a reply is
prepared from the shop's own rules, in French or English, and shown in Slack: the summary, the category, the full text, and
the page it is based on. One click sends it. Another opens it in Gmail for a correction. A third says "not for AI".

Upset customers never get a prepared answer. They go to a person at once, marked urgent.

When a colleague corrects a draft, the correction can be used as an example. A person decides that, every time.

**How it fails safely.** We disconnected Slack. The drafts were still waiting in Gmail, a notice appeared in the inbox, and
nothing was sent. When Slack came back, so did the messages.

**Measured on 30 test emails, in a test environment with simulated outside services.**

| | |
|---|---|
| Emails sent without a click | 0 |
| Complaints held for a person | 4 of 4 |
| Right policy section found | 23 of 24 |
| Sorting accuracy with the real AI | Not yet measured |
| Drafts usable as they are | Not yet measured |

**Offer.** Test: one inbox and 50 of your emails, with pass criteria agreed before we start. Starter: full build and 30 days
of support. Monthly: tuning and a weekly report.

**Tools.** Gmail, Slack, n8n, Claude, Python, FastAPI, Google Sheets.
