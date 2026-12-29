"""Reads Gmail's message format, writes replies, and compares a draft with what was finally sent."""

import base64
import html
import re
from email.message import EmailMessage
from email.utils import parseaddr
from html.parser import HTMLParser

QUOTE = re.compile(
    r"^\s*(>|On .{5,200} wrote:\s*$|Le .{5,200} a écrit\s*:\s*$|-{2,}\s*(Original Message|Message d'origine)|_{10,}$)",
    re.I,
)


class _Text(HTMLParser):
    BLOCKS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "blockquote"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip += 1
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(source: str) -> str:
    p = _Text()
    p.feed(source)
    return html.unescape("".join(p.out))


def header(message: dict, name: str) -> str:
    return next((h["value"] for h in message["payload"].get("headers", []) if h["name"].lower() == name.lower()), "")


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _walk(part: dict):
    yield part
    for p in part.get("parts", []):
        yield from _walk(p)


def body_of(message: dict) -> str:
    """The new text of an email, without the conversation quoted below it."""
    texts = {"text/plain": "", "text/html": ""}
    for p in _walk(message["payload"]):
        if (
            p.get("mimeType") in texts
            and not p.get("filename")
            and p.get("body", {}).get("data")
            and not texts[p["mimeType"]]
        ):
            texts[p["mimeType"]] = _decode(p["body"]["data"])
    text = texts["text/plain"].strip() or html_to_text(texts["text/html"])
    lines = []
    for line in text.replace("\r", "").split("\n"):
        if QUOTE.match(line):
            break
        lines.append(line.strip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def attachments_of(message: dict) -> list[str]:
    """For example 'photo (pan.jpg)'. Logos inside the text are left out."""
    out = []
    for p in _walk(message["payload"]):
        name = p.get("filename") or ""
        inline = any(
            h["name"].lower() == "content-disposition" and h["value"].lower().startswith("inline")
            for h in p.get("headers", [])
        )
        if not name or (inline and p["mimeType"].startswith("image/")):
            continue
        kind = (
            "photo"
            if p["mimeType"].startswith("image/")
            else "invoice"
            if re.search(r"factur|invoice|receipt", name, re.I)
            else "PDF"
            if name.lower().endswith(".pdf")
            else "file"
        )
        out.append(f"{kind} ({name})")
    return out


def parse(message: dict) -> dict:
    name, sender = parseaddr(header(message, "From"))
    _, reply_to = parseaddr(header(message, "Reply-To"))
    robot = (
        header(message, "Auto-Submitted").lower() not in ("", "no")
        or header(message, "Precedence").lower() in ("bulk", "list", "junk")
        or bool(header(message, "List-Unsubscribe"))
    )
    robot = robot or bool(
        re.match(r"(no-?reply|ne-?pas-?repondre|mailer-daemon|postmaster|notifications?)@", sender, re.I)
    )
    return {"id": message["id"], "thread": message["threadId"], "sender": sender.lower(), "sender_name": name, "reply_to": (reply_to or sender).lower(), "subject": header(message, "Subject"), "body": body_of(message),
            "attachments": attachments_of(message), "robot": robot}  # fmt: skip


def raw(message: EmailMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def reply(message: dict, to: str, text: str, email_id: str) -> str:
    m, subject, mid = EmailMessage(), header(message, "Subject"), header(message, "Message-ID")
    m["To"], m["Subject"] = to, subject if re.match(r"re\s*:", subject, re.I) else f"Re: {subject}"
    if mid:
        m["In-Reply-To"], m["References"] = mid, f"{header(message, 'References')} {mid}".strip()
    m["X-Triage-Id"] = email_id
    m.set_content(text)
    return raw(m)


def notice(mailbox: str, subject: str, text: str) -> str:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["X-Triage-Notice"] = f"Inbox triage <{mailbox}>", mailbox, subject, "1"
    m.set_content(text)
    return raw(m)


def sentences(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text).strip()
    return [s.strip() for s in re.split(r"(?<=[.!?…])\s+", flat) if s.strip()]


def changed_sentences(before: str, after: str) -> int:
    """How many sentences a person changed, added or removed. A replaced sentence counts once."""
    a, b = sentences(before), sentences(after)
    gone, new = [s for s in a if s not in b], [s for s in b if s not in a]
    return max(len(gone), len(new))
