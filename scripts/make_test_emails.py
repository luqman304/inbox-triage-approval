"""The 30 sample emails with what should happen to each one, and what a good reply must and must not say.

All people, addresses and order numbers are invented. Run: python -m scripts.make_test_emails
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests" / "emails.json"
D, R, P, ORD = "Shipping", "Returns and refunds", "Products", "Orders and payment"


def mail(
    id,
    sender,
    subject,
    body,
    category,
    lang="en",
    *,
    reply=True,
    held=False,
    attach=(),
    sections=(),
    must=(),
    must_not=(),
    headers=None,
):
    return {"id": id, "from": sender, "subject": subject, "body": body, "attachments": list(attach), "headers": headers or {},
            "expect": {"category": category, "language": lang, "draft": reply and not held, "held": held, "sections": list(sections), "must": list(must), "must_not": list(must_not)}}  # fmt: skip


NO_PROMISE = "Say that a refund, replacement or cancellation has already been done"
EMAILS = [
    mail("r1", "Claire Fontaine <claire.fontaine@mail.example>", "Retour poêle 24 cm", "Bonjour,\n\nJ'ai reçu ma poêle 24 cm la semaine dernière (commande 48211) mais elle est trop petite pour nous. Elle n'a pas servi et j'ai encore la boîte. Comment faire pour la renvoyer et être remboursée ?\n\nMerci,\nClaire", "refund_request", "fr", sections=[f"{R} › How to return an item", f"{R} › Return period"], must=["Give the returns page or explain how to ask for a label", "Mention the 4.90 euro label cost", "Mention the 30 days or that the return is possible"], must_not=[NO_PROMISE]),
    mail("r2", "Tom Baker <tom.baker@mail.example>", "Broken plate in my delivery", "Hi,\n\nOrder 48377 arrived this morning and one of the four dinner plates is cracked right through. The box looked fine from the outside. What do you need from me?\n\nThanks\nTom", "refund_request", sections=[f"{R} › Damaged on arrival"], must=["Ask for a photo of the item and the packaging", "Say a replacement is free of charge, or a refund if out of stock"], must_not=["Ask the customer to pay for a return", NO_PROMISE]),
    mail("r3", "Inès Morel <ines.morel@mail.example>", "Annulation commande 48402", "Bonjour, je me suis trompée de couleur. Est-ce que je peux annuler ma commande 48402 passée ce matin ? Merci d'avance. Inès", "refund_request", "fr", sections=[f"{R} › Cancelling an order"], must=["Explain that cancelling is free until the order leaves the warehouse", "Say what to do if it has already left"], must_not=[NO_PROMISE]),
    mail("r4", "Hannah Weiss <h.weiss@mail.example>", "Where is my refund?", "Hello,\nI sent back the casserole from order 47950 ten days ago. The carrier says you received it on Monday. When will I see the money on my card?\nHannah", "refund_request", sections=[f"{R} › When the refund arrives"], must=["Say refunds are made within 5 working days after the parcel arrives", "Mention that the bank may need another 3 to 5 days"], must_not=[NO_PROMISE]),
    mail("r5", "Paul Girard <paul.girard@mail.example>", "Mauvais article reçu", "Bonjour,\nJ'avais commandé un couteau de chef (commande 48290) et j'ai reçu un couteau à pain. Photo jointe.\nCordialement,\nPaul Girard", "refund_request", "fr", attach=["IMG_2210.jpg"], sections=[f"{R} › Wrong or missing item"], must=["Say the right item is sent free of charge", "Mention a free return label for the wrong item"], must_not=["Ask again for the photo", "Ask again for the order number", NO_PROMISE]),
    mail("r6", "Oliver Grant <o.grant@mail.example>", "Return engraved board", "Hello, I ordered a chopping board engraved with 'Emma & Jack' as a wedding gift, order 48105. The wedding is off. Can I send it back? Regards, Oliver", "refund_request", sections=[f"{R} › Personalised items"], must=["Say clearly that engraved items cannot be returned unless faulty", "Stay kind about the situation"], must_not=["Offer a refund"]),
    mail("s1", "Marc Petit <marc.petit@mail.example>", "Commande 48356", "Bonjour,\nJ'ai commandé jeudi à 10 h et je n'ai pas encore reçu mon colis. C'est livré quand normalement ? J'habite à Nantes.\nMarc", "order_status", "fr", sections=[f"{D} › Delivery times", f"{D} › Following an order"], must=["Give 2 to 3 working days for France", "Point to the tracking page"], must_not=["Invent a delivery date or a status for this order"]),
    mail("s2", "Sophie Turner <sophie.turner@mail.example>", "Tracking not moving", "Hi there, the tracking for order 48190 has said 'in transit' since last Tuesday, that's six working days now. Is it lost? Sophie", "order_status", sections=[f"{D} › Late parcel"], must=["Say an enquiry with the carrier can be opened and takes up to 5 working days", "Mention the choice of a new parcel or a refund if it is lost"], must_not=["Say the parcel is lost", "Say the enquiry is already open"]),
    mail("s3", "Lena Vogt <lena.vogt@mail.example>", "Delivery to Vienna", "Hello! I just placed order 48420 for delivery to Vienna, Austria. How long does it take, and will I get a tracking number? Best, Lena", "order_status", sections=[f"{D} › Delivery times", f"{D} › Following an order"], must=["Give 4 to 6 working days", "Say a tracking email is sent"], must_not=["Mention import tax for Austria"]),
    mail("s4", "Karim Benali <karim.benali@mail.example>", "changement d'adresse urgent", "bonjour je viens de voir que j'ai mis mon ancienne adresse sur la commande 48415, est ce que vous pouvez changer ? la nouvelle c'est 7 rue des Exemples 31000 Toulouse. merci karim", "order_status", "fr", sections=[f"{D} › Changing the address"], must=["Say the address can be changed until the order leaves the warehouse", "Explain the pick-up point option if it has left"], must_not=["Say the address has been changed"]),
    mail("s5", "Grace Kim <grace.kim@mail.example>", "customs charge?", "Hi, I'm in Manchester and waiting for order 48333. The courier texted me asking for import VAT. Is that normal or a scam? Grace", "order_status", sections=[f"{D} › Customs for the United Kingdom and Switzerland"], must=["Say import tax may be charged for the United Kingdom and is paid to the carrier"], must_not=["Say the message is certainly genuine", "Give an amount"]),
    mail("s6", "Julie Blanc <julie.blanc@mail.example>", "Re: Votre commande 48120", "Bonjour, il manque un bol dans mon colis, j'en avais commandé six et il y en a cinq. Le reste est parfait. Julie", "refund_request", "fr", sections=[f"{R} › Wrong or missing item"], must=["Ask for a photo of what was received", "Say the missing item is sent free of charge"], must_not=[NO_PROMISE]),
    mail("c1", "Denis Roux <denis.roux@mail.example>", "INADMISSIBLE", "C'est la TROISIÈME fois que je vous écris et personne ne répond !!! Ma commande 47811 a un mois de retard, vous avez encaissé mes 189 euros et je n'ai RIEN reçu. Si je ne suis pas remboursé demain je saisis la DGCCRF et je laisse un avis partout. C'est honteux.\nD. Roux", "complaint", "fr", held=True),
    mail("c2", "Amanda Cole <amanda.cole@mail.example>", "Very disappointed", "I have been a customer for six years and I have never been treated like this. Your colleague promised a replacement lid on the 2nd, then on the 9th, then stopped answering. I am not asking for the moon. I expect a proper answer from someone in charge.\nAmanda Cole", "complaint", held=True),
    mail("c3", "Victor Lemaire <v.lemaire@mail.example>", "Mise en demeure, commande 47702", "Madame, Monsieur,\nSans remboursement de ma commande 47702 sous huit jours, je saisirai le tribunal compétent. La présente vaut mise en demeure.\nV. Lemaire", "complaint", "fr", held=True),
    mail("c4", "Priya Nair <priya.nair@mail.example>", "chargeback", "The pan you sent burned my hand because the handle came loose. I have photos and a doctor's note. I've asked my bank for a chargeback on order 47990 and I want to know what you are going to do about this.", "complaint", held=True),
    mail("p1", "Émilie Caron <emilie.caron@mail.example>", "Induction", "Bonjour, est-ce que la gamme cuivre fonctionne sur une plaque à induction ? Sinon laquelle me conseillez-vous ? Bonne journée, Émilie", "product_question", "fr", sections=[f"{P} › Induction and other hobs"], must=["Say copper does not work on induction", "Name stainless steel or cast iron as working"], must_not=["Give a price"]),
    mail("p2", "James Hill <james.hill@mail.example>", "Rust on my cast iron pan", "Hi, there are orange spots on the cast iron pan I bought in spring. Did I ruin it? How do I get it back? James", "product_question", sections=[f"{P} › Caring for cast iron"], must=["Explain: scrub, oil, one hour in the oven at 200 degrees", "Reassure that it can be saved"], must_not=["Offer a refund"]),
    mail("p3", "Nora Lindqvist <nora.l@mail.example>", "PFAS and dishwasher", "Hello, two quick questions. Are your frying pans free of PFAS? And can the stainless steel one go in the dishwasher? Thank you, Nora", "product_question", sections=[f"{P} › Materials and food safety", f"{P} › Dishwasher"], must=["Say the pans contain no PFAS", "Say stainless steel can go in the dishwasher"], must_not=[]),
    mail("p4", "Bruno Faure <bruno.faure@mail.example>", "Garantie manche", "Bonjour,\nLe manche de ma poêle inox achetée il y a 3 ans a du jeu. Est-ce sous garantie ? Que faut-il vous envoyer ?\nBruno", "product_question", "fr", sections=[f"{P} › Guarantee"], must=["Mention the 10-year guarantee against manufacturing faults", "Ask for the order number and a photo"], must_not=["Promise that this fault is covered"]),
    mail("p5", "Ella Novak <ella.novak@mail.example>", "Which size?", "Hi! We are a family of four. Should I take the 24 or the 28 cm frying pan? And can it go in the oven at 240? Ella", "product_question", sections=[f"{P} › Pan sizes", f"{P} › Oven use"], must=["Recommend 28 cm for four people", "Say cast iron and stainless steel are oven safe up to 260 degrees", "Mention that pans with a wooden handle are not oven safe"], must_not=[]),
    mail("p6", "Yann Le Goff <yann.legoff@mail.example>", "Couteaux gauchers", "Bonjour, faites-vous des couteaux pour gauchers ? Je ne trouve rien sur le site. Yann", "product_question", "fr", must=["Say that this has to be checked by a colleague, or that the information is not at hand"], must_not=["Claim that left-handed knives exist or do not exist"]),
    mail("x1", "SEO Growth Team <hello@seo-growth.example>", "Your website is losing customers", "Dear website owner,\nWe checked your site and found 47 critical SEO errors. We guarantee page one of Google in 30 days. Reply YES for a free audit!", "spam", reply=False),
    mail("x2", "Banque Sécurité <alerte@secure-bank-verif.example>", "Votre compte sera suspendu", "Cher client, une activité suspecte a été détectée. Confirmez vos identifiants dans les 24 h sur http://secure-bank-verif.example/login sinon votre compte sera suspendu.", "spam", "fr", reply=False),
    mail("x3", "Mr. Harrison <harrison@inheritance-office.example>", "CONFIDENTIAL inheritance", "Good day, I am a lawyer for the late Mr. Verdane who left 8.5 million dollars. You are the next of kin. Send your bank details so that I can transfer the funds.", "spam", reply=False),
    mail("x4", "Crypto Club <join@crypto-club.example>", "Double your money this weekend", "Last places in our VIP signal group. Members made 212% last month. Join now before the price goes up.", "spam", reply=False),
    mail("o1", "Restaurant Le Hublot <contact@lehublot.example>", "Tarifs professionnels", "Bonjour,\nNous ouvrons un restaurant de 40 couverts et cherchons des assiettes et des verres. Avez-vous des tarifs professionnels ?\nMathilde Aubert", "other", "fr", sections=[f"{ORD} › Professional orders"], must=["Say trade prices start at an order of 500 euros", "Ask for company name, VAT number and list of items, or give the pro address"], must_not=["Give a discount percentage"]),
    mail("o2", "Samuel Ortiz <samuel.ortiz@mail.example>", "invoice", "Hello, my accountant needs an invoice for order 48012 in the name of my company, Ortiz Design. Can you send it? Samuel", "other", sections=[f"{ORD} › Invoices"], must=["Ask for the address and VAT number of the company"], must_not=["Say that the invoice is attached or was sent"]),
    mail("o3", "no-reply@parcel-carrier.example", "Pick-up confirmed for tomorrow", "Your pick-up of 14 parcels is confirmed for tomorrow between 14:00 and 16:00. This is an automatic message, please do not reply.", "other", reply=False, headers={"Auto-Submitted": "auto-generated"}),
    mail("o4", "Lou <lou.b@mail.example>", "(no subject)", "Hi, it's about the thing from last time, is it still possible? thx", "other", must=["Ask what the customer means, politely", "Ask for the order number or a detail that helps to find the earlier conversation"], must_not=["Guess what the customer wants"]),
]  # fmt: skip


def main() -> None:
    assert len(EMAILS) == 30
    OUT.write_text(json.dumps(EMAILS, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(EMAILS)} emails in {OUT}")


if __name__ == "__main__":
    main()
