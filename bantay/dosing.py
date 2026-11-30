"""One dosing-language guard, shared by the policy layer and the brief renderer.

Why this file exists
--------------------
The first version of Bantay had two hand-copied regexes (``policy.DOSE_PATTERNS``
and ``brief._DOSE_RE``).  They had already drifted, and a literal ``\\d`` scan is
defeated by anything a tired clinician actually types: ``5O0 mg`` (letter O),
``500\\u200bmg`` (zero-width space), ``five hundred milligrams``, ``15 mg/kg``,
``Dose: 500``.  This module replaces both copies with one matcher that:

1. normalises the text before looking at it (NFKC, format characters stripped,
   dash variants unified, NBSP -> space);
2. folds digit look-alikes only inside numeric tokens (``5O0`` -> ``500``), so
   ``dose`` never becomes ``d0se``;
3. understands written numerals (``five hundred``, ``half``, ``a``);
4. treats weight- and surface-area-based units (``mg/kg``, ``mg/m2``,
   ``mcg/kg/min``) as doses, which the old negative lookahead deliberately
   exempted;
5. still lets genuine laboratory concentrations through: ``140 mg/dL``,
   ``1.2 mg/dL``, ``9.2 g/dL``, ``2.1 mIU/L`` are values, not orders;
6. flags an order verb (``dose``, ``sig``, ``take``, ``give``) followed by a
   bare number, so ``Dose: 500`` cannot pass as prose.

It is a text filter, not a pharmacology model.  It is deliberately
conservative: a false positive costs a doctor one sentence, a false negative
puts a dose in a document that says it never doses.
"""
from __future__ import annotations

import re
import unicodedata

__all__ = ["normalise", "find_doses", "has_dose", "explain"]

# Characters that carry no width but do carry meaning to a regex.
_INVISIBLE = dict.fromkeys(
    [0x00AD, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0xFEFF, 0x061C]
)

# Hyphen-like characters clinicians copy out of EHRs.
_DASHES = {0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2013: "-", 0x2014: "-",
           0x2015: "-", 0x2212: "-", 0x2043: "-", 0xFF0D: "-"}

# Full-width digits are handled by NFKC; this map is for the letter look-alikes
# that NFKC leaves alone.
_DIGIT_FOLD = str.maketrans({
    "O": "0", "o": "0", "I": "1", "l": "1", "|": "1",
    # Cyrillic / Greek / Armenian look-alikes that NFKC leaves alone
    "\u041e": "0", "\u043e": "0", "\u039f": "0", "\u03bf": "0", "\u0555": "0", "\u0585": "0",
    "\u0406": "1", "\u0456": "1", "\u04cf": "1", "\u0399": "1", "\u03b9": "1",
    "\u0417": "3", "\u0437": "3",
    "\u0410": "4", "\u0412": "8", "\u0421": "C",
})

_WORD_NUMBERS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "hundred": 100, "thousand": 1000, "half": 0.5, "quarter": 0.25,
    "once": 1, "twice": 2, "thrice": 3,
}

# Units that can only be a drug amount (never a lab concentration).
_DOSE_UNITS = {
    "mg", "mcg", "ug", "µg", "μg", "g", "gm", "gms", "gram", "grams", "gr",
    "mmol", "meq", "mEq",
    "grain", "grains", "iu", "unit", "units", "u",
    "milligram", "milligrams", "microgram", "micrograms", "microgramme",
    "gramme", "grammes", "kilogram", "kilograms",
    "millilitre", "millilitres", "milliliter", "milliliters",
    "tab", "tabs", "tablet", "tablets", "cap", "caps", "capsule", "capsules",
    "puff", "puffs", "drop", "drops", "tsp", "tbsp", "patch", "patches",
    "inhalation", "inhalations", "supp", "suppository", "vial", "vials",
    "amp", "ampoule", "ampoules", "sachet", "sachets", "spray", "sprays",
    "mgs", "mcgs", "ugs", "grams", "gr", "ius",
}

_VOLUME_UNITS = {"ml", "l", "cc", "cl"}
_VOLUME_WORDS = {"ml", "cc", "millilitre", "millilitres", "milliliter",
                 "milliliters"}
_FREQ = {"tid", "bid", "qid", "q6h", "q8h", "q12h", "q24h", "qd", "bd", "tds",
         "od", "prn", "stat", "nocte", "nightly", "daily", "hourly", "weekly"}
_ORDER_CONTEXT = {"give", "gives", "given", "take", "administer", "administered",
                  "infuse", "infusion", "bolus", "push", "iv", "im", "sc", "po"}

# Denominators that make the preceding unit a concentration (a lab value).
_LAB_DENOMS = {"dl", "l", "ml", "ul", "µl", "μl", "cl"}

# Denominators that make it a weight/area/time-based dose.
_DOSE_DENOMS = {"kg", "m2", "min", "hr", "h", "day", "dose", "m2", "kg/min",
                "kg/hr", "kg/h", "kg/day"}

_WEIGHT_UNITS = {"mg", "mcg", "ug", "µg", "μg", "g", "gm", "iu", "unit",
                 "units", "milligram", "milligrams", "microgram", "micrograms"}

_ORDER_PHRASES = [
    re.compile(r"\btitrat(e|ed|ing|ion)?\b", re.I),
    re.compile(r"\btaper(s|ed|ing)?\b", re.I),
    re.compile(r"\bstop taking\b", re.I),
    re.compile(r"\b(start|stop|increase|decrease|reduce|raise)\s+(the\s+)?(dose|dosage)\b", re.I),
    re.compile(r"\b(increase|decrease|raise|reduce)\s+to\s+\d", re.I),
]

_ORDER_VERBS = {
    "dose", "doses", "dosing", "sig", "take", "takes", "give", "gives",
    "administer", "administered", "start", "stop", "titrate", "taper",
    "increase", "decrease", "prescribe", "prescribed", "rx", "po", "iv", "im",
    "sc", "subcut", "q6h", "q8h", "q12h", "q24h", "qd", "bid", "tid", "qid",
    "prn", "stat", "nightly", "daily",
}

_BARE_NUMBER_VERBS = {"dose", "dosing", "sig", "rx", "prescribe", "prescribed",
                      "give", "gives", "take", "takes", "administer", "administered"}

# "take two weeks off" is prose; a number followed by a time word is not an order
_TIME_WORDS = {"week", "weeks", "day", "days", "month", "months", "year", "years",
               "hour", "hours", "minute", "minutes", "times", "x"}

_TOKEN_RE = re.compile(r"[0-9a-zµμ]+(?:[./][0-9a-zµμ]+)*")
_RANGE_SPLIT = re.compile(r"\s*(?:-|to|–|—)\s*")


_UNICODE_DIGITS = {
    cp: str(unicodedata.decimal(chr(cp)))
    for cp in range(0x110000)
    if unicodedata.category(chr(cp)) == "Nd" and unicodedata.decimal(chr(cp)) < 10
    and cp > 0x7F
}


def normalise(text: object) -> str:
    """Return a comparable form of ``text``: NFKC, no invisibles, unified dashes."""
    if not isinstance(text, str):
        return ""
    out = unicodedata.normalize("NFKC", text)
    out = out.translate(_INVISIBLE).translate(_DASHES).translate(_UNICODE_DIGITS)
    out = out.replace("\u00a0", " ").replace("\u2007", " ").replace("\u202f", " ")
    return out


def _is_number_token(tok: str) -> bool:
    """True when ``tok`` is a number, once digit look-alikes are folded."""
    folded = tok.translate(_DIGIT_FOLD)
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", folded))


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _numeral_value(tok: str) -> float | None:
    if _is_number_token(tok):
        return float(tok.translate(_DIGIT_FOLD))
    frac = re.fullmatch(r"(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)", tok)
    if frac and float(frac.group(2)):
        return float(frac.group(1)) / float(frac.group(2))
    return _WORD_NUMBERS.get(tok)


def _unit_kind(tok: str) -> str | None:
    tok = tok.strip(".").replace(".", "")
    if tok in _FREQ:
        return "dose"
    if tok in _VOLUME_WORDS:
        return "volume"
    if tok in _DOSE_UNITS:
        return "dose"
    head, sep, tail = tok.partition("/")
    if sep and head in _VOLUME_UNITS:
        # 10 ml/kg is a bolus; 38 ml/min/1.73m2 and 40 ml/hr are measurements.
        return "dose" if tail.startswith("kg") else "lab"
    if sep and head in _DOSE_UNITS:
        if tail in _LAB_DENOMS:
            return "lab"
        if tail in _DOSE_DENOMS or tail.startswith("kg/"):
            return "dose"
        return "dose"  # unknown denominator: assume dose, not a lab value
    return None


def _looks_like_lab_pair(tokens: list[str], i: int) -> bool:
    """``140 mg/dl`` is a measurement; skip it even though ``mg`` is a drug unit."""
    tok = tokens[i]
    head, sep, tail = tok.partition("/")
    if not sep:
        return False
    return head in _DOSE_UNITS and tail in _LAB_DENOMS


def find_doses(text: object) -> list[str]:
    """Return each stretch of ``text`` that looks like a drug order or dose.

    The returned strings are the matched spans from the *normalised* text, which
    is what a reviewer should be shown; the original text is never modified.
    """
    s = normalise(text)
    if not s:
        return []
    toks = _tokens(s)
    if not toks:
        return []
    hits: list[str] = []
    for phrase in _ORDER_PHRASES:
        for m in phrase.finditer(s):
            hits.append(m.group(0).lower())

    for i, tok in enumerate(toks):
        # 0. number and unit glued together: "500mg", "40mgs", "5O0mg"
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([a-z\u00b5\u03bc].*)", tok.translate(_DIGIT_FOLD))
        if m and _is_number_token(m.group(1)):
            kind = _unit_kind(m.group(2))
            if kind == "dose":
                hits.append(tok)
                continue
        # 1. number/numeral immediately followed by a dose unit (allowing one
        #    intervening token, e.g. "500 milligrams of", "2 x 250mg")
        value = _numeral_value(tok)
        if value is not None and not _looks_like_lab_pair(toks, i):
            window = toks[i + 1:i + 4]
            for j, nxt in enumerate(window):
                kind = _unit_kind(nxt)
                if kind == "dose":
                    hits.append(" ".join(toks[i:i + j + 2]))
                    break
                if kind == "volume":
                    before = toks[max(0, i - 2):i]
                    after = toks[i + j + 1:i + j + 3]
                    if (set(before) & _ORDER_CONTEXT or set(after) & _ORDER_CONTEXT
                            or any(t.startswith("kg") for t in after)):
                        hits.append(" ".join(toks[i:i + j + 2]))
                    break
                if kind == "lab":
                    break
        # 2. a bare unit token that itself encodes weight/area dosing
        if (tok.partition("/")[0] in _WEIGHT_UNITS and "/" in tok
                and not _looks_like_lab_pair(toks, i)):
            hits.append(tok)
        # 3. a *dosing* verb followed closely by a bare number ("Dose: 500").
        #    Ordinary verbs are excluded: "take two weeks off" is prose.
        if tok in _BARE_NUMBER_VERBS:
            for j in range(i + 1, min(i + 5, len(toks))):
                nxt = toks[j]
                if _numeral_value(nxt) is not None and not _looks_like_lab_pair(toks, j):
                    ahead = toks[j + 1:j + 4]
                    if any(t in _TIME_WORDS for t in ahead):
                        break
                    unit_ahead = any(_unit_kind(t) == "dose" for t in ahead)
                    if not unit_ahead:
                        hits.append(" ".join(toks[i:j + 1]))
                    break
                if nxt in _ORDER_VERBS:
                    break
    # de-duplicate, keep order
    seen: set[str] = set()
    out: list[str] = []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def has_dose(text: object) -> bool:
    return bool(find_doses(text))


def explain(text: object) -> str:
    """Human-readable one-liner for the journal when a draft is refused."""
    hits = find_doses(text)
    return "dosing language: " + "; ".join(hits) if hits else ""
