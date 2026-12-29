"""From a new email to a decision. An email leaves this system in one place only: send(), after a person's click."""

import json
import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

from . import mail, slack_ui
from .ai import Ai, ModelDown, NoAnswer, warnings
from .knowledge import Knowledge
from .services import Gmail, ServiceError, Sheets, Slack
from .store import now_iso

log = logging.getLogger("triage")
EMAIL_COLUMNS = [
    "Received",
    "From",
    "Subject",
    "Category",
    "Urgent",
    "Language",
    "Attachments",
    "Outcome",
    "Sentences changed",
    "Reason",
    "Decided by",
    "Minutes to label",
    "Minutes to decision",
    "Minutes editing",
    "Prompt version",
    "Sample data",
]
WEEK_COLUMNS = [
    "Week from",
    "Emails",
    "Complaints held",
    "Spam archived",
    "Drafts decided",
    "Sent as drafted",
    "One sentence changed",
    "More changed",
    "Not used",
    "Drafts usable",
    "Average minutes to label",
    "Average minutes to decision",
    "Average minutes editing",
    "Minutes per email before",
    "Sample data",
]
TABS = {"Emails": EMAIL_COLUMNS, "Weekly": WEEK_COLUMNS}
OPEN = ("waiting", "held")


class Refused(Exception):
    """A click that cannot be carried out, with the reason to show."""


class Desk:
    def __init__(self, settings, store, clock=lambda: datetime.now(UTC), knowledge=None):
        self.s, self.store, self.clock, self.config = settings, store, clock, settings.config
        self.gmail, self.slack, self.sheets, self.ai = (
            Gmail(settings, store),
            Slack(settings),
            Sheets(settings),
            Ai(settings),
        )
        self.knowledge = knowledge or Knowledge(settings.knowledge, settings.get("FASTEMBED_CACHE"), settings.get("SEARCH_MODEL_FOLDER"))
        self.mailbox = settings.get("MAILBOX").lower()
        # A restart in the middle of sending: open it again, then look in Gmail what happened.
        store.run("UPDATE emails SET status='waiting' WHERE status='sending'")
        self.stop, self.wake, self.lock, self.checked = threading.Event(), threading.Event(), threading.Lock(), 0.0
        if not store.setting("installed_at"):
            store.set_setting("installed_at", str(int(clock().timestamp() * 1000)))

    # ---- intake ----
    def unseen(self, ids: list[str]) -> list[str]:
        have = {
            x["id"] for x in self.store.rows(f"SELECT id FROM emails WHERE id IN ({','.join('?' * len(ids))})", *ids)
        }
        return [i for i in ids if i not in have]

    def receive(self, message: dict) -> dict:
        """Keeps the raw email first. Mail from before the set-up, our own mail and our own notices are only noted."""
        m = mail.parse(message)
        arrived = datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC).isoformat(timespec="milliseconds")
        old = int(message["internalDate"]) < int(self.store.setting("installed_at"))
        skip = (
            "older than the set-up"
            if old
            else "a notice from this service"
            if mail.header(message, "X-Triage-Notice")
            else "sent by the team"
            if m["sender"] == self.mailbox
            else ""
        )
        new = self.store.run(
            "INSERT OR IGNORE INTO emails (id, thread, raw, received_at, sender, sender_name, subject, body, attachments, status, outcome) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            m["id"], m["thread"], json.dumps(message), arrived, m["sender"], m["sender_name"][:100], m["subject"][:300], m["body"][:20000], json.dumps(m["attachments"], ensure_ascii=False), "done" if skip else "received", skip,
        )  # fmt: skip
        if new and not skip:
            self.wake.set()
        return {"new": bool(new), "ignored": skip}

    # ---- sorting and drafting ----
    def drafting_on(self) -> bool:
        return self.store.setting("drafting", "on" if self.config["drafting"] else "off") == "on"

    def process(self, n: int) -> None:
        e = self.store.email(n)
        try:
            self._process(e)
        except (ModelDown, ServiceError) as err:
            attempts = e["attempts"] + 1
            self.store.log(n, "sorting", "will try again" if attempts < 8 else "gave up", str(err)[:400])
            if attempts >= 8:
                self._hold(n, "This email could not be sorted automatically. Please handle it yourself.")
            else:
                self.store.update(n, attempts=attempts, next_at=time.time() + min(1800, 10 * 2**attempts))
            what = "The AI service" if isinstance(err, ModelDown) else "Gmail"
            self.alert("processing", f"{what} is failing, so new emails are waiting in the inbox. {str(err)[:200]}")
        except Exception as err:  # a bug must not stop the next email
            log.exception("email %s failed", n)
            self.store.log(n, "sorting", "", f"{type(err).__name__}: {err}"[:400])
            self._hold(n, "This email could not be processed. Please handle it yourself.")

    def _process(self, e: dict) -> None:
        n, message = e["n"], json.loads(e["raw"])
        m = mail.parse(message)
        thread = self.gmail.thread(e["thread"])
        if not e["sorted_at"]:
            e = self._sort(e, m)
        later = [x for x in thread if int(x["internalDate"]) > int(message["internalDate"])]
        if any("SENT" in x.get("labelIds", []) for x in later):
            return self._finish(n, ("received",), "answered")
        before = self.store.rows(
            "SELECT * FROM emails WHERE thread=? AND n<? AND status IN ('waiting','held')", e["thread"], n
        )
        for old in before:
            if old["draft_id"]:
                self.gmail.delete_draft(old["draft_id"])
            self._finish(old["n"], OPEN, "replaced")
        if any(old["status"] == "held" for old in before):
            return self._hold(n, "An earlier email in this conversation was still waiting for a personal answer.")
        if e["category"] == "spam":
            return self._finish(n, ("received",), "spam archived")
        if e["urgent"]:
            return self._hold(n, "No draft was written, because this customer is upset. Please answer personally.")
        if m["robot"] or e["note"] == "no reply needed":
            return self._finish(n, ("received",), "no reply needed")
        if not self.drafting_on():
            self.store.log(n, "drafting", "paused, labelled only")
            return self._finish(n, ("received",), "drafting paused")
        self._draft(e, m, message, thread)

    def _sort(self, e: dict, m: dict) -> dict:
        n = e["n"]
        try:
            r = self.ai.sort(m)
        except NoAnswer as err:
            self.store.log(n, "sorting", "a person has to look", str(err))
            r = {
                "category": "other",
                "angry": False,
                "needs_reply": True,
                "confidence": "low",
                "language": "en",
                "summary": "The AI could not sort this email.",
            }
        text = f"{m['subject']} {m['body']}".lower()
        words = [w for w in self.config["always_hold"] if w in text]
        category = r["category"]
        if category == "spam" and r["confidence"] == "low":
            category = "other"  # doubtful spam stays in the inbox
        # Spam often uses alarming words, so the word list does not apply to it.
        urgent = category != "spam" and not m["robot"] and (r["angry"] or category == "complaint" or bool(words))
        if urgent:
            category = "complaint"
        labels = [self.config["labels"][category]] + ([self.config["urgent_label"]] if urgent else [])
        self.gmail.change(e["id"], labels, archive=category == "spam")
        note = "no reply needed" if not r["needs_reply"] and not urgent else ""
        fields = {
            "category": category,
            "urgent": int(urgent),
            "language": r["language"],
            "summary": r["summary"][:500],
            "note": note,
            "sorted_at": now_iso(),
        }
        self.store.update(n, **fields)
        self.store.log(n, "sorted", r | {"words": words, "labels": labels, "model": self.ai.names["sort"]})
        return e | fields

    def _draft(self, e: dict, m: dict, message: dict, thread: list[dict]) -> None:
        n = e["n"]
        if not m["reply_to"]:
            return self._hold(n, "The sender's address cannot be read, so no draft was written. Please look at this email in Gmail.")
        earlier = "\n\n".join(
            f"{mail.header(x, 'From')}:\n{mail.body_of(x)[:2000]}"
            for x in thread
            if int(x["internalDate"]) < int(message["internalDate"]) and "DRAFT" not in x.get("labelIds", [])
        )[-8000:]
        sections = self.knowledge.search(m["subject"], m["body"])
        version = self.version()
        try:
            r = self.ai.draft(m, sections, earlier, self.lessons(e["category"]))
        except NoAnswer as err:
            self.store.log(n, "drafting", "a person has to answer", str(err))
            return self._hold(n, "No draft could be written for this one. Please answer it yourself.")
        sign = self.config["sign_off"]
        text = f"{r['reply'].strip()}\n\n{sign.get(e['language'], sign['en'])}"
        notes = warnings(r, sections, m, earlier)
        if m["reply_to"] != m["sender"]:
            notes.append(f"The reply would go to {m['reply_to']}, not to the sender {m['sender']}.")
        # After a lost answer from Gmail, the draft may already be there.
        mine = next(
            (x for x in thread if "DRAFT" in x.get("labelIds", []) and mail.header(x, "X-Triage-Id") == e["id"]), None
        )
        if mine:
            text = mail.body_of(mine)
        draft_id = (self.gmail.find_draft(mine["id"]) if mine else "") or self.gmail.create_draft(
            e["thread"], mail.reply(message, m["reply_to"], text, e["id"])
        )
        self.store.update(
            n,
            ("received",),
            status="waiting",
            draft_id=draft_id,
            draft=text,
            sources=json.dumps([s for s in r["sources"] if s in {x["id"] for x in sections}], ensure_ascii=False),
            warnings=json.dumps(notes, ensure_ascii=False),
            prompt_version=version,
        )
        self.store.log(
            n,
            "drafted",
            {"model": self.ai.names["draft"], "prompt_version": version, "sources": r["sources"], "warnings": notes},
        )
        self._tell(n)

    def _hold(self, n: int, note: str) -> None:
        self.store.update(n, ("received",), status="held", note=note)
        self.store.log(n, "held for a person", note)
        self._tell(n)

    # ---- Slack and sheet, through the outbox ----
    def _tell(self, n: int) -> None:
        self.store.enqueue(f"slack:{n}", "slack", {"n": n}, again=True)
        self.store.enqueue(f"sheet:{n}", "sheet", {"n": n}, again=True)
        self.wake.set()

    def _finish(self, n: int, from_status: tuple, outcome: str, **fields) -> bool:
        done = self.store.update(n, from_status, status="done", outcome=outcome, decided_at=now_iso(), **fields)
        if done:
            self.store.log(
                n,
                "finished",
                {"outcome": outcome}
                | {k: v for k, v in fields.items() if k in ("decided_by", "reason", "changed_sentences")},
            )
            self._tell(n)
        return done

    # ---- what a person can do ----
    def send(self, n: int, who: str) -> None:
        """Sends the Gmail draft as it is now, so a correction made in Gmail is what goes out."""
        if not self.store.update(n, ("waiting",), status="sending"):
            raise Refused("This email was already handled.")
        try:
            e = self.store.email(n)
            draft = self.gmail.draft(e["draft_id"])
            if draft is None:
                self.store.update(n, ("sending",), status="waiting")
                self.reconcile(n)
                raise Refused("The draft is no longer in Gmail. It was sent or deleted there.")
            mine = int(json.loads(e["raw"])["internalDate"])
            if any(
                int(x["internalDate"]) > mine and not {"SENT", "DRAFT"} & set(x.get("labelIds", []))
                for x in self.gmail.thread(e["thread"])
            ):
                raise Refused("The customer has written again since this draft. A new one is on its way.")
            final = mail.body_of(draft)
            self.gmail.send_draft(e["draft_id"])
        except (Refused, ServiceError) as err:
            self.store.update(n, ("sending",), status="waiting")
            self.store.log(n, "send", f"asked by {who}", str(err)[:300])
            if isinstance(err, Refused):
                raise
            raise Refused(
                f"Gmail did not confirm. Nothing is lost: look in Gmail, or press Send again. ({str(err)[:120]})"
            ) from err
        self._sent(n, ("sending",), final, who)

    def _sent(self, n: int, from_status: tuple, final: str, who: str) -> None:
        e = self.store.email(n)
        changed = mail.changed_sentences(e["draft"], final)
        if (
            self._finish(
                n,
                from_status,
                "edited" if changed else "accepted",
                final=final,
                changed_sentences=changed,
                decided_by=who,
            )
            and changed
        ):
            self.store.run(
                "INSERT OR IGNORE INTO lessons (email, category, question, before, after) VALUES (?,?,?,?,?)",
                n,
                e["category"],
                e["summary"],
                e["draft"],
                final,
            )

    def gmail_link(self, thread: str) -> str:
        """Opens this conversation in Gmail, in the shared mailbox even if the person has several accounts."""
        address = self.s.get("GMAIL_WEB_URL", "https://mail.google.com/mail/?authuser={mailbox}#all/{thread}")
        return address.format(mailbox=quote(self.mailbox), thread=thread)

    def editing(self, n: int) -> None:
        self.store.run(
            "UPDATE emails SET edit_started_at=COALESCE(edit_started_at, ?) WHERE n=? AND status='waiting'",
            now_iso(),
            n,
        )

    def not_for_ai(self, n: int, reason: str, who: str) -> None:
        e = self.store.email(n)
        if not e or e["status"] != "waiting":
            raise Refused("This email was already handled.")
        try:
            self.gmail.delete_draft(e["draft_id"])
            self.gmail.change(e["id"], archive=True)
        except ServiceError as err:
            self.store.log(n, "not for AI", "", str(err)[:300])
            raise Refused(f"Gmail is not answering, please try again. ({str(err)[:120]})") from err
        self._finish(n, ("waiting",), "not_for_ai", reason=reason[:400], decided_by=who)

    def handled(self, n: int, who: str) -> None:
        if not self._finish(n, ("held",), "handled", decided_by=who):
            raise Refused("This email was already handled.")

    def reconcile(self, n: int) -> None:
        """Notices what people did directly in Gmail."""
        e = self.store.email(n)
        if e["status"] == "waiting" and self.gmail.draft(e["draft_id"]) is not None:
            return
        mine = int(json.loads(e["raw"])["internalDate"])
        answer = next(
            (
                x
                for x in reversed(self.gmail.thread(e["thread"]))
                if "SENT" in x.get("labelIds", []) and int(x["internalDate"]) > mine
            ),
            None,
        )
        if e["status"] == "held":
            if answer:
                self._finish(n, ("held",), "handled", decided_by="Gmail")
        elif answer:
            self._sent(n, ("waiting",), mail.body_of(answer), "Gmail")
        else:
            self._finish(n, ("waiting",), "rejected", reason="Draft deleted in Gmail", decided_by="Gmail")

    # ---- learning, always decided by a person ----
    def version(self) -> int:
        return self.store.one("SELECT COALESCE(MAX(version), 0) v FROM versions")["v"]

    def lessons(self, category: str) -> list[dict]:
        return self.store.rows(
            "SELECT * FROM lessons WHERE status='used' AND category=? ORDER BY version DESC LIMIT 4", category
        )

    def decide_lesson(self, lesson_id: int, use: bool, question: str, after: str, who: str) -> None:
        lesson = self.store.one("SELECT * FROM lessons WHERE id=?", lesson_id)
        if not lesson:
            return
        version = self.version() + 1
        if use:
            self.store.run(
                "UPDATE lessons SET status='used', question=?, after=?, decided_by=?, version=? WHERE id=?",
                question[:1000],
                after[:4000],
                who,
                version,
                lesson_id,
            )
        else:
            self.store.run("UPDATE lessons SET status='skipped', decided_by=? WHERE id=?", who, lesson_id)
        if use or lesson["status"] == "used":
            change = (
                f"{'Added' if use else 'Removed'} example {lesson_id} for {slack_ui.NAMES[lesson['category']].lower()}"
            )
            self.store.run("INSERT INTO versions VALUES (?,?,?,?)", version, now_iso(), who, change)

    # ---- background ----
    def loop(self) -> None:
        while not self.stop.is_set():
            self.wake.wait(2)
            self.wake.clear()
            try:
                self.tick()
            except Exception:
                log.exception("background run failed")

    def tick(self) -> None:
        with self.lock:
            self.store.set_setting("worker_seen", str(time.time()))
            for e in self.store.rows(
                "SELECT n FROM emails WHERE status='received' AND next_at<=? ORDER BY n LIMIT 20", time.time()
            ):
                self.process(e["n"])
                self.store.set_setting("worker_seen", str(time.time()))
            if time.time() - self.checked > 120:
                self.checked = time.time()
                for e in self.store.rows("SELECT n FROM emails WHERE status IN ('waiting','held') ORDER BY n"):
                    try:
                        self.reconcile(e["n"])
                    except ServiceError as err:
                        self.alert("gmail", f"Gmail is failing. {str(err)[:200]}")
                        break
            self.weekly()
            self.deliver()

    def deliver(self) -> None:
        for row in self.store.rows(
            "SELECT * FROM outbox WHERE status='waiting' AND next_at<=? ORDER BY id LIMIT 100", time.time()
        ):
            payload = json.loads(row["payload"])
            try:
                getattr(self, "_do_" + row["kind"])(payload)
            except (ServiceError, KeyError, ValueError) as err:
                attempts = row["attempts"] + 1
                final = attempts >= 14
                self.store.run(
                    "UPDATE outbox SET attempts=?, status=?, next_at=?, error=? WHERE id=?",
                    attempts,
                    "failed" if final else "waiting",
                    time.time() + min(1800, 5 * 2**attempts),
                    str(err)[:300],
                    row["id"],
                )
                self.store.log(
                    payload.get("n"),
                    f"write to {row['kind']}",
                    "gave up" if final else "will try again",
                    str(err)[:300],
                )
                if row["kind"] in ("slack", "slack_text"):
                    self._notice(str(err))
                else:
                    self.alert(
                        row["kind"],
                        f"Writing to the {row['kind']} is failing. Nothing is lost, it will be written later. {str(err)[:200]}",
                    )
            else:
                self.store.run(
                    "UPDATE outbox SET status='done', error='' WHERE id=? AND payload=?", row["id"], row["payload"]
                )

    def _notice(self, error: str) -> None:
        """Slack is the way to alert people. When Slack itself is down, a notice is placed in the inbox. Nothing is sent."""
        hour = str(int(time.time() // 3600))
        if self.store.setting("slack_notice") == hour:
            return
        text = f"Inbox triage cannot reach Slack.\n\nDrafts are still being written and are waiting in Gmail, under Drafts. Nothing has been sent.\nOpen emails: {self.s.get('PUBLIC_URL')}\n\nReason: {error[:300]}"
        try:
            self.gmail.put_in_inbox(
                mail.notice(self.mailbox, "Slack is not working. Drafts are waiting in Gmail", text)
            )
            self.store.set_setting("slack_notice", hour)
            self.store.log(None, "alert", "Slack failing, notice placed in the inbox", error[:300])
        except ServiceError as err:
            self.store.log(None, "alert", "Slack and Gmail are both failing", str(err)[:300])

    def _do_slack(self, p: dict) -> None:
        e = self.store.email(p["n"])
        if not e["slack_ts"] and e["status"] == "done":
            return  # nobody has to decide anything any more
        text, blocks = slack_ui.message(e, self.gmail_link(e["thread"]), self.config["sample_data"])
        if e["slack_ts"]:
            return self.slack.update(e["slack_channel"], e["slack_ts"], text, blocks)
        channel = (self.s.get("SLACK_URGENT_CHANNEL") if e["urgent"] else "") or self.s.get("SLACK_CHANNEL")
        reply = self.slack.post(channel, text, blocks)
        self.store.update(e["n"], slack_channel=reply["channel"], slack_ts=reply["ts"])

    def _do_slack_text(self, p: dict) -> None:
        self.slack.post(self.s.get("SLACK_CHANNEL"), p["text"])

    def _do_sheet(self, p: dict) -> None:
        e = self.store.email(p["n"])
        self.sheets.prepare(TABS)
        row = [e["received_at"][:16].replace("T", " "), e["sender"], e["subject"], slack_ui.NAMES.get(e["category"], ""), "yes" if e["urgent"] else "", e["language"], ", ".join(json.loads(e["attachments"])), e["outcome"] or e["status"],
               "" if e["changed_sentences"] is None else e["changed_sentences"], e["reason"], e["decided_by"], minutes(e["received_at"], e["sorted_at"]), minutes(e["received_at"], e["decided_at"]), minutes(e["edit_started_at"], e["decided_at"]), e["prompt_version"], "yes" if self.config["sample_data"] else ""]  # fmt: skip
        self.sheets.write("Emails", e["n"] + 1, [row])

    def _do_week(self, p: dict) -> None:
        self.sheets.prepare(TABS)
        self.sheets.write("Weekly", p["row"], [p["values"]])

    def alert(self, key: str, text: str) -> None:
        self.store.enqueue(
            f"alert:{key}:{int(time.time() // 1800)}", "slack_text", {"text": f":warning: {slack_ui.clean(text)}"}
        )

    # ---- numbers ----
    def numbers(self, monday: date, days: int = 7) -> dict:
        start = datetime(monday.year, monday.month, monday.day, tzinfo=self.s.tz)
        a, b = (
            start.astimezone(UTC).isoformat(timespec="milliseconds"),
            (start + timedelta(days=days)).astimezone(UTC).isoformat(timespec="milliseconds"),
        )
        rows = self.store.rows("SELECT * FROM emails WHERE received_at>=? AND received_at<? AND category!=''", a, b)
        count = lambda test: sum(1 for e in rows if test(e))  # noqa: E731
        average = lambda values: round(sum(v) / len(v), 1) if (v := [x for x in values if x != ""]) else ""  # noqa: E731
        sent, one = (
            count(lambda e: e["outcome"] == "accepted"),
            count(lambda e: e["outcome"] == "edited" and e["changed_sentences"] == 1),
        )
        more, unused = (
            count(lambda e: e["outcome"] == "edited" and e["changed_sentences"] > 1),
            count(lambda e: e["outcome"] in ("rejected", "not_for_ai")),
        )
        decided = sent + one + more + unused
        return {
            "emails": len(rows), "complaints": count(lambda e: e["urgent"]), "spam": count(lambda e: e["category"] == "spam"), "decided": decided, "sent": sent, "one": one, "more": more, "unused": unused,
            "usable": f"{round(100 * (sent + one) / decided)}%" if decided else "", "to_label": average(minutes(e["received_at"], e["sorted_at"]) for e in rows),
            "to_decision": average(minutes(e["received_at"], e["decided_at"]) for e in rows if e["draft_id"] or e["urgent"]), "editing": average(minutes(e["edit_started_at"], e["decided_at"]) for e in rows),
        }  # fmt: skip

    def weekly(self) -> None:
        now = self.clock().astimezone(self.s.tz)
        monday = now.date() - timedelta(days=now.weekday() + 7)
        last = self.store.setting("last_week")
        if not last:
            return self.store.set_setting("last_week", monday.isoformat())
        if now.hour < 8 and now.weekday() == 0 or monday.isoformat() <= last:
            return
        x, row = self.numbers(monday), int(self.store.setting("weeks", "0")) + 2
        before = self.config["minutes_per_email_before"]
        self.store.enqueue(
            f"week:{monday}",
            "week",
            {
                "row": row,
                "values": [
                    monday.isoformat(),
                    *x.values(),
                    "" if before is None else before,
                    "yes" if self.config["sample_data"] else "",
                ],
            },
        )
        text = f"*Inbox, week from {monday}*\n{x['emails']} emails. {x['complaints']} complaints held for a person, {x['spam']} spam archived.\n{x['decided']} drafts decided"
        self.store.enqueue(
            f"week-text:{monday}",
            "slack_text",
            {"text": text + (f", {x['usable']} sent with at most one sentence changed." if x["decided"] else ".")},
        )
        self.store.set_setting("weeks", str(row - 1))
        self.store.set_setting("last_week", monday.isoformat())

    def health(self) -> dict:
        failing = self.store.one(
            "SELECT COUNT(*) c FROM outbox WHERE status='failed' OR (status='waiting' AND attempts>0)"
        )["c"]
        stuck = self.store.one("SELECT COUNT(*) c FROM emails WHERE status='received' AND attempts>0")["c"]
        worker = time.time() - float(self.store.setting("worker_seen", "0")) < 600
        connected = bool(self.store.setting("gmail_refresh"))
        ok = worker and connected and not failing and not stuck
        return {
            "status": "ok" if ok else "failing",
            "worker": "ok" if worker else "stopped",
            "mailbox": "connected" if connected else "not connected",
            "writes_failing": failing,
            "emails_waiting": stuck,
            "drafting": "on" if self.drafting_on() else "paused",
        }


def minutes(start: str | None, end: str | None):
    if not start or not end:
        return ""
    return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60, 1)
