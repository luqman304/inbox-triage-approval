"""Starts the whole service on this computer with stand-ins for every account, and delivers the 30 sample emails.

Run: python -m sandbox.run     Then open http://127.0.0.1:8020 and sign in with any name and the password "sandbox-admin".
"""

import os
import tempfile
from pathlib import Path

import uvicorn

from triage import settings
from triage.app import create_app

from .vendors import EMAILS, Vendors


def main() -> None:
    v, tmp = Vendors(int(os.environ.get("VENDORS_PORT", "0")), prepared=True), Path(tempfile.mkdtemp(prefix="triage-"))
    port = int(os.environ.get("PORT", "8020"))
    env = v.env(tmp) | {"PUBLIC_URL": f"http://127.0.0.1:{port}", "FASTEMBED_CACHE": os.environ.get("FASTEMBED_CACHE", "")}
    app = create_app(settings.load(env))
    app.state.store.set_setting("gmail_refresh", "sandbox-refresh")
    app.state.store.set_setting("installed_at", "0")
    for e in EMAILS.values():
        message = v.deliver(e)
        if not os.environ.get("EMPTY"):
            app.state.desk.receive(message)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
