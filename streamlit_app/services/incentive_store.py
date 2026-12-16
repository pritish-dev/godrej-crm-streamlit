"""
services/incentive_store.py
─────────────────────────────────────────────────────────────────────────────
Helpers for the Sales Incentive Dashboard.

Maintains two dedicated tabs in the same Google Sheet used by the rest of
the CRM (Spreadsheet ID lives in services.sheets):

    1. "Incentive_Quarterly_Targets"
            → SALES PERSON | FY | QUARTER | MONTH | TARGET | UPDATED TARGET (Lakh)
            → seeded with Q1 FY 26-27 if empty.
            → TARGET is the original start-of-month baseline given to each
              salesperson. UPDATED TARGET is auto-populated when the store
              target is adjusted (proportional split); it is blank until then.
              The dashboards use the "effective" target = UPDATED TARGET when
              set, otherwise the original TARGET.

    2. "Incentive_Audit_Log"
            → TIMESTAMP | USERNAME | FULL NAME | ROLE | FY | QUARTER
              | SALES PERSON FILTER | ACTION | NOTES
            → every page load, filter change & download is appended.

    3. "Incentive_Users"
            → username | passwordhash | full_name | role | active
            → bcrypt-hashed credentials specifically for the Incentive page.
              Allowed roles: ADMIN | MANAGER | OWNER | PROPRIETOR

All read calls cache for 60 s to keep page loads fast.
"""
from __future__ import annotations

import datetime as _dt
from typing import Optional

import pandas as pd
import streamlit as st

from services.sheets import _get_sh, get_df  # type: ignore

# ─────────────────────────────────────────────────────────────────────────────
# Sheet names + canonical headers
# ─────────────────────────────────────────────────────────────────────────────
TARGETS_SHEET = "Incentive_Quarterly_Targets"
TARGETS_HEADERS = ["SALES PERSON", "FY", "QUARTER", "MONTH", "TARGET"]

# The store/monthly-target adjustment writes each salesperson's recalculated
# figure into a *per-month* column, e.g. "UPDATED TARGET SEPTEMBER". The
# original TARGET is never overwritten. A row's effective target is the value in
# its own month's UPDATED TARGET column when set, otherwise the original TARGET.
UPDATED_TARGET_PREFIX = "UPDATED TARGET "


def updated_target_col_name(month: str) -> str:
    """Column header that holds the adjusted target for ``month``.

    e.g. ``updated_target_col_name("September") -> "UPDATED TARGET SEPTEMBER"``.
    """
    return f"{UPDATED_TARGET_PREFIX}{str(month).strip().upper()}"

LOG_SHEET = "Incentive_Audit_Log"
LOG_HEADERS = [
    "TIMESTAMP", "USERNAME", "FULL NAME", "ROLE",
    "FY", "QUARTER", "SALES PERSON FILTER", "ACTION", "NOTES",
]

USERS_SHEET = "Incentive_Users"
USERS_HEADERS = ["username", "passwordhash", "full_name", "role", "active"]

# Q1 FY 26-27 default seed (₹ Lakh)
DEFAULT_FY = "26-27"
DEFAULT_QUARTER = "Q1"
SEED_TARGETS = [
    # (person, month, target_lakh)
    ("SWATI",   "APRIL", 16), ("SWATI",   "MAY", 18), ("SWATI",   "JUNE", 18),
    ("ARCHITA", "APRIL", 16), ("ARCHITA", "MAY", 18), ("ARCHITA", "JUNE", 18),
    ("DIPU",    "APRIL", 6),  ("DIPU",    "MAY", 8),  ("DIPU",    "JUNE", 8),
    ("SAROJ",   "APRIL", 3),  ("SAROJ",   "MAY", 3),  ("SAROJ",   "JUNE", 3),
    ("BISWA",   "APRIL", 3),  ("BISWA",   "MAY", 3),  ("BISWA",   "JUNE", 3),
]


# ─────────────────────────────────────────────────────────────────────────────
# Sheet-tab provisioning
# ─────────────────────────────────────────────────────────────────────────────
# Tabs already verified in this process. Provisioning costs 2-3 READ requests
# (metadata + header row + full sheet) and get_targets_df() used to repeat it
# on every 60-second cache refresh, tripping the Sheets 429 read quota.
_ENSURED_TABS: dict = {}


def _ensure_tab(name: str, headers: list[str], rows: int = 1000) -> "object":
    """Get the worksheet tab; create with headers if missing."""
    cached = _ENSURED_TABS.get(name)
    if cached is not None:
        return cached
    ws = _ensure_tab_uncached(name, headers, rows)
    _ENSURED_TABS[name] = ws
    return ws


def _ensure_tab_uncached(name: str, headers: list[str], rows: int = 1000) -> "object":
    sh = _get_sh(name)
    try:
        ws = sh.worksheet(name)
    except Exception:
        ws = sh.add_worksheet(title=name, rows=rows, cols=max(10, len(headers)))
        ws.append_row(headers)
    # Make sure header row exists; if first row blank, write headers
    try:
        first = ws.row_values(1)
        if not first:
            ws.update("A1", [headers])
    except Exception:
        pass
    return ws


def _ensure_month_updated_column(ws, month: str) -> str:
    """Ensure a per-month 'UPDATED TARGET <MONTH>' column exists; return its name.

    Creates the header at the next free column if missing (data cells left
    blank). Best-effort — never raises.
    """
    col_name = updated_target_col_name(month)
    try:
        headers = [str(h).strip().upper() for h in (ws.row_values(1) or [])]
        if col_name not in headers:
            ws.update_cell(1, len(headers) + 1, col_name)
            try:
                get_df.clear()
            except Exception:
                pass
    except Exception:
        pass
    return col_name


_TARGETS_SEED_CHECKED = False


def ensure_targets_tab():
    global _TARGETS_SEED_CHECKED
    ws = _ensure_tab(TARGETS_SHEET, TARGETS_HEADERS, rows=200)
    if _TARGETS_SEED_CHECKED:
        return ws
    # Seed only if completely empty (just header)
    try:
        existing = ws.get_all_values()
        _TARGETS_SEED_CHECKED = True
        if len(existing) <= 1:
            for person, month, tgt in SEED_TARGETS:
                ws.append_row([person, DEFAULT_FY, DEFAULT_QUARTER, month, tgt])
            try:
                get_df.clear()
            except Exception:
                pass
    except Exception:
        pass
    return ws


def ensure_log_tab():
    return _ensure_tab(LOG_SHEET, LOG_HEADERS, rows=5000)


def ensure_users_tab():
    return _ensure_tab(USERS_SHEET, USERS_HEADERS, rows=200)


# ─────────────────────────────────────────────────────────────────────────────
# Targets read
# ─────────────────────────────────────────────────────────────────────────────
@st.cache_data(ttl=60)
def get_targets_df() -> pd.DataFrame:
    ensure_targets_tab()
    df = get_df(TARGETS_SHEET).copy()
    if df is None or df.empty:
        return pd.DataFrame(columns=TARGETS_HEADERS)
    df.columns = [str(c).strip().upper() for c in df.columns]
    for col in TARGETS_HEADERS:
        if col not in df.columns:
            df[col] = ""
    df["SALES PERSON"] = df["SALES PERSON"].astype(str).str.strip().str.upper()
    df["FY"] = df["FY"].astype(str).str.strip()
    df["QUARTER"] = df["QUARTER"].astype(str).str.strip().str.upper()
    df["MONTH"] = df["MONTH"].astype(str).str.strip().str.upper()
    df["TARGET"] = pd.to_numeric(df["TARGET"], errors="coerce").fillna(0.0)

    # Normalise every per-month "UPDATED TARGET <MONTH>" column to numeric.
    month_cols = [
        c for c in df.columns
        if str(c).strip().upper().startswith(UPDATED_TARGET_PREFIX)
    ]
    for c in month_cols:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)

    # For each row, its adjusted figure lives in the column named after its own
    # MONTH (e.g. a SEPTEMBER row -> "UPDATED TARGET SEPTEMBER").
    def _own_month_updated(row) -> float:
        col = updated_target_col_name(row["MONTH"])
        if col in df.columns:
            try:
                return float(row[col])
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    if len(df):
        df["UPDATED TARGET"] = df.apply(_own_month_updated, axis=1)
    else:
        df["UPDATED TARGET"] = pd.Series(dtype="float64")

    # Effective target = the month's UPDATED TARGET when set (> 0), else the
    # original TARGET. Dashboards read this so an adjustment is reflected
    # everywhere while the baseline TARGET stays intact.
    df["EFFECTIVE TARGET"] = df["TARGET"].where(
        df["UPDATED TARGET"] <= 0, df["UPDATED TARGET"]
    )
    return df


# ─────────────────────────────────────────────────────────────────────────────
# Targets write (create / update a monthly target row)
# ─────────────────────────────────────────────────────────────────────────────
def _quarter_for_month(month_name: str) -> str:
    """Map a month name to its fiscal-year quarter (FY starts in April)."""
    q_map = {
        "APRIL": "Q1", "MAY": "Q1", "JUNE": "Q1",
        "JULY": "Q2", "AUGUST": "Q2", "SEPTEMBER": "Q2",
        "OCTOBER": "Q3", "NOVEMBER": "Q3", "DECEMBER": "Q3",
        "JANUARY": "Q4", "FEBRUARY": "Q4", "MARCH": "Q4",
    }
    return q_map.get(str(month_name).strip().upper(), "")


def upsert_target(
    sales_person: str,
    fy: str,
    month: str,
    target_lakh: float,
    quarter: str = "",
) -> str:
    """Create or update a target row in Incentive_Quarterly_Targets.

    Matches on SALES PERSON + FY + MONTH (case-insensitive). ``target_lakh`` is
    stored in Lakh (e.g. ₹20,00,000 → 20). Whole numbers are stored without a
    trailing ``.0`` so the existing 'Target vs Achievement' rendering does not
    break.
    """
    ws = ensure_targets_tab()
    headers = [h.strip().upper() for h in (ws.row_values(1) or [])]
    if not headers:
        ws.update("A1", [TARGETS_HEADERS])
        headers = TARGETS_HEADERS[:]

    sp_u  = (sales_person or "").strip().upper()
    fy_c  = (fy or "").strip()
    mon_u = (month or "").strip().upper()
    if not quarter:
        quarter = _quarter_for_month(mon_u)

    # Store whole numbers as ints (18, 20) and fractions rounded to 2 dp.
    try:
        tgt_num = float(target_lakh)
    except (TypeError, ValueError):
        tgt_num = 0.0
    tgt_store = int(round(tgt_num)) if float(tgt_num).is_integer() else round(tgt_num, 2)

    all_data  = ws.get_all_values()
    found_row = None
    for i, row in enumerate(all_data[1:], start=2):
        row_padded = row + [""] * (len(headers) - len(row))
        rd = {h: row_padded[j] for j, h in enumerate(headers)}
        if (rd.get("SALES PERSON", "").strip().upper() == sp_u and
                rd.get("FY", "").strip() == fy_c and
                rd.get("MONTH", "").strip().upper() == mon_u):
            found_row = i
            break

    val_map = {
        "SALES PERSON": sp_u,
        "FY":           fy_c,
        "QUARTER":      quarter,
        "MONTH":        mon_u,
        "TARGET":       tgt_store,
    }
    if found_row:
        for col_idx, col_name in enumerate(headers, start=1):
            if col_name in val_map:
                ws.update_cell(found_row, col_idx, val_map[col_name])
        action = "updated"
    else:
        ws.append_row([val_map.get(c, "") for c in headers])
        action = "set"

    # Bust caches so the new value is reflected immediately.
    for _clearable in (get_df, get_targets_df):
        try:
            _clearable.clear()
        except Exception:
            pass

    return f"✅ Target {action} for {sales_person} — {month} (FY {fy_c}): {tgt_store} Lakh"


def upsert_updated_target(
    sales_person: str,
    fy: str,
    month: str,
    updated_target_lakh: float,
    quarter: str = "",
) -> str:
    """Write the auto-populated updated target for one salesperson-month into the
    **per-month** column ``UPDATED TARGET <MONTH>`` (created on demand).

    Leaves the original TARGET untouched. Matches on SALES PERSON + FY + MONTH
    (case-insensitive). ``updated_target_lakh`` is stored in Lakh, whole numbers
    without a trailing ``.0``. If the row does not yet exist it is created (with
    a blank TARGET) so nothing is lost.
    """
    ws = ensure_targets_tab()
    mon_u = (month or "").strip().upper()
    # Guarantee the month-specific column exists, then (re)read the headers.
    upd_col = _ensure_month_updated_column(ws, mon_u)
    headers = [h.strip().upper() for h in (ws.row_values(1) or [])]
    if not headers:
        ws.update("A1", [TARGETS_HEADERS])
        headers = TARGETS_HEADERS[:]
    if upd_col not in headers:
        # Header write did not take yet — append it to our local list so the
        # append/update below still targets the right column index.
        headers = headers + [upd_col]

    sp_u  = (sales_person or "").strip().upper()
    fy_c  = (fy or "").strip()
    if not quarter:
        quarter = _quarter_for_month(mon_u)

    try:
        tgt_num = float(updated_target_lakh)
    except (TypeError, ValueError):
        tgt_num = 0.0
    tgt_store = int(round(tgt_num)) if float(tgt_num).is_integer() else round(tgt_num, 2)

    all_data  = ws.get_all_values()
    found_row = None
    for i, row in enumerate(all_data[1:], start=2):
        row_padded = row + [""] * (len(headers) - len(row))
        rd = {h: row_padded[j] for j, h in enumerate(headers)}
        if (rd.get("SALES PERSON", "").strip().upper() == sp_u and
                rd.get("FY", "").strip() == fy_c and
                rd.get("MONTH", "").strip().upper() == mon_u):
            found_row = i
            break

    if found_row:
        col_idx = headers.index(upd_col) + 1
        ws.update_cell(found_row, col_idx, tgt_store)
        action = "updated"
    else:
        val_map = {
            "SALES PERSON": sp_u,
            "FY":           fy_c,
            "QUARTER":      quarter,
            "MONTH":        mon_u,
            "TARGET":       "",
            upd_col:        tgt_store,
        }
        ws.append_row([val_map.get(c, "") for c in headers])
        action = "set"

    for _clearable in (get_df, get_targets_df):
        try:
            _clearable.clear()
        except Exception:
            pass

    return (
        f"✅ {upd_col} {action} for {sales_person} (FY {fy_c}): {tgt_store} Lakh"
    )


# ─────────────────────────────────────────────────────────────────────────────
# Store target — proportional redistribution
# ─────────────────────────────────────────────────────────────────────────────
# The "store target" is simply the sum of every salesperson's monthly target.
# At the start of a month each salesperson is given a target (e.g. senior 20 L,
# next 10 L, rest 5 L each) and the store target = their sum. When the store
# target has to be changed (e.g. lowered because sales are behind), we keep the
# *same proportion* between salespeople and only rescale the total.
#
# Standards: the store keeps three benchmark levels of its base ("actual")
# target — 90 %, 100 % and 110 %. Picking a standard sets the store target to
# base × standard and splits it across the team in the existing proportion.

QUARTER_MONTHS = {
    "Q1": ["APRIL", "MAY", "JUNE"],
    "Q2": ["JULY", "AUGUST", "SEPTEMBER"],
    "Q3": ["OCTOBER", "NOVEMBER", "DECEMBER"],
    "Q4": ["JANUARY", "FEBRUARY", "MARCH"],
}

# The three store-target standards, as fractions of the base ("actual") target.
STORE_TARGET_STANDARDS = {"90%": 0.90, "100%": 1.00, "110%": 1.10}


def _safe_float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def plan_store_target_split(current_targets: dict, new_store_total_lakh: float) -> dict:
    """Split ``new_store_total_lakh`` across salespeople keeping the *same*
    proportion as ``current_targets`` (a ``{key: current_lakh}`` map).

    Returns ``{key: new_lakh}`` whose values sum *exactly* to
    ``new_store_total_lakh`` (rounded to 2 dp). Keys can be salesperson names
    (monthly split) or ``(person, month)`` tuples (quarterly split) — the
    proportion is preserved either way. Entries with a non-positive current
    target are ignored, and an empty/zero input map yields ``{}``.
    """
    try:
        new_total = round(float(new_store_total_lakh), 2)
    except (TypeError, ValueError):
        return {}
    if new_total < 0:
        return {}

    keys = [k for k, v in current_targets.items() if _safe_float(v) > 0]
    cur_sum = sum(_safe_float(current_targets[k]) for k in keys)
    if not keys or cur_sum <= 0:
        return {}

    raw = {k: _safe_float(current_targets[k]) / cur_sum * new_total for k in keys}
    rounded = {k: round(raw[k], 2) for k in keys}

    # Push any rounding residual onto the largest share so the parts sum
    # exactly to the requested store total.
    residual = round(new_total - sum(rounded.values()), 2)
    if abs(residual) >= 0.01:
        top = max(keys, key=lambda k: raw[k])
        rounded[top] = round(rounded[top] + residual, 2)

    return rounded


def get_store_target_lakh(
    fy: str, month: str = "", quarter: str = "", use_effective: bool = True
) -> float:
    """Current store target (Lakh) = sum of salesperson targets.

    Pass ``month`` for a monthly store target or ``quarter`` for a quarterly
    one (the sum across that quarter's three months).

    ``use_effective`` (default True) sums the **effective** target — the
    adjusted UPDATED TARGET where set, else the original TARGET — i.e. the live
    store target the dashboards show. Pass ``use_effective=False`` to sum the
    original baseline TARGET (the true 100% "actual" figure).
    """
    df = get_targets_df()
    if df is None or df.empty:
        return 0.0
    fy_c = (fy or "").strip()
    mask = df["FY"] == fy_c
    if month:
        mask &= df["MONTH"] == str(month).strip().upper()
    if quarter:
        mask &= df["QUARTER"] == str(quarter).strip().upper()
    col = "EFFECTIVE TARGET" if use_effective else "TARGET"
    return round(float(df.loc[mask, col].sum()), 2)


def _fmt_lakh_cell(v):
    """Whole numbers stored without '.0'; fractions rounded to 2 dp."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return ""
    return int(round(n)) if n.is_integer() else round(n, 2)


def write_month_updated_targets(fy: str, month: str, plan: Optional[dict]) -> int:
    """Set the ``UPDATED TARGET <MONTH>`` cell for every salesperson row of
    ``fy`` + ``month`` in a single batch write.

    ``plan`` maps SALES PERSON -> new Lakh figure. Rows of that month not in
    ``plan`` are cleared (blank), so their effective target falls back to the
    original TARGET. Pass ``plan=None`` to clear the whole month — i.e. go back
    to the individual (Aspired) targets. Returns the number of cells written.
    """
    from gspread.utils import rowcol_to_a1

    ws = ensure_targets_tab()
    fy_c = (fy or "").strip()
    mon_u = (month or "").strip().upper()
    upd_col = updated_target_col_name(mon_u)

    all_data = ws.get_all_values()
    if not all_data:
        return 0
    headers = [str(h).strip().upper() for h in all_data[0]]
    if upd_col not in headers:
        if not plan:
            return 0  # nothing to clear
        ws.update_cell(1, len(headers) + 1, upd_col)
        headers.append(upd_col)
    col_idx = headers.index(upd_col) + 1

    def _idx(name):
        return headers.index(name) if name in headers else None

    i_sp, i_fy, i_mon = _idx("SALES PERSON"), _idx("FY"), _idx("MONTH")
    plan_u = {str(k).strip().upper(): v for k, v in (plan or {}).items()}

    updates = []
    for r_no, row in enumerate(all_data[1:], start=2):
        row = row + [""] * (len(headers) - len(row))
        if (i_fy is None or i_mon is None or
                row[i_fy].strip() != fy_c or row[i_mon].strip().upper() != mon_u):
            continue
        person = row[i_sp].strip().upper() if i_sp is not None else ""
        val = _fmt_lakh_cell(plan_u[person]) if person in plan_u else ""
        updates.append({"range": rowcol_to_a1(r_no, col_idx), "values": [[val]]})

    if updates:
        ws.batch_update(updates, value_input_option="USER_ENTERED")
    for _clearable in (get_df, get_targets_df):
        try:
            _clearable.clear()
        except Exception:
            pass
    return len(updates)


def apply_monthly_store_target(
    fy: str, month: str, new_store_total_lakh: float, quarter: str = ""
) -> dict:
    """Rescale every salesperson's target for ``month`` so their sum becomes
    ``new_store_total_lakh`` (Lakh), keeping the existing proportion.

    Returns ``{"ok": bool, "msg": str, "rows": [...], "new_total": float}``.
    """
    df = get_targets_df()
    fy_c  = (fy or "").strip()
    mon_u = (month or "").strip().upper()
    if not quarter:
        quarter = _quarter_for_month(mon_u)

    mask = (df["FY"] == fy_c) & (df["MONTH"] == mon_u) & (df["TARGET"] > 0)
    cur = df[mask]
    current = {
        str(r["SALES PERSON"]).strip().upper(): float(r["TARGET"])
        for _, r in cur.iterrows()
    }

    plan = plan_store_target_split(current, new_store_total_lakh)
    if not plan:
        return {
            "ok": False,
            "msg": (
                f"No existing salesperson targets found for {mon_u} (FY {fy_c}) "
                "to split. Set individual monthly targets first, then adjust the "
                "store target."
            ),
            "rows": [],
            "new_total": 0.0,
        }

    # Write every adjusted figure into "UPDATED TARGET <MONTH>" in ONE batch
    # (keeps TARGET untouched and stays well inside the Sheets quota).
    write_month_updated_targets(fy_c, mon_u, plan)
    rows = []
    for person, new_lakh in plan.items():
        rows.append({
            "SALES PERSON": person,
            "OLD": round(current.get(person, 0.0), 2),
            "NEW": new_lakh,
        })
    rows.sort(key=lambda r: r["NEW"], reverse=True)
    new_total = round(sum(plan.values()), 2)
    return {
        "ok": True,
        "msg": (
            f"Monthly target for {mon_u} (FY {fy_c}) set to {new_total} Lakh, "
            f"split across {len(rows)} salesperson(s) in the same proportion "
            f"(written to the '{updated_target_col_name(mon_u)}' column; "
            "original targets kept)."
        ),
        "rows": rows,
        "new_total": new_total,
    }


def apply_quarterly_store_target(
    fy: str, quarter: str, new_store_total_lakh: float
) -> dict:
    """Rescale every salesperson's target across ``quarter``'s three months so
    their combined sum becomes ``new_store_total_lakh`` (Lakh), keeping the
    existing per-person, per-month proportion.

    Returns ``{"ok": bool, "msg": str, "rows": [...], "new_total": float}``.
    """
    df = get_targets_df()
    fy_c = (fy or "").strip()
    q_u  = (quarter or "").strip().upper()

    mask = (df["FY"] == fy_c) & (df["QUARTER"] == q_u) & (df["TARGET"] > 0)
    cur = df[mask]
    # Key on (person, month) so both the split between people and the split
    # across the quarter's months keep their original proportion.
    current = {
        (str(r["SALES PERSON"]).strip().upper(), str(r["MONTH"]).strip().upper()):
            float(r["TARGET"])
        for _, r in cur.iterrows()
    }

    plan = plan_store_target_split(current, new_store_total_lakh)
    if not plan:
        return {
            "ok": False,
            "msg": (
                f"No existing salesperson targets found for {q_u} (FY {fy_c}) "
                "to split. Set individual monthly targets first, then adjust the "
                "store target."
            ),
            "rows": [],
            "new_total": 0.0,
        }

    rows = []
    for (person, mon_u), new_lakh in plan.items():
        # Write the adjusted figure into "UPDATED TARGET <MONTH>"; keep TARGET.
        upsert_updated_target(person, fy_c, mon_u, new_lakh, q_u)
        rows.append({
            "SALES PERSON": person,
            "MONTH": mon_u,
            "OLD": round(current.get((person, mon_u), 0.0), 2),
            "NEW": new_lakh,
        })
    rows.sort(key=lambda r: (r["SALES PERSON"], r["MONTH"]))
    new_total = round(sum(plan.values()), 2)
    q_month_cols = ", ".join(
        f"'{updated_target_col_name(m)}'" for m in QUARTER_MONTHS.get(q_u, [])
    )
    return {
        "ok": True,
        "msg": (
            f"Quarterly target for {q_u} (FY {fy_c}) set to {new_total} Lakh, "
            f"split across {len(rows)} salesperson-month(s) in the same "
            f"proportion (written to the {q_month_cols} columns; "
            "original targets kept)."
        ),
        "rows": rows,
        "new_total": new_total,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Store monthly target (the 100% figure) + active target mode
# ─────────────────────────────────────────────────────────────────────────────
# The MONTHLY TARGET is the store's official 100% figure for a month. Each
# salesperson is then given an individual TARGET; their sum may be *higher*
# than the monthly target — that sum is the "Aspired Target" the team aims
# for, and it is shown as a % of the monthly target (e.g. 70 L / 63 L = 111%).
#
# ACTIVE MODE decides which figure the salespeople are measured against:
#   ASPIRED -> each person's original individual TARGET (default)
#   100%    -> monthly target × 100%, split in the same proportion
#   CUSTOM  -> monthly target × a custom % (e.g. 90%, 95%), split in the
#              same proportion. The % is saved in the "CUSTOM %" column.
# 100% / CUSTOM are written to "UPDATED TARGET <MONTH>"; switching back to
# ASPIRED clears that column so the original targets apply again.
#
# The Aspired Target itself can be reset to a fixed % of the monthly target
# (e.g. 110%) with set_aspired_target_pct(): every salesperson's individual
# TARGET is rescaled in the same proportion so they add up to that figure.
STORE_TARGETS_SHEET = "Incentive_Store_Monthly_Targets"
STORE_TARGETS_HEADERS = [
    "FY", "QUARTER", "MONTH", "MONTHLY TARGET", "ACTIVE MODE", "UPDATED AT",
    "CUSTOM %",
]
# "ASPIRED" = measure against the individual targets (their sum is the
# Aspired Target). Older rows saved as "STRETCH" are read as ASPIRED.
MODE_ASPIRED = "ASPIRED"
MODE_STRETCH = MODE_ASPIRED  # backward-compatible alias
MODE_CUSTOM = "CUSTOM"
# Default % used by CUSTOM mode until one is saved for the month.
DEFAULT_CUSTOM_PCT = 90.0
# Mode -> fraction of the monthly target (None = individual targets). For
# CUSTOM the value is only the default; the month's saved "CUSTOM %" wins.
TARGET_MODES = {MODE_ASPIRED: None, "100%": 1.00, MODE_CUSTOM: DEFAULT_CUSTOM_PCT / 100}
# Older rows saved as "90%" are read as CUSTOM at 90%.
_LEGACY_MODES = {"STRETCH": MODE_ASPIRED, "90%": MODE_CUSTOM}
# The "set Aspired Target" button resets the aspired sum to this % of the
# monthly target.
ASPIRED_TARGET_PCT = 110.0
# Sensible bounds for a custom %.
CUSTOM_PCT_MIN, CUSTOM_PCT_MAX = 1.0, 300.0


def _valid_custom_pct(v) -> Optional[float]:
    try:
        n = round(float(v), 2)
    except (TypeError, ValueError):
        return None
    if n < CUSTOM_PCT_MIN or n > CUSTOM_PCT_MAX:
        return None
    return n


def mode_fraction(mode: str, custom_pct=None) -> Optional[float]:
    """Fraction of the monthly target for ``mode`` (None for ASPIRED)."""
    if mode == MODE_CUSTOM:
        pct = _valid_custom_pct(custom_pct)
        return (pct if pct is not None else DEFAULT_CUSTOM_PCT) / 100
    return TARGET_MODES.get(mode)

# Monthly targets are stored in Lakh. Any stored figure above this many Lakh
# (₹100 Cr) can only be a rupee amount typed into the box by mistake, so it is
# read as rupees and converted (e.g. 4200000 -> 42 L).
_MAX_PLAUSIBLE_LAKH = 10_000.0


def normalize_target_lakh(v) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return 0.0
    if n > _MAX_PLAUSIBLE_LAKH:
        n = n / 100_000
    return round(n, 2)


def ensure_store_targets_tab():
    return _ensure_tab(STORE_TARGETS_SHEET, STORE_TARGETS_HEADERS, rows=200)


@st.cache_data(ttl=60)
def get_store_monthly_targets_df() -> pd.DataFrame:
    ensure_store_targets_tab()
    df = get_df(STORE_TARGETS_SHEET).copy()
    if df is None or df.empty:
        return pd.DataFrame(columns=STORE_TARGETS_HEADERS)
    df.columns = [str(c).strip().upper() for c in df.columns]
    for col in STORE_TARGETS_HEADERS:
        if col not in df.columns:
            df[col] = ""
    df["FY"] = df["FY"].astype(str).str.strip()
    df["MONTH"] = df["MONTH"].astype(str).str.strip().str.upper()
    df["MONTHLY TARGET"] = pd.to_numeric(df["MONTHLY TARGET"], errors="coerce").fillna(0.0)
    df["ACTIVE MODE"] = df["ACTIVE MODE"].astype(str).str.strip().str.upper()
    df["CUSTOM %"] = pd.to_numeric(
        df["CUSTOM %"].astype(str).str.replace("%", "", regex=False).str.strip(),
        errors="coerce")
    return df


def get_monthly_store_setting(fy: str, month: str) -> dict:
    """Return ``{"monthly_target": Lakh, "mode": "ASPIRED"|"100%"|"CUSTOM",
    "custom_pct": float, "updated_at": str}``."""
    out = {"monthly_target": 0.0, "mode": MODE_STRETCH, "updated_at": "",
           "custom_pct": DEFAULT_CUSTOM_PCT}
    try:
        df = get_store_monthly_targets_df()
    except Exception:
        return out
    if df is None or df.empty:
        return out
    m = df[(df["FY"] == (fy or "").strip()) &
           (df["MONTH"] == (month or "").strip().upper())]
    if m.empty:
        return out
    r = m.iloc[-1]
    raw_mode = r["ACTIVE MODE"]
    mode = _LEGACY_MODES.get(raw_mode, raw_mode)
    if mode not in TARGET_MODES:
        mode = MODE_ASPIRED
    custom_pct = _valid_custom_pct(r.get("CUSTOM %"))
    if custom_pct is None:
        custom_pct = 90.0 if raw_mode == "90%" else DEFAULT_CUSTOM_PCT
    return {"monthly_target": normalize_target_lakh(r["MONTHLY TARGET"]), "mode": mode,
            "custom_pct": custom_pct,
            "updated_at": str(r.get("UPDATED AT", "") or "").strip()}


def _save_monthly_store_setting(fy: str, month: str, monthly_target=None, mode=None,
                                custom_pct=None) -> None:
    ws = ensure_store_targets_tab()
    fy_c = (fy or "").strip()
    mon_u = (month or "").strip().upper()
    all_data = ws.get_all_values()
    headers = [str(h).strip().upper() for h in (all_data[0] if all_data else [])]
    if not headers:
        ws.update("A1", [STORE_TARGETS_HEADERS])
        headers = STORE_TARGETS_HEADERS[:]
        all_data = [headers]
    for h in STORE_TARGETS_HEADERS:
        if h not in headers:
            ws.update_cell(1, len(headers) + 1, h)
            headers.append(h)

    found, existing = None, {}
    for r_no, row in enumerate(all_data[1:], start=2):
        row = row + [""] * (len(headers) - len(row))
        rd = dict(zip(headers, row))
        if rd.get("FY", "").strip() == fy_c and rd.get("MONTH", "").strip().upper() == mon_u:
            found, existing = r_no, rd

    vals = {
        "FY": fy_c,
        "QUARTER": _quarter_for_month(mon_u),
        "MONTH": mon_u,
        "MONTHLY TARGET": (_fmt_lakh_cell(monthly_target) if monthly_target is not None
                           else existing.get("MONTHLY TARGET", "")),
        "ACTIVE MODE": (mode if mode is not None
                        else (existing.get("ACTIVE MODE", "") or MODE_STRETCH)),
        "UPDATED AT": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "CUSTOM %": (_fmt_lakh_cell(custom_pct) if custom_pct is not None
                     else existing.get("CUSTOM %", "")),
    }
    row_vals = [vals.get(h, existing.get(h, "")) for h in headers]
    if found:
        from gspread.utils import rowcol_to_a1
        ws.update(f"A{found}:{rowcol_to_a1(found, len(headers))}", [row_vals],
                  value_input_option="USER_ENTERED")
    else:
        ws.append_row(row_vals, value_input_option="USER_ENTERED")
    for _clearable in (get_df, get_store_monthly_targets_df):
        try:
            _clearable.clear()
        except Exception:
            pass


def mode_label(mode: str, custom_pct=None) -> str:
    """'ASPIRED' -> 'Aspired Target', '100%' -> '100%', CUSTOM -> '95% (custom)'."""
    if mode == MODE_CUSTOM:
        return f"{mode_fraction(mode, custom_pct) * 100:g}% (custom)"
    if mode == MODE_ASPIRED:
        return "Aspired Target"
    return mode


def _apply_mode(fy: str, month: str, monthly_target: float, mode: str,
                custom_pct=None) -> dict:
    """Push ``mode`` onto the salespeople's UPDATED TARGET column."""
    mon_u = (month or "").strip().upper()
    pct = mode_fraction(mode, custom_pct)
    if pct is None:
        n = write_month_updated_targets(fy, mon_u, None)
        return {"ok": True, "msg": (
            f"Switched {mon_u.title()} to the Aspired Target (individual targets) — "
            f"{n} salesperson target(s) restored to their original figure.")}
    if monthly_target <= 0:
        return {"ok": False, "msg": "Set the monthly target first."}
    res = apply_monthly_store_target(fy, mon_u, round(monthly_target * pct, 2))
    if res.get("ok"):
        lbl = f"{pct * 100:g}%"
        res["msg"] = (f"Switched {mon_u.title()} to {mode_label(mode, custom_pct)} of the "
                      f"monthly target ({monthly_target:,.2f} L × {lbl} = "
                      f"{res['new_total']:,.2f} L), "
                      "split across salespeople in the same proportion as their "
                      "individual targets.")
    return res


def set_store_target_mode(fy: str, month: str, mode: str, custom_pct=None) -> dict:
    """Switch the month between ASPIRED / 100% / CUSTOM and re-split the
    salesperson targets accordingly. ``custom_pct`` (e.g. 95) is required for
    CUSTOM; when omitted the month's saved custom % is used."""
    raw = (mode or "").strip().upper()
    mode = _LEGACY_MODES.get(raw, raw)
    if mode not in TARGET_MODES:
        return {"ok": False, "msg": f"Unknown target mode '{mode}'."}
    setting = get_monthly_store_setting(fy, month)
    pct = None
    if mode == MODE_CUSTOM:
        if custom_pct is None:
            custom_pct = 90.0 if raw == "90%" else setting.get("custom_pct")
        pct = _valid_custom_pct(custom_pct)
        if pct is None:
            return {"ok": False, "msg": (
                f"Custom % must be between {CUSTOM_PCT_MIN:g} and {CUSTOM_PCT_MAX:g}.")}
    res = _apply_mode(fy, month, setting["monthly_target"], mode, pct)
    if res.get("ok"):
        _save_monthly_store_setting(fy, month, mode=mode, custom_pct=pct)
    return res


def write_month_base_targets(fy: str, month: str, plan: dict) -> int:
    """Overwrite the original ``TARGET`` cell of every salesperson in ``plan``
    (SALES PERSON -> Lakh) for ``fy`` + ``month`` in one batch write. Rows not
    in ``plan`` are left untouched. Returns the number of cells written."""
    from gspread.utils import rowcol_to_a1

    ws = ensure_targets_tab()
    fy_c = (fy or "").strip()
    mon_u = (month or "").strip().upper()
    all_data = ws.get_all_values()
    if not all_data or not plan:
        return 0
    headers = [str(h).strip().upper() for h in all_data[0]]
    if "TARGET" not in headers:
        return 0
    col_idx = headers.index("TARGET") + 1

    def _idx(name):
        return headers.index(name) if name in headers else None

    i_sp, i_fy, i_mon = _idx("SALES PERSON"), _idx("FY"), _idx("MONTH")
    if i_sp is None or i_fy is None or i_mon is None:
        return 0
    plan_u = {str(k).strip().upper(): v for k, v in plan.items()}

    updates = []
    for r_no, row in enumerate(all_data[1:], start=2):
        row = row + [""] * (len(headers) - len(row))
        if row[i_fy].strip() != fy_c or row[i_mon].strip().upper() != mon_u:
            continue
        person = row[i_sp].strip().upper()
        if person in plan_u:
            updates.append({"range": rowcol_to_a1(r_no, col_idx),
                            "values": [[_fmt_lakh_cell(plan_u[person])]]})
    if updates:
        ws.batch_update(updates, value_input_option="USER_ENTERED")
    for _clearable in (get_df, get_targets_df):
        try:
            _clearable.clear()
        except Exception:
            pass
    return len(updates)


def set_aspired_target_pct(fy: str, month: str, pct: float = ASPIRED_TARGET_PCT) -> dict:
    """Reset the month's Aspired Target to ``pct`` % (default 110%) of the
    saved monthly target. Every salesperson's individual TARGET is rescaled in
    the same proportion so they add up exactly to the new Aspired Target. If
    the month is on 100% / CUSTOM mode, the active split is re-applied too.

    Returns ``{"ok", "msg", "rows", "new_total"}``."""
    fy_c = (fy or "").strip()
    mon_u = (month or "").strip().upper()
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        return {"ok": False, "msg": "Invalid percentage."}
    if pct <= 0:
        return {"ok": False, "msg": "Percentage must be greater than 0."}
    setting = get_monthly_store_setting(fy_c, mon_u)
    monthly = float(setting["monthly_target"])
    if monthly <= 0:
        return {"ok": False, "msg": "Set the monthly target first."}

    df = get_targets_df()
    cur = df[(df["FY"] == fy_c) & (df["MONTH"] == mon_u) & (df["TARGET"] > 0)]
    current = {str(r["SALES PERSON"]).strip().upper(): float(r["TARGET"])
               for _, r in cur.iterrows()}
    new_total = round(monthly * pct / 100, 2)
    plan = plan_store_target_split(current, new_total)
    if not plan:
        return {"ok": False, "msg": (
            f"No individual salesperson targets for {mon_u.title()} (FY {fy_c}) "
            "to rescale. Set individual targets first."), "rows": [], "new_total": 0.0}

    write_month_base_targets(fy_c, mon_u, plan)
    rows = sorted(({"SALES PERSON": p, "OLD": round(current.get(p, 0.0), 2), "NEW": v}
                   for p, v in plan.items()), key=lambda r: -r["NEW"])
    msg = (f"Aspired Target for {mon_u.title()} (FY {fy_c}) set to {pct:g}% of the "
           f"monthly target ({monthly:,.2f} L × {pct:g}% = {new_total:,.2f} L); "
           f"{len(rows)} salesperson target(s) rescaled in the same proportion.")
    if setting["mode"] != MODE_ASPIRED:
        re_res = _apply_mode(fy_c, mon_u, monthly, setting["mode"], setting.get("custom_pct"))
        msg += " " + re_res.get("msg", "")
    return {"ok": True, "msg": msg, "rows": rows, "new_total": new_total}


def set_monthly_store_target(fy: str, month: str, monthly_target_lakh: float) -> dict:
    """Save the store's 100% monthly target. If the month is currently on
    100% / CUSTOM mode, the salesperson split is recomputed with the new figure."""
    try:
        tgt = normalize_target_lakh(monthly_target_lakh)
    except (TypeError, ValueError):
        return {"ok": False, "msg": "Invalid monthly target."}
    if tgt <= 0:
        return {"ok": False, "msg": "Monthly target must be greater than 0."}
    setting = get_monthly_store_setting(fy, month)
    _save_monthly_store_setting(fy, month, monthly_target=tgt)
    msg = f"Monthly target for {str(month).title()} (FY {fy}) saved: {tgt:,.2f} L (100%)."
    if setting["mode"] != MODE_STRETCH:
        res = _apply_mode(fy, month, tgt, setting["mode"], setting.get("custom_pct"))
        msg += " " + res.get("msg", "")
        return {"ok": res.get("ok", False), "msg": msg}
    return {"ok": True, "msg": msg}


def reapply_store_mode(fy: str, month: str) -> Optional[dict]:
    """Re-split the month after an individual target changed, if the month is
    on 100% / CUSTOM mode (so the new person's share is included). No-op on
    ASPIRED."""
    setting = get_monthly_store_setting(fy, month)
    if setting["mode"] == MODE_STRETCH:
        return None
    return _apply_mode(fy, month, setting["monthly_target"], setting["mode"],
                       setting.get("custom_pct"))


# ─────────────────────────────────────────────────────────────────────────────
# Audit log
# ─────────────────────────────────────────────────────────────────────────────
def append_log(
    username: str,
    full_name: str,
    role: str,
    fy: str,
    quarter: str,
    salesperson_filter: str,
    action: str,
    notes: str = "",
) -> None:
    """Append one row to the Incentive_Audit_Log tab. Best-effort, never raises."""
    try:
        ws = ensure_log_tab()
        ws.append_row([
            _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            (username or "").strip(),
            (full_name or "").strip(),
            (role or "").strip(),
            (fy or "").strip(),
            (quarter or "").strip(),
            (salesperson_filter or "").strip(),
            (action or "").strip(),
            (notes or "").strip(),
        ])
    except Exception:
        # Never let logging break the page
        pass


@st.cache_data(ttl=30)
def get_log_df(limit: int = 500) -> pd.DataFrame:
    ensure_log_tab()
    df = get_df(LOG_SHEET).copy()
    if df is None or df.empty:
        return pd.DataFrame(columns=LOG_HEADERS)
    df.columns = [str(c).strip() for c in df.columns]
    return df.tail(limit).reset_index(drop=True)


# ─────────────────────────────────────────────────────────────────────────────
# Incentive-specific credentials (bcrypt)
# ─────────────────────────────────────────────────────────────────────────────
@st.cache_data(ttl=60)
def get_incentive_users_df() -> pd.DataFrame:
    ensure_users_tab()
    df = get_df(USERS_SHEET).copy()
    if df is None or df.empty:
        return pd.DataFrame(columns=USERS_HEADERS)
    df.columns = [str(c).strip().lower() for c in df.columns]
    for col in USERS_HEADERS:
        if col not in df.columns:
            df[col] = ""
    df["username"] = df["username"].astype(str).str.strip().str.lower()
    df["passwordhash"] = df["passwordhash"].astype(str).str.strip()
    df["full_name"] = df["full_name"].astype(str).str.strip()
    df["role"] = df["role"].astype(str).str.strip()
    df["active"] = df["active"].astype(str).str.strip()
    return df


def upsert_incentive_user(
    username: str, passwordhash: str, full_name: str, role: str, active: str = "Y"
) -> str:
    """Create or update an Incentive_Users row by username (case-insensitive)."""
    ws = ensure_users_tab()
    headers = [h.strip().lower() for h in (ws.row_values(1) or [])]
    if not headers:
        ws.update("A1", [USERS_HEADERS])
        headers = USERS_HEADERS[:]

    df = get_incentive_users_df()
    uname = (username or "").strip().lower()
    role_clean = (role or "").strip().upper()

    row_payload = {
        "username": uname,
        "passwordhash": passwordhash.strip(),
        "full_name": (full_name or "").strip(),
        "role": role_clean,
        "active": (active or "Y").strip().upper(),
    }

    if not df.empty and (df["username"] == uname).any():
        idx = df.index[df["username"] == uname][0] + 2  # +1 header, +1 1-based
        for col, val in row_payload.items():
            if col in headers:
                ws.update_cell(idx, headers.index(col) + 1, val)
        try:
            get_df.clear()
        except Exception:
            pass
        return f"Updated user '{uname}'"

    row = [row_payload.get(c, "") for c in headers]
    ws.append_row(row)
    try:
        get_df.clear()
    except Exception:
        pass
    return f"Added user '{uname}'"


def verify_incentive_login(username: str, password: str) -> Optional[dict]:
    """Return user dict if bcrypt password matches and active, else None."""
    import bcrypt  # local import keeps module cheap to import elsewhere
    df = get_incentive_users_df()
    if df.empty:
        return None
    u = (username or "").strip().lower()
    rows = df[df["username"] == u]
    if rows.empty:
        return None
    rec = rows.iloc[0].to_dict()
    if str(rec.get("active", "Y")).strip().upper() not in ("Y", "YES", "1", "TRUE"):
        return None
    pw_hash = (rec.get("passwordhash") or "").encode()
    if not pw_hash:
        return None
    try:
        if bcrypt.checkpw(password.encode(), pw_hash):
            return {
                "username": rec["username"],
                "full_name": rec.get("full_name") or rec["username"],
                "role": (rec.get("role") or "").upper(),
            }
    except Exception:
        return None
    return None
