"""bom_order.py — The orders the BOM can be shown in, shared by both UIs. No Qt imports."""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from pcb_model import NO_COMMENT, BomEntry

DEFAULT_ORDER = "designator"
REMAINING = "remaining"  # the only one that depends on what is placed

# Mirrored by the options of #bom-order in web/index.html
ORDERS = {
    DEFAULT_ORDER: "Designator",
    "assembly": "Assembly order",
    "quantity": "Quantity",
    "name": "Name / value",
    "part_number": "Part number",
    REMAINING: "Remaining",
}

# The assembly order: lowest parts first, so that nothing tall is in the way of what is
# still to be placed. The board file has no heights, so this goes by the letters of the
# designator and by words in the footprint name, description and comment. Edit it to suit
# the way you build.
#
# The first rule that fits a part gives its rank, and the lowest rank is assembled first.
#   rank  designator letters ("" for any)       regular expression, ignoring case ("" for any)
ASSEMBLY_RULES: tuple[tuple[int, str, str], ...] = (
    # What the part is made for says more than its designator
    (100, "",                                   r"through[- ]?hole|\btht\b|\bdip-?\d|\bpdip|\bto-?(92|220|247)\b"),
    # Nothing to fit, as a rule
    (110, "TP SB FID NT",                       r""),
    # Tall parts that share their letters with low ones
    (80,  "C",                                  r"electrolytic|\bcap_?ae|\bcap_eee|super ?cap"),
    (80,  "D DS",                               r"\bdisplay\b|\blcd\b|\boled\b"),
    (80,  "U IC",                               r"wroom|wrover|esp32-\w+-mini"),
    # By designator
    (10,  "R RN RA RP TH NTC PTC",              r""),
    (20,  "C",                                  r""),
    (30,  "FB F D DS LED ZD TVS",               r""),
    (35,  "L",                                  r""),
    (40,  "Q TR M",                             r""),
    (50,  "U IC PS VR REG",                     r""),
    (60,  "Y X XTAL OSC",                       r""),
    (80,  "MD MOD A T K RL RV POT BZ LS LCD",   r""),
    (85,  "S SW BTN KEY",                       r""),
    (90,  "J P CN CON CONN JP USB ANT BT BAT",  r""),
    (95,  "H MH MP SC",                         r""),  # spacers and other hardware
)
_OTHER_RANK = 70  # after the usual small parts, before the tall ones

_RULES = [(rank, frozenset(letters.split()), re.compile(pattern, re.IGNORECASE))
          for rank, letters, pattern in ASSEMBLY_RULES]


def assembly_rank(entry: BomEntry) -> int:
    """When to assemble a BOM row, by ASSEMBLY_RULES."""
    letters = re.match(r"[A-Za-z]*", entry.designators[0].strip())[0].upper()
    text = "\n".join((entry.footprint, entry.description, entry.comment))
    return next((rank for rank, prefixes, pattern in _RULES
                 if (not prefixes or letters in prefixes) and pattern.search(text)), _OTHER_RANK)


def _text_key(text: str) -> tuple:
    """Sorts 2k before 10k, and blanks last."""
    text = "" if text == NO_COMMENT else text.strip().lower()
    # Alternately text and numbers, so that like is compared with like
    return not text, [int(s) if i % 2 else s for i, s in enumerate(re.split(r"(\d+)", text))]


_KEYS: dict[str, Callable[[BomEntry], object]] = {
    "assembly": lambda e: (assembly_rank(e), -e.quantity),
    "quantity": lambda e: -e.quantity,
    "name": lambda e: _text_key(e.comment),
    "part_number": lambda e: _text_key(e.part_number),
}


def ordered(bom: Sequence[BomEntry], order: str,
            to_place: Callable[[BomEntry], int]) -> list[BomEntry]:
    """The rows of a BOM, given in designator order, in another of ORDERS. Rows that rank
    the same stay in designator order. to_place: how many parts of a row remain."""
    key = (lambda e: -to_place(e)) if order == REMAINING else _KEYS.get(order)
    return sorted(bom, key=key) if key else list(bom)


def positions(bom: Sequence[BomEntry]) -> list[dict[str, int]]:
    """For each row of a BOM in designator order, its place in each of the other orders
    but REMAINING. The browser sorts by these, so that the rules are only here."""
    result: list[dict[str, int]] = [{} for _ in bom]
    for order, key in _KEYS.items():
        keys = [key(entry) for entry in bom]
        for place, row in enumerate(sorted(range(len(bom)), key=keys.__getitem__)):
            result[row][order] = place
    return result
