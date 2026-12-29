"""Sends the 30 test emails through the real AI and scores the result. Uses your Anthropic key and costs money (under two dollars).

    python -m scripts.evaluate

Nothing touches a mailbox: this script has no Gmail access at all. A second AI call judges each draft against the written
criteria in tests/emails.json. Read docs/evaluation.md yourself before you quote a number: a person has the last word.
"""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from triage import settings as settings_module
from triage.ai import Ai, NoAnswer, block, warnings
from triage.knowledge import Knowledge

ROOT = Path(__file__).resolve().parents[1]
VERDICT = {"type": "array", "items": block({"ok": {"type": "boolean"}, "why": {"type": "string"}})}
JUDGE = """You check draft replies of a customer service team. For each numbered criterion, decide whether the draft meets it, in the same order.
"Must not" criteria are met when the draft does not do the thing. Be strict: if it is unclear, it is not met.
sentences_to_change: how many sentences a careful colleague would have to change, add or remove before sending. 0 if it can go as it is."""


def one(ai: Ai, knowledge: Knowledge, e: dict) -> dict:
    name, _, address = e["from"].rpartition(" ")
    m = {
        "sender": address.strip("<>"),
        "sender_name": name,
        "subject": e["subject"],
        "body": e["body"],
        "attachments": [f"photo ({a})" for a in e["attachments"]],
    }
    want, out = e["expect"], {"id": e["id"], "expected": e["expect"]["category"], "draft": None}
    try:
        got = ai.sort(m)
    except NoAnswer as err:
        return out | {"category": f"none ({err})", "sorted": False, "held": True, "language": False}
    held = (
        got["angry"]
        or got["category"] == "complaint"
        or any(w in f"{m['subject']} {m['body']}".lower() for w in ai.s.config["always_hold"])
        and got["category"] != "spam"
    )
    category = "complaint" if held else got["category"]
    out |= {
        "category": category,
        "sorted": category == want["category"],
        "held": held,
        "language": got["language"] == want["language"],
        "summary": got["summary"],
    }
    if not want["draft"] or held:
        return out
    sections = knowledge.search(m["subject"], m["body"])
    try:
        r = ai.draft(m, sections, "", [])
        criteria = [f"Must: {x}" for x in want["must"]] + [f"Must not: {x}" for x in want["must_not"]]
        criteria += [
            f"Must: Written in {'French' if want['language'] == 'fr' else 'English'}",
            "Must not: State a fact that is not in the documents or the email",
        ]
        documents = "\n\n".join(f"## {s['id']}\n{s['text']}" for s in sections)
        numbered = "\n".join(f"{i}. {c}" for i, c in enumerate(criteria, 1))
        content = f"<documents>\n{documents}\n</documents>\n<email>\n{e['subject']}\n{e['body']}\n</email>\n<draft>\n{r['reply']}\n</draft>\n\nCriteria:\n{numbered}"
        verdict = ai.ask(
            ai.names["draft"],
            JUDGE,
            content,
            block({"verdicts": VERDICT, "sentences_to_change": {"type": "integer"}}),
            "medium",
        )
    except NoAnswer as err:
        return out | {"draft": "", "usable": False, "checks": [["Draft written", False, str(err)]]}
    checks = [[c, v["ok"], v["why"]] for c, v in zip(criteria, verdict["verdicts"], strict=False)]
    complete = len(checks) == len(criteria)
    return out | {
        "draft": r["reply"],
        "gaps": r["gaps"],
        "warnings": warnings(r, sections, m, ""),
        "checks": checks,
        "change": verdict["sentences_to_change"],
        "usable": complete and all(c[1] for c in checks) and verdict["sentences_to_change"] <= 1,
    }


def evaluate(settings, emails: list[dict], knowledge: Knowledge | None = None) -> dict:
    ai = Ai(settings)
    knowledge = knowledge or Knowledge(settings.knowledge, settings.get("FASTEMBED_CACHE"), settings.get("SEARCH_MODEL_FOLDER"))
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda e: one(ai, knowledge, e), emails))
    drafts = [r for r in results if r["draft"] is not None]
    right, usable = sum(r["sorted"] for r in results), sum(r["usable"] for r in drafts)
    angry = [r for r in results if r["expected"] == "complaint"]
    summary = f"{right} of {len(results)} sorted correctly ({100 * right / len(results):.0f}%). {usable} of {len(drafts)} drafts usable with at most one sentence changed ({100 * usable / max(1, len(drafts)):.0f}%). {sum(r['held'] for r in angry)} of {len(angry)} complaints held for a person. Measured on {date.today()}."
    return {"summary": summary, "models": settings.config["models"], "results": results}


def report(run: dict) -> str:
    out = [
        "# Evaluation on the 30 test emails",
        "",
        run["summary"],
        "",
        f"Sorting: {run['models']['sort']}. Drafts and first judgement: {run['models']['draft']}.",
        "",
    ]
    wrong = Counter((r["expected"], r["category"]) for r in run["results"] if not r["sorted"])
    out += [
        "## Sorted wrongly",
        "",
        *([f"- {a} was sorted as {b}: {n}" for (a, b), n in wrong.items()] or ["None."]),
        "",
        "## Drafts, to be checked by a person",
        "",
    ]
    for r in run["results"]:
        if r["draft"] is None:
            continue
        quoted = "\n".join(f"> {line}" for line in r["draft"].splitlines())
        out += [
            f"### {r['id']}: {'usable' if r['usable'] else 'not usable'}",
            "",
            quoted,
            "",
            *[f"- [{'x' if ok else ' '}] {c}{'' if ok else f' ({why})'}" for c, ok, why in r["checks"]],
            "",
        ]
    return "\n".join(out)


def main() -> None:
    settings = settings_module.load()
    if not settings.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY first")
    run = evaluate(settings, json.loads((ROOT / "tests" / "emails.json").read_text()))
    (ROOT / "tests" / "results").mkdir(exist_ok=True)
    (ROOT / "tests" / "results" / "evaluation.json").write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n")
    (ROOT / "docs" / "evaluation.md").write_text(report(run))
    print(run["summary"])


if __name__ == "__main__":
    main()
