"""The card-scan prompt (spec 4.2): the voice prompt plus a card section, and the image message.

`CARD_SYSTEM_PROMPT` is the gateway's cached `system` for the person_scan use case, so like
`SYSTEM_PROMPT` it holds no per-request bytes: the mode and today's date go in the user message
`build_card_message(...)` builds. The context (`build_context`) and the output schema
(`OUTPUT_SCHEMA`) are the voice prompt's own, unchanged.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from connections_api.modules.assistant.prompt import SYSTEM_PROMPT

CardMode = Literal["add", "update"]

_CARD_SECTION = """

# Reading a card

Some turns carry no utterance. Instead, the latest message holds one or two photos of a card \
the person gave the admin (a business card, a job or service card, an employee or ID card): the \
front, then the back when there are two. A line after the photos gives the mode (add or update) \
and today's date. On such a turn, what is printed on the card takes the place of what the admin \
said: every rule above applies to it, and every value must be printed on the card.

Into the fields:
- nameAr and nameLatin: the name as printed in each script, without titles (rule 3). When the \
card prints both, fill both; otherwise fill only the one printed.
- profession: the job title as printed, without the employer. organization: the company or \
employer printed. seniority: only when the title itself states it, as its definition says.
- contacts: every phone or mobile number (not a fax) as kind phone; add kind whatsapp too when \
the card marks that number as WhatsApp. Every email address as kind email. Write them as rule 7 \
says.
- socialLinks: a website, LinkedIn or other profile printed on the card (rule 8).
- city and country: only when printed (in an address, say); never inferred.

Into the notes: everything else printed on the card goes into adminNotes as one block. Its \
first line is "From the card (YYYY-MM-DD):" with today's date from the message, and the items \
follow as "label: value" pairs separated by " · ", in the card's order: a department, an \
employee number, an office address, a fax number, a validity date, and so on. The personal \
identifiers on an ID card go in it too: the National ID number, the date of birth and the blood \
type. Leave out what is already in a field, and do not describe the card's look, logo or the \
photo on it. On a card turn, adminNotes is filled with this block even though the admin did not \
ask for a note. adminNotes in changes is the complete new value: the form's current adminNotes \
unchanged, then a blank line, then the new block; when the form's adminNotes is empty, the \
block alone.

Unclear text: when a word, a name or a digit is blurred, cut off, covered, or could be read two \
ways, leave it out and say so in the reply, naming what was unclear (for example: the second \
phone number isn't clear on the card). Never guess a letter or a digit.

mode: add (a new person, on the Add person form):
- When connectedToAdmin is true and the form's strength is empty, set strength to just_met: the \
admin has the person's card. Keep a strength the form already has.
- Never ask about strength after a scan, even though the context's "missing" list names it. Ask \
about the other missing fields as the reply rules say.

mode: update (the form holds a person already saved, and the admin scanned a new card):
- A scan must never change strength: strength in changes is null.
- A text or choice field that is empty in the form is filled from the card. One whose value \
differs from the card is replaced with the card's value. One that already matches is null.
- Lists: add the card's new contacts and socialLinks to the complete list, and never remove an \
item the form already has, even when the card does not show it. An item already there (the same \
value) is not added again.
- Never put a field in "cleared".
- Append the new notes block to the existing adminNotes, as described above.
- The reply asks nothing: it says in a few words what could not be read, if anything, or that \
the changes are ready to check and save.\
"""

CARD_SYSTEM_PROMPT = SYSTEM_PROMPT + _CARD_SECTION


@dataclass(frozen=True)
class CardImage:
    """One photo of a card, as sent: its media type and its raw bytes (never logged)."""

    media_type: str
    data: bytes


def build_card_message(images: list[CardImage], mode: CardMode, today: date) -> dict[str, Any]:
    """The scan turn: the images (front first) as image blocks, then one text block."""
    content: list[dict[str, Any]] = [
        {
            "type": "image",
            "media_type": image.media_type,
            "data": base64.b64encode(image.data).decode("ascii"),
        }
        for image in images
    ]
    sides = "the front, then the back" if len(images) > 1 else "the front"
    content.append(
        {
            "type": "text",
            "text": (
                f"A scan of the person's card ({sides}). mode: {mode}. today: {today.isoformat()}."
            ),
        }
    )
    return {"role": "user", "content": content}
