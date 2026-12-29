"""Web server: receives emails from n8n and clicks from Slack, and gives staff the queue, the numbers and the settings."""

import hashlib
import hmac
import json
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode

from fastapi import BackgroundTasks, Body, Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import settings as settings_module
from . import slack_ui
from .desk import Desk, Refused
from .look import Look, e, figures, table, tag
from .services import Gmail, ServiceError
from .store import Store

KIND = {"complaint": "bad", "spam": ""}
OUTCOME = {"accepted": ("Sent as drafted", "good"), "edited": ("Sent after a correction", "good"), "not_for_ai": ("Not for AI", "")}
STATE = {"held": ("For a person", "warn"), "waiting": ("Draft to approve", "warn"), "sending": ("Being sent", ""), "received": ("Being read", "")}


def signed_by_slack(body: bytes, stamp: str, signature: str, key: str, now: float) -> bool:
    if not stamp.isdigit() or abs(now - int(stamp)) > 300 or not key:
        return False
    return hmac.compare_digest(
        "v0=" + hmac.new(key.encode(), b"v0:" + stamp.encode() + b":" + body, hashlib.sha256).hexdigest(), signature
    )


def create_app(settings=None, clock=None, background: bool = True, knowledge=None) -> FastAPI:
    s = settings or settings_module.load()
    if s.missing():
        raise SystemExit("Not set yet: " + ", ".join(s.missing()))
    store = Store(s.data_dir)
    desk = Desk(s, store, knowledge=knowledge, **({"clock": clock} if clock else {}))
    redirect = s.get("PUBLIC_URL").rstrip("/") + "/google/callback"

    @asynccontextmanager
    async def lifespan(_):
        if background:
            threading.Thread(target=desk.loop, daemon=True).start()
        yield
        desk.stop.set()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.desk = store, desk
    form_token = hmac.new(s.get("ADMIN_PASSWORD").encode(), b"forms", hashlib.sha256).hexdigest()
    hidden = f"<input type=hidden name=token value={form_token}>"
    look = app.state.look = Look(app, s.config["business"]["name"], s.get("ADMIN_PASSWORD"), s.get("PUBLIC_URL").startswith("https"), s.get("SAMPLE_NOTE", "Sample data. The shop and its customers are fictional.") if s.config["sample_data"] else "")
    staff = look.staff

    def our_form(token: str = Form("")) -> None:
        if not secrets.compare_digest(token.encode(), form_token.encode()):
            raise HTTPException(403, "this form is out of date, reload the page")

    # ---- n8n ----
    def from_n8n(request: Request) -> None:
        if not secrets.compare_digest(request.headers.get("x-intake-key", "").encode(), s.get("INTAKE_KEY").encode()):
            raise HTTPException(401, "wrong key")

    @app.post("/intake/unseen", dependencies=[Depends(from_n8n)])
    def unseen(ids: list[str] = Body(embed=True, max_length=500)):
        return {"ids": desk.unseen(ids) if ids else []}

    @app.post("/intake/email", dependencies=[Depends(from_n8n)])
    def email(message: dict = Body(embed=True)):
        if not {"id", "threadId", "internalDate", "payload"} <= message.keys():
            raise HTTPException(422, "not a Gmail message in full format")
        return desk.receive(message)

    @app.get("/health")
    def health():
        state = desk.health()
        return JSONResponse(state, 200 if state["status"] == "ok" else 503)

    # ---- Slack ----
    def carry_out(action: str, n: int, who: dict, channel: str, extra: str = "") -> None:
        """Runs after Slack got its answer, because Slack waits only three seconds."""
        name = who.get("name") or who.get("username") or who["id"]
        try:
            if action == "send":
                desk.send(n, name)
            elif action == "handled":
                desk.handled(n, name)
            elif action == "not_for_ai":
                desk.not_for_ai(n, extra, name)
        except Refused as err:
            try:
                desk.slack.whisper(channel, who["id"], str(err))
            except ServiceError as problem:
                store.log(n, "slack answer", str(err), str(problem)[:200])
        desk.wake.set()

    @app.post("/slack/actions")
    async def slack_actions(request: Request, tasks: BackgroundTasks):
        body = await request.body()
        if not signed_by_slack(
            body,
            request.headers.get("x-slack-request-timestamp", ""),
            request.headers.get("x-slack-signature", ""),
            s.get("SLACK_SIGNING_SECRET"),
            time.time(),
        ):
            raise HTTPException(401, "bad signature")
        p = json.loads(parse_qs(body.decode())["payload"][0])
        if p["type"] == "view_submission" and p["view"]["callback_id"] == "not_for_ai":
            values, n = p["view"]["state"]["values"], int(p["view"]["private_metadata"])
            why, more = values["why"]["v"]["selected_option"]["value"], values["more"]["v"].get("value") or ""
            item = await run_in_threadpool(store.email, n)
            tasks.add_task(
                carry_out, "not_for_ai", n, p["user"], item["slack_channel"], f"{why}: {more}" if more else why
            )
        elif p["type"] == "block_actions":
            action, n = p["actions"][0]["action_id"], int(p["actions"][0].get("value") or 0)
            if action == "edit":  # the button itself opens Gmail
                await run_in_threadpool(desk.editing, n)
            elif action == "not_for_ai":
                try:
                    await run_in_threadpool(desk.slack.open_form, p["trigger_id"], slack_ui.reason_form(n))
                except ServiceError as err:
                    store.log(n, "not for AI", "", str(err)[:200])
            elif action in ("send", "handled"):
                tasks.add_task(carry_out, action, n, p["user"], p["channel"]["id"])
        return Response(status_code=200)

    # ---- staff pages ----
    def page(title: str, body: str, status: int = 200, at: str = "") -> HTMLResponse:
        count = store.one("SELECT COUNT(*) c FROM emails WHERE status IN ('held','waiting')")["c"]
        off = "" if desk.drafting_on() else "<p class='note bad'>Drafting is paused. Emails are only sorted and labelled.</p>"
        return look.page(title, body, [("/", f"Open ({count})"), ("/all", "All emails"), ("/learning", "Learning"), ("/report", "Report"), ("/settings", "Settings")], status, at, off)

    def local(at: str, form: str = "%d %b, %H:%M") -> str:
        return datetime.fromisoformat(at).astimezone(s.tz).strftime(form).lstrip("0") if at else ""

    def state(x: dict) -> str:
        if x["outcome"]:
            return tag(*OUTCOME.get(x["outcome"], (x["outcome"].replace("_", " ").capitalize(), "")))
        return tag(*STATE.get(x["status"], (x["status"].capitalize(), "")))

    def category(x: dict) -> str:
        return tag(slack_ui.NAMES.get(x["category"], ""), "bad" if x["urgent"] else KIND.get(x["category"], ""))

    def listing(rows: list[dict], status: bool = True, empty: str = "Nothing here yet.") -> str:
        cells = [
            [f"<span class=when>{local(x['received_at'])}</span>", e(x["sender_name"] or x["sender"]), f"<a href='/emails/{x['n']}'>{e(x['subject'] or 'No subject')}</a>", e(x["summary"]), category(x)] + ([state(x)] if status else [])
            for x in rows
        ]
        return table(["Received", "From", "Subject", "Summary", "Category"] + (["Status"] if status else []), cells, empty)

    @app.get("/", dependencies=[Depends(staff)])
    def queue():
        held = store.rows("SELECT * FROM emails WHERE status='held' ORDER BY urgent DESC, n")
        waiting = store.rows("SELECT * FROM emails WHERE status IN ('waiting','sending','received') ORDER BY n")
        return page(
            "Open emails",
            f"<h2 class=first>For a person ({len(held)})</h2>{listing(held, False, 'Nobody is waiting for a personal answer.')}<h2>Drafts to approve ({len(waiting)})</h2>{listing(waiting, False, 'No drafts are waiting.')}",
        )

    @app.get("/all", dependencies=[Depends(staff)])
    def everything():
        return page(
            "All emails", listing(store.rows("SELECT * FROM emails WHERE category!='' ORDER BY n DESC LIMIT 300"))
        )

    def show(n: int, said: str = "", status: int = 200) -> HTMLResponse:
        x = store.email(n)
        if not x:
            raise HTTPException(404)
        link = e(desk.gmail_link(x["thread"]))
        forms, open_gmail = "", f"<a class=button href='{link}' target=_blank rel=noopener>"
        if x["status"] == "waiting":
            forms = f"<form method=post action=/emails/{n}/send>{hidden}<button class=main>Send this reply</button></form>{open_gmail}Edit in Gmail</a><form method=post action=/emails/{n}/not-for-ai>{hidden}<input name=reason required maxlength=300 placeholder='Reason' aria-label=Reason><button>Not for AI</button></form>"
        elif x["status"] == "held":
            forms = f"{open_gmail}Open in Gmail</a><form method=post action=/emails/{n}/handled>{hidden}<button class=main>Mark as handled</button></form>"
        files = f"<p class='quiet small'>Attached: {e(', '.join(json.loads(x['attachments'])))}</p>" if x["attachments"] != "[]" else ""
        notes = "".join(f"<p class='note bad'>{e(w)}</p>" for w in json.loads(x["warnings"]))
        based = "".join(f"<li>{e(b)}</li>" for b in json.loads(x["sources"]))
        based = f"<p class='quiet small'>Based on these documents:</p><ul class=small>{based}</ul>" if based else ""
        draft = f"<h2>{'Sent' if x['final'] else 'Draft'}</h2>{notes}<div class='card box'>{e(x['final'] or x['draft'])}</div>{based}" if x["draft"] else f"<h2>No draft</h2><p class=card>{e(x['note'])}</p>"
        steps = [[local(r["at"], "%d %b, %H:%M:%S"), e(r["step"]), e(r["detail"]), f"<span class=problem>{e(r['error'])}</span>" if r["error"] else ""] for r in store.rows("SELECT * FROM log WHERE email=? ORDER BY id", n)]
        by = f"<span class=quiet>by {e(x['decided_by'])}</span>" if x["decided_by"] else ""
        why = f"<span>{e(x['reason'])}</span>" if x["reason"] else ""
        return page(
            x["subject"] or "No subject",
            (f"<p class='note bad' role=alert>{e(said)}</p>" if said else "")
            + f"<div class=go>{category(x)}{state(x)}{by}{why}</div><div class=go>{forms}</div>"
            f"<div class=two><div><h2>Email</h2><div class='card mail'><b>{e(x['sender_name'])}</b> <span class=quiet>{e(x['sender'])}<br>{local(x['received_at'], '%d %B %Y, %H:%M')}</span><div class=box>{e(x['body'])}</div>{files}</div></div><div>{draft}</div></div>"
            f"<details><summary>What happened</summary>{table(['Time', 'Step', 'Detail', 'Problem'], steps)}</details>",
            status,
            at="/" if x["status"] in ("held", "waiting") else "/all",
        )

    @app.get("/emails/{n}", dependencies=[Depends(staff)])
    def one_email(n: int):
        return show(n)

    @app.post("/emails/{n}/{action}", dependencies=[Depends(our_form)])
    def act(n: int, action: str, reason: str = Form(""), who: str = Depends(staff)):
        if action not in ("send", "handled", "not-for-ai") or not store.email(n):
            raise HTTPException(404)
        try:
            desk.send(n, who) if action == "send" else desk.handled(n, who) if action == "handled" else desk.not_for_ai(
                n, reason, who
            )
        except Refused as err:
            return show(n, str(err), 409)
        return RedirectResponse("/", 303)

    @app.get("/learning", dependencies=[Depends(staff)])
    def learning():
        def card(x: dict) -> str:
            return (
                f"<div class='card lesson'><div class=go>{tag(slack_ui.NAMES[x['category']])}<a href='/emails/{x['email']}'>Email {x['email']}</a></div><div class=two><div><b>What the AI wrote</b><p class=box>{e(x['before'])}</p></div><form method=post action=/learning/{x['id']}>{hidden}"
                f"<label>The question, in one sentence<input name=question value='{e(x['question'])}'></label><label>The better answer<textarea name=after>{e(x['after'])}</textarea><span class='quiet small'>Remove names, order numbers and other personal details.</span></label>"
                f"<button class=main name=use value=yes>{'Save' if x['status'] == 'used' else 'Use as an example'}</button> <button name=use value=no>{'Stop using it' if x['status'] == 'used' else 'Skip'}</button></form></div></div>"
            )

        new, used = (
            store.rows("SELECT * FROM lessons WHERE status='new' ORDER BY id"),
            store.rows("SELECT * FROM lessons WHERE status='used' ORDER BY version DESC"),
        )
        history = [[v["version"], local(v["at"]), e(v["who"]), e(v["change"])] for v in store.rows("SELECT * FROM versions ORDER BY version DESC")]
        none = lambda text: f"<p class='card quiet'>{text}</p>"  # noqa: E731
        return page(
            "Learning",
            f"<p>When someone corrects a draft, it appears here. Nothing changes until a person decides. The four newest examples per category are used. Prompt version: {desk.version()}.</p><h2>To decide ({len(new)})</h2>{''.join(map(card, new)) or none('Nothing to decide.')}"
            f"<h2>In use ({len(used)})</h2>{''.join(map(card, used)) or none('No examples yet.')}<h2>History</h2>{table(['Version', 'When', 'Who', 'Change'], history, 'No changes yet.')}",
        )

    @app.post("/learning/{lesson_id}", dependencies=[Depends(our_form)])
    def decide(
        lesson_id: int, use: str = Form(), question: str = Form(""), after: str = Form(""), who: str = Depends(staff)
    ):
        desk.decide_lesson(lesson_id, use == "yes", question.strip(), after.strip(), who)
        return RedirectResponse("/learning", 303)

    @app.get("/report", dependencies=[Depends(staff)])
    def report():
        today = desk.clock().astimezone(s.tz).date()
        monday = today - timedelta(days=today.weekday())
        weeks = [(monday - timedelta(days=7 * i), desk.numbers(monday - timedelta(days=7 * i))) for i in range(8)]
        keys = [("emails", "Emails"), ("complaints", "Complaints held"), ("spam", "Spam"), ("decided", "Drafts decided"), ("sent", "Sent as drafted"), ("one", "One sentence changed"), ("more", "More changed"), ("unused", "Not used"), ("usable", "Usable"), ("to_label", "Minutes to label"), ("to_decision", "Minutes to decision"), ("editing", "Minutes editing")]  # fmt: skip
        rows = [[f"<span class=when>{d.strftime('%d %b %Y').lstrip('0')}</span>", *(e(x[k]) for k, _ in keys)] for d, x in weeks if x["emails"]]
        now = weeks[0][1]
        boxes = figures([(now["emails"], "emails this week"), (now["complaints"], "complaints held"), (now["decided"], "drafts decided"), (now["usable"] or "-", "usable drafts"), (now["spam"], "spam archived")])
        before = s.config["minutes_per_email_before"]
        result = settings_module.ROOT / "tests" / "results" / "evaluation.json"
        tested = (
            json.loads(result.read_text())["summary"]
            if result.exists()
            else "Not measured yet. Run scripts/evaluate.py with a real AI key."
        )
        return page(
            "Report",
            f"{boxes}{table(['Week from', *('#' + label for _, label in keys)], rows)}<p class='quiet small'>Usable: sent with at most one sentence changed.</p><p>Minutes per email before this system: {before if before is not None else 'not entered. Time ten emails by hand and put the average in config/store.json.'}</p><h2>On the test emails</h2><p>{e(tested)}</p>",
        )

    @app.get("/settings", dependencies=[Depends(staff)])
    def settings_page():
        on = desk.drafting_on()
        connected = bool(store.setting("gmail_refresh"))
        return page(
            "Settings",
            f"<div class=two><div class=card><h2>Drafting</h2><p>{tag('On', 'good') if on else tag('Paused', 'bad')} {'Every draft still needs a person to send it.' if on else 'Emails are only sorted and labelled.'}</p><form method=post action=/settings/drafting>{hidden}<button{' class=main' if not on else ''} name=on value={'no' if on else 'yes'}>{'Pause drafting now' if on else 'Start drafting again'}</button></form></div>"
            f"<div class=card><h2>Mailbox</h2><p>{tag('Connected', 'good') if connected else tag('Not connected', 'bad')} {e(s.get('MAILBOX'))}</p><a class=button href=/google/connect>{'Connect again' if connected else 'Connect the mailbox'}</a></div></div>",
        )

    @app.post("/settings/drafting", dependencies=[Depends(our_form)])
    def set_drafting(on: str = Form(), who: str = Depends(staff)):
        store.set_setting("drafting", "on" if on == "yes" else "off")
        store.log(None, "drafting switched", f"{'on' if on == 'yes' else 'off'} by {who}")
        return RedirectResponse("/settings", 303)

    @app.get("/google/connect", dependencies=[Depends(staff)])
    def connect():
        state = secrets.token_urlsafe(24)
        store.set_setting("oauth_state", f"{state} {time.time()}")
        query = {
            "client_id": s.get("GOOGLE_OAUTH_CLIENT_ID"),
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": Gmail.SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "login_hint": s.get("MAILBOX"),
            "state": state,
        }
        return RedirectResponse(
            s.get("GOOGLE_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth") + "?" + urlencode(query), 303
        )

    @app.get("/google/callback")
    def callback(who: str = Depends(staff), code: str = "", state: str = "", error: str = ""):
        wanted, _, at = store.setting("oauth_state", "none 0").partition(" ")
        store.set_setting("oauth_state", "none 0")
        if (
            error
            or not code
            or not secrets.compare_digest(state.encode(), wanted.encode())
            or time.time() - float(at) > 600
        ):
            return page(
                "The mailbox was not connected",
                f"<p>{e(error or 'The sign-in took too long or was started elsewhere.')}</p><p><a href=/settings>Back to Settings</a></p>",
                400,
            )
        try:
            desk.gmail.connect(code, redirect)
        except ServiceError as err:
            return page(
                "The mailbox was not connected", f"<p>{e(err)}</p><p><a href=/settings>Back to Settings</a></p>", 400
            )
        store.log(None, "mailbox connected", who)
        return RedirectResponse("/settings", 303)

    return app
