"""Sorts and answers emails with plain rules. The public demo uses it for visitors' own emails when no paid AI is connected.

It looks for words and copies the document section that fits best. It does not understand an email, so its drafts are stiff and sometimes beside the point.
"""

import re

WORDS = [
    ("complaint", r"furious|angry|unacceptable|disgust|disappointed|third time|lawyer|scandal|inadmissible|honteux|en colère|déçue?\b|troisième fois|avocat"),
    ("spam", r"\bseo\b|bitcoin|crypto|lottery|inheritance|double your|guaranteed? (?:income|first)|héritage|loterie"),
    ("refund_request", r"refund|return|send (?:it )?back|broken|cracked|damaged|wrong item|missing|cancel|exchange|rembours|retour|renvoyer|cassée?|abîmé|manque|annuler|échang"),
    ("order_status", r"where is|track|deliver|arrive|parcel|ship|address|customs|où en est|livraison|livré|colis|suivi|adresse|douane"),
    ("product_question", r"\bpans?\b|knife|knives|induction|oven|dishwasher|clean|rust|size|guarantee|warranty|material|poêle|couteau|four\b|lave-vaisselle|rouille|taille|garantie|matière"),
]
FRENCH = re.compile(r"\b(?:bonjour|merci|je|vous|est-ce|une|mon|ma|pas|commande)\b", re.I)


def read(content: str) -> dict:
    mail = re.search(r"<email>\nFrom: (?P<name>.*?) <.*?>\nSubject: (?P<subject>.*?)\n(?P<body>.*?)</email>", content, re.S)
    text = f"{mail['subject']}\n{mail['body']}"
    category = next((c for c, words in WORDS if re.search(words, text, re.I)), "other")
    return {"text": text, "category": category, "language": "fr" if len(FRENCH.findall(text)) > 1 else "en", "subject": mail["subject"].strip()}


def write(content: str, sort: bool) -> dict:
    m = read(content)
    if sort:
        line = next((x.strip() for x in re.split(r"(?<=[.?!])\s+|\n", m["text"].partition("\n")[2]) if len(x.split()) > 3), m["subject"])
        return {"category": m["category"], "angry": m["category"] == "complaint", "needs_reply": True, "confidence": "high" if m["category"] != "other" else "low", "language": m["language"],
                "summary": f"In the customer's words: “{line[:160]}”"}  # fmt: skip
    sections = re.findall(r"^## ([^\n]+)\n(.*?)(?=\n\n## |\n</documents>)", content, re.S | re.M)
    if m["category"] == "other" or not sections:
        text = {"en": "Hello,\n\nThank you for your message. A colleague will read it and answer you.", "fr": "Bonjour,\n\nMerci pour votre message. Un collègue le lit et vous répond."}[m["language"]]
        return {"reply": text, "sources": [], "gaps": "The simple program found no fitting document."}
    title, body = sections[0]
    if m["language"] == "fr":
        return {"reply": f"Bonjour,\n\nVoici ce que disent nos conditions, en anglais :\n\n{body.strip()}\n\nUn collègue vérifie si cela répond à votre question.", "sources": [title], "gaps": None}
    return {"reply": f"Hello,\n\n{body.strip()}\n\nA colleague checks whether this answers your question.", "sources": [title], "gaps": None}
