"""Lawyer names inside generated documents."""

import re

_TITOLO = re.compile(r"^(?:(?:avvocat(?:o|a|essa)\b|avv\.?t[oa]\b\.?|avv\.|avv\b)\s*)+", re.IGNORECASE)
# "Avv.ti Rossi e Verdi", "Prof. Avv. Rossi": the title is already there, and not at the front or not singular.
_TITOLO_ALTROVE = re.compile(
    r"^(?:avv\.?ti\b|avvocati\b|(?:(?:prof|dott|dr|on)\w*\.?(?:\s*ssa\.?)?\s*)+avv(?:\.|ocat|\b))", re.IGNORECASE
)


def senza_titolo_avv(nome: str) -> str:
    """`nome` without a leading «Avv.», for a sentence that already writes the title."""
    return _TITOLO.sub("", nome.strip())


def con_titolo_avv(nome: str) -> str:
    """`nome` preceded by «Avv.» exactly once, whether or not the caller already wrote the title."""
    nome = nome.strip()
    if _TITOLO_ALTROVE.match(nome):
        return nome
    return f"Avv. {senza_titolo_avv(nome)}".rstrip()
