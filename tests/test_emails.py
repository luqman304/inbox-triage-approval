"""The 30 test emails from arrival to approval. The AI is a stand-in here: real quality is measured by scripts/evaluate.py."""

import json
from datetime import datetime
from pathlib import Path

from sandbox.vendors import EMAILS

RESULTS = Path(__file__).parent / "results"
LABEL = {
    "refund_request": "Refund request",
    "order_status": "Order status",
    "complaint": "Complaint",
    "product_question": "Product question",
    "spam": "Spam",
    "other": "Other",
}


def test_thirty_emails(shop):
    ids = {name: shop.arrive(name) for name in EMAILS}
    shop.settle()
    done = {name: shop.store.email(n) for name, n in ids.items()}
    for name, e in EMAILS.items():
        want, got, labels = e["expect"], done[name], shop.v.names(f"m-{name}")
        assert got["category"] == want["category"] and f"Triage/{LABEL[want['category']]}" in labels, name
        assert bool(got["draft_id"]) == want["draft"], name
        assert (got["status"] == "held") == want["held"] == ("Triage/Urgent" in labels), name
        assert ("INBOX" in labels) == (want["category"] != "spam"), name
        assert (
            datetime.fromisoformat(got["sorted_at"]) - datetime.fromisoformat(got["received_at"])
        ).total_seconds() < 120
        if want["draft"]:
            assert ("Bien à vous" if want["language"] == "fr" else "Kind regards") in got["draft"]

    drafts, held = sum(e["expect"]["draft"] for e in EMAILS.values()), sum(e["expect"]["held"] for e in EMAILS.values())
    assert (drafts, held, len(shop.v.drafts)) == (21, 4, 21)
    assert shop.v.sends == []  # nobody clicked, so nothing left
    assert (
        sorted({p["channel"] for p in shop.v.slack_posts}) == ["C1", "C2"]
        and sum(p["channel"] == "C2" for p in shop.v.slack_posts) == held
    )
    assert len(shop.v.slack_posts) == drafts + held
    assert len(shop.v.sheets["Emails"]) == 31

    RESULTS.mkdir(exist_ok=True)
    out = {"note": "Run against the local sandbox. The AI is a stand-in that knows the expected answers, so this checks the flow and the rules, not the quality of sorting or writing.",
           "emails": 30, "drafts_waiting": drafts, "held_for_a_person": held, "spam_archived": 4, "sent_automatically": len(shop.v.sends)}  # fmt: skip
    (RESULTS / "test-emails.json").write_text(json.dumps(out, indent=1) + "\n")


def test_search_finds_the_right_section(knowledge):
    """This one uses the real search model."""
    RESULTS.mkdir(exist_ok=True)
    wanted = missed = 0
    for e in EMAILS.values():
        found = [s["id"] for s in knowledge.search(e["subject"], e["body"])]
        for section in e["expect"]["sections"]:
            wanted += 1
            missed += section not in found
            if section not in found:
                print(e["id"], section, found)
    (RESULTS / "search.json").write_text(
        json.dumps({"sections_needed": wanted, "found_in_top_8": wanted - missed}) + "\n"
    )
    assert missed / wanted <= 0.05, f"{missed} of {wanted}"


def test_slack_message_has_everything(shop):
    n = shop.read("r5")["n"]
    post = json.dumps(shop.v.slack_posts[0], ensure_ascii=False)
    for text in (
        "Refund request",
        "Paul Girard",
        "Summary of r5",
        "photo (IMG_2210.jpg)",
        "Voici la réponse",
        "Returns and refunds › Wrong or missing item",
    ):
        assert text in post
    buttons = shop.v.slack_posts[0]["blocks"][-2]["elements"]
    assert (
        [b["action_id"] for b in buttons] == ["send", "edit", "not_for_ai"]
        and buttons[1]["url"].endswith("#all/t-r5")
        and buttons[0]["value"] == str(n)
    )


def test_reply_stays_in_the_conversation(shop):
    e = shop.read("s6")
    h = {x["name"]: x["value"] for x in shop.v.drafts[e["draft_id"]]["payload"]["headers"]}
    assert (
        h["To"] == "julie.blanc@mail.example"
        and h["Subject"] == "Re: Votre commande 48120"
        and h["In-Reply-To"] == "<s6@mail.example>"
    )
