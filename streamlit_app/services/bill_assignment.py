"""
services/bill_assignment.py

Decides who a sales invoice is credited to in "Target vs Achievement":

  * FREE STOCK order -> nobody's sale: always the "FREE STOCK" category.
  * B2B order        -> the "B2B" category, unless the invoice is in the name of
                        one of B2B_KEEP_PEOPLE, who keep their B2B invoices.
  * anything else    -> the invoice's own Sales Executive.

The order is found by Sales Order No <-> GODREJ SO NO. Only the credit moves;
the month's total is never changed. Keep in step with ``assignBills`` in the
ordering app (4s-orders/index.html).
"""
from __future__ import annotations

import re

import pandas as pd

from services.invoice_email_import import (
    _canon_col,
    _find_so_col,
    _iter_order_sheets,
    _normalize_so,
    _so_tokens,
)

CAT_B2B = "B2B"
CAT_FREE_STOCK = "FREE STOCK"
BILL_CATEGORIES = (CAT_B2B, CAT_FREE_STOCK)

# Each tuple is ONE person under different names.
B2B_KEEP_PEOPLE = (("NAZRIN", "NAZREEN"), ("SKS", "SUBRAT"), ("BKD", "BIREN"))

_TYPE_COLS = {"ORDERTYPE", "B2CB2B", "B2BB2C", "ORDERCATEGORY"}


def keep_group(name) -> "tuple[str, ...] | None":
    """The B2B_KEEP_PEOPLE entry a salesperson name belongs to, if any."""
    words = [re.sub(r"[^A-Z]", "", w) for w in str(name).upper().split()]
    words = [w for w in words if w]
    words.append("".join(words))
    return next((g for g in B2B_KEEP_PEOPLE if any(a in words for a in g)), None)


def canonical_person(name, known_names=()) -> str:
    """Upper-case name, with the two names of one person folded into one: the
    spelling used in ``known_names`` (the targets sheet) when it has one."""
    group = keep_group(name)
    if group is None:
        return str(name).strip().upper()
    known = sorted(str(k).strip().upper() for k in known_names if keep_group(k) == group)
    return known[0] if known else group[0]


def classify_orders(so_numbers) -> dict[str, str]:
    """{normalized SO: "B2B" | "FREE STOCK"} for the SOs whose order is so marked.

    Reads ORDER TYPE (ordering app) and B2B/B2C + FREE STOCK (older tabs). The
    FREE STOCK column is per item line, so an order counts as free stock through
    it only when every one of its lines is flagged.
    """
    wanted = {_normalize_so(s) for s in so_numbers} - {""}
    if not wanted:
        return {}
    b2b: set[str] = set()
    free: set[str] = set()
    flagged: set[str] = set()
    unflagged: set[str] = set()

    for _name, raw in _iter_order_sheets():
        cols = [str(c).strip().upper() for c in raw.columns]
        so_col = _find_so_col(cols)
        if so_col is None:
            continue
        type_ix = [i for i, c in enumerate(cols) if _canon_col(c) in _TYPE_COLS]
        flag_ix = [i for i, c in enumerate(cols) if _canon_col(c) == "FREESTOCK"]
        so_vals = raw.iloc[:, cols.index(so_col)]
        for pos, so_val in enumerate(so_vals):
            hit = _so_tokens(so_val) & wanted
            if not hit:
                continue
            types = [str(raw.iat[pos, i]).strip().upper() for i in type_ix]
            if any(t == CAT_FREE_STOCK for t in types):
                free |= hit
            if any(t.startswith(CAT_B2B) for t in types):
                b2b |= hit
            if any(str(raw.iat[pos, i]).strip().upper() == CAT_FREE_STOCK for i in flag_ix):
                flagged |= hit
            else:
                unflagged |= hit

    out = {so: CAT_B2B for so in b2b}
    out.update({so: CAT_FREE_STOCK for so in free | (flagged - unflagged)})
    return out


def assign_bills(df: pd.DataFrame, known_names=()) -> pd.Series:
    """Who each invoice row of a SALE INVOICE sheet is credited to. Expects a
    "SALES PERSON" column; "Sales Order No" is used to find the order."""
    people = df["SALES PERSON"]
    if "Sales Order No" in df.columns:
        sos = df["Sales Order No"]
    else:
        sos = pd.Series("", index=df.index)
    kinds = classify_orders(sos.tolist())

    def _one(person, so):
        kind = kinds.get(_normalize_so(so), "")
        if kind == CAT_FREE_STOCK or (kind == CAT_B2B and keep_group(person) is None):
            return kind
        return canonical_person(person, known_names)

    return pd.Series([_one(p, s) for p, s in zip(people, sos)], index=df.index, dtype=object)
