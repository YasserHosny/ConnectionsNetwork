"""The card-scan prompt: the voice prompt plus a card section, and the message with the images."""

from __future__ import annotations

import base64
from datetime import date
from typing import Literal

import pytest

from connections_api.modules.assistant.card_prompt import (
    CARD_SYSTEM_PROMPT,
    CardImage,
    build_card_message,
)
from connections_api.modules.assistant.prompt import SYSTEM_PROMPT

CARD_SECTION = CARD_SYSTEM_PROMPT.removeprefix(SYSTEM_PROMPT)


def rule_2(prompt: str) -> str:
    return prompt.split("2. Never invent.")[1].split("3. Names:")[0]


def test_the_card_prompt_is_the_voice_prompt_plus_a_card_section() -> None:
    assert CARD_SYSTEM_PROMPT.startswith(SYSTEM_PROMPT)
    assert CARD_SECTION.lstrip().startswith("# Reading a card")


def test_the_card_section_names_the_notes_block_and_the_identifiers_in_it() -> None:
    for text in ("From the card (", "National ID", "date of birth", "blood type", "adminNotes"):
        assert text in CARD_SECTION, text


def test_the_card_section_preselects_just_met_on_add_and_never_asks_it() -> None:
    assert "just_met" in CARD_SECTION
    assert "mode: add" in CARD_SECTION
    assert "never ask about strength" in CARD_SECTION.lower()


def test_the_card_section_update_rules() -> None:
    section = CARD_SECTION.lower()
    assert "mode: update" in section
    assert "never change strength" in section
    assert "never remove" in section
    assert "append" in section


def test_the_card_section_names_without_titles_and_phones_without_a_fax() -> None:
    assert "the name as printed in each script, without titles (rule 3)" in CARD_SECTION
    assert "every phone or mobile number (not a fax)" in CARD_SECTION


def test_the_card_section_leaves_unclear_text_out_and_says_so() -> None:
    assert "leave it out and say so" in CARD_SECTION


def test_rule_2_is_the_voice_prompts_rule_2() -> None:
    assert rule_2(CARD_SYSTEM_PROMPT) == rule_2(SYSTEM_PROMPT)
    # The card section never restates or amends it.
    assert "Never invent" not in CARD_SECTION


def test_the_card_section_holds_no_per_request_bytes() -> None:
    # It is the gateway's cached system: today's date and the mode go in the message instead.
    assert "2026-" not in CARD_SECTION


@pytest.mark.parametrize("mode", ["add", "update"])
def test_build_card_message_puts_the_images_first_then_the_mode_and_date(
    mode: Literal["add", "update"],
) -> None:
    front = CardImage(media_type="image/jpeg", data=b"\xff\xd8front")
    back = CardImage(media_type="image/png", data=b"\x89PNGback")

    message = build_card_message([front, back], mode, date(2026, 12, 7))

    assert message["role"] == "user"
    *images, text = message["content"]
    assert images == [
        {
            "type": "image",
            "media_type": "image/jpeg",
            "data": base64.b64encode(b"\xff\xd8front").decode("ascii"),
        },
        {
            "type": "image",
            "media_type": "image/png",
            "data": base64.b64encode(b"\x89PNGback").decode("ascii"),
        },
    ]
    assert text["type"] == "text"
    assert f"mode: {mode}" in text["text"]
    assert "2026-12-07" in text["text"]


def test_build_card_message_with_the_front_only() -> None:
    message = build_card_message(
        [CardImage(media_type="image/webp", data=b"RIFF")], "add", date(2026, 1, 2)
    )
    kinds = [block["type"] for block in message["content"]]
    assert kinds == ["image", "text"]
    assert "2026-01-02" in message["content"][-1]["text"]
