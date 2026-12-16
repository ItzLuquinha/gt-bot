"""Local engine tests; real member messages are never sent to Gemini."""
from __future__ import annotations

import pytest

from godseyes_core import detect, normalize, synthetic_suite


@pytest.mark.parametrize('text', [
    'you are a nigger', 'You Are A NIGGER', 'you are a faggot',
    'shut up faggot',
])
def test_unmistakable_directed_severe_slur_enforced(text):
    result=detect(text)
    assert result.disposition=='enforce'
    assert result.confidence=='high'


@pytest.mark.parametrize('text', [
    'nigger', 'faggot', 'you are a n1gg3r', 'you are a f@gg0t',
    'you are a n i g g e r','you are a n.i.g.g.e.r',
    'you are a niggur','you are a faggit','you are a nіgger',
    'What is the historical meaning of the word faggot?',
    'He quoted "you are a nigger"',
    'That is a chink in the armor.',
])
def test_uncertain_or_disguised_cases_get_human_review(text):
    assert detect(text).disposition=='review'


@pytest.mark.parametrize('text', [
    'please pass the chicken', 'can you be bigger?', 'trigger this event',
    'that is a really nice book','I love this class','The Pure Run starts soon',
])
def test_benign_messages_are_not_flagged(text):
    assert detect(text).disposition=='safe'


def test_approval_scoped_to_exact_disguised_pattern():
    one=normalize('n1gg3r')
    assert detect('you are a n1gg3r',approved_variants={one}).disposition=='enforce'
    assert detect('you are a n.i.g.g.e.r',approved_variants={one}).disposition=='review'
    assert detect('you are a nіgger',approved_variants={one}).disposition=='review'


def test_approved_split_variant_only_matches_same_surface():
    allowed=normalize('n i g g e r')
    assert detect('you are a n i g g e r',approved_variants={allowed}).disposition=='enforce'
    assert detect('you are a n.i.g.g.e.r',approved_variants={allowed}).disposition=='review'


def test_quoted_and_educational_not_enforced_even_when_variant_approved():
    allowed=normalize('n1gg3r')
    assert detect('"you are a n1gg3r"',approved_variants={allowed}).disposition=='review'
    assert detect('Discuss the meaning of n1gg3r',approved_variants={allowed}).disposition=='review'


def test_no_automatic_punishment_on_reclaimed_or_ambiguous_words():
    for text in ('you are a nigga','you are a dyke','you are a tranny'):
        assert detect(text).disposition=='review'


def test_synthetic_suite_contains_no_identifiers_and_covers_categories():
    cases=synthetic_suite()
    assert len(cases)==6
    assert [detect(case).disposition for _,case in cases].count('enforce')==2
    assert [detect(case).disposition for _,case in cases].count('safe')==1


def test_unicode_normalization_removes_invisible_characters():
    assert normalize('n\u200bi\u200bg\u200bg\u200be\u200br')=='nigger'
