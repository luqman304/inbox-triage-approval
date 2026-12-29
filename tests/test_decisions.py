import threading
import time

from sandbox.vendors import EMAILS

from .test_emails import RESULTS


def test_send(shop):
    n = shop.read("r1")["n"]
    assert shop.click("send", n) == 200
    e = shop.store.email(n)
    assert (e["status"], e["outcome"], e["decided_by"], e["changed_sentences"]) == (
        "done",
        "accepted",
        "marie",
        0,
    ) and len(shop.v.sends) == 1
    last = shop.v.slack_updates[-1]
    assert "Sent as drafted" in str(last) and "actions" not in [b["type"] for b in last["blocks"]]
    assert shop.v.sheets["Emails"][2][7] == "accepted"


def test_double_click_sends_once(shop):
    n = shop.read("r1")["n"]
    threads = [
        threading.Thread(target=shop.http.post, args=(f"/emails/{n}/send",), kwargs={"data": {"token": token(shop, n)}})
        for _ in range(6)
    ]
    [t.start() for t in threads], [t.join() for t in threads]
    shop.click("send", n)
    assert len(shop.v.sends) == 1 and "already handled" in shop.v.whispers[-1]["text"]


def token(shop, n):
    return shop.http.get("/settings").text.split("name=token value=")[1].split(">")[0]


def test_edit_in_gmail_then_send_in_slack(shop):
    e = shop.read("p1")
    shop.click("edit", e["n"])
    shop.v.edit_draft(
        e["draft_id"], lambda t: t.replace("Un collègue vérifie le reste.", "Prenez plutôt l'inox. Il va partout.")
    )
    shop.click("send", e["n"])
    e = shop.store.email(e["n"])
    assert (e["outcome"], e["changed_sentences"]) == ("edited", 2) and e["edit_started_at"] and "inox" in e["final"]
    assert shop.store.one("SELECT status, category FROM lessons") == {"status": "new", "category": "product_question"}


def test_edited_and_sent_in_gmail(shop):
    a, b = shop.read("p1"), shop.read("p2")
    shop.v.edit_draft(a["draft_id"], lambda t: t.replace("Voici la réponse à votre question.", "Non, pas le cuivre."))
    shop.v.send_from_gmail(a["draft_id"])
    shop.v.send_from_gmail(b["draft_id"])
    shop.settle()
    a, b = shop.store.email(a["n"]), shop.store.email(b["n"])
    assert (a["outcome"], a["decided_by"], a["changed_sentences"]) == ("edited", "Gmail", 1) and b[
        "outcome"
    ] == "accepted"


def test_draft_deleted_in_gmail(shop):
    e = shop.read("p1")
    shop.v.drafts.clear()
    shop.settle()
    assert shop.store.email(e["n"])["outcome"] == "rejected"


def test_not_for_ai(shop):
    n = shop.read("o2")["n"]
    shop.click("not_for_ai", n)
    form = shop.v.forms[0]
    assert form["trigger_id"] == "T1" and form["view"]["private_metadata"] == str(n)
    assert shop.submit(n, "Needs a personal answer", "Accounts will do it") == 200
    e = shop.store.email(n)
    assert (e["outcome"], e["reason"]) == ("not_for_ai", "Needs a personal answer: Accounts will do it")
    assert shop.v.drafts == {} and "INBOX" not in shop.v.names("m-o2") and shop.v.sends == []


def test_complaint_has_no_draft_and_is_closed_by_a_person(shop):
    for name in ("c1", "c2", "c3", "c4"):
        n = shop.read(name)["n"]
    assert shop.v.drafts == {} and "Send" not in str(shop.v.slack_posts)
    shop.click("handled", n)
    assert shop.store.email(n)["outcome"] == "handled"


def test_angry_words_hold_even_if_the_ai_is_calm(shop):
    shop.v.override = {"sort": {"category": "order_status", "angry": False, "needs_reply": False}}
    e = shop.read("c3")
    assert (e["category"], e["urgent"], e["draft_id"]) == ("complaint", 1, "")


def test_doubtful_spam_stays(shop):
    shop.v.override = {"sort": {"confidence": "low"}}
    e = shop.read("x1")
    assert e["category"] == "other" and "INBOX" in shop.v.names("m-x1")


def test_automatic_mail_never_gets_a_draft(shop):
    shop.v.override = {"sort": {"needs_reply": True}}
    assert shop.read("o3")["outcome"] == "no reply needed" and shop.v.drafts == {}


def test_customer_writes_again(shop):
    first = shop.read("r1")
    message = shop.v.deliver(
        EMAILS["r1"] | {"id": "r1b", "body": "Finalement je la garde, merci !"}, "t-r1", at=time.time() + 5
    )
    shop.click("send", first["n"])
    assert shop.v.sends == [] and "written again" in shop.v.whispers[-1]["text"]
    shop.http.post("/intake/email", headers={"x-intake-key": "sandbox-intake"}, json={"message": message})
    shop.settle()
    assert shop.store.email(first["n"])["outcome"] == "replaced" and len(shop.v.drafts) == 1
    assert "earlier_conversation" in str(shop.v.prompts[-1]) and "trop petite" in str(shop.v.prompts[-1])


def test_calm_follow_up_does_not_hide_a_complaint(shop):
    shop.read("c2")
    message = shop.v.deliver(EMAILS["p3"], "t-c2", at=time.time() + 5)
    shop.http.post("/intake/email", headers={"x-intake-key": "sandbox-intake"}, json={"message": message})
    shop.settle()
    assert shop.store.one("SELECT status FROM emails WHERE id='m-p3'")["status"] == "held" and shop.v.drafts == {}


def test_kill_switch(shop):
    page = shop.http.get("/settings").text
    shop.http.post("/settings/drafting", data={"token": token(shop, 0), "on": "no"})
    assert "Pause drafting now" in page and "Drafting is paused" in shop.http.get("/").text
    calm, angry = shop.read("r1"), shop.read("c1")
    assert (
        calm["outcome"] == "drafting paused" and "Triage/Refund request" in shop.v.names("m-r1") and shop.v.drafts == {}
    )
    assert angry["status"] == "held"
    assert not any("reply" in p["output_config"]["format"]["schema"]["properties"] for p in shop.v.prompts)
    shop.http.post("/settings/drafting", data={"token": token(shop, 0), "on": "yes"})
    assert shop.read("r2")["status"] == "waiting"


def test_learning_needs_a_person(shop):
    e = shop.read("p1")
    shop.v.edit_draft(
        e["draft_id"], lambda t: t.replace("Voici la réponse à votre question.", "Le cuivre ne va pas sur l'induction.")
    )
    shop.click("send", e["n"])
    assert shop.read("p4")["prompt_version"] == 0 and "Le cuivre ne va pas" not in str(shop.v.prompts[-1])
    page = shop.http.get("/learning").text
    assert "Le cuivre ne va pas" in page and "To decide (1)" in page
    shop.http.post(
        "/learning/1",
        data={
            "token": token(shop, 0),
            "use": "yes",
            "question": "Copper on induction?",
            "after": "Le cuivre ne va pas sur l'induction.",
        },
    )
    assert shop.read("p6")["prompt_version"] == 1 and "Le cuivre ne va pas" in shop.v.prompts[-1]["system"]
    assert "Added example 1 for product question" in shop.http.get("/learning").text
    shop.http.post("/learning/1", data={"token": token(shop, 0), "use": "no"})
    shop.read("p2")
    assert "Le cuivre ne va pas" not in shop.v.prompts[-1]["system"] and shop.desk.version() == 2


def test_warnings_for_invented_facts(shop):
    shop.v.override = {
        "draft": {
            "reply": "Hello,\n\nIt has been refunded: 48 euros, see https://other.example/x. Delivery takes 4 to 6 working days.",
            "sources": ["Made up"],
            "gaps": "The status of the order",
        }
    }
    notes = shop.read("s3")["warnings"]
    for text in (
        "do not cover: The status",
        "not based on any document",
        "https://other.example/x",
        'Numbers not in the documents or the email: 48"',
        "been refunded",
    ):
        assert text in notes, text
    assert "confirm" in shop.v.slack_posts[0]["blocks"][-2]["elements"][0]


def test_reply_to_another_address_is_pointed_out(shop):
    e = shop.read("r1", headers={"Reply-To": "someone@else.example"})
    assert "The reply would go to someone@else.example" in e["warnings"]


def test_already_answered_and_own_mail(shop):
    m = shop.v.deliver(EMAILS["r1"])
    own = shop.v.deliver(
        EMAILS["r2"] | {"from": "Maison Verdane <hello@maison-verdane.example>"}, "t-r1", at=time.time() + 5
    )
    own["labelIds"] = ["SENT"]
    for x in (m, own):
        shop.http.post("/intake/email", headers={"x-intake-key": "sandbox-intake"}, json={"message": x})
    shop.settle()
    assert [x["outcome"] for x in shop.store.rows("SELECT outcome FROM emails ORDER BY n")] == [
        "answered",
        "sent by the team",
    ] and shop.v.drafts == {}


def test_weekly_numbers(make):
    shop = make(now="2026-12-22T10:00:00+01:00")
    sent, edited, dropped = shop.read("r1"), shop.read("p1"), shop.read("o2")
    shop.read("c1"), shop.read("x1")
    shop.click("send", sent["n"])
    shop.v.edit_draft(edited["draft_id"], lambda t: t.replace("Voici la réponse à votre question.", "Oui."))
    shop.click("send", edited["n"])
    shop.submit(dropped["n"])
    shop.store.run(
        "UPDATE emails SET received_at='2026-12-23T09:00:00.000+00:00', sorted_at='2026-12-23T09:00:30.000+00:00', decided_at='2026-12-23T09:10:00.000+00:00'"
    )
    shop.now = "2026-12-28T09:00:00+01:00"
    shop.settle()
    week = shop.v.sheets["Weekly"][2]
    assert week[:12] == ["2026-12-21", 5, 1, 1, 3, 1, 1, 0, 1, "67%", 0.5, 10.0]
    assert sum("Inbox, week from 2026-12-21" in p["text"] for p in shop.v.slack_posts) == 1
    assert "67%" in shop.http.get("/report").text and RESULTS.name == "results"
