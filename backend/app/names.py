"""Lightweight Devanagari/Tamil -> Latin phonetic key for cross-script deduplication and search.

Ensures "विकास" and "Vikas", or "राम सप्लायर्स" and "Ram Suppliers", resolve to the same
shop customer or supplier without requiring external transliteration libraries.
"""
import re

_DEVANAGARI_VOWELS = {
    "अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}
_DEVANAGARI_MATRAS = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
    "्": "",  # halant suppresses inherent 'a'
}
_DEVANAGARI_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क़": "k", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f",
}
_DEVANAGARI_MODIFIERS = {"ं": "n", "ँ": "n", "ः": "h", "़": ""}

_TAMIL_VOWELS = {
    "அ": "a", "ஆ": "a", "இ": "i", "ஈ": "i", "உ": "u", "ஊ": "u",
    "எ": "e", "ஏ": "e", "ஐ": "ai", "ஒ": "o", "ஓ": "o", "ஔ": "au",
}
_TAMIL_MATRAS = {
    "ா": "a", "ி": "i", "ீ": "i", "ு": "u", "ூ": "u",
    "ெ": "e", "ே": "e", "ை": "ai", "ொ": "o", "ோ": "o", "ௌ": "au",
    "்": "",
}
_TAMIL_CONSONANTS = {
    "க": "k", "ங": "ng", "ச": "s", "ஜ": "j", "ஞ": "ny", "ட": "t", "ண": "n",
    "த": "t", "ந": "n", "ன": "n", "ப": "p", "ம": "m", "ய": "y", "ர": "r",
    "ற": "r", "ல": "l", "ள": "l", "ழ": "zh", "வ": "v", "ஶ": "sh", "ஷ": "sh",
    "ஸ": "s", "ஹ": "h",
}


def _transliterate(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in _DEVANAGARI_CONSONANTS:
            out.append(_DEVANAGARI_CONSONANTS[ch])
            if nxt in _DEVANAGARI_MATRAS:
                out.append(_DEVANAGARI_MATRAS[nxt])
                i += 2
                continue
            # Add inherent 'a' unless at word end (Hindi schwa deletion).
            if nxt and (nxt in _DEVANAGARI_CONSONANTS or nxt in _DEVANAGARI_VOWELS or nxt in _DEVANAGARI_MODIFIERS):
                out.append("a")
        elif ch in _DEVANAGARI_VOWELS:
            out.append(_DEVANAGARI_VOWELS[ch])
        elif ch in _DEVANAGARI_MODIFIERS:
            out.append(_DEVANAGARI_MODIFIERS[ch])
        elif ch in _TAMIL_CONSONANTS:
            out.append(_TAMIL_CONSONANTS[ch])
            if nxt in _TAMIL_MATRAS:
                out.append(_TAMIL_MATRAS[nxt])
                i += 2
                continue
            if nxt and (nxt in _TAMIL_CONSONANTS or nxt in _TAMIL_VOWELS):
                out.append("a")
        elif ch in _TAMIL_VOWELS:
            out.append(_TAMIL_VOWELS[ch])
        else:
            out.append(ch.lower())
        i += 1
    return "".join(out)


def phonetic_key(name: str) -> str:
    """Return a canonical lowercase alphanumeric phonetic key for cross-script matching."""
    latin = _transliterate(name.strip().lower())
    # Normalize common Hindi/English spelling variations (v/w, sh/s, ee/i, oo/u, double letters).
    latin = re.sub(r"[^a-z0-9\s]", " ", latin)
    latin = latin.replace("w", "v").replace("ee", "i").replace("oo", "u").replace("aa", "a")
    latin = re.sub(r"(.)\1+", r"\1", latin)
    return " ".join(latin.split())


def _has_indic(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097F" or "\u0B80" <= ch <= "\u0BFF" for ch in text)


def _consonant_skeleton(key: str) -> list[str]:
    return [re.sub(r"[aeiouy]", "", word) for word in key.split()]


def names_match(a: str, b: str) -> bool:
    ka, kb = phonetic_key(a), phonetic_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    # Cross-script loanwords (e.g. "Ram Suppliers" vs "राम सप्लायर्स") share identical consonant skeletons.
    if _has_indic(a) != _has_indic(b):
        sa, sb = _consonant_skeleton(ka), _consonant_skeleton(kb)
        if len(sa) == len(sb) and all(len(x) >= 2 and x == y for x, y in zip(sa, sb)):
            return True
    return False


def name_contains(haystack: str, query: str) -> bool:
    kh, kq = phonetic_key(haystack), phonetic_key(query)
    return bool(kq) and (kq in kh or query.strip().lower() in haystack.strip().lower())
