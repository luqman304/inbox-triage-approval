"""Local stand-in for Gmail, Google sign-in, Sheets, Slack and Anthropic, used by the tests. Never part of a client deployment.

faults["slack"] = 500 | "after" breaks a service; "after" does the work and then loses the answer.
The stand-in for the AI does not think. It knows the expected answer for each test email, so tests here say nothing about real quality.
"""

import base64
import copy
import json
import re
import threading
import time
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

EMAILS = {e["id"]: e for e in json.loads((Path(__file__).resolve().parents[1] / "tests" / "emails.json").read_text())}
MAILBOX = "hello@maison-verdane.example"
STATE = ("messages", "drafts", "labels", "sends", "slack_posts", "slack_updates", "sheets", "count", "stored")
b64 = lambda text: base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")  # noqa: E731


def error(status, text):
    return status, {"error": {"message": text}}


def gmail_message(e: dict, labels=("INBOX", "UNREAD"), at: float | None = None, thread: str = "") -> dict:
    """A sample email in the format of Gmail's users.messages.get?format=full."""
    parts = [
        {
            "partId": "0",
            "mimeType": "text/plain",
            "filename": "",
            "headers": [],
            "body": {"size": 1, "data": b64(e["body"])},
        }
    ]
    for i, name in enumerate(e.get("attachments", []), 1):
        parts.append(
            {
                "partId": str(i),
                "mimeType": "image/jpeg" if name.endswith("jpg") else "application/pdf",
                "filename": name,
                "headers": [{"name": "Content-Disposition", "value": "attachment"}],
                "body": {"attachmentId": "a", "size": 9},
            }
        )
    headers = {
        "From": e["from"],
        "To": MAILBOX,
        "Subject": e["subject"],
        "Message-ID": f"<{e['id']}@mail.example>",
        **e.get("headers", {}),
    }
    return {"id": f"m-{e['id']}", "threadId": thread or f"t-{e['id']}", "labelIds": list(labels), "internalDate": str(int((at or time.time()) * 1000)), "snippet": "",
            "payload": {"partId": "", "mimeType": "multipart/mixed", "filename": "", "headers": [{"name": k, "value": v} for k, v in headers.items()], "body": {"size": 0}, "parts": parts}}  # fmt: skip


class Vendors:
    def __init__(self, port: int = 0, like: "Vendors | None" = None, prepared: bool = False, writer=None):
        """`like`: starts with everything another stand-in has received so far. `prepared`: real summaries and drafts for the sample emails.
        `writer`: answers for all other emails."""
        self.key = like.key if like else rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.lock, self.writer = threading.Lock(), writer
        self.prepared = json.loads(Path(__file__).with_name("prepared.json").read_text()) if prepared else {}
        self.reset()
        if like:
            with like.lock:
                for name in STATE:
                    setattr(self, name, copy.deepcopy(getattr(like, name)))
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                parts = urlsplit(self.path)
                name, _, rest = parts.path.lstrip("/").partition("/")
                fault = outer.faults.get(name)
                if isinstance(fault, int):
                    return self.answer(*error(fault, "Injected fault"))
                with outer.lock:
                    status, body = getattr(outer, name)(self.command, rest, parse_qs(parts.query), raw, self.headers)
                if fault == "after" and self.command != "GET":
                    return self.answer(*error(503, "Injected fault after the work was done"))
                self.answer(status, body)

            def answer(self, status, body):
                data = b"" if status == 204 else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def env(self, folder: Path) -> dict:
        """Settings that point the service at this stand-in."""
        (folder / "google.json").write_text(json.dumps(self.service_account()))
        u = self.url
        return {
            "DATA_DIR": str(folder / "data"), "ADMIN_PASSWORD": "sandbox-admin", "INTAKE_KEY": "sandbox-intake", "MAILBOX": MAILBOX,
            "ANTHROPIC_URL": f"{u}/anthropic", "ANTHROPIC_API_KEY": "sandbox-anthropic", "GMAIL_URL": f"{u}/gmail/v1", "GOOGLE_TOKEN_URL": f"{u}/token", "GOOGLE_OAUTH_CLIENT_ID": "x", "GOOGLE_OAUTH_CLIENT_SECRET": "y",
            "GOOGLE_SERVICE_ACCOUNT_FILE": str(folder / "google.json"), "GOOGLE_SHEETS_URL": f"{u}/sheetsapi", "GOOGLE_SHEET_ID": "s1", "SLACK_URL": f"{u}/slack", "SLACK_BOT_TOKEN": "sandbox-slack", "SLACK_SIGNING_SECRET": "sandbox-sign", "SLACK_CHANNEL": "C1",
        }  # fmt: skip

    def reset(self):
        self.messages, self.drafts, self.labels, self.sends = {}, {}, {"INBOX": "INBOX"}, []
        self.slack_posts, self.slack_updates, self.whispers, self.forms = [], [], [], []
        self.sheets, self.faults, self.prompts, self.override, self.count, self.stored = {}, {}, [], {}, 0, 0

    # ---- helpers for tests ----
    def deliver(self, e: dict, thread: str = "", at: float | None = None) -> dict:
        m = gmail_message(e, at=at, thread=thread)
        self.messages[m["id"]] = m
        return m

    def edit_draft(self, draft_id: str, change) -> None:
        part = self.drafts[draft_id]["payload"]["parts"][0]
        part["body"]["data"] = b64(change(base64.urlsafe_b64decode(part["body"]["data"] + "==").decode()))

    def send_from_gmail(self, draft_id: str) -> None:
        """A person presses Send in Gmail itself."""
        m = self.drafts.pop(draft_id)
        m["labelIds"], m["internalDate"] = ["SENT"], str(int(time.time() * 1000) + 5)
        self.messages[m["id"]] = m

    def names(self, message_id: str) -> set[str]:
        by_id = {v: k for k, v in self.labels.items()}
        return {by_id.get(x, x) for x in self.messages[message_id]["labelIds"]}

    def service_account(self) -> dict:
        pem = self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        return {"client_email": "triage@sandbox.example", "private_key": pem, "token_uri": f"{self.url}/token"}

    # ---- Google ----
    def token(self, method, path, query, raw, headers):
        form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        if form["grant_type"].endswith("jwt-bearer"):
            jwt.decode(form["assertion"], self.key.public_key(), algorithms=["RS256"], audience=f"{self.url}/token")
            return 200, {"access_token": "sandbox-sheets", "expires_in": 3600}
        if form["grant_type"] == "authorization_code" and form["code"] in ("good", "stranger"):
            return 200, {
                "access_token": f"sandbox-gmail-{form['code']}",
                "refresh_token": "sandbox-refresh",
                "expires_in": 3600,
            }
        if form.get("refresh_token") == "sandbox-refresh":
            return 200, {"access_token": "sandbox-gmail-good", "expires_in": 3600}
        return error(400, "invalid_grant")

    def gmail(self, method, path, query, raw, headers):
        auth = headers.get("authorization", "")
        if not auth.startswith("Bearer sandbox-gmail"):
            return error(401, "bad token")
        _, _, _, what, *rest = path.split("/")
        body = json.loads(raw) if raw else {}
        if what == "profile":
            return 200, {"emailAddress": "someone@else.example" if auth.endswith("stranger") else MAILBOX}
        if what == "labels":
            if method == "POST":
                self.labels[body["name"]] = f"L{len(self.labels)}"
                return 200, {"id": self.labels[body["name"]], "name": body["name"]}
            return 200, {"labels": [{"id": v, "name": k} for k, v in self.labels.items()]}
        if what == "threads":
            found = [m for m in [*self.messages.values(), *self.drafts.values()] if m["threadId"] == rest[0]]
            return (200, {"id": rest[0], "messages": found}) if found else error(404, "no thread")
        if what == "messages":
            if method == "GET" and not rest:
                return 200, {
                    "messages": [
                        {"id": i, "threadId": m["threadId"]}
                        for i, m in self.messages.items()
                        if "INBOX" in m["labelIds"]
                    ]
                }
            if method == "GET":
                return 200, self.messages[rest[0]]
            if not rest:  # insert: places a message, sends nothing
                m = self._stored(body["raw"], f"n-{len(self.messages)}", body["labelIds"])
                self.messages[m["id"]] = m
                return 200, m
            m = self.messages[rest[0]]
            known = set(self.labels.values()) | {"UNREAD"}
            assert set(body["addLabelIds"]) <= known and set(body["removeLabelIds"]) <= known
            m["labelIds"] = [x for x in m["labelIds"] if x not in body["removeLabelIds"]] + body["addLabelIds"]
            return 200, m
        if what == "drafts":
            if method == "POST" and rest == ["send"]:
                if body["id"] not in self.drafts:
                    return error(404, "no draft")
                self.sends.append(body["id"])
                self.send_from_gmail(body["id"])
                return 200, {"id": "x", "labelIds": ["SENT"]}
            if method == "POST":
                self.count += 1
                self.drafts[f"d{self.count}"] = self._stored(
                    body["message"]["raw"], body["message"]["threadId"], ["DRAFT"]
                )
                return 200, {"id": f"d{self.count}", "message": {"id": self.drafts[f"d{self.count}"]["id"]}}
            if not rest:
                return 200, {"drafts": [{"id": i, "message": {"id": m["id"]}} for i, m in self.drafts.items()]}
            if rest[0] not in self.drafts:
                return error(404, "no draft")
            if method == "DELETE":
                del self.drafts[rest[0]]
                return 204, None
            return 200, {"id": rest[0], "message": self.drafts[rest[0]]}
        return error(404, path)

    def _stored(self, raw: str, thread: str, labels: list) -> dict:
        m = message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
        self.stored += 1
        text = m.get_content().replace("\n", "\r\n")
        return {"id": f"s-{self.stored}", "threadId": thread, "labelIds": list(labels), "internalDate": str(int(time.time() * 1000)),
                "payload": {"mimeType": "multipart/mixed", "headers": [{"name": k, "value": str(v)} for k, v in m.items()], "parts": [{"partId": "0", "mimeType": "text/plain", "filename": "", "headers": [], "body": {"data": b64(text)}}]}}  # fmt: skip

    def sheetsapi(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-sheets":
            return error(401, "bad token")
        if path.endswith(":batchUpdate"):
            for r in json.loads(raw)["requests"]:
                self.sheets.setdefault(r["addSheet"]["properties"]["title"], {})
            return 200, {}
        if "/values/" in path:
            tab, start = re.fullmatch(r"(\w+)!A(\d+)", unquote(path.rsplit("/", 1)[1])).groups()
            for i, row in enumerate(json.loads(raw)["values"]):
                self.sheets[tab][int(start) + i] = row
            return 200, {}
        return 200, {"sheets": [{"properties": {"title": t}} for t in self.sheets]}

    # ---- Slack ----
    def slack(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-slack":
            return 200, {"ok": False, "error": "invalid_auth"}
        body = json.loads(raw)
        for b in body.get("blocks", []):
            assert len(json.dumps(b.get("text", ""))) < 4000 and len(b.get("text", {}).get("text", "")) <= 3000
        kind = path.rsplit("/", 1)[1]
        if kind == "chat.postMessage":
            self.slack_posts.append(body | {"ts": f"{len(self.slack_posts) + 1}.0"})
            return 200, {"ok": True, "channel": body["channel"], "ts": self.slack_posts[-1]["ts"]}
        {"chat.update": self.slack_updates, "chat.postEphemeral": self.whispers, "views.open": self.forms}[kind].append(
            body
        )
        return 200, {"ok": True}

    # ---- Anthropic ----
    def anthropic(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-anthropic":
            return error(401, "bad key")
        body = json.loads(raw)
        self.prompts.append(body)
        content = body["messages"][0]["content"]
        properties = body["output_config"]["format"]["schema"]["properties"]
        e = next((x for x in EMAILS.values() if x["body"] in content), None)
        want = (
            e["expect"] if e else {"category": "other", "language": "en", "draft": True, "held": False, "sections": []}
        )
        ready = self.prepared.get(e["id"] if e else "")
        if not e and self.writer and "verdicts" not in properties:
            answer = self.writer(content, "category" in properties)
        elif "category" in properties:
            answer = {
                "category": want["category"],
                "angry": want["held"],
                "needs_reply": want["draft"] or want["held"],
                "confidence": "high",
                "language": want["language"],
                "summary": ready["summary"] if ready else f"Summary of {e['id'] if e else 'an email'}.",
            } | self.override.get("sort", {})
        elif "verdicts" in properties:
            count = len(re.findall(r"^\d+\. ", content, re.M))
            answer = {
                "verdicts": [{"ok": True, "why": "stand-in"}] * count,
                "sentences_to_change": 0,
            } | self.override.get("judge", {})
        else:
            text = (
                "Bonjour,\n\nVoici la réponse à votre question. Un collègue vérifie le reste."
                if want["language"] == "fr"
                else "Hello,\n\nHere is the answer to your question. A colleague will check the rest."
            )
            answer = {k: ready[k] for k in ("reply", "sources", "gaps")} if ready else {"reply": text, "sources": want["sections"][:1], "gaps": None}
            answer |= self.override.get("draft", {})
        stop = self.override.get("stop", "end_turn")
        return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": stop, "stop_sequence": None,
                     "content": [] if stop == "refusal" else [{"type": "text", "text": json.dumps(answer)}], "usage": {"input_tokens": 900, "output_tokens": 150}}  # fmt: skip
