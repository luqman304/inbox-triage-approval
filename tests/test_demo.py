"""The public demo: private copies, writing to the shop, correcting a draft in the mailbox, and Slack's buttons."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from demo.live import create
from demo.simple_writer import write
from sandbox.vendors import EMAILS
from triage import mail
from triage.ai import email_block, warnings


@pytest.fixture(scope="module")
def demo(tmp_path_factory, knowledge):
    rooms, prepare = create(tmp_path_factory.mktemp("demo"), "http://testserver", knowledge, most=2, patience=0)
    before = TestClient(rooms)
    assert before.get("/demo/health").json() == {"status": "starting"} and "still starting" in before.post("/demo/start", data={"as": "staff"}).text
    prepare()
    yield rooms
    for token in list(rooms.rooms):
        rooms._close(token)


def test_the_public_demo(demo, monkeypatch):
    assert "Open the demo" in TestClient(demo).get("/all").text  # no copy yet: the start page
    one, two = TestClient(demo), TestClient(demo)
    assert "For a person (4)" in one.post("/demo/start", data={"as": "staff"}).text and two.post("/demo/start", data={"as": "staff"}).status_code == 200
    room = list(demo.rooms.values())[0].app.state
    monkeypatch.setattr("demo.live.time.sleep", lambda _: room.desk.tick())  # in place of the background thread

    # the learning page and the report are not empty
    assert "To decide (1)" in one.get("/learning").text and "In use (1)" in one.get("/learning").text
    assert "5</b>" in one.get("/report").text

    # a polite and an angry email take different ways
    page = one.post("/demo/write", data={"subject": "Dishwasher", "body": "Hello, can I put the stainless steel pan in the dishwasher? Thanks, Sam"}).text
    assert "Draft to approve" in page and "Product question" in page and "can go in the dishwasher" in page
    page = one.post("/demo/write", data={"subject": "Again", "body": "This is the third time I write and nobody answers. Unacceptable."}).text
    assert "For a person" in page and "No draft was written" in page and "you@visitor.example" in page
    assert "Please write a message" in one.post("/demo/write", data={"subject": "x", "body": " "}).text
    assert "Dishwasher" in one.get("/demo/gmail").text and "nobody answers" not in two.get("/all").text

    # correcting a draft in the mailbox leads to a lesson
    n = room.store.one("SELECT n, thread FROM emails WHERE id='m-p2'")
    link = re.search(r"href='([^']+)'[^>]*>Edit in Gmail", one.get(f"/emails/{n['n']}").text)[1]
    assert link == f"http://testserver/demo/gmail/{n['thread']}"
    text = re.search(r"<textarea[^>]*>(.*?)</textarea>", one.get(link).text, re.S)[1]
    page = one.post(link, data={"text": text.replace("Scrub the rust off", "Scrub the rust off with steel wool"), "do": "send"}).text
    assert "Sent after a correction" in page and "steel wool" in page and "To decide (2)" in one.get("/learning").text

    # Slack's Send button
    room.desk.tick()
    action = re.search(r"/demo/slack/send/(\d+)", one.get("/demo/outside").text)
    assert "Sent as drafted" in one.post(action[0]).text
    assert "already handled" in one.post(action[0]).text


def test_prepared_drafts_pass_the_checks(vendors, knowledge):
    from pathlib import Path

    ready = json.loads((Path(__file__).parents[1] / "sandbox" / "prepared.json").read_text())
    for name, x in EMAILS.items():
        if not x["expect"]["draft"]:
            continue
        m = mail.parse(vendors.deliver(x))
        sections = knowledge.search(m["subject"], m["body"])
        known = {s["id"] for s in sections}
        assert set(ready[name]["sources"]) <= known, (name, set(ready[name]["sources"]) - known)
        notes = [w for w in warnings(ready[name], sections, m, "") if not w.startswith(("The documents do not cover", "This draft is not based"))]
        assert not notes, (name, notes)


def test_the_simple_writer(knowledge):
    def sort(subject, body):
        return write(email_block({"sender_name": "A", "sender": "a@b.example", "subject": subject, "body": body, "attachments": []}), True)

    assert sort("x", "Bonjour, où en est mon colis ? Merci")["category"] == "order_status" and sort("x", "Bonjour, où en est mon colis ? Merci")["language"] == "fr"
    assert sort("Hi", "Do you have a job for me this summer?")["category"] == "other"
