"""Lawyer names inside generated documents."""

import re
from dataclasses import dataclass

# One singular «avvocato» title: "Avv.", "avv", "Avv.to", "Avvocato", "Avvocata". "Avv.ssa" is kept apart because it stays as written.
_TITOLO = re.compile(r"^(?:(?:avvocat(?:o|a|essa)\b|avv\.?\s?ssa\b\.?|avv\.?t[oa]\b\.?|avv\.|avv\b)\s*)+", re.IGNORECASE)
_TITOLO_SSA = re.compile(r"^(?:avv(?:\.|ocat[oa])?\s*)*?avv\.?\s?ssa\b", re.IGNORECASE)
_TITOLO_PLURALE = re.compile(r"^(?:avv\.?\s?ti\b\.?|avvocati\b)\s*", re.IGNORECASE)
# "Prof. Avv. Rossi": the title is already there, after another one.
_TITOLO_ALTROVE = re.compile(r"^(?:(?:prof|dott|dr|on)\w*\.?(?:\s*ssa\.?)?\s*)+avv(?:\.|ocat|\b)", re.IGNORECASE)
# A title that is feminine in itself. The gender is never guessed from the first name.
_FEMMINILE = re.compile(
    r"^(?:(?:avv|prof|dott|dr|on)\w*\.?\s*)*?(?:avvocat(?:a|essa)|avv\.?ta|(?:avv|prof|dott|dr)(?:\.\s?|\s)?ssa|professoressa|dottoressa)\b",
    re.IGNORECASE,
)
_PLURALE_ALTROVE = re.compile(r"^(?:(?:prof|dott|dr|on)\w*\.?\s*)+(?:avv\.?\s?ti\b|avvocati\b)", re.IGNORECASE)

_ARTICOLI = {
    "": {"l'": "l'", "il": "il ", "la": "la ", "gli": "gli ", "i": "i "},
    "a": {"l'": "all'", "il": "al ", "la": "alla ", "gli": "agli ", "i": "ai "},
    "da": {"l'": "dall'", "il": "dal ", "la": "dalla ", "gli": "dagli ", "i": "dai "},
}


def senza_titolo_avv(nome: str) -> str:
    """`nome` without a leading «Avv.», for a sentence that already writes the title."""
    return _TITOLO.sub("", nome.strip())


def con_titolo_avv(nome: str) -> str:
    """`nome` preceded by «Avv.» exactly once, whether or not the caller already wrote the title."""
    nome = nome.strip()
    if _TITOLO_ALTROVE.match(nome):
        return nome
    if _TITOLO_PLURALE.match(nome):
        return f"Avv.ti {_TITOLO_PLURALE.sub('', nome)}".rstrip()
    titolo = "Avv.ssa" if _TITOLO_SSA.match(nome) else "Avv."
    return f"{titolo} {senza_titolo_avv(nome)}".rstrip()


@dataclass(frozen=True)
class Legale:
    """The lawyer(s) of a deed, with what the sentence around the name must agree with.

    Only the titles written by the caller count: «Avv. Anna Bianchi» reads in the masculine form, as the
    templates always did, while «Avv.ssa» or «Prof.ssa Avv.» is feminine and «Avv.ti» is plural.
    """

    nome: str

    def __str__(self) -> str:
        return con_titolo_avv(self.nome)

    @property
    def plurale(self) -> bool:
        nome = self.nome.strip()
        return bool(_TITOLO_PLURALE.match(nome) or _PLURALE_ALTROVE.match(nome))

    @property
    def femminile(self) -> bool:
        return not self.plurale and bool(_FEMMINILE.match(self.nome.strip()))

    def concorda(self, singolare: str, plurale: str, femminile: str | None = None) -> str:
        """The form that agrees with the lawyer(s); the feminine one defaults to `singolare`."""
        if self.plurale:
            return plurale
        return femminile if self.femminile and femminile is not None else singolare

    def con(self, preposizione: str = "") -> str:
        """The name after its article («l'Avv.», «il Prof. Avv.»), or after 'a' / 'da' joined to it."""
        testo = str(self)
        vocale = testo[:1].lower() in "aeiou"
        if self.plurale:
            articolo = "gli" if vocale else "i"
        elif vocale:
            articolo = "l'"
        else:
            # The article agrees with the first title: «la Prof.ssa Avv.»
            articolo = "la" if self.femminile else "il"
        return _ARTICOLI[preposizione][articolo] + testo

    @property
    def sottoscritto(self) -> str:
        return self.concorda("Il sottoscritto", "I sottoscritti", "La sottoscritta")
