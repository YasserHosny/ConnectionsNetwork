"""Text normalisation, the Python twin of SQL public.normalize_text.

Source of truth: supabase/migrations/20261119000001_extensions_and_normalize.sql. Any change there
must be mirrored here; tests/integration/test_assistant_text_parity.py compares the two on a
sample set against a real database.
"""

from __future__ import annotations

import re

_FOLD = str.maketrans("أإآٱةىؤئ", "ااااهيوي")
_REMOVE = re.compile("[ً-ْـ]")
_SPACES = re.compile("[ \t\n\r\f\v ]+")


def _lower(t: str) -> str:
    """Lowercase one character at a time with the simple (one-to-one) case mapping.

    Postgres lower() on the libc locales the database uses (en_US.utf8) maps each character on its
    own. str.lower() differs in two ways, and the twin must not: it applies the context rule that
    turns a word-final capital sigma into the final form, and it expands U+0130 (dotted capital I)
    to "i" plus a combining dot where the database gives plain "i".
    """
    return "".join(c.lower() if len(c.lower()) == 1 else c.lower()[0] for c in t)


def normalize(t: str) -> str:
    """Lowercase, fold Arabic letters, drop harakat and tatweel, collapse whitespace, trim."""
    folded = _lower(t).translate(_FOLD)
    return _SPACES.sub(" ", _REMOVE.sub("", folded)).strip(" ")
