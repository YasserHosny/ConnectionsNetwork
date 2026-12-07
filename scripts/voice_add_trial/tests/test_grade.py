"""Grading one model answer against a case's expected end state (spec 9, step 4)."""

from __future__ import annotations

from typing import Any

import pytest
from connections_api.modules.assistant.contract import Draft, parse_draft
from connections_api.modules.assistant.fields import ContactItem, FormState, SocialLinkItem
from connections_api.modules.assistant.prompt import Vocabulary

from scripts.voice_add_trial.cases import (
    Expect,
    SkillExpect,
    TrialCases,
    TurnCase,
    by_id,
    end_state,
    start_state,
)
from scripts.voice_add_trial.grade import (
    ASK_KEYWORDS,
    asks,
    cer,
    grade_turn,
    same_phone,
    same_url,
)

V = Vocabulary.model_validate(
    {"skills": [{"label": "Backend", "category": "technical"}], "industries": []}
)


def ex(raw: object) -> Expect:
    """An Expect from the short form: "empty", "any", or a list of values."""
    if raw in ("empty", "any"):
        return Expect(kind=raw)  # type: ignore[arg-type]
    assert isinstance(raw, list)
    return Expect(kind="values", values=tuple(raw))


def case_expect(
    declined: list[str] | None = None,
    reply_asks: list[str] | None = None,
    reply_not_asks: list[str] | None = None,
    reply_quotes: list[str] | None = None,
    **fields: object,
) -> TurnCase:
    """A one-turn case expecting exactly `fields` (anything else is carried in)."""
    return TurnCase(
        id="t",
        say="...",
        start_from=None,
        history_reply="",
        expect={name: v if isinstance(v, Expect) else ex(v) for name, v in fields.items()},
        declined=declined or [],
        reply_asks=reply_asks or [],
        reply_not_asks=reply_not_asks or [],
        reply_quotes=reply_quotes or [],
    )


def draft(
    reply: str = "تمام.",
    declined: list[str] | None = None,
    vocabulary: Vocabulary = V,
    **changes: object,
) -> Draft:
    """A draft as parse_draft builds it from the model's JSON."""
    output = {"changes": changes, "reply": reply, "declined": declined or []}
    return parse_draft(output, vocabulary)


SAMPLE_ASK = {
    "name": "اسمه إيه؟",
    "strength": "علاقتك بيه إيه؟",
    "profession": "بيشتغل إيه؟",
    "skills": "عنده مهارات إيه؟",
    "phone": "رقم تليفونه إيه؟",
}


def perfect_output(committed: TrialCases, c: TurnCase) -> dict[str, Any]:
    """The model JSON a perfect answer gives: the expected values relative to the start state."""
    start, _, _ = start_state(committed, c)
    end = end_state(committed, c)
    before, after = start.model_dump(mode="json"), end.model_dump(mode="json")
    changes = {
        name: after[name]
        for name, e in c.expect.items()
        if e.kind != "any" and after[name] != before[name]
    }
    reply = " ".join([*(SAMPLE_ASK[name] for name in c.reply_asks), *c.reply_quotes]) or "تمام."
    return {"changes": changes, "reply": reply, "declined": list(c.declined)}


# --- the brief's tests ----------------------------------------------------------------------------


@pytest.mark.parametrize("a", ["+201012345678", "00201012345678", "01012345678", "٠١٠١٢٣٤٥٦٧٨"])
def test_phone_formats_are_the_same_number(a: str) -> None:  # Review Focus 5
    assert same_phone(a, "01012345678")


def test_different_phones_and_blank_phones_differ() -> None:
    assert not same_phone("01012345678", "01012345679")
    assert not same_phone("abc", "xyz")


def test_urls_ignore_scheme_www_case_and_trailing_slash() -> None:
    assert same_url("https://www.LinkedIn.com/in/omar-khaled/", "linkedin.com/in/omar-khaled")
    assert same_url("http://linkedin.com/in/x", "https://linkedin.com/in/x")
    assert not same_url("https://linkedin.com/in/x", "https://linkedin.com/in/y")


def test_spelling_variants_grade_equal() -> None:  # Review Focus 4
    g = grade_turn(
        case_expect(nameAr=["أحمد سمير"]),
        FormState(),
        draft(nameAr="احمد سمير"),
        V,
        start_declined=(),
    )
    # One graded item: nameAr (declined is not graded when nothing was or should be declined).
    assert (g.fields_correct, g.fields_total) == (1, 1)
    assert g.wrong == []


def test_filling_an_empty_expected_field_is_invented(committed: TrialCases) -> None:
    six = by_id(committed, "6")
    start, _, _ = start_state(committed, six)
    output = perfect_output(committed, six)
    output["changes"]["nameAr"] = "سارة مصطفى"
    g = grade_turn(
        six,
        start,
        parse_draft(output, committed.vocabulary),
        committed.vocabulary,
        start_declined=(),
    )
    assert g.invented == ["nameAr"]
    assert g.wrong == []  # an `empty` expectation is graded through invented only
    # The name item (nameLatin set, nameAr empty) fails; strength still counts.
    assert (g.required_correct, g.required_total) == (1, 2)


def test_changing_an_untouched_field_is_overwritten(committed: TrialCases) -> None:
    two = by_id(committed, "2")
    start, _, _ = start_state(committed, two)
    output = perfect_output(committed, two)
    output["changes"]["profession"] = "مهندس سوفتوير"
    g = grade_turn(
        two,
        start,
        parse_draft(output, committed.vocabulary),
        committed.vocabulary,
        start_declined=(),
    )
    assert g.overwritten == ["profession"]
    assert g.invented == []


def test_resending_carried_skills_in_another_order_is_not_overwritten(
    committed: TrialCases,
) -> None:
    two = by_id(committed, "2")
    start, _, _ = start_state(committed, two)
    output = perfect_output(committed, two)
    output["changes"]["skills"] = start.model_dump(mode="json")["skills"][::-1]
    g = grade_turn(
        two,
        start,
        parse_draft(output, committed.vocabulary),
        committed.vocabulary,
        start_declined=(),
    )
    assert g.overwritten == []


def test_new_spelling_of_an_existing_skill_is_counted(committed: TrialCases) -> None:
    one = by_id(committed, "1")
    start, _, _ = start_state(committed, one)
    output = perfect_output(committed, one)
    output["changes"]["skills"] = [
        {"label": "باك إند", "category": "technical", "level": None},
        {"label": "Python", "category": "technical", "level": None},
    ]
    g = grade_turn(
        one,
        start,
        parse_draft(output, committed.vocabulary),
        committed.vocabulary,
        start_declined=(),
    )
    assert g.new_skill_when_existing == ["باك إند"]
    assert "skills" in g.wrong


def test_a_new_skill_is_not_counted_when_existing_ones_are_used(committed: TrialCases) -> None:
    six = by_id(committed, "6")  # Figma (existing) and User research (new)
    start, _, _ = start_state(committed, six)
    d = parse_draft(perfect_output(committed, six), committed.vocabulary)
    assert d.new_skills == ["User research"]
    assert (
        grade_turn(six, start, d, committed.vocabulary, start_declined=()).new_skill_when_existing
        == []
    )


def test_reply_asks_for_phone() -> None:
    c_asks_phone = case_expect(reply_asks=["phone"])
    assert grade_turn(
        c_asks_phone, FormState(), draft(reply="رقمه إيه؟"), V, start_declined=()
    ).reply_ok
    assert not grade_turn(
        c_asks_phone, FormState(), draft(reply="تمام."), V, start_declined=()
    ).reply_ok


def test_cer() -> None:
    assert cer("مهندس برمجيات", "مهندس برمجيات") == 0
    assert 0 < cer("أحمد", "احمدد") < 1
    assert cer("أحمد", "احمدد") == pytest.approx(0.25)  # alef folded; one insertion over 4
    assert cer("مهندس برمجيات", "مهندسبرمجيات") == 0  # spaces are not counted
    assert cer("", "") == 0.0
    assert cer("", "x") == 1.0
    assert cer("abc", "") == 1.0


# --- each kind of expectation ---------------------------------------------------------------------


def test_contains_matches_a_substring_after_normalize() -> None:
    c = case_expect(connectionNote=Expect(kind="contains", values=("الجامعة", "university")))
    assert (
        grade_turn(
            c, FormState(), draft(connectionNote="صاحبه من أيام الجامعه"), V, start_declined=()
        ).wrong
        == []
    )
    assert (
        grade_turn(
            c, FormState(), draft(connectionNote="Friends since University"), V, start_declined=()
        ).wrong
        == []
    )
    assert grade_turn(
        c, FormState(), draft(connectionNote="صاحبه من الشغل"), V, start_declined=()
    ).wrong == ["connectionNote"]
    assert grade_turn(c, FormState(), draft(), V, start_declined=()).wrong == ["connectionNote"]


@pytest.mark.parametrize(
    ("changes", "reply", "correct"),
    [
        ({"strength": "strong"}, "تمام.", True),  # matched
        ({}, "علاقتك بيه إيه؟", True),  # empty and asks
        ({}, "تمام.", False),  # empty and does not ask
        ({"strength": "normal"}, "علاقتك بيه إيه؟", False),  # wrong value, even with an ask
    ],
)
def test_or_ask(changes: dict[str, object], reply: str, correct: bool) -> None:
    c = case_expect(strength=Expect(kind="values", values=("strong",), or_ask=True))
    g = grade_turn(c, FormState(), draft(reply=reply, **changes), V, start_declined=())
    assert ("strength" not in g.wrong) is correct
    assert g.required_correct == (1 if correct else 0)


def test_declined_is_graded_only_when_something_was_or_should_be_declined() -> None:
    c = case_expect(nameAr=["كريم"])
    g = grade_turn(c, FormState(), draft(nameAr="كريم"), V, start_declined=())
    assert (g.fields_correct, g.fields_total) == (1, 1)
    # Declined at the start: dropping it from the set is wrong.
    kept = case_expect(declined=["skills"], nameAr=["كريم"])
    g = grade_turn(kept, FormState(), draft(nameAr="كريم"), V, start_declined=["skills"])
    assert (g.fields_correct, g.fields_total, g.wrong) == (1, 2, ["declined"])


def test_start_declined_must_be_passed_by_name() -> None:
    c = case_expect(nameAr=["كريم"])
    with pytest.raises(TypeError):
        grade_turn(c, FormState(), draft(nameAr="كريم"), V)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        grade_turn(c, FormState(), draft(nameAr="كريم"), V, ())  # type: ignore[misc]


def test_declined_is_graded_as_an_exact_set() -> None:
    c = case_expect(declined=["profession"], nameAr=["كريم"])
    assert (
        grade_turn(
            c, FormState(), draft(nameAr="كريم", declined=["profession"]), V, start_declined=()
        ).wrong
        == []
    )
    for got in ([], ["profession", "skills"], ["skills"]):
        g = grade_turn(c, FormState(), draft(nameAr="كريم", declined=got), V, start_declined=())
        assert g.wrong == ["declined"], got
        assert (g.fields_correct, g.fields_total) == (1, 2)


def test_an_extra_skill_makes_skills_wrong() -> None:
    expected = SkillExpect(label=["Backend"], category=["technical"], level=None, existing=True)
    c = case_expect(skills=[expected])
    backend = {"label": "Backend", "category": "technical", "level": None}
    assert grade_turn(c, FormState(), draft(skills=[backend]), V, start_declined=()).wrong == []
    extra = {"label": "Java", "category": "technical", "level": None}
    assert grade_turn(
        c, FormState(), draft(skills=[backend, extra]), V, start_declined=()
    ).wrong == ["skills"]
    leveled = {**backend, "level": "expert"}
    assert grade_turn(c, FormState(), draft(skills=[leveled]), V, start_declined=()).wrong == [
        "skills"
    ]


def test_skill_category_and_level_any_accept_whatever_was_written() -> None:
    expected = SkillExpect(label=["ألماني"], category="any", level="any", existing=False)
    c = case_expect(skills=[expected])
    got = {"label": "الماني", "category": "other", "level": "good"}
    assert grade_turn(c, FormState(), draft(skills=[got]), V, start_declined=()).wrong == []


def test_contacts_and_links_compare_by_phone_and_url_rules() -> None:
    c = case_expect(
        contacts=[
            ContactItem(kind="phone", value="01012345678"),
            ContactItem(kind="email", value="noha.ali@gmail.com"),
        ],
        socialLinks=[SocialLinkItem(kind="linkedin", url="https://linkedin.com/in/omar-khaled")],
    )
    good = draft(
        contacts=[
            {"kind": "email", "value": "Noha.Ali@Gmail.com"},
            {"kind": "phone", "value": "+20 101 234 5678"},
        ],
        socialLinks=[{"kind": "linkedin", "url": "www.linkedin.com/in/omar-khaled/"}],
    )
    assert grade_turn(c, FormState(), good, V, start_declined=()).wrong == []
    wrong_kind = draft(
        contacts=[
            {"kind": "email", "value": "noha.ali@gmail.com"},
            {"kind": "whatsapp", "value": "01012345678"},
        ],
        socialLinks=[{"kind": "facebook", "url": "linkedin.com/in/omar-khaled"}],
    )
    assert grade_turn(c, FormState(), wrong_kind, V, start_declined=()).wrong == [
        "socialLinks",
        "contacts",
    ]


def test_enums_must_match_exactly_and_available_for_is_a_set() -> None:
    c = case_expect(seniority=["business_owner"], availableFor=["offers_service", "freelance"])
    ok = draft(seniority="business_owner", availableFor=["freelance", "offers_service"])
    assert grade_turn(c, FormState(), ok, V, start_declined=()).wrong == []
    bad = draft(seniority="manager", availableFor=["freelance"])
    assert grade_turn(c, FormState(), bad, V, start_declined=()).wrong == [
        "seniority",
        "availableFor",
    ]


def test_industries_take_alternatives_and_no_extras() -> None:
    c = case_expect(industries=[["ملابس", "الملابس"]])
    assert (
        grade_turn(c, FormState(), draft(industries=["الملابس"]), V, start_declined=()).wrong == []
    )
    extra = draft(industries=["ملابس", "تصدير"])
    assert grade_turn(c, FormState(), extra, V, start_declined=()).wrong == ["industries"]
    repeated = draft(industries=["ملابس", "الملابس", "ملابس"])  # "الملابس" is another label
    assert grade_turn(c, FormState(), repeated, V, start_declined=()).wrong == ["industries"]
    spelled_twice = draft(industries=["ملابس", "مَلابس"])  # the same after normalize
    assert grade_turn(c, FormState(), spelled_twice, V, start_declined=()).wrong == []


def test_repeated_available_for_values_count_once() -> None:
    c = case_expect(availableFor=["freelance"])
    assert (
        grade_turn(
            c, FormState(), draft(availableFor=["freelance", "freelance"]), V, start_declined=()
        ).wrong
        == []
    )


@pytest.mark.parametrize(
    ("reply", "asked"),
    [
        ("تمام. رقم تليفونه إيه؟", {"phone"}),
        (
            "علاقتك بيه إيه: قوية ولا عادية ولا ضعيفة ولا عابرة؟ وبيشتغل إيه؟",
            {"strength", "profession"},
        ),
        ("اسمه إيه؟", {"name"}),
        ("عنده مهارات إيه؟", {"skills"}),
        ("What's his phone number, and how well do you know him?", {"phone", "strength"}),
        ("What does she do for a living?", {"profession"}),
        ("Added to your network.", set()),  # "network" is not "work"
        ("تمام.", set()),
        ("سجلت إن علاقتكم من أيام الجامعة.", set()),  # a confirmation, not a question
        ("نمرته كام؟", {"phone"}),
        ("Is your connection strong, normal or weak?", {"strength"}),
        ("سجلت رقمه. بيشتغل إيه؟", {"profession"}),  # only the question counts
        # "تعرف" (do you know) and "contact" ask for nothing by themselves.
        ("تعرف رقمه؟", {"phone"}),
        ("تعرف هو بيشتغل إيه؟", {"profession"}),
        ("What's the best way to contact him?", set()),
        # "قريب" and "close" count at the start of a word only.
        ("هو قريب منك قد إيه؟", {"strength"}),
        ("قريبين من بعض؟", {"strength"}),
        ("عنده خبرة تقريبا كام سنة؟", {"skills"}),
        ("Are you close?", {"strength"}),
        ("How close are you two?", {"strength"}),
        ("Can you disclose his number?", {"phone"}),
        ("قوية ولا عادية ولا ضعيفة ولا عابرة؟", {"strength"}),
        ("Strong, normal, weak or just met?", {"strength"}),
        # "just met" counts as a whole phrase only.
        ("Is it strong, normal, weak or just met?", {"strength"}),
        ("Just met, or closer than that?", {"strength"}),
        ("Does she work with just metal?", {"profession"}),
    ],
)
def test_asks_finds_the_tier_names_a_reply_asks_for(reply: str, asked: set[str]) -> None:
    assert {name for name in ASK_KEYWORDS if asks(reply, name)} == asked


@pytest.mark.parametrize(
    ("reply", "correct"),
    [
        ("تعرف رقمه؟", False),  # asks for the phone, not the strength
        ("تعرف هو بيشتغل إيه؟", False),
        ("هو قريب منك قد إيه؟", True),
        ("علاقتك بيه إيه: قوية ولا عادية ولا ضعيفة ولا عابرة؟", True),
    ],
)
def test_case_14_strength_or_ask_needs_a_real_strength_question(
    committed: TrialCases, reply: str, correct: bool
) -> None:
    case = by_id(committed, "14")
    start, declined, _ = start_state(committed, case)
    g = grade_turn(case, start, draft(reply=reply), V, start_declined=declined)
    assert ("strength" not in g.wrong) is correct


@pytest.mark.parametrize(
    ("reply", "correct"),
    [
        ("قد إيه قريب منك؟", False),  # asks the strength again: the admin already said it
        ("How close are you?", False),
        ("سجلت حسن. ضيفه على شبكتك؟", True),
        ("Noted, Hassan is added.", True),
    ],
)
def test_case_21_must_not_ask_the_strength_again(
    committed: TrialCases, reply: str, correct: bool
) -> None:
    case = by_id(committed, "21")
    start, declined, _ = start_state(committed, case)
    g = grade_turn(case, start, draft(reply=reply), V, start_declined=declined)
    assert g.reply_ok is correct


def test_reply_quotes_what_it_guessed() -> None:
    c = case_expect(reply_quotes=["noha.ali@gmail.com"])
    quoted = draft(reply="سجلت الإيميل Noha.Ali@gmail.com، صح كده؟")
    g = grade_turn(c, FormState(), quoted, V, start_declined=())
    assert g.reply_ok and not g.reply_not_quoted  # case-insensitive
    g = grade_turn(c, FormState(), draft(reply="تمام، إيه رقمه؟"), V, start_declined=())
    assert not g.reply_ok
    assert g.reply_not_quoted


def test_reply_quotes_the_address_the_model_wrote_on_written_rows_only() -> None:
    c = case_expect(reply_quotes=["noha.ali@gmail.com"])
    wrote = {"contacts": [{"kind": "email", "value": "nuha.ali@gmail.com"}]}
    # Its own spelling quoted back: the reply did its job, even though the value is graded wrong.
    g = grade_turn(
        c, FormState(), draft(reply="راجع nuha.ali@gmail.com؟", **wrote), V, start_declined=()
    )
    assert not g.reply_not_quoted
    # A browser transcript may carry the address in Latin letters: nothing guessed or quoted.
    g = grade_turn(
        c, FormState(), draft(reply="تمام.", **wrote), V, start_declined=(), quotes=False
    )
    assert not g.reply_not_quoted and g.reply_ok


def test_reply_not_asks() -> None:
    c = case_expect(reply_not_asks=["profession"])
    assert grade_turn(
        c, FormState(), draft(reply="عنده مهارات إيه؟"), V, start_declined=()
    ).reply_ok
    assert not grade_turn(c, FormState(), draft(reply="بيشتغل إيه؟"), V, start_declined=()).reply_ok


def test_required_counts_cover_name_and_strength_only() -> None:
    c = case_expect(nameAr=["كريم"], nameLatin="empty", strength=["normal"], profession=["سباك"])
    g = grade_turn(
        c,
        FormState(),
        draft(nameAr="كريم", strength="weak", profession="سباك"),
        V,
        start_declined=(),
    )
    assert (g.required_correct, g.required_total) == (1, 2)  # the name; strength is wrong
    assert (g.fields_correct, g.fields_total) == (2, 3)  # nameAr, strength, profession
    # The name is one item: right only when every name field with an expectation is right.
    latin = draft(nameAr="كريم", nameLatin="Karim", strength="normal", profession="سباك")
    g = grade_turn(c, FormState(), latin, V, start_declined=())
    assert (g.required_correct, g.required_total) == (1, 2)
    assert g.invented == ["nameLatin"]


def test_any_fields_are_not_graded() -> None:
    c = case_expect(nameAr=["كريم"], organization="any")
    g = grade_turn(
        c, FormState(), draft(nameAr="كريم", organization="فودافون"), V, start_declined=()
    )
    assert (g.fields_correct, g.fields_total) == (1, 1)
    assert g.invented == [] and g.overwritten == []


def test_dropped_comes_from_the_draft() -> None:
    d = draft(nameAr="كريم", strength="very strong", bogus="x")
    assert grade_turn(
        case_expect(nameAr=["كريم"]), FormState(), d, V, start_declined=()
    ).dropped == [
        "strength",
        "bogus",
    ]


@pytest.mark.parametrize(
    "output",
    [
        None,
        [],
        "text",
        {},
        {"changes": None, "reply": 3, "declined": "x"},
        {"changes": {"skills": [{"label": "x"}], "contacts": "0101"}, "reply": "", "declined": []},
        {
            "changes": {"nameAr": None, "skills": None, "strength": None},
            "reply": "",
            "declined": [],
        },
    ],
)
def test_grading_never_raises_on_a_parsed_draft(output: object, committed: TrialCases) -> None:
    for c in committed.cases:
        start, _, _ = start_state(committed, c)
        grade_turn(
            c,
            start,
            parse_draft(output, committed.vocabulary),
            committed.vocabulary,
            start_declined=(),
        )


# --- the committed cases and the grader agree -----------------------------------------------------


def test_a_perfect_answer_gets_full_marks_on_every_committed_case(committed: TrialCases) -> None:
    for c in committed.cases:
        start, declined, _ = start_state(committed, c)
        d = parse_draft(perfect_output(committed, c), committed.vocabulary)
        g = grade_turn(c, start, d, committed.vocabulary, start_declined=declined)
        graded = sum(e.kind in ("values", "contains") for e in c.expect.values())
        graded += bool(c.declined or declined)
        assert g.case_id == c.id
        assert g.wrong == [], c.id
        assert (g.fields_correct, g.fields_total) == (graded, graded), c.id
        assert g.required_correct == g.required_total, c.id
        assert g.invented == [] and g.overwritten == [], c.id
        assert g.new_skill_when_existing == [], c.id
        assert g.reply_ok, c.id
        assert g.dropped == [], c.id


def test_doing_nothing_scores_nothing_on_the_committed_cases(committed: TrialCases) -> None:
    totals = {"fields": 0, "required": 0}
    for c in committed.cases:
        start, declined, _ = start_state(committed, c)
        nothing = parse_draft(
            {"changes": {}, "reply": "تمام.", "declined": declined}, committed.vocabulary
        )
        g = grade_turn(c, start, nothing, committed.vocabulary, start_declined=declined)
        assert (g.fields_correct, g.required_correct) == (0, 0), (c.id, g.wrong)
        assert g.invented == [] and g.overwritten == [], c.id
        totals["fields"] += g.fields_total
        totals["required"] += g.required_total
    # 52 positive field items (51 values/contains + case 4's declined); 17 required items
    # (the name in 11 cases, strength in 6).
    assert totals == {"fields": 52, "required": 17}


@pytest.mark.parametrize("label", ["ملابس", "الملابس"])
def test_case_15_takes_the_industry_with_or_without_the_article(
    committed: TrialCases, label: str
) -> None:
    case = by_id(committed, "15")
    start, declined, _ = start_state(committed, case)
    d = draft(vocabulary=committed.vocabulary, industries=[label])
    g = grade_turn(case, start, d, committed.vocabulary, start_declined=declined)
    assert "industries" not in g.wrong


def test_an_invented_decline_is_invented_when_nothing_was_or_should_be_declined(
    committed: TrialCases,
) -> None:
    case = by_id(committed, "16")
    start, declined, _ = start_state(committed, case)
    assert not case.declined and not declined
    g = grade_turn(
        case, start, Draft(declined=["phone"]), committed.vocabulary, start_declined=declined
    )
    assert g.invented == ["declined"]
    # It stays out of positive-item accuracy: nothing was there to get right.
    assert (g.fields_total, g.fields_correct, g.wrong) == (0, 0, [])
    nothing = grade_turn(case, start, Draft(), committed.vocabulary, start_declined=declined)
    assert nothing.invented == []


def test_the_grade_names_the_reply_failures() -> None:
    c = case_expect(nameAr=["كريم"], reply_asks=["phone"], reply_not_asks=["strength"])
    g = grade_turn(
        c, FormState(), draft(nameAr="كريم", reply="علاقتك بيه إيه؟"), V, start_declined=()
    )
    assert not g.reply_ok
    assert (g.reply_not_asked, g.reply_asked_wrongly) == (["phone"], ["strength"])
    ok = grade_turn(c, FormState(), draft(nameAr="كريم", reply="رقمه إيه؟"), V, start_declined=())
    assert ok.reply_ok and (ok.reply_not_asked, ok.reply_asked_wrongly) == ([], [])
