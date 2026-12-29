import hashlib
import hmac
import json
import os
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

import triage.desk
from sandbox.vendors import EMAILS, MAILBOX, Vendors
from triage import settings
from triage.app import create_app
from triage.knowledge import Knowledge

CACHE = Path(__file__).resolve().parents[2] / ".tooling" / "fastembed_cache"


@pytest.fixture(scope="session")
def vendors():
    return Vendors()


@pytest.fixture(scope="session")
def knowledge():
    """The real search model, loaded once."""
    return Knowledge(
        settings.load({"DATA_DIR": "/tmp"}).knowledge,
        os.environ.get("FASTEMBED_CACHE") or (str(CACHE) if CACHE.exists() else ""),
    )


class Shop:
    def __init__(self, vendors, tmp, now=None, connected=True, **extra):
        self.v, self.now, u = vendors, now, vendors.url
        key = tmp / "google.json"
        key.write_text(json.dumps(vendors.service_account()))
        self.env = {
            "PUBLIC_URL": "https://triage.example", "DATA_DIR": str(tmp / "data"), "ADMIN_PASSWORD": "sandbox-admin", "INTAKE_KEY": "sandbox-intake", "MAILBOX": MAILBOX,
            "ANTHROPIC_URL": f"{u}/anthropic", "ANTHROPIC_API_KEY": "sandbox-anthropic", "GMAIL_URL": f"{u}/gmail/v1", "GOOGLE_TOKEN_URL": f"{u}/token", "GOOGLE_OAUTH_CLIENT_ID": "x", "GOOGLE_OAUTH_CLIENT_SECRET": "y",
            "GOOGLE_SERVICE_ACCOUNT_FILE": str(key), "GOOGLE_SHEETS_URL": f"{u}/sheetsapi", "GOOGLE_SHEET_ID": "s1", "SLACK_URL": f"{u}/slack", "SLACK_BOT_TOKEN": "sandbox-slack", "SLACK_SIGNING_SECRET": "sandbox-sign", "SLACK_CHANNEL": "C1", "SLACK_URGENT_CHANNEL": "C2", **extra,
        }  # fmt: skip
        self.connected = connected
        self.start()

    def start(self):
        clock = (lambda: datetime.fromisoformat(self.now)) if self.now else None
        self.app = create_app(settings.load(self.env), clock=clock, background=False)
        self.http = TestClient(self.app, follow_redirects=False)
        self.http.auth = ("marie", "sandbox-admin")
        self.store, self.desk = self.app.state.store, self.app.state.desk
        self.desk.ai.client.max_retries = 0
        self.store.set_setting("installed_at", "0")
        if self.connected:
            self.store.set_setting("gmail_refresh", "sandbox-refresh")

    def arrive(self, name, thread="", **change):
        """An email reaches Gmail and n8n hands it over."""
        message = self.v.deliver(EMAILS[name] | change, thread)
        r = self.http.post("/intake/email", headers={"x-intake-key": "sandbox-intake"}, json={"message": message})
        assert r.status_code == 200, r.text
        return self.store.one("SELECT n FROM emails WHERE id=?", message["id"])["n"]

    def settle(self):
        for _ in range(3):
            self.store.run("UPDATE outbox SET next_at=0 WHERE status='waiting'")
            self.store.run("UPDATE emails SET next_at=0 WHERE status='received'")
            self.desk.checked = 0
            self.desk.tick()

    def read(self, name, **kw):
        n = self.arrive(name, **kw)
        self.settle()
        return self.store.email(n)

    def slack(self, payload, secret="sandbox-sign", at=None):
        body, stamp = urlencode({"payload": json.dumps(payload)}), str(int(at or time.time()))
        sign = "v0=" + hmac.new(secret.encode(), f"v0:{stamp}:{body}".encode(), hashlib.sha256).hexdigest()
        return self.http.post(
            "/slack/actions",
            content=body,
            headers={
                "x-slack-request-timestamp": stamp,
                "x-slack-signature": sign,
                "content-type": "application/x-www-form-urlencoded",
            },
        )

    def click(self, action, n, **kw):
        e = self.store.email(n)
        user = {"id": "U1", "username": "marie", "name": "marie"}
        r = self.slack(
            {
                "type": "block_actions",
                "user": user,
                "trigger_id": "T1",
                "channel": {"id": e["slack_channel"]},
                "actions": [{"action_id": action, "value": str(n)}],
            },
            **kw,
        )
        self.settle()
        return r.status_code

    def submit(self, n, reason="Draft was wrong", more=None):
        values = {"why": {"v": {"selected_option": {"value": reason}}}, "more": {"v": {"value": more}}}
        view = {"callback_id": "not_for_ai", "private_metadata": str(n), "state": {"values": values}}
        r = self.slack({"type": "view_submission", "user": {"id": "U1", "username": "marie"}, "view": view})
        self.settle()
        return r.status_code


@pytest.fixture
def make(vendors, tmp_path, knowledge, monkeypatch):
    vendors.reset()
    monkeypatch.setattr(triage.desk, "Knowledge", lambda *_: knowledge)
    return lambda **kw: Shop(vendors, tmp_path, **kw)


@pytest.fixture
def shop(make):
    return make()
