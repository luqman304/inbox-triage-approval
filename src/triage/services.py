"""Clients for Gmail, Google Sheets and Slack."""

import json
import threading
import time
from pathlib import Path

import httpx
import jwt


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def call(
    client: httpx.Client, method: str, url: str, *, tries: int = 2, ok=(200, 201, 202, 204), **kw
) -> httpx.Response:
    for attempt in range(1, tries + 1):
        try:
            r = client.request(method, url, **kw)
        except httpx.HTTPError as e:
            error = ServiceError(f"no answer ({type(e).__name__})")
        else:
            if r.status_code in ok:
                return r
            error = ServiceError(f"HTTP {r.status_code}: {r.text[:300]}", r.status_code)
            if r.status_code < 500 and r.status_code != 429:
                raise error
        if attempt < tries:
            time.sleep(0.5 * 2 ** (attempt - 1))
    raise error


class Gmail:
    SCOPE = "https://www.googleapis.com/auth/gmail.modify"

    def __init__(self, settings, store):
        self.s, self.store = settings, store
        self.base = settings.get("GMAIL_URL", "https://gmail.googleapis.com/gmail/v1") + "/users/me"
        self.token_url = settings.get("GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
        self.http = httpx.Client(timeout=20)
        self.lock, self.token, self.expires, self.labels = threading.Lock(), "", 0.0, {}

    # ---- sign-in ----
    def _exchange(self, form: dict) -> dict:
        who = {
            "client_id": self.s.get("GOOGLE_OAUTH_CLIENT_ID"),
            "client_secret": self.s.get("GOOGLE_OAUTH_CLIENT_SECRET"),
        }
        return call(self.http, "POST", self.token_url, data=form | who).json()

    def connect(self, code: str, redirect: str) -> None:
        """Finishes the Google sign-in started on the Settings page. Only the mailbox named in .env is accepted."""
        body = self._exchange({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect})
        seen = call(
            self.http, "GET", self.base + "/profile", headers={"Authorization": f"Bearer {body['access_token']}"}
        ).json()["emailAddress"]
        if seen.lower() != self.s.get("MAILBOX").lower():
            raise ServiceError(f"{seen} was signed in, but this service is set up for {self.s.get('MAILBOX')}", 403)
        if not body.get("refresh_token"):
            raise ServiceError(
                "Google gave no lasting access. Remove the app at myaccount.google.com/permissions and connect again",
                403,
            )
        self.store.set_setting("gmail_refresh", body["refresh_token"])
        with self.lock:
            self.token, self.expires = body["access_token"], time.time() + body["expires_in"]

    def _headers(self) -> dict:
        with self.lock:
            if time.time() > self.expires - 60:
                refresh = self.store.setting("gmail_refresh")
                if not refresh:
                    raise ServiceError("the mailbox is not connected yet, see the Settings page", 401)
                body = self._exchange({"grant_type": "refresh_token", "refresh_token": refresh})
                self.token, self.expires = body["access_token"], time.time() + body["expires_in"]
            return {"Authorization": f"Bearer {self.token}"}

    def _do(self, method: str, path: str, tries: int = 2, **kw) -> dict:
        r = call(self.http, method, self.base + path, tries=tries, headers=self._headers(), **kw)
        return r.json() if r.content else {}

    # ---- mailbox ----
    def label_id(self, name: str) -> str:
        if name not in self.labels:
            self.labels = {x["name"]: x["id"] for x in self._do("GET", "/labels")["labels"]}
        if name not in self.labels:
            self.labels[name] = self._do(
                "POST",
                "/labels",
                json={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
            )["id"]
        return self.labels[name]

    def change(self, message_id: str, add: list[str] = (), archive: bool = False) -> None:
        body = {"addLabelIds": [self.label_id(x) for x in add], "removeLabelIds": ["INBOX"] if archive else []}
        self._do("POST", f"/messages/{message_id}/modify", json=body)

    def thread(self, thread_id: str) -> list[dict]:
        messages = self._do("GET", f"/threads/{thread_id}", params={"format": "full"}).get("messages", [])
        return sorted(messages, key=lambda m: int(m["internalDate"]))

    def create_draft(self, thread_id: str, raw: str) -> str:
        return self._do("POST", "/drafts", tries=1, json={"message": {"raw": raw, "threadId": thread_id}})["id"]

    def find_draft(self, message_id: str) -> str:
        """The draft id for a draft message, for when Gmail made the draft but its answer was lost."""
        drafts = self._do("GET", "/drafts", params={"maxResults": 500}).get("drafts", [])
        return next((d["id"] for d in drafts if d["message"]["id"] == message_id), "")

    def draft(self, draft_id: str) -> dict | None:
        try:
            return self._do("GET", f"/drafts/{draft_id}", params={"format": "full"})["message"]
        except ServiceError as e:
            if e.status == 404:
                return None
            raise

    def delete_draft(self, draft_id: str) -> None:
        try:
            self._do("DELETE", f"/drafts/{draft_id}")
        except ServiceError as e:
            if e.status != 404:
                raise

    def send_draft(self, draft_id: str) -> None:
        """The only place that sends an email. Called from one function, which needs a person's click."""
        self._do("POST", "/drafts/send", tries=1, json={"id": draft_id})

    def put_in_inbox(self, raw: str) -> None:
        """Places a notice in the team's own inbox. This sends nothing."""
        self._do(
            "POST",
            "/messages",
            params={"internalDateSource": "receivedTime"},
            json={"raw": raw, "labelIds": ["INBOX", "UNREAD"]},
        )


class Sheets:
    SCOPE = "https://www.googleapis.com/auth/spreadsheets"

    def __init__(self, settings):
        self.account = json.loads(Path(settings.get("GOOGLE_SERVICE_ACCOUNT_FILE")).read_text())
        self.base = f"{settings.get('GOOGLE_SHEETS_URL', 'https://sheets.googleapis.com/v4')}/spreadsheets/{settings.get('GOOGLE_SHEET_ID')}"
        self.http = httpx.Client(timeout=15)
        self.lock, self.token, self.expires, self.ready = threading.Lock(), "", 0.0, False

    def _headers(self) -> dict:
        with self.lock:
            if time.time() > self.expires - 60:
                now = int(time.time())
                claim = {
                    "iss": self.account["client_email"],
                    "scope": self.SCOPE,
                    "aud": self.account["token_uri"],
                    "iat": now,
                    "exp": now + 3600,
                }
                assertion = jwt.encode(claim, self.account["private_key"], algorithm="RS256")
                form = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}
                body = call(self.http, "POST", self.account["token_uri"], data=form).json()
                self.token, self.expires = body["access_token"], time.time() + body["expires_in"]
            return {"Authorization": f"Bearer {self.token}"}

    def prepare(self, tabs: dict[str, list]) -> None:
        if self.ready:
            return
        have = call(
            self.http, "GET", self.base, headers=self._headers(), params={"fields": "sheets.properties.title"}
        ).json()
        titles = {s["properties"]["title"] for s in have.get("sheets", [])}
        new = [{"addSheet": {"properties": {"title": t}}} for t in tabs if t not in titles]
        if new:
            call(self.http, "POST", self.base + ":batchUpdate", headers=self._headers(), json={"requests": new})
        for tab, columns in tabs.items():
            self.write(tab, 1, [columns])
        self.ready = True

    def write(self, tab: str, row: int, values: list[list]) -> None:
        """Always the same rows for the same invoice, so writing twice changes nothing. RAW keeps text from running as a formula."""
        cells = f"{tab}!A{row}"
        body = {"range": cells, "majorDimension": "ROWS", "values": values}
        call(
            self.http,
            "PUT",
            f"{self.base}/values/{cells}",
            headers=self._headers(),
            params={"valueInputOption": "RAW"},
            json=body,
        )

    def ping(self) -> None:
        call(self.http, "GET", self.base, headers=self._headers(), params={"fields": "spreadsheetId"})


class Slack:
    def __init__(self, settings):
        self.s, self.http = settings, httpx.Client(timeout=10)

    def _call(self, method: str, body: dict) -> dict:
        url = f"{self.s.get('SLACK_URL', 'https://slack.com')}/api/{method}"
        reply = call(
            self.http, "POST", url, headers={"Authorization": f"Bearer {self.s.get('SLACK_BOT_TOKEN')}"}, json=body
        ).json()
        if not reply.get("ok"):
            raise ServiceError(f"Slack refused: {reply.get('error')}", 401)
        return reply

    def post(self, channel: str, text: str, blocks: list | None = None) -> dict:
        return self._call(
            "chat.postMessage",
            {"channel": channel, "text": text, "unfurl_links": False} | ({"blocks": blocks} if blocks else {}),
        )

    def update(self, channel: str, ts: str, text: str, blocks: list) -> None:
        self._call("chat.update", {"channel": channel, "ts": ts, "text": text, "blocks": blocks})

    def whisper(self, channel: str, user: str, text: str) -> None:
        self._call("chat.postEphemeral", {"channel": channel, "user": user, "text": text})

    def open_form(self, trigger: str, view: dict) -> None:
        self._call("views.open", {"trigger_id": trigger, "view": view})
