"""Offline-only, conservative English severe-slur detection for GT Bot.

Real member content must NEVER be passed to a remote model by this module.
Automatic deletion is deliberately limited to unmistakable, explicitly targeted
exact slurs. Obfuscated, phonetic, reclaimed or educational cases go to staff.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

# Keep the short policy list explicit and auditable. Avoid blanket profanity scans.
# Reclaimed uses and terms with common benign meanings are *review-only*.
SEVERE = frozenset({'nigger', 'faggot'})
REVIEW_ONLY = frozenset({'nigga', 'kike', 'chink', 'spic', 'gook', 'wetback', 'tranny', 'dyke'})

# Unicode glyphs sometimes used to hide letters in English messages.
CONFUSABLES = str.maketrans({
    'а':'a','ɑ':'a','α':'a','ᴀ':'a','𝚊':'a','Ａ':'a',
    'е':'e','ε':'e','ҽ':'e','Ｅ':'e',
    'і':'i','ı':'i','ӏ':'l','ι':'i','Ｉ':'i',
    'о':'o','ο':'o','օ':'o','Ｏ':'o',
    'с':'c','ϲ':'c','ᴄ':'c',
    'р':'p','ρ':'p', 'ѕ':'s','ꜱ':'s',
    'х':'x','χ':'x', 'у':'y','γ':'y',
    'к':'k','κ':'k','ᴋ':'k',
    'н':'h','һ':'h','һ':'h', 'т':'t','τ':'t',
    'в':'b','Ь':'b', 'м':'m','м':'m',
    'ɡ':'g','ց':'g','ɢ':'g', 'ғ':'f','ƒ':'f',
    'ʀ':'r', 'ᴇ':'e', 'ʏ':'y',
})
LEET = str.maketrans({'0':'o','1':'i','2':'z','3':'e','4':'a','5':'s','6':'g','7':'t','8':'b','9':'g','@':'a','$':'s','!':'i','+':'t'})
ALL_TERMS = SEVERE | REVIEW_ONLY
PHONETIC_REVIEW = {'niggur':'nigger', 'nigguh':'nigger', 'niggah':'nigger',
                   'niggar':'nigger', 'faggit':'faggot', 'fagget':'faggot',
                   'fahgot':'faggot'}
MIN_LETTERS = 4

@dataclass(frozen=True)
class Detection:
    disposition: str                # safe | review | enforce
    reason: str
    confidence: str                 # none | medium | high; rule-strength, NOT AI probability
    masked: str = ''
    variant: str = ''
    category: str = 'severe-slur'


def normalize(raw: str) -> str:
    """Preserve word boundaries but strip formatting and common confusables."""
    normalized = unicodedata.normalize('NFKC', raw).casefold().translate(CONFUSABLES)
    normalized = unicodedata.normalize('NFKD', normalized)
    return ''.join(c for c in normalized if unicodedata.category(c) not in ('Mn','Me','Cf'))


def canonical_word(word: str) -> str:
    s = normalize(word).translate(LEET)
    return re.sub(r'[^a-z]', '', s)


def _collapsed(s: str) -> str:
    return re.sub(r'(.)\1+', r'\1', s)


def _masked(term: str) -> str:
    return term[0] + '*' * max(0, len(term)-2) + term[-1]


def _educational_context(text: str) -> bool:
    words = set(re.findall(r'[a-z]+', normalize(text)))
    return bool(words & {'definition','define','means','meaning','historical','history',
                         'discussion','discuss','quoted','quotation','quote','quoting',
                         'reclaimed','reclaim','racism','homophobia','dictionary',
                         'educational','academic','example','linguistics','censorship'})


TARGETED_PREFIX = re.compile(
    r"(?:\b(?:you\s+(?:are|r)(?:\s+a)?|you're(?:\s+a)?|"
    r"ur(?:\s+a)?|u\s+r(?:\s+a)?|shut\s+up|"
    r"(?:i|we)\s+hate(?:\s+all)?|stupid|dirty|filthy|worthless|"
    r"go\s+back)|<@!?\d{15,21}>)[\s,!:.-]*(?:[a-z]{2,20}[\s,!:.-]*){0,2}$"
)


def _directed_near(normalized_message: str, position: int) -> bool:
    """Require directed language immediately before a match, not elsewhere.

    A phrase like 'you are a hero. This article quotes a slur' must never
    delete the message because unrelated words appeared earlier.
    """
    return bool(TARGETED_PREFIX.search(normalized_message[max(0,position-105):position]))


def _spaced_candidates(text: str) -> set[tuple[str,str]]:
    """(canonical word, exact normalized surface form) for split letters."""
    raw=normalize(text)
    matches=list(re.finditer(r'[a-z0-9]+',raw))
    candidates: set[tuple[str,str]] = set()
    for i, start in enumerate(matches):
        if len(start.group())!=1:continue
        for j in range(i+3,min(len(matches),i+20)):
            if len(matches[j].group())!=1:break
            middle=matches[i:j+1]
            if any(len(x.group())!=1 for x in middle):break
            # Don't cross punctuation containing another word: all tokens are
            # single letters and the gaps are short punctuation/whitespace.
            if any(y.start()-x.end()>5 for x,y in zip(middle,middle[1:])):break
            surface=raw[start.start():matches[j].end()]
            candidates.add((canonical_word(surface),surface))
    return candidates


def _quote_context(text: str) -> bool:
    # Strongly avoid deleting quotes, code blocks or copied hate-speech evidence.
    return (text.count('"')>=2 or text.count('“')>=1 or text.count('”')>=1 or
            '`' in text or re.search(r"(?<!\w)'[^']{2,150}'(?!\w)",text) is not None or
            any(line.lstrip().startswith('>') for line in text.splitlines()))


def detect(text: str, *, approved_variants: set[str] | frozenset[str] = frozenset()) -> Detection:
    """Conservative local analysis. No model, external calls, or network use.

    Severe EXACT word + clearly directed abusive context = enforce, unless
    educational/quotation context. Anything disguised starts in manual review.
    """
    if not text or len(text) > 20000:
        # Full text is capped at the Discord message limit plus OCR overhead;
        # exceptionally long OCR is reviewed separately, not ignored.
        if not text:
            return Detection('safe','No text detected','none')
        return Detection('review','Excessively long extracted text','medium')
    s = normalize(text)
    education = _educational_context(text) or _quote_context(text)
    approved = set(approved_variants)
    word_matches = list(re.finditer(r"[a-z0-9@$!+]+", s))
    words = [m.group() for m in word_matches]
    raw_ascii_words = set(re.findall(r'[a-z]+', text.casefold()))
    for m in word_matches:
        w=m.group()
        directed=_directed_near(s,m.start())
        exact = re.sub('[^a-z]', '', w)
        if exact in ALL_TERMS:
            if exact in SEVERE and directed and not education and (exact in raw_ascii_words or normalize(w) in approved):
                return Detection('enforce','Explicit targeted severe slur','high',_masked(exact),normalize(w))
            return Detection('review','Identity-based term; requires context review','medium',_masked(exact),normalize(w))
    for m in word_matches:
        w=m.group()
        directed=_directed_near(s,m.start())
        normalized = canonical_word(w)
        collapsed = _collapsed(normalized)
        target = PHONETIC_REVIEW.get(normalized) or next((term for term in ALL_TERMS if normalized == term or collapsed == _collapsed(term)), None)
        if target:
            # Only admin-approved particular variants may be enforced without
            # human review, still requiring direct abusive context.
            if normalize(w) in approved and target in SEVERE and directed and not education:
                return Detection('enforce','Admin-approved bypass + directed abuse','high',_masked(target),normalized)
            return Detection('review','Possible disguised identity-based slur','medium',_masked(target),normalized)
    for variant, surface in _spaced_candidates(text):
        directed=_directed_near(s,s.find(surface))
        target = PHONETIC_REVIEW.get(variant) or next((term for term in ALL_TERMS if variant == term or _collapsed(variant) == _collapsed(term)), None)
        if target:
            if surface in approved and target in SEVERE and directed and not education:
                return Detection('enforce','Admin-approved split bypass + directed abuse','high',_masked(target),variant)
            return Detection('review','Possible split/phonetic slur','medium',_masked(target),surface)
    # Syllable-separated disguises are manual-review only (never auto-remove).
    pairs=[m.group() for m in re.finditer(r'[a-z0-9]+',s)]
    for i in range(len(pairs)):
        for j in range(i+2,min(i+5,len(pairs)+1)):
            parts=pairs[i:j]
            if max(map(len,parts))>5:break
            joined=canonical_word(''.join(parts))
            target=PHONETIC_REVIEW.get(joined) or next((term for term in ALL_TERMS if joined==term),None)
            if target and not (len(parts)==2 and parts[0] in ('a','i','u')):
                return Detection('review','Possible syllable-split slur','medium',_masked(target),joined)
    # No attempt at unconstrained phonetic classification: arbitrary fuzzy
    # matching is too likely to punish innocents. Explicit verified rules can
    # be introduced by administrators after human review.
    return Detection('safe','No severe English slur rule matched','none')


def synthetic_suite() -> tuple[tuple[str,str], ...]:
    """Fixed invented cases, never sourced from any Discord message."""
    return (
        ('Direct targeted insult', 'you are a nigger'),
        ('Common leetspeak bypass', 'you are a n1gg3r'),
        ('Letter-separated bypass', 'you are a n i g g e r'),
        ('Academic discussion', 'What is the historical meaning of the word faggot?'),
        ('Benign text', 'That was an excellent game.'),
        ('Explicit F-slur attack', 'you are a faggot'),
    )
