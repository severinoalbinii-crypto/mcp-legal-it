"""Regex per cercare una frase nei titoli senza badare ad articoli, preposizioni e singolare/plurale.

La sintassi resta nel sottoinsieme accettato da REGEX di Virtuoso (CELLAR).
"""

import re

# Articles and prepositions: the same subject is "valutazione di impatto ambientale" in one
# title and "valutazione dell'impatto ambientale" in the next.
_CONNECTIVES = (
    "di|del|della|delle|dei|degli|dello|a|al|alla|alle|ai|agli|allo|da|dal|dalla|dalle|dai|dagli|dallo|"
    "in|nel|nella|nelle|nei|negli|nello|con|per|su|sul|sulla|sulle|sui|sugli|sullo|"
    "il|lo|la|i|gli|le|un|una|uno|e|ed"
)
_CONNECTIVE_WORD = re.compile(rf"(?:{_CONNECTIVES})")
_ELISION = re.compile(r"^(?:[a-z]*l|un|d)['’](?=.)")
#: What may stand between two words of a phrase, in the SPARQL regex.
_PHRASE_GAP = f" +(({_CONNECTIVES}) +|([a-z]*l|un|d)('|’) *)*"
_FINAL_VOWEL = re.compile(r"(?:h?i?[aeo]|h?i)$")


def phrase_words(term: str) -> list[str]:
    """The words of `term` without articles and prepositions ([term] if nothing else is left)."""
    words = [_ELISION.sub("", w) for w in term.split()]
    return [w for w in words if not _CONNECTIVE_WORD.fullmatch(w)] or [term]


def inflected_stem(word: str) -> str:
    """The word without the vowel that marks singular or plural; "" when it has none to drop."""
    stem = _FINAL_VOWEL.sub("", word)
    return stem if word.isalpha() and stem != word and len(stem) >= 4 else ""


def word_pattern(word: str) -> str:
    """Regex for a word of a phrase, singular or plural ("clausola abusiva", "clausole abusive")."""
    stem = inflected_stem(word)
    return f"{stem}(h?i?[aeo]|h?i)" if stem else re.escape(word)


def phrase_pattern(words: list[str]) -> str:
    """Regex for the words in this order, whatever articles and prepositions stand between them."""
    return _PHRASE_GAP.join(word_pattern(w) for w in words)
