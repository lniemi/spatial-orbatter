"""ORBAT Mapper's short unit names (src/lib/textToOrbat/shortUnitName.ts): an abbreviation
of a unit's name within a length, the unit edit form's "Generate short name".

"1st Armoured Brigade" becomes "1 Armd Bde": leading numbers stay, echelons and a few
arms take their usual abbreviation, other words give their initial, and where there is
room and reason (sibling names to tell apart, or a forced length) words grow letter by
letter. The candidates are tried in the web app's order and the first one no sibling
already uses wins.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque

STOPWORDS = frozenset("a an and at de del der di do dos du el la las le les los of the van von y".split())

ECHELON_ABBREVIATIONS = {
    "army group": "AG",
    "army": "Army",
    "corps": "Corps",
    "division": "Div",
    "divn": "Div",
    "brigade": "Bde",
    "brig": "Bde",
    "bgde": "Bde",
    "bde": "Bde",
    "combat team": "BCT",
    "bct": "BCT",
    "rct": "RCT",
    "regiment": "Rgt",
    "regt": "Rgt",
    "rgmt": "Rgt",
    "rgt": "Rgt",
    "group": "Grp",
    "grp": "Grp",
    "gp": "Gp",
    "battalion": "Bn",
    "btn": "Bn",
    "btln": "Bn",
    "bn": "Bn",
    "squadron": "Sqn",
    "sqdn": "Sqn",
    "sqn": "Sqn",
    "sq": "Sq",
    "company": "Coy",
    "coy": "Coy",
    "co": "Co",
    "battery": "Bty",
    "btry": "Bty",
    "bty": "Bty",
    "troop": "Trp",
    "trp": "Trp",
    "flight": "Flt",
    "flt": "Flt",
    "platoon": "Plt",
    "plt": "Plt",
    "pl": "Pl",
    "ptn": "Plt",
    "detachment": "Det",
    "det": "Det",
    "element": "Elem",
    "elem": "Elem",
    "section": "Sec",
    "sect": "Sec",
    "sec": "Sec",
    "sctn": "Sec",
    "squad": "Sqd",
    "sqd": "Sqd",
    "team": "Tm",
    "tm": "Tm",
}

PREFERRED_ABBREVIATIONS = {
    "ad": "AD",
    "armored": "Armd",
    "engineer": "Engr",
    "engineers": "Engr",
    "field": "Fd",
    "flank": "Flk",
    "guards": "Gds",
    "gurkha": "Gkha",
    "inf": "Inf",
    "infantry": "Inf",
    "left": "L",
    "recon": "Rec",
    "right": "R",
    "rifles": "Rif",
    "scots": "Scot",
    "welsh": "Wel",
}

#: The max lengths the form's settings offer, and the web app's defaults.
MAX_LENGTHS = (3, 4, 6, 8, 10, 12)
DEFAULT_OPTIONS = {"maxLength": 8, "uppercase": True, "allowWhitespace": True, "forceLength": False}

_SPLIT = re.compile(r"[/-]+")
_LEADING_DIGITS = re.compile(r"^[0-9]+")
_CAPITALS = re.compile(r"^[A-Z0-9]+$")


def _kind(character: str) -> str:
    """The Unicode general category's first letter: L a letter, N a number, M a mark."""
    return unicodedata.category(character)[0]


def _normalize_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip())


def _tokenize(name: str) -> list[str]:
    """Runs of letters, numbers, marks, slashes and hyphens; a compound such as "A/B" stays
    one token while each of its parts is three characters or fewer, else it splits."""
    tokens: list[str] = []
    current = ""
    for character in _normalize_whitespace(name):
        if _kind(character) in "LNM" or character in "/-":
            current += character
        elif current:
            tokens.append(current)
            current = ""
    if current:
        tokens.append(current)
    result = []
    for token in tokens:
        parts = [part for part in _SPLIT.split(token) if part]
        if len(parts) <= 1 or all(len(part) <= 3 for part in parts):
            result.append(token)
        else:
            result.extend(parts)
    return result


def _comparable(token: str) -> str:
    decomposed = unicodedata.normalize("NFD", token)
    return "".join(character for character in decomposed if _kind(character) != "M").lower()


def _compact(token: str) -> str:
    return "".join(character for character in token if _kind(character) in "LN")


def _primary(token: str, allow_whitespace: bool = False) -> str:
    compact = _compact(token)
    if not compact:
        return ""
    digits = _LEADING_DIGITS.match(compact)
    if digits:
        return digits.group(0)
    if _CAPITALS.match(compact) and len(compact) <= 4:
        return compact
    if allow_whitespace:
        known = ECHELON_ABBREVIATIONS.get(_comparable(token)) or PREFERRED_ABBREVIATIONS.get(_comparable(token))
        if known:
            return known
    return compact[0].upper()


def _expanded(token: str) -> str:
    known = ECHELON_ABBREVIATIONS.get(_comparable(token)) or PREFERRED_ABBREVIATIONS.get(_comparable(token))
    if known:
        return known
    compact = _compact(token)
    if not compact:
        return ""
    primary = _primary(token)
    if len(compact) <= len(primary) or compact[0] in "0123456789":
        return primary
    return (compact[0].upper() + compact[1:])[:3]


def _shared_prefix(token_sets: list[list[str]]) -> int:
    if not token_sets:
        return 0
    length = 0
    for index in range(min(len(tokens) for tokens in token_sets)):
        candidate = _comparable(token_sets[0][index])
        if all(_comparable(tokens[index]) == candidate for tokens in token_sets):
            length += 1
        else:
            break
    return length


def _supported_prefix(current: list[str], siblings: list[list[str]]) -> int:
    """The longest leading run of words that at least two siblings share with the name."""
    best_length = best_support = 0
    for length in range(1, len(current)):
        prefix = [_comparable(token) for token in current[:length]]
        support = sum(
            1
            for tokens in siblings
            if len(tokens) >= length and all(_comparable(tokens[index]) == token for index, token in enumerate(prefix))
        )
        if support < 2:
            continue
        if length > best_length or (length == best_length and support > best_support):
            best_length, best_support = length, support
    return best_length


def _candidate(contributions: list[str], limit: int, allow_whitespace: bool) -> str:
    if not allow_whitespace:
        return "".join(contributions)[:limit]
    result = ""
    visible = 0
    for contribution in contributions:
        if not contribution:
            continue
        if visible + len(contribution) > limit:
            break
        result += (" " if result else "") + contribution
        visible += len(contribution)
    return result


def _budget(candidate: str, allow_whitespace: bool) -> int:
    return len(re.sub(r"\s+", "", candidate)) if allow_whitespace else len(candidate)


def _candidates(primary: list[str], expanded: list[str], limit: int, expand: bool, allow_whitespace: bool) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def push(parts: list[str]) -> None:
        candidate = _candidate(parts, limit, allow_whitespace)
        if candidate and candidate not in seen:
            seen.add(candidate)
            candidates.append(candidate)

    preferred = list(primary)
    if expand:
        remaining = limit - _budget(_candidate(preferred, limit, allow_whitespace), allow_whitespace)
        index = len(preferred) - 1
        while index >= 0 and remaining > 0:
            current = preferred[index]
            longer = expanded[index] if index < len(expanded) else current
            if len(longer) > len(current):
                extra = len(longer) - len(current)
                if allow_whitespace:
                    additional = extra if extra <= remaining else 0
                else:
                    additional = min(remaining, extra)
                if additional > 0:
                    preferred[index] = longer[: len(current) + additional]
                    remaining -= additional
            index -= 1
    push(preferred)
    push(list(primary))
    if not expand:
        return candidates
    queue = deque([list(primary)])
    visited = {"\0".join(primary)}
    while queue:
        current = queue.popleft()
        for index in range(len(current) - 1, -1, -1):
            part = current[index]
            longer = expanded[index] if index < len(expanded) else part
            if len(longer) <= len(part):
                continue
            following = list(current)
            following[index] = longer[: len(part) + 1]
            candidate = _candidate(following, limit, allow_whitespace)
            if not candidate:
                continue
            expected = " ".join(following) if allow_whitespace else "".join(following)[:limit]
            if candidate != expected:
                continue
            key = "\0".join(following)
            if key in visited:
                continue
            visited.add(key)
            queue.append(following)
            push(following)
    return candidates


def create_short_unit_name(
    name: str,
    max_length: int = 4,
    other_names: list[str] | None = None,
    existing_short_names: list[str] | None = None,
    uppercase: bool = False,
    force_length: bool = False,
    allow_whitespace: bool = False,
) -> str:
    """createShortUnitName."""
    limit = max(0, int(max_length))
    if limit == 0:
        return ""
    normalized = _normalize_whitespace(name or "")
    if not normalized:
        return ""
    original = _tokenize(normalized)
    if not original:
        return ""
    reserved = {
        _comparable(short) for short in (_normalize_whitespace(each) for each in existing_short_names or []) if short
    }
    siblings = [
        tokens
        for tokens in (
            _tokenize(other)
            for other in (_normalize_whitespace(each) for each in other_names or [])
            if other and other.lower() != normalized.lower()
        )
        if tokens
    ]
    working = original
    if siblings:
        prefix = max(_shared_prefix([original, *siblings]), _supported_prefix(original, siblings))
        if 0 < prefix < len(original):
            working = original[prefix:]

    def final(value: str) -> str:
        return value.upper() if uppercase else value

    def select(candidates: list[str]) -> str:
        for candidate in candidates:
            if _comparable(final(candidate)) not in reserved:
                return final(candidate)
        return final(candidates[0] if candidates else "")

    if len(working) == 1:
        compact = _compact(working[0])
        return select([compact[:length] for length in range(min(limit, len(compact)), 0, -1)])
    content = [token for token in working if _comparable(token) not in STOPWORDS]
    tokens = content or working
    primary = [part for part in (_primary(token, allow_whitespace) for token in tokens) if part]
    if not primary:
        return ""
    expanded = [_expanded(token) for token in tokens]
    candidates = _candidates(primary, expanded, limit, bool(siblings) or force_length, allow_whitespace)
    if not candidates:
        return select([_expanded(tokens[0])[:limit]])
    return select(candidates)
