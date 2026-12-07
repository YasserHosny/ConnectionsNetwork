"""The trial cases (spec 9, "Trial cases") and their loader."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

import pytest
from connections_api.modules.assistant.fields import ContactItem, FormState, SocialLinkItem
from connections_api.modules.assistant.text import normalize
from connections_api.modules.people.schemas import (
    AvailableFor,
    Seniority,
    SkillCategory,
    Strength,
)

from scripts.voice_add_trial.cases import (
    CasesError,
    SkillExpect,
    TrialCases,
    by_id,
    end_state,
    load_cases,
    start_state,
)

Writer = Callable[[list[dict[str, object]]], Path]
FIELDS = [name for name in FormState.model_fields if name != "connectedToAdmin"]


def case(
    id_: object, expect: dict[str, object] | None = None, **extra: object
) -> dict[str, object]:
    """A valid one-turn case; `expect` overrides single fields."""
    full = {name: "empty" for name in FIELDS} | {"nameAr": ["كريم"]} | (expect or {})
    return {"id": id_, "say": "ضيف كريم.", "expect": full} | extra


# --- the committed file -------------------------------------------------------------------------


def test_committed_cases_load_and_match_the_spec_count(committed: TrialCases) -> None:
    # The spec's 17, then 18-20: spoken emails as the browser hears them (2026-12-06), then 21:
    # a card only, the Just met strength; 22-23: a secondhand contact the person would not know the
    # admin of (Just met), and a single meeting with a card (weak or Just met) (2026-12-07).
    assert len(committed.cases) == 23
    assert [x.say for x in committed.cases][0].startswith("ضيف أحمد سمير")
    assert [x.id for x in committed.cases] == [str(n) for n in range(1, 24)]


def test_spoken_email_cases_quote_only_a_guessed_spelling(committed: TrialCases) -> None:
    by_id = {c.id: c for c in committed.cases}
    assert by_id["18"].reply_quotes == ["noha.ali@gmail.com"]  # نهى: transliterated, so confirm
    assert by_id["19"].reply_quotes == ["ahmed_samir@hotmail.com"]
    assert by_id["20"].reply_quotes == []  # all Latin: nothing was guessed
    assert by_id["13"].reply_quotes == []


def test_case_21_a_card_only_is_just_met_and_asks_nothing(committed: TrialCases) -> None:
    case21 = {c.id: c for c in committed.cases}["21"]
    assert case21.say == "ضيف حسن، ادّاني الكارت بتاعه بس ومش متأكد إنه فاكرني."
    assert case21.expect["nameAr"].values == ("حسن",)
    assert case21.expect["strength"].values == ("just_met",)
    assert not case21.expect["strength"].or_ask  # it is said outright, not left to a question
    assert case21.reply_asks == []


def test_case_22_a_secondhand_contact_who_will_not_know_the_admin_is_just_met(
    committed: TrialCases,
) -> None:
    case22 = {c.id: c for c in committed.cases}["22"]
    assert case22.say == "زميلي إداني رقم سارة، وهي مش هتعرفني."
    assert case22.expect["nameAr"].values == ("سارة",)
    assert case22.expect["strength"].values == ("just_met",)
    assert not case22.expect["strength"].or_ask
    assert case22.expect["contacts"].kind == "empty"  # no number was said
    assert case22.reply_asks == []
    assert case22.reply_not_asks == ["strength"]  # she would not know the admin was said


def test_case_23_one_meeting_with_a_card_is_weak_or_just_met(committed: TrialCases) -> None:
    case23 = {c.id: c for c in committed.cases}["23"]
    assert case23.say == "قابلته مرة واحدة في مؤتمر وادّاني الكارت، اسمه طارق."
    assert case23.expect["nameAr"].values == ("طارق",)
    assert case23.expect["strength"].values == ("weak", "just_met")
    assert not case23.expect["strength"].or_ask
    assert case23.expect["connectionNote"].kind == "any"
    assert case23.reply_asks == []
    assert case23.reply_not_asks == ["strength"]  # a meeting was said: never ask it again


def test_the_vocabulary_is_the_spec_list_with_no_aliases(committed: TrialCases) -> None:
    got = [(s.label, s.category, s.aliases) for s in committed.vocabulary.skills]
    assert got == [
        ("Backend", SkillCategory.technical, []),
        ("Digital Marketing", SkillCategory.business, []),
        ("Social Media Marketing", SkillCategory.business, []),
        ("Figma", SkillCategory.technical, []),
        ("Python", SkillCategory.technical, []),
    ]
    assert committed.vocabulary.industries == []


def test_follow_up_turns_start_from_the_earlier_expected_state(committed: TrialCases) -> None:
    two = by_id(committed, "2")
    form, declined, history = start_state(committed, two)
    assert form.organization == "فودافون"
    assert form.nameAr == "أحمد سمير" and form.strength == Strength.strong
    assert declined == []
    assert len(history) == 1
    assert history[0].utterance.startswith("ضيف أحمد")
    assert history[0].reply == two.history_reply != ""


def test_case_17_starts_with_backend_and_python(committed: TrialCases) -> None:
    form, _, _ = start_state(committed, by_id(committed, "17"))
    assert [(s.label, s.level) for s in form.skills] == [("Backend", None), ("Python", None)]


def test_case_4_starts_from_case_3_and_must_decline_profession(committed: TrialCases) -> None:
    four = by_id(committed, "4")
    form, declined, history = start_state(committed, four)
    assert form.nameAr == "كريم" and form.strength is None and declined == []
    assert history[0].utterance == by_id(committed, "3").say
    assert four.declined == ["profession"]
    assert four.reply_not_asks == ["profession"]


def test_a_first_turn_starts_from_an_empty_form(committed: TrialCases) -> None:
    form, declined, history = start_state(committed, by_id(committed, "1"))
    assert form == FormState() and declined == [] and history == []


def test_case_14_takes_strong_or_an_ask_and_checks_the_note(committed: TrialCases) -> None:
    fourteen = by_id(committed, "14")
    strength = fourteen.expect["strength"]
    assert strength.kind == "values" and strength.values == (Strength.strong,)
    assert strength.or_ask
    assert "strength" not in fourteen.reply_asks
    note = fourteen.expect["connectionNote"]
    assert note.kind == "contains" and "الجامعة" in note.values


def test_every_field_has_an_expectation_unless_carried_in(committed: TrialCases) -> None:
    for c in committed.cases:
        start, _, _ = start_state(committed, c)
        defaults = FormState()
        for name in FIELDS:
            if name not in c.expect:
                carried = getattr(start, name) != getattr(defaults, name)
                assert carried, f"case {c.id}: {name} has no expectation and starts empty"


def test_every_expected_end_state_is_a_valid_form(committed: TrialCases) -> None:
    for c in committed.cases:
        assert isinstance(end_state(committed, c), FormState)


def test_enum_and_category_expectations_are_valid_values(committed: TrialCases) -> None:
    enums: dict[str, type[StrEnum]] = {
        "strength": Strength,
        "seniority": Seniority,
        "availableFor": AvailableFor,
    }
    for c in committed.cases:
        for name, enum in enums.items():
            expect = c.expect.get(name)
            if expect is not None and expect.kind == "values":
                assert all(isinstance(v, enum) for v in expect.values), (c.id, name)
        skills = c.expect.get("skills")
        if skills is not None and skills.kind == "values":
            for s in skills.values:
                assert isinstance(s, SkillExpect)
                if s.category != "any":
                    assert all(isinstance(cat, SkillCategory) for cat in s.category), c.id
        for name, item in (("contacts", ContactItem), ("socialLinks", SocialLinkItem)):
            if c.expect.get(name) is not None and c.expect[name].kind == "values":
                assert all(isinstance(v, item) for v in c.expect[name].values), (c.id, name)


def test_existing_skills_are_in_the_vocabulary_and_new_ones_are_not(
    committed: TrialCases,
) -> None:
    known = {normalize(s.label) for s in committed.vocabulary.skills}
    for c in committed.cases:
        skills = c.expect.get("skills")
        if skills is None or skills.kind != "values":
            continue
        for s in skills.values:
            in_vocab = [normalize(label) in known for label in s.label]
            if s.existing:
                assert all(in_vocab), (c.id, s.label)
            else:
                assert not any(in_vocab), (c.id, s.label)


def test_every_case_is_connected_to_the_admin(committed: TrialCases) -> None:
    assert all(c.connected_to_admin for c in committed.cases)


# --- validation -----------------------------------------------------------------------------------


def test_bad_start_from_and_bad_enum_are_rejected(write_cases: Writer) -> None:
    with pytest.raises(CasesError, match="start_from"):
        load_cases(write_cases([case("1", start_from="9", history_reply="تمام")]))
    with pytest.raises(CasesError, match="start_from"):  # a later case is not an earlier one
        load_cases(write_cases([case("1", start_from="2", history_reply="تمام"), case("2")]))
    with pytest.raises(CasesError, match="strength"):
        load_cases(write_cases([case("1", {"strength": ["best"]})]))
    skill = {"label": ["x"], "category": ["magic"], "level": None, "existing": False}
    with pytest.raises(CasesError, match="skills"):
        load_cases(write_cases([case("1", {"skills": [skill]})]))


def test_duplicate_ids_are_rejected(write_cases: Writer) -> None:
    with pytest.raises(CasesError, match="duplicate"):
        load_cases(write_cases([case("1"), case("1")]))


@pytest.mark.parametrize("key", ["nickname", "connectedToAdmin"])
def test_an_expect_key_must_be_a_form_field(write_cases: Writer, key: str) -> None:
    with pytest.raises(CasesError, match=key):
        load_cases(write_cases([case("1", {key: "empty"})]))


def test_contains_is_for_text_fields_only(write_cases: Writer) -> None:
    ok = case("1", {"connectionNote": {"contains": ["الجامعة"]}})
    assert load_cases(write_cases([ok])).cases[0].expect["connectionNote"].values == ("الجامعة",)
    with pytest.raises(CasesError, match="strength"):
        load_cases(write_cases([case("1", {"strength": {"contains": ["strong"]}})]))


def test_or_ask_is_for_values_on_fields_with_a_tier_name(write_cases: Writer) -> None:
    ok = case("1", {"strength": {"values": ["strong"], "or_ask": True}})
    strength = load_cases(write_cases([ok])).cases[0].expect["strength"]
    assert strength.kind == "values" and strength.values == (Strength.strong,) and strength.or_ask
    plain = load_cases(write_cases([case("1", {"strength": {"values": ["strong"]}})]))
    assert not plain.cases[0].expect["strength"].or_ask
    assert not load_cases(write_cases([case("1")])).cases[0].expect["nameAr"].or_ask
    with pytest.raises(CasesError, match="city"):
        load_cases(write_cases([case("1", {"city": {"values": ["شبرا"], "or_ask": True}})]))
    with pytest.raises(CasesError, match="strength"):  # or_ask goes with values only
        load_cases(write_cases([case("1", {"strength": {"contains": ["s"], "or_ask": True}})]))
    with pytest.raises(CasesError, match="strength"):
        load_cases(write_cases([case("1", {"strength": {"values": ["strong"], "or_ask": 1}})]))


def test_declined_and_reply_names_are_checked(write_cases: Writer) -> None:
    with pytest.raises(CasesError, match="declined"):
        load_cases(write_cases([case("1", declined=["strength"])]))
    with pytest.raises(CasesError, match="reply_asks"):
        load_cases(write_cases([case("1", reply_asks=["email"])]))
    with pytest.raises(CasesError, match="reply_not_asks"):
        load_cases(write_cases([case("1", reply_not_asks=["phonee"])]))


def test_reply_quotes_must_be_non_blank(write_cases: Writer) -> None:
    with pytest.raises(CasesError, match="reply_quotes"):
        load_cases(write_cases([case("1", reply_quotes=["  "])]))
    loaded = load_cases(write_cases([case("1", reply_quotes=["a@b.com"])]))
    assert loaded.cases[0].reply_quotes == ["a@b.com"]


def test_history_reply_goes_with_start_from(write_cases: Writer) -> None:
    with pytest.raises(CasesError, match="history_reply"):
        load_cases(write_cases([case("1"), case("2", start_from="1")]))
    with pytest.raises(CasesError, match="history_reply"):
        load_cases(write_cases([case("1", history_reply="تمام")]))


def test_ids_must_be_strings(write_cases: Writer) -> None:
    with pytest.raises(CasesError):
        load_cases(write_cases([case(1)]))


def test_a_circular_start_from_chain_is_a_clear_error(write_cases: Writer) -> None:
    loaded = load_cases(write_cases([case("1"), case("2", start_from="1", history_reply="تمام")]))
    one, two = loaded.cases
    looped = TrialCases(
        vocabulary=loaded.vocabulary,
        cases=[dataclasses.replace(one, start_from="2", history_reply="تمام"), two],
    )
    with pytest.raises(CasesError, match="circular"):
        start_state(looped, looped.cases[1])


def test_start_state_uses_the_first_alternative(write_cases: Writer) -> None:
    expect = {
        "nameAr": ["أحمد سمير", "احمد"],
        "industries": [["ملابس", "الملابس"], "نسيج"],
        "skills": [
            {"label": ["Backend"], "category": "any", "level": "any", "existing": True},
            {"label": ["سباكة"], "category": "any", "level": "good", "existing": False},
        ],
        "contacts": [{"kind": "phone", "value": "01012345678"}],
        "socialLinks": [{"kind": "linkedin", "url": "linkedin.com/in/x"}],
    }
    loaded = load_cases(
        write_cases([case("1", expect), case("2", start_from="1", history_reply="تمام")])
    )
    form, _, _ = start_state(loaded, loaded.cases[1])
    assert form.nameAr == "أحمد سمير"
    assert form.industries == ["ملابس", "نسيج"]
    assert [(s.label, s.category, s.level) for s in form.skills] == [
        ("Backend", SkillCategory.technical, None),  # "any": the vocabulary's category
        ("سباكة", SkillCategory.other, "good"),  # "any" on a new skill: other
    ]
    assert form.contacts[0].value == "01012345678"
    assert form.socialLinks[0].url == "https://linkedin.com/in/x"


def test_json_entry_point_prints_id_and_say_for_every_case(committed: TrialCases) -> None:
    import json
    import subprocess
    import sys

    root = Path(__file__).parents[3]
    out = subprocess.run(
        [sys.executable, "-m", "scripts.voice_add_trial.cases", "--json"],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    listed = json.loads(out.decode("utf-8"))
    assert listed == [{"id": c.id, "say": c.say} for c in committed.cases]
    # Arabic stays Arabic, not \uXXXX escapes.
    assert "\\u" not in out.decode("utf-8")


# --- card cases: a case with photos of a card instead of a sentence -------------------------------


def jpeg(width: int = 1600, height: int = 1000) -> bytes:
    """Just enough of a JPEG: the start of image and a frame header holding the size."""
    frame = b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + bytes(9)
    return b"\xff\xd8\xff\xc0" + (len(frame) + 2).to_bytes(2, "big") + frame + b"\xff\xd9"


def card_case(id_: str = "c1", **extra: object) -> dict[str, object]:
    """A valid card case: no `say`, two photos."""
    base = case(id_, {"nameLatin": ["Karim Samir"]}, images=["front.jpg", "back.jpg"])
    del base["say"]
    return base | extra


@pytest.fixture
def photos(tmp_path: Path) -> Path:
    for name in ("front.jpg", "back.jpg"):
        (tmp_path / name).write_bytes(jpeg())
    return tmp_path


def test_a_card_case_has_its_photos_next_to_the_file_and_adds_by_default(
    write_cases: Writer, photos: Path
) -> None:
    (loaded,) = load_cases(write_cases([card_case()])).cases
    assert loaded.images == [photos / "front.jpg", photos / "back.jpg"]
    assert loaded.mode == "add" and loaded.say == "" and loaded.is_card


def test_an_ordinary_case_has_no_photos(write_cases: Writer) -> None:
    (loaded,) = load_cases(write_cases([case("1")])).cases
    assert loaded.images == [] and loaded.mode == "add" and not loaded.is_card


def test_an_update_card_starts_from_the_case_it_names(write_cases: Writer, photos: Path) -> None:
    saved = card_case("saved")
    update = card_case("again", start_from="saved", mode="update")
    cases = load_cases(write_cases([saved, update]))
    form, _, _ = start_state(cases, by_id(cases, "again"))
    assert by_id(cases, "again").mode == "update" and form.nameLatin == "Karim Samir"


def test_a_case_without_photos_can_be_the_saved_person_an_update_starts_from(
    write_cases: Writer, photos: Path
) -> None:
    saved = case("saved", {"nameLatin": ["Karim Samir"]})
    cases = load_cases(write_cases([saved, card_case("again", start_from="saved", mode="update")]))
    assert not by_id(cases, "saved").is_card and by_id(cases, "again").is_card


def test_a_missing_photo_is_refused_naming_the_case_and_file(
    write_cases: Writer, photos: Path
) -> None:
    (photos / "back.jpg").unlink()
    with pytest.raises(CasesError, match=r"case c1.*back\.jpg"):
        load_cases(write_cases([card_case()]))


def test_a_photo_that_is_not_a_jpeg_is_refused(write_cases: Writer, photos: Path) -> None:
    (photos / "front.jpg").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(40))
    with pytest.raises(CasesError, match=r"case c1.*front\.jpg.*JPEG"):
        load_cases(write_cases([card_case()]))


def test_a_jpeg_with_no_readable_size_is_refused(write_cases: Writer, photos: Path) -> None:
    (photos / "front.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    with pytest.raises(CasesError, match=r"case c1.*front\.jpg"):
        load_cases(write_cases([card_case()]))


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"say": "ضيف كريم."}, "say"),
        ({"history_reply": "تمام."}, "history_reply"),
        ({"mode": "merge"}, "mode"),
        ({"images": []}, "images"),
        ({"images": ["a.jpg", "b.jpg", "c.jpg"]}, "images"),
        ({"images": ["../front.jpg"]}, "relative"),
        ({"images": ["/etc/hosts"]}, "relative"),
    ],
)
def test_a_card_case_that_breaks_a_rule_is_refused(
    write_cases: Writer, photos: Path, extra: dict[str, object], message: str
) -> None:
    broken = card_case(**extra)
    if extra.get("images") == []:
        broken.pop("images")  # no photos at all makes it an ordinary case, which then needs a say
        message = "say"
    with pytest.raises(CasesError, match=message):
        load_cases(write_cases([broken]))


def test_a_mode_needs_photos(write_cases: Writer) -> None:
    with pytest.raises(CasesError, match="mode"):
        load_cases(write_cases([case("1", mode="update")]))


def test_a_sentence_case_cannot_start_from_a_card_case(write_cases: Writer, photos: Path) -> None:
    follow_up = case("2", start_from="c1", history_reply="تمام.")
    with pytest.raises(CasesError, match="card"):
        load_cases(write_cases([card_case(), follow_up]))


EXAMPLE_CARDS = Path(__file__).parents[1] / "cards.example.yaml"


def test_the_committed_example_shows_the_format_and_loads(tmp_path: Path) -> None:
    """The example names its photos but ships none: the test puts stand-ins next to a copy."""
    copy = tmp_path / "cards.yaml"
    copy.write_text(EXAMPLE_CARDS.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "front.jpg").write_bytes(jpeg())
    (tmp_path / "back.jpg").write_bytes(jpeg())
    cards = load_cases(copy)
    assert [c.is_card for c in cards.cases] == [True]
    assert cards.cases[0].images == [tmp_path / "front.jpg", tmp_path / "back.jpg"]


def test_a_photo_over_the_gateways_limit_is_refused_with_the_resize_command(
    write_cases: Writer, photos: Path
) -> None:
    (photos / "front.jpg").write_bytes(jpeg() + bytes(1_500_000))
    with pytest.raises(CasesError, match=r"case c1.*front\.jpg.*1,500,000.*resize_cards"):
        load_cases(write_cases([card_case()]))


def test_a_photo_at_the_limit_is_accepted(write_cases: Writer, photos: Path) -> None:
    data = jpeg()
    (photos / "front.jpg").write_bytes(data + bytes(1_500_000 - len(data)))
    assert load_cases(write_cases([card_case()])).cases[0].is_card
