"""
services/create_rpl_service.py

Data layer of the "Create RPL LIST" page (Inventory and Stocks).

Finds every item booked at least MIN_BOOKINGS times in the last WINDOW_MONTHS
months across the Franchise + 4S order tabs listed in SHEET_DETAILS, and keeps
the list in the OPS sheet tab "Create_RPL_list":

    Item Code | Item Description | Category | Booking Frequency | Booking Quantity

Category (Home Furniture / Home Storage / Kreation) comes from the item's
section in the Product Catalogue. Items that are not in the catalogue use the
CATEGORY of their order line, else "Others" (e.g. mattresses).

Booking Frequency = number of different orders the item was booked in
(cancelled items / orders are not counted). Booking Quantity starts at 1 and is
edited by staff; a refresh of the analysis never resets it. Quantity 0 means
"removed": the row stays in the sheet, so that a refresh does not bring the item
back, but the page does not show it.

Rows with a saved frequency below MIN_BOOKINGS can only have been added by hand
from the Product Catalogue, so a refresh always keeps them.
"""
from __future__ import annotations

import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import pandas as pd

from services.delivery_status import is_cancelled

RPL_LIST_SHEET = "Create_RPL_list"
COL_CODE = "Item Code"
COL_DESC = "Item Description"
COL_CAT  = "Category"
COL_FREQ = "Booking Frequency"
COL_QTY  = "Booking Quantity"
LIST_COLUMNS   = [COL_CODE, COL_DESC, COL_CAT, COL_FREQ, COL_QTY]
EXPORT_COLUMNS = [COL_CODE, COL_DESC]

CAT_FURNITURE = "Home Furniture"
CAT_STORAGE   = "Home Storage"
CAT_KREATION  = "Kreation"
CAT_OTHERS    = "Others"
CATEGORIES    = [CAT_FURNITURE, CAT_STORAGE, CAT_KREATION, CAT_OTHERS]

WINDOW_MONTHS = 6
MIN_BOOKINGS  = 2

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
IST = timezone(timedelta(hours=5, minutes=30))

CATALOG_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "visualise_catalog", "catalog.json",
)

_BLANK = {"", "NAN", "NONE", "NAT", "NULL", "NA", "N/A", "-", "--", "0"}


# ── Normalisers ───────────────────────────────────────────────────────────────

def norm_code(v) -> str:
    s = "".join(str("" if v is None else v).split()).upper()
    return "" if s in _BLANK else s


def norm_desc(v) -> str:
    s = " ".join(str("" if v is None else v).split())
    return "" if s.upper() in _BLANK else s


def item_key(code, desc) -> str:
    """Identity of an item: its code, or its description when it has no code."""
    c = norm_code(code)
    return c or "NAME:" + norm_desc(desc).upper()


def categorise(section, desc="") -> str:
    """
    Catalogue section ("Kreation X3 > Filler Panel", "Home Storage > SLIMLINE",
    "Bedroom Furniture > …") or order-sheet CATEGORY ("HF", "HOME STORAGE") →
    one of CATEGORIES. Only the part before ">" counts, so a bed's
    "Bedroom Furniture > BOX STORAGE" stays furniture.
    """
    top = norm_desc(section).split(">")[0].strip().upper()
    name = norm_desc(desc).upper()
    if "KREATION" in top or "KREATION" in name or name.startswith("KREX"):
        return CAT_KREATION
    if "STORAGE" in top or top == "HS":
        return CAT_STORAGE
    if top == "HF" or any(w in top for w in (
            "FURNITURE", "SOFA", "UPMODS", "SEATING", "OCCASIONAL")):
        return CAT_FURNITURE
    return CAT_OTHERS


def parse_order_date(v):
    """dd-mm-yyyy / dd.mm.yy / dd-Mon-yyyy / ISO / Sheets serial → Timestamp or NaT."""
    s = str(v).strip()
    for fmt in ("%d-%m-%Y", "%d.%m.%y", "%d.%m.%Y", "%d-%b-%Y", "%d-%b-%y",
                "%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return pd.Timestamp(datetime.strptime(s, fmt))
        except ValueError:
            pass
    if re.fullmatch(r"\d{5}", s):
        return pd.Timestamp("1899-12-30") + pd.Timedelta(days=int(s))
    d = pd.to_datetime(s, dayfirst=True, errors="coerce")
    if pd.isna(d):
        return pd.NaT
    return d.tz_localize(None) if d.tzinfo else d


def _to_int(v, default: int) -> int:
    n = pd.to_numeric(str(v).replace(",", "").strip(), errors="coerce")
    return default if pd.isna(n) else int(n)


# ── Product Catalogue ─────────────────────────────────────────────────────────

def load_catalogue_items() -> pd.DataFrame:
    """Every item of the Product Catalogue page: Item Code | Item Description | Category | Product."""
    with open(CATALOG_FILE, encoding="utf-8") as fh:
        products = json.load(fh).get("products", [])
    seen: dict[str, dict] = {}
    for p in products:
        for group in p.get("prices", []):
            for it in group.get("items", []):
                code = norm_code(it.get("code")) or norm_code(it.get("ln_code"))
                desc = norm_desc(it.get("name"))
                if code and desc and code not in seen:
                    # Everything the catalogue doesn't file under Kreation or
                    # Home Storage is furniture (beds, sofas, tables, …).
                    cat = categorise(it.get("category"), desc)
                    seen[code] = {COL_CODE: code, COL_DESC: desc,
                                  COL_CAT: CAT_FURNITURE if cat == CAT_OTHERS else cat,
                                  "Product": norm_desc(p.get("name"))}
    return pd.DataFrame(list(seen.values()), columns=[COL_CODE, COL_DESC, COL_CAT, "Product"])


# ── Booking analysis ──────────────────────────────────────────────────────────

def _booked_lines(df: pd.DataFrame, sheet: str) -> pd.DataFrame:
    """One order tab → live booked lines: date, order, code, desc, section."""
    out_cols = ["date", "order", "code", "desc", "section"]
    df = df.copy()
    df.columns = [" ".join(str(c).split()).upper() for c in df.columns]
    df = df.loc[:, ~df.columns.duplicated()].reset_index(drop=True)
    date_col = next((c for c in ("ORDER DATE", "DATE") if c in df.columns), None)
    if df.empty or date_col is None or "PRODUCT NAME" not in df.columns:
        return pd.DataFrame(columns=out_cols)

    # Cancelled / refunded: whole order, single item, or full quantity.
    status_cols = [c for c in df.columns
                   if c in ("ITEM STATUS", "ORDER STATUS", "DELIVERY STATUS",
                            "REMARKS", "CUSTOMER NAME")
                   or c.replace(" ", "").startswith("DELIVERYREMARKS")]
    dead = pd.Series(False, index=df.index)
    for c in status_cols:
        dead |= df[c].map(is_cancelled).astype(bool)
    if "CANCELLED QTY" in df.columns and "QTY" in df.columns:
        cancelled = df["CANCELLED QTY"].map(lambda v: _to_int(v, 0))
        qty = df["QTY"].map(lambda v: max(_to_int(v, 1), 1))
        dead |= cancelled >= qty

    order = df["ORDER NO"].map(norm_desc) if "ORDER NO" in df.columns \
        else pd.Series("", index=df.index)
    out = pd.DataFrame({
        "date": pd.to_datetime(df[date_col].map(parse_order_date)),
        # A line without an order number counts as its own booking.
        "order": [f"{sheet}|{o}" if o else f"{sheet}|row{i}" for i, o in order.items()],
        "code": df["ITEM CODE"].map(norm_code) if "ITEM CODE" in df.columns else "",
        "desc": df["PRODUCT NAME"].map(norm_desc),
        "section": df["CATEGORY"].map(norm_desc) if "CATEGORY" in df.columns else "",
    })
    out = out[~dead]
    return out[(out["code"] != "") | (out["desc"] != "")]


def analyse_bookings(tabs: dict[str, pd.DataFrame], catalogue: pd.DataFrame,
                     today=None) -> pd.DataFrame:
    """
    {tab name: raw order frame} → every item booked in the window with its
    Booking Frequency (all frequencies — callers apply MIN_BOOKINGS).
    """
    today = pd.Timestamp(today or datetime.now(IST).date()).normalize()
    start = today - pd.DateOffset(months=WINDOW_MONTHS)
    parts = [_booked_lines(df, name) for name, df in tabs.items()
             if df is not None and not df.empty]
    parts = [p for p in parts if not p.empty]
    if not parts:
        return pd.DataFrame(columns=EXPORT_COLUMNS + [COL_CAT, COL_FREQ])
    lines = pd.concat(parts, ignore_index=True)
    lines = lines[(lines["date"] >= start) & (lines["date"] < today + pd.Timedelta(days=1))]

    # Some tabs carry no ITEM CODE: take it from an identical description,
    # but only when that description belongs to exactly one code.
    name_to_code: dict[str, str] = {}
    for codes, descs in ((catalogue[COL_CODE], catalogue[COL_DESC]),
                         (lines["code"], lines["desc"])):
        ref = pd.DataFrame({"c": list(codes), "d": [d.upper() for d in descs]})
        ref = ref[(ref["c"] != "") & (ref["d"] != "")].drop_duplicates()
        name_to_code.update(ref.groupby("d")["c"].first()[ref.groupby("d")["c"].size() == 1])
    lines["code"] = [c or name_to_code.get(d.upper(), "")
                     for c, d in zip(lines["code"], lines["desc"])]

    cat_desc = dict(zip(catalogue[COL_CODE], catalogue[COL_DESC]))
    cat_cat  = dict(zip(catalogue[COL_CODE], catalogue[COL_CAT]))
    lines["key"] = [item_key(c, d) for c, d in zip(lines["code"], lines["desc"])]
    rows = []
    for _, g in lines.sort_values("date", kind="stable").groupby("key", sort=False):
        code = g["code"].iloc[0]
        names = g.loc[g["desc"] != "", "desc"]
        desc = names.iloc[-1] if len(names) else cat_desc.get(code, "")
        sections = g.loc[g["section"] != "", "section"]
        rows.append({COL_CODE: code,
                     COL_DESC: desc,
                     COL_CAT: cat_cat.get(code) or categorise(
                         sections.iloc[-1] if len(sections) else "", desc),
                     COL_FREQ: int(g["order"].nunique())})
    return pd.DataFrame(rows, columns=EXPORT_COLUMNS + [COL_CAT, COL_FREQ])


def load_order_tabs() -> tuple[dict[str, pd.DataFrame], list[str]]:
    """All order tabs from SHEET_DETAILS → ({tab: frame}, [tabs that failed])."""
    from services.sheets import get_df
    cfg = get_df("SHEET_DETAILS")
    if cfg is None or cfg.empty:
        raise RuntimeError("The SHEET_DETAILS tab is empty — no order tabs to analyse.")
    cfg = cfg.copy()
    cfg.columns = [str(c).strip().upper() for c in cfg.columns]
    names = [norm_desc(v) for col in ("FRANCHISE_SHEETS", "FOUR_S_SHEETS")
             if col in cfg.columns for v in cfg[col]]
    tabs, failed = {}, []
    for name in dict.fromkeys(n for n in names if n):
        try:
            tabs[name] = get_df(name)
        except Exception as e:
            print(f"[CREATE RPL] Could not read '{name}': {e}")
            failed.append(name)
    return tabs, failed


# ── The saved list ────────────────────────────────────────────────────────────

def clean_list(df: pd.DataFrame) -> pd.DataFrame:
    """Sheet values → typed, de-duplicated list sorted by frequency."""
    df = df.copy()
    for c in LIST_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    df = df[LIST_COLUMNS]
    df[COL_CODE] = df[COL_CODE].map(norm_code).astype(object)
    df[COL_DESC] = df[COL_DESC].map(norm_desc).astype(object)
    known = {c.upper(): c for c in CATEGORIES}
    df[COL_CAT] = [known.get(norm_desc(v).upper(), "") for v in df[COL_CAT]]
    df[COL_CAT] = df[COL_CAT].astype(object)
    df[COL_FREQ] = [max(_to_int(v, 0), 0) for v in df[COL_FREQ]]
    df[COL_QTY]  = [max(_to_int(v, 1), 0) for v in df[COL_QTY]]
    df = df[(df[COL_CODE] != "") | (df[COL_DESC] != "")]
    keys = pd.Series([item_key(c, d) for c, d in zip(df[COL_CODE], df[COL_DESC])],
                     index=df.index, dtype=object)
    df = df[~keys.duplicated()]
    return df.sort_values([COL_FREQ, COL_DESC], ascending=[False, True],
                          kind="stable").reset_index(drop=True)


def active_items(df: pd.DataFrame) -> pd.DataFrame:
    """The items to show: everything not removed (quantity 0). Keeps the index."""
    return df[df[COL_QTY] > 0]


def merge_list(saved: pd.DataFrame, booked: pd.DataFrame, catalogue: pd.DataFrame,
               complete: bool = True) -> pd.DataFrame:
    """
    Fresh analysis + saved sheet → new list. Saved quantities, hand-added items
    and removed items (quantity 0) survive. With complete=False (an order tab could not be read) no
    saved row is dropped and no frequency is lowered.
    Category: catalogue first, then the order line, then what the sheet says —
    so a category typed in the sheet for an "Others" item is kept.
    """
    saved = clean_list(saved)
    freq = {item_key(r[COL_CODE], r[COL_DESC]): r for r in booked.to_dict("records")}
    cat_cat = dict(zip(catalogue[COL_CODE], catalogue[COL_CAT]))
    rows, seen = [], set()
    for r in saved.to_dict("records"):
        k = item_key(r[COL_CODE], r[COL_DESC])
        now = int(freq[k][COL_FREQ]) if k in freq else 0
        by_hand = r[COL_FREQ] < MIN_BOOKINGS
        if not complete:
            now = max(now, r[COL_FREQ])
        elif now < MIN_BOOKINGS and not by_hand and r[COL_QTY] > 0:
            continue
        cat = (cat_cat.get(r[COL_CODE])
               or (freq[k][COL_CAT] if k in freq else categorise("", r[COL_DESC])))
        if cat == CAT_OTHERS:
            cat = r[COL_CAT] or CAT_OTHERS
        rows.append({**r, COL_CAT: cat, COL_FREQ: now})
        seen.add(k)
    for k, r in freq.items():
        if k not in seen and r[COL_FREQ] >= MIN_BOOKINGS:
            rows.append({**r, COL_QTY: 1})
    return clean_list(pd.DataFrame(rows, columns=LIST_COLUMNS))


def _worksheet():
    """The Create_RPL_list tab, always in the OPS spreadsheet (created if missing)."""
    from gspread.exceptions import WorksheetNotFound
    from services.sheets import _api_retry, _get_ops_spreadsheet
    sh = _get_ops_spreadsheet()
    try:
        return _api_retry(sh.worksheet, RPL_LIST_SHEET)
    except WorksheetNotFound:
        ws = _api_retry(sh.add_worksheet, title=RPL_LIST_SHEET, rows=1000, cols=len(LIST_COLUMNS))
        _api_retry(ws.update, range_name="A1", values=[LIST_COLUMNS])
        return ws


def read_list() -> pd.DataFrame:
    """Current sheet content. Raises on failure, so a bad read is never saved back."""
    from services.sheets import _api_retry
    data = _api_retry(_worksheet().get_all_values)
    if len(data) < 2:
        return clean_list(pd.DataFrame(columns=LIST_COLUMNS))
    return clean_list(pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]]))


def save_list(df: pd.DataFrame) -> None:
    """Overwrite the tab in one call (old surplus rows are blanked, never a bare clear)."""
    from services.sheets import _api_retry
    df = clean_list(df)
    values = [LIST_COLUMNS] + [
        [r[COL_CODE], r[COL_DESC], r[COL_CAT], int(r[COL_FREQ]), int(r[COL_QTY])]
        for r in df.to_dict("records")
    ]
    ws = _worksheet()
    old_rows = len(_api_retry(ws.get_all_values))
    values += [[""] * len(LIST_COLUMNS)] * max(old_rows - len(values), 0)
    if ws.col_count < len(LIST_COLUMNS):      # tab made before Category existed
        _api_retry(ws.add_cols, len(LIST_COLUMNS) - ws.col_count)
    if len(values) > ws.row_count:
        _api_retry(ws.add_rows, len(values) - ws.row_count + 100)
    _api_retry(ws.update, range_name="A1", values=values)


def refresh_list() -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """Re-run the analysis and save it. Returns (list, all booked items, failed tabs)."""
    tabs, failed = load_order_tabs()
    catalogue = load_catalogue_items()
    booked = analyse_bookings(tabs, catalogue)
    saved = read_list()
    merged = merge_list(saved, booked, catalogue, complete=not failed)
    if not merged.equals(saved):
        save_list(merged)
    return merged, booked, failed


# ── Excel + Gmail draft ───────────────────────────────────────────────────────

def build_excel(items: pd.DataFrame) -> bytes:
    """Selected items → .xlsx with Item Code and Item Description."""
    from openpyxl.styles import Font
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        items[EXPORT_COLUMNS].to_excel(xw, sheet_name="RPL List", index=False)
        ws = xw.sheets["RPL List"]
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.column_dimensions["A"].width = 22
        ws.column_dimensions["B"].width = 50
        ws.freeze_panes = "A2"
    return buf.getvalue()


def export_filename() -> str:
    return f"RPL_List_{datetime.now(IST):%d-%b-%Y}.xlsx"


def save_rpl_draft(items: pd.DataFrame) -> str:
    """
    Save a Gmail draft with the Excel attached in 4sinteriorsbbsr@gmail.com
    (never in another account). Recipients are left blank to be filled in Gmail.
    Returns the account address; raises on failure.
    """
    import imaplib
    import time
    from services import crm_mail

    if items.empty:
        raise ValueError("No items selected.")
    account, password = crm_mail.official_credentials()
    if not account or not password:
        raise ValueError("EMAIL_SENDER / EMAIL_PASSWORD are not set in the app secrets.")
    if account.lower() != crm_mail.OFFICIAL_SENDER:
        raise ValueError(f"EMAIL_SENDER is not {crm_mail.OFFICIAL_SENDER}, "
                         "so the draft was not saved.")

    msg = EmailMessage()
    msg["Subject"] = f"RPL LIST - {datetime.now(IST):%d %b %Y}"
    msg["From"] = account
    msg.set_content(
        "Dear Sir,\n\n"
        f"Please find attached the RPL list of {len(items)} item(s).\n\n"
        "Thanks & Regards,\nInterio by Godrej Patia\n"
    )
    maintype, subtype = XLSX_MIME.split("/")
    msg.add_attachment(build_excel(items), maintype=maintype, subtype=subtype,
                       filename=export_filename())

    mail = crm_mail._imap_login(account, password)
    try:
        folder = crm_mail._drafts_folder(mail)
        typ, data = mail.append(folder, "(\\Draft)", imaplib.Time2Internaldate(time.time()),
                                msg.as_bytes())
        if typ != "OK":
            raise RuntimeError(f"Gmail did not accept the draft: {data}")
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return account
