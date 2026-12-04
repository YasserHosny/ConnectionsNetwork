"""The voice-add form model and the field tiers (spec 8.4).

Attribute names are the web form's names (person-form.model.ts), which is also what the model
sees in the JSON. Value sets and text limits are imported from people/schemas.py, never retyped.
"""

from __future__ import annotations

from collections.abc import Collection

from pydantic import BaseModel, ConfigDict

from connections_api.modules.people.schemas import (
    AvailableFor,
    ContactKind,
    ContactValue,
    Label,
    LongText,
    Seniority,
    ShortText,
    SkillCategory,
    SkillLevel,
    SocialLinkKind,
    Strength,
    Url,
)

# Tier names, not form field names: "name" is nameAr or nameLatin, "phone" is a contact of kind
# phone or whatsapp. Tier membership lives here, not in the gateway's config (spec 8.4).
REQUIRED = ("name", "strength")
IMPORTANT = ("profession", "skills", "phone")
OPTIONAL = (
    "headline",
    "organization",
    "seniority",
    "availableFor",
    "city",
    "country",
    "industries",
    "socialLinks",
    "email",
    "connectionNote",
    "adminNotes",
)
# "Don't know" on these adds the field to `declined`; required fields cannot be declined.
DECLINABLE = IMPORTANT
LIST_FIELDS = ("skills", "industries", "contacts", "socialLinks", "availableFor")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillItem(_Strict):
    label: Label
    category: SkillCategory
    level: SkillLevel | None = None


class SocialLinkItem(_Strict):
    kind: SocialLinkKind
    url: Url


class ContactItem(_Strict):
    kind: ContactKind
    value: ContactValue


class FormState(_Strict):
    """Everything the person form holds that the model may see or change.

    `connectTo` is never sent to the model: only `connectedToAdmin` says whether the person is
    connected to the admin (True) or to someone else (False).
    """

    nameAr: ShortText = ""
    nameLatin: ShortText = ""
    strength: Strength | None = None
    connectionNote: LongText = ""
    headline: ShortText = ""
    organization: ShortText = ""
    profession: ShortText = ""
    seniority: Seniority | None = None
    availableFor: list[AvailableFor] = []
    city: ShortText = ""
    country: ShortText = ""
    adminNotes: LongText = ""
    skills: list[SkillItem] = []
    industries: list[Label] = []
    socialLinks: list[SocialLinkItem] = []
    contacts: list[ContactItem] = []
    connectedToAdmin: bool = True


def _has_phone(form: FormState) -> bool:
    return any(c.kind in (ContactKind.phone, ContactKind.whatsapp) for c in form.contacts)


def missing(form: FormState, declined: Collection[str]) -> list[str]:
    """Tier names still to ask about, in tier order.

    Required ones always count; important ones count unless declined. `strength` is never listed
    when the person is connected to someone other than the admin: the admin sets it later.
    """
    out: list[str] = []
    if not (form.nameAr.strip() or form.nameLatin.strip()):
        out.append("name")
    if form.strength is None and form.connectedToAdmin:
        out.append("strength")
    important = {
        "profession": bool(form.profession.strip()),
        "skills": bool(form.skills),
        "phone": _has_phone(form),
    }
    out.extend(name for name in IMPORTANT if not important[name] and name not in declined)
    return out
