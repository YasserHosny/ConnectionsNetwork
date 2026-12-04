"""The network's skill and industry labels, for the voice-add prompt (spec 8.3).

The model is shown the labels the network already uses so that it reuses them instead of inventing
a new spelling. Skills carry their aliases, so "back-end" is recognised as "Backend".
"""

from __future__ import annotations

from typing import Any

import psycopg

from connections_api.modules.assistant.prompt import VocabSkill, Vocabulary
from connections_api.modules.people.schemas import SkillCategory

# The longest alias chain followed. The schema forbids a tag aliasing itself but not a longer
# cycle, so the walk is bounded; a chain that does not end at a canonical tag within the bound is
# left out rather than guessed at.
_ALIAS_HOPS = 20

_SQL = """
with recursive
  walk (start_id, cur_id, parent_id, hops, path) as (
    select t.id, t.id, t.alias_of_tag_id, 0, array[t.id]
    from tag t
    where t.alias_of_tag_id is not null
    union all
    select w.start_id, p.id, p.alias_of_tag_id, w.hops + 1, w.path || p.id
    from walk w join tag p on p.id = w.parent_id
    where w.hops < %(hops)s and p.id <> all (w.path)
  ),
  -- Every alias with the canonical tag its chain ends at. A chain that loops, runs past the bound
  -- or breaks (the target is not visible) never reaches a row with no parent, so it is absent.
  resolved (alias_id, root_id) as (
    select start_id, cur_id from walk where parent_id is null
  )
select r.kind::text, r.label, r.category::text, a.label
from tag r
left join resolved on resolved.root_id = r.id
left join tag a on a.id = resolved.alias_id and a.kind = r.kind
where r.alias_of_tag_id is null
"""


def load_vocabulary(conn: psycopg.Connection[Any]) -> Vocabulary:
    """The visible network's canonical skills (with aliases) and canonical industries.

    Run it on the admin's RLS transaction: only the admin's own network is visible, so no other
    network's labels can reach the prompt. One query; sorted by label so the prompt is stable.
    """
    rows = conn.execute(_SQL, {"hops": _ALIAS_HOPS}).fetchall()

    skills: dict[tuple[str, str], list[str]] = {}
    industries: set[str] = set()
    for kind, label, category, alias in rows:
        if kind == "industry":
            industries.add(label)
            continue
        aliases = skills.setdefault((label, category), [])
        if alias is not None:
            aliases.append(alias)

    return Vocabulary(
        skills=[
            VocabSkill(label=label, category=SkillCategory(category), aliases=sorted(aliases))
            for (label, category), aliases in sorted(skills.items())
        ],
        industries=sorted(industries),
    )
