"""What staff see in Slack."""

import json

NAMES = {
    "refund_request": "Refund request",
    "order_status": "Order status",
    "complaint": "Complaint",
    "product_question": "Product question",
    "spam": "Spam",
    "other": "Other",
}
OUTCOMES = {
    "accepted": ":white_check_mark: Sent as drafted", "edited": ":pencil2: Edited and sent", "rejected": ":wastebasket: Draft deleted in Gmail", "not_for_ai": ":no_entry_sign: Not for AI, archived",
    "handled": ":white_check_mark: Handled by a person", "answered": ":white_check_mark: Already answered in Gmail", "replaced": ":arrows_counterclockwise: Replaced, the customer wrote again",
}  # fmt: skip
REASONS = ["Needs a personal answer", "Wrong category", "Draft was wrong", "No answer needed", "Other"]


def clean(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def pieces(text: str, size: int = 2800) -> list[str]:
    out = []
    while text:
        cut = len(text) if len(text) <= size else max(text.rfind("\n", 0, size), text.rfind(" ", 0, size), size // 2)
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return out


def button(text: str, action: str, n: int, **extra) -> dict:
    return {
        "type": "button",
        "text": {"type": "plain_text", "text": text},
        "action_id": action,
        "value": str(n),
        **extra,
    }


def message(e: dict, gmail: str, sample: bool) -> tuple[str, list]:
    held = e["category"] == "complaint" or e["urgent"] or not e["draft_id"]
    title = f"{':rotating_light: Urgent: ' if e['urgent'] else ''}{NAMES.get(e['category'], 'Not sorted')}"
    who = clean(e["sender_name"] or e["sender"])
    files = json.loads(e["attachments"])
    facts = f"*{title}* from {who}\n*{clean(e['subject'][:200] or 'No subject')}*\n{clean(e['summary'])}"
    if files:
        facts += f"\n:paperclip: Attached: {clean(', '.join(files))[:500]}"
    blocks = [section(facts)]
    if e["draft_id"]:
        blocks += [{"type": "divider"}, *[section(clean(p)[:2990]) for p in pieces(e["draft"], 2500)]]
        notes = [f":warning: {clean(w)}" for w in json.loads(e["warnings"])]
        based = json.loads(e["sources"])
        if based:
            notes.append(clean("Based on: " + ", ".join(based)))
        blocks += [{"type": "context", "elements": [{"type": "mrkdwn", "text": x[:1900]}]} for x in notes[:8]]
    elif held:
        blocks.append(section(clean(e["note"]) or "No draft was written. Please answer this one yourself."))
    if e["status"] == "done":
        by = f" by {clean(e['decided_by'])}" if e["decided_by"] else ""
        why = f"\n{clean(e['reason'])}" if e["reason"] else ""
        blocks.append(section(f"*{OUTCOMES.get(e['outcome'], clean(e['outcome']))}*{by}{why}"))
    elif e["draft_id"]:
        sure = {
            "title": {"type": "plain_text", "text": "Send this reply?"},
            "text": {"type": "mrkdwn", "text": f"It goes to {clean(e['sender'])}."},
            "confirm": {"type": "plain_text", "text": "Send"},
            "deny": {"type": "plain_text", "text": "Back"},
        }
        extra = {"confirm": sure} if json.loads(e["warnings"]) else {}
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    button("Send", "send", e["n"], style="primary", **extra),
                    button("Edit", "edit", e["n"], url=gmail),
                    button("Not for AI", "not_for_ai", e["n"]),
                ],
            }
        )
    else:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    button("Open in Gmail", "open", e["n"], url=gmail, style="primary"),
                    button("Mark as handled", "handled", e["n"]),
                ],
            }
        )
    if sample:
        blocks.append(
            {"type": "context", "elements": [{"type": "mrkdwn", "text": "Sample data. This shop is fictional."}]}
        )
    return f"{title} from {who}: {clean(e['subject'][:150])}", blocks


def reason_form(n: int) -> dict:
    options = [{"text": {"type": "plain_text", "text": r}, "value": r} for r in REASONS]
    return {
        "type": "modal", "callback_id": "not_for_ai", "private_metadata": str(n), "title": {"type": "plain_text", "text": "Not for AI"}, "submit": {"type": "plain_text", "text": "Archive"}, "close": {"type": "plain_text", "text": "Back"},
        "blocks": [
            section("The draft is deleted and the email is archived."),
            {"type": "input", "block_id": "why", "label": {"type": "plain_text", "text": "Why?"}, "element": {"type": "static_select", "action_id": "v", "options": options}},
            {"type": "input", "block_id": "more", "optional": True, "label": {"type": "plain_text", "text": "Anything to add?"}, "element": {"type": "plain_text_input", "action_id": "v", "max_length": 300}},
        ],
    }  # fmt: skip
