"""The public demo of the inbox triage. Every visitor works on a private copy.

    python -m demo.live          (PORT, PUBLIC_URL)

With ANTHROPIC_API_KEY set, the real AI handles what visitors write. DEMO_DAILY_USD limits all visitors together, until the server restarts, so set a limit at Anthropic as well.
"""

import atexit
import base64
import html
import itertools
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import Depends, Form, HTTPException
from fastapi.responses import RedirectResponse

from sandbox.vendors import EMAILS, Vendors
from triage import mail, settings
from triage.ai import NoAnswer
from triage.app import create_app
from triage.desk import Refused
from triage.knowledge import Knowledge
from triage.look import e, table, tag

from . import known
from .rooms import Page, Room, Rooms
from .simple_writer import write

PRICES = {"claude-opus-5-6": (4, 20), "claude-haiku-5-5": (0.1, 0.5)}  # dollars per million tokens, in and out
SHOWN = 8  # rows of each list on the page about the other systems


def page(key: str) -> Page:
    ai = "The AI: the drafts for the sample emails were prepared in advance, and your own emails get a simple program that copies the fitting section. In the real system, Claude writes the drafts."
    return Page(
        title="Inbox triage with human approval",
        summary="Every email to a shared inbox is sorted and gets a draft reply. Angry customers go straight to a person. Nothing is ever sent before somebody approves it. The shop, Maison Verdane, and its 30 sample emails are fictional.",
        entries={"staff": "Open the demo"},
        try_this=[
            "Open an email under Drafts to approve. Compare it with the draft and the documents it is based on, then send it.",
            "Choose “Edit in Gmail”, change a sentence and send it there. Your correction appears under Learning, where a person decides whether it becomes an example.",
            "Write to the shop yourself, first politely and then angrily, and see where each email goes.",
        ],
        real=["The sorting rules, the word list for angry emails and every check on a draft", "The search in the shop's documents, with the real search model", "Sending exactly once, learning from corrections, the weekly report"],
        stand_in=([] if key else [ai]) + ["Gmail, Slack and Google Sheets. No email leaves this demo."],
        code="https://github.com/luqman304/inbox-triage-approval",
        accent="#6b3fa0",
    )


def body_of(message: dict) -> str:
    return base64.urlsafe_b64decode(message["payload"]["parts"][0]["body"]["data"] + "==").decode().replace("\r\n", "\n")


def outside(app, v: Vendors) -> None:
    """Pages that exist only in the demo: the mailbox, a form to write to the shop, and what the other systems received."""
    look, store, desk = app.state.look, app.state.store, app.state.desk
    links = [("/", "Back to the emails"), ("/demo/write", "Write to the shop"), ("/demo/gmail", "Mailbox"), ("/demo/outside", "Slack and the sheet")]
    signed_in = [Depends(look.staff)]
    show = lambda title, body, status=200, at="": look.page(title, body, links, status, at)  # noqa: E731

    def names(m: dict) -> str:
        known = {i: n.removeprefix("Triage/") for n, i in v.labels.items() if n.startswith("Triage/")}
        return "<span>" + " ".join(tag(known[x], "bad" if known[x] in ("Urgent", "Complaint") else "") for x in m["labelIds"] if x in known) + "</span>"

    # ---- a customer writes ----
    def form(subject: str = "", body: str = "", problem: str = ""):
        ideas = [("A polite question", "Dishwasher", "Hello, can I put the stainless steel pan in the dishwasher? Thanks, Sam"), ("An angry customer", "Third time!", "This is the third time I write about my parcel and nobody answers. This is unacceptable.")]
        buttons = "".join(f"<button type=button data-s='{e(s)}' data-b='{e(b)}'>{t}</button>" for t, s, b in ideas)
        note = f"<p class='note bad' role=alert>{e(problem)}</p>" if problem else ""
        inside = f"""{note}<p>Your message arrives in the shared inbox of the shop. Please do not type personal data: everything here is deleted after a while.</p>
<div class=go>{buttons}</div><form method=post action=/demo/write class=card><label>Subject<input name=subject maxlength=150 required value="{e(subject)}"></label><label>Your message<textarea name=body maxlength=3000 required>{e(body)}</textarea></label><button class=main>Send</button></form>"""
        script = "document.querySelectorAll('[data-s]').forEach(b=>b.onclick=()=>{document.querySelector('[name=subject]').value=b.dataset.s;document.querySelector('[name=body]').value=b.dataset.b})"
        return look.page("Write to the shop", inside, links, 422 if problem else 200, script=script)

    @app.get("/demo/write", dependencies=signed_in)
    def write_page():
        return form()

    @app.post("/demo/write", dependencies=signed_in)
    def arrive(subject: str = Form("", max_length=200), body: str = Form("", max_length=4000)):
        if len(body.strip()) < 5:
            return form(subject, body, "Please write a message.")
        name = f"visitor{secrets.token_hex(3)}"
        with v.lock:
            message = v.deliver({"id": name, "from": "Demo visitor <you@visitor.example>", "subject": re.sub(r"\s+", " ", subject).strip(), "body": body.strip()})
        desk.receive(message)
        until = time.monotonic() + 25
        while (x := store.one("SELECT n, status FROM emails WHERE id=?", message["id"]))["status"] == "received" and time.monotonic() < until:
            time.sleep(0.1)
        return RedirectResponse(f"/emails/{x['n']}", 303)

    # ---- the mailbox ----
    @app.get("/demo/gmail", dependencies=signed_in)
    def mailbox():
        with v.lock:
            inbox = sorted((m for m in v.messages.values() if "INBOX" in m["labelIds"]), key=lambda m: -int(m["internalDate"]))
            drafts = {m["threadId"] for m in v.drafts.values()}
            rows = [[e(mail.header(m, "From").partition(" <")[0]), f"<a href='/demo/gmail/{e(m['threadId'])}'>{e(mail.header(m, 'Subject') or 'No subject')}</a>", names(m), tag("Draft") if m["threadId"] in drafts else ""] for m in inbox]
        return show("Mailbox", f"<p>A stand-in for Gmail. The labels and drafts were put there by the service, as it does in a real mailbox. Spam is no longer in the inbox.</p>{table(['From', 'Subject', 'Labels', 'Reply'], rows)}")

    def conversation(thread: str):
        with v.lock:
            messages = sorted((m for m in v.messages.values() if m["threadId"] == thread), key=lambda m: int(m["internalDate"]))
            draft = next(((i, body_of(m)) for i, m in v.drafts.items() if m["threadId"] == thread), None)
        if not messages:
            raise HTTPException(404)
        return messages, draft

    @app.get("/demo/gmail/{thread}", dependencies=signed_in)
    def open_thread(thread: str):
        messages, draft = conversation(thread)
        parts = "".join(f"<div class='card mail'><b>{e(mail.header(m, 'From'))}</b> {tag('Sent', 'good') if 'SENT' in m['labelIds'] else names(m)}<div class=box>{e(body_of(m))}</div></div><br>" for m in messages)
        if draft:
            parts += f"<h2>Draft</h2><form method=post class=card><label>Change what you like<textarea name=text rows=12 maxlength=5000>{e(draft[1])}</textarea></label><div class=go style='margin:0'><button class=main name=do value=send>Send from the mailbox</button><button name=do value=save>Save the draft</button></div></form>"
        n = store.one("SELECT n FROM emails WHERE thread=? ORDER BY n DESC", thread)
        return show(mail.header(messages[0], "Subject") or "No subject", parts + (f"<p><a href='/emails/{n['n']}'>See this email in the triage</a></p>" if n else ""), at="/demo/gmail")

    @app.post("/demo/gmail/{thread}", dependencies=signed_in)
    def change_draft(thread: str, text: str = Form("", max_length=6000), do: str = Form("save")):
        _, draft = conversation(thread)
        x = store.one("SELECT n FROM emails WHERE thread=? ORDER BY n DESC", thread)
        if draft and text.strip():
            with v.lock:
                v.edit_draft(draft[0], lambda _: text.replace("\r\n", "\n").replace("\n", "\r\n"))
                if do == "send":
                    v.send_from_gmail(draft[0])
            if do == "send" and x:
                desk.reconcile(x["n"])  # the real service notices this within two minutes
        return RedirectResponse(f"/emails/{x['n']}" if x and do == "send" else f"/demo/gmail/{thread}", 303)

    # ---- Slack and the sheet ----
    @app.get("/demo/outside", dependencies=signed_in)
    def received(problem: str = ""):
        with v.lock:
            posts = {p["ts"]: p for p in v.slack_posts} | {}
            for change in v.slack_updates:
                posts[change["ts"]] = posts.get(change["ts"], {}) | change
            sheets = {t: [rows[r] for r in sorted(rows)] for t, rows in v.sheets.items()}

        def words(text: str) -> str:
            text = html.escape(html.unescape(text))
            for name, sign in (("rotating_light", "🚨"), ("paperclip", "📎"), ("warning", "⚠️"), ("white_check_mark", "✅"), ("pencil2", "✏️"), ("no_entry_sign", "🚫"), ("wastebasket", "🗑️"), ("arrows_counterclockwise", "🔄")):
                text = text.replace(f":{name}:", sign)
            return re.sub(r"\*(.+?)\*", r"<b>\1</b>", text)

        def message(p: dict) -> str:
            parts = []
            for b in p.get("blocks") or [{"type": "section", "text": {"text": p["text"]}}]:
                if b["type"] == "section":
                    parts.append(f"<p class=box>{words(b['text']['text'])}</p>")
                elif b["type"] == "context":
                    parts.append(f"<p class='quiet small'>{words(b['elements'][0]['text'])}</p>")
                elif b["type"] == "actions":
                    parts.append("<div class=go style='margin:0'>" + "".join(knob(x) for x in b["elements"]) + "</div>")
            return f"<div class=card style='max-width:760px'>{''.join(parts)}</div>"

        def knob(x: dict) -> str:
            text = e(x["text"]["text"])
            if x.get("url"):
                return f"<a class=button href='{e(x['url'])}'>{text}</a>"
            return f"<form method=post action='/demo/slack/{e(x['action_id'])}/{e(x['value'])}'><button{' class=main' if x.get('style') == 'primary' else ''}>{text}</button></form>"

        newest = sorted(posts.values(), key=lambda p: -float(p["ts"]))[:6]
        body = (f"<p class='note bad' role=alert>{e(problem)}</p>" if problem else "") + f"<p>Stand-ins for Slack and Google Sheets. The buttons work. Newest first.</p><h2>Slack</h2>{''.join(map(message, newest)) or '<p class=card>No messages.</p>'}"
        for name, rows in sheets.items():
            if len(rows) > 1:
                body += f"<h2>Google Sheet, tab {e(name)}</h2><div class=sheet>{table(rows[0], [[e(c) for c in r] for r in rows[:0:-1][:SHOWN]])}</div>"
        return show("Slack and the sheet", body)

    @app.post("/demo/slack/{action}/{n}")
    def press(action: str, n: int, who: str = Depends(look.staff)):
        try:
            if action == "send":
                desk.send(n, who)
            elif action == "handled":
                desk.handled(n, who)
            else:  # Slack would ask for the reason in a window of its own
                return RedirectResponse(f"/emails/{n}", 303)
        except Refused as err:
            return received(str(err))
        desk.tick()
        return RedirectResponse("/demo/outside", 303)


def create(folder: Path, url: str, knowledge: Knowledge, key: str = "", daily_usd: float = 1.0, **rooms_options) -> tuple[Rooms, Callable[[], None]]:
    """The demo, and a function that fills the sample data every room is copied from."""
    first, numbers, spent = Vendors(prepared=True, writer=write), itertools.count(1), {}
    note = "[Public demo](/demo) with a fictional shop. [Write to the shop](/demo/write), open the [mailbox](/demo/gmail), or see [Slack and the sheet](/demo/outside)."
    note += "" if key else " No paid AI is connected."

    def service(place: Path, v: Vendors, ai: str = ""):
        env = v.env(place) | {"PUBLIC_URL": url, "SAMPLE_NOTE": note, "GMAIL_WEB_URL": url + "/demo/gmail/{thread}"} | ({"ANTHROPIC_API_KEY": ai, "ANTHROPIC_URL": ""} if ai else {})
        app = create_app(settings.load(env), background=False, knowledge=knowledge)
        if ai:
            messages = app.state.desk.ai.client.messages
            ask = messages.create

            def within_budget(**request):
                today = datetime.now(UTC).date()
                if spent.get(today, 0) >= daily_usd:
                    raise NoAnswer("today's AI budget of this demo is used up")
                r, (low, high) = ask(**request), PRICES[request["model"]]
                spent[today] = spent.get(today, 0) + (r.usage.input_tokens * low + r.usage.output_tokens * high) / 1e6
                return r

            messages.create = within_budget
        return app

    def build(_: str):
        place = folder / f"room{next(numbers)}"
        shutil.copytree(folder / "sample", place)
        v = Vendors(like=first, prepared=True, writer=write)
        app = service(place, v, key)
        outside(app, v)

        def close():
            v.close()
            shutil.rmtree(place, ignore_errors=True)

        return Room(app, app.state.desk.tick, close), "/", {"staff": app.state.look.ticket("Demo visitor")}

    rooms = Rooms(page(key), build, secure=url.startswith("https"), **rooms_options)

    def prepare() -> None:
        place = folder / "sample"
        place.mkdir(parents=True)
        app = service(place, first)
        desk, store = app.state.desk, app.state.store
        store.set_setting("gmail_refresh", "sandbox-refresh")
        store.set_setting("installed_at", "0")
        number = {}
        for name, x in EMAILS.items():
            desk.receive(first.deliver(x))
            number[name] = store.one("SELECT MAX(n) n FROM emails")["n"]
        while store.one("SELECT 1 FROM emails WHERE status='received'") or store.one("SELECT 1 FROM outbox WHERE status='waiting'"):
            desk.tick()
        # Some work is already done, so that the report and the learning page have something to show.
        for name in ("r5", "p1", "s3"):
            desk.send(number[name], "Claire")
        for name, old, new in (("p3", "Only cast iron", "Please wash the copper pans by hand. Only cast iron"), ("p5", "Take the 28 cm pan: it suits four people.", "For four people, I would take the 28 cm pan.")):
            draft = store.email(number[name])["draft_id"]
            first.edit_draft(draft, lambda t, old=old, new=new: t.replace(old, new))
            desk.send(number[name], "Marc")
        lesson = store.one("SELECT * FROM lessons ORDER BY id DESC")
        desk.decide_lesson(lesson["id"], True, lesson["question"], lesson["after"], "Claire")
        while store.one("SELECT 1 FROM outbox WHERE status='waiting'"):
            desk.tick()
        rooms.ready.set()

    return rooms, prepare


def setup(url: str) -> tuple[Rooms, Callable[[], None]]:
    folder = Path(tempfile.mkdtemp(prefix="triage-demo-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    knowledge = Knowledge(settings.load({"DATA_DIR": tempfile.mkdtemp()}).knowledge, os.environ.get("FASTEMBED_CACHE", ""), os.environ.get("SEARCH_MODEL_FOLDER", ""))
    return create(folder, url, knowledge, os.environ.get("ANTHROPIC_API_KEY", ""), float(os.environ.get("DEMO_DAILY_USD", "1")))


def main() -> None:
    port = int(os.environ.get("PORT", "8052"))
    url = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or f"http://127.0.0.1:{port}").rstrip("/")
    known.use(known.load())
    rooms, prepare = setup(url)
    threading.Thread(target=prepare, daemon=True).start()
    print(f"Open {url}", flush=True)
    uvicorn.run(rooms, host="0.0.0.0" if os.environ.get("PORT") else "127.0.0.1", port=port, log_level="warning", proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
