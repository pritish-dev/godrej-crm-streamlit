"""
pages/30_Sales_Reports_and_Strategy.py
Sales Reports and Strategy — full BA-grade dashboard for Interio by Godrej Patia.

Sections
────────
1. Headline KPIs (lifetime + current month + run-rate)
2. Monthly target tracker (persistent target)
3. Revenue & order trends — by month, by day-of-week, by hour-of-week
4. Sales person leaderboard + GMB ratings
5. Category & Product mix
6. Best product per month, best day per metric
7. Customer cohort summary
8. Odia festival calendar — pulled live from web with sales-strategy
   recommendations (decoration / activations / customer games — NO offers /
   discounts, per the requirement).

Implementation notes
────────────────────
• Data is pulled from every sheet listed in SHEET_DETAILS (Franchise + 4S),
  so both old and new sheet formats are supported.  Column unification is
  identical to b2c_dashboard.py so totals tie out across pages.
• Festival data is fetched from Wikipedia’s “Public holidays in Odisha” /
  “List of Hindu festivals in 2026” pages with a 24-hour cache.  If the
  network call fails (corporate firewall, etc.) we gracefully fall back to a
  curated static list so the page never breaks.
"""
from __future__ import annotations

import calendar
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

import altair as alt
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from services.sheets import get_df  # noqa: E402
from utils.helpers import fmt_inr, money, money_sum, to_indian_number_string, to_money  # noqa: E402
from services import monthly_metrics as mm  # noqa: E402

# Streamlit Community Cloud re-executes the page script on every rerun but keeps
# already-imported service modules cached in sys.modules — it does not reload a
# deep service module when its file changes on disk, only on a full app reboot.
# So a newly-added function can be missing from the cached module even though the
# on-disk source (and this page) are current. Reload it from disk in that case so
# the page self-heals instead of crashing until someone remembers to reboot.
if not hasattr(mm, "get_pending_order_value_crm"):
    import importlib
    mm = importlib.reload(mm)

from services.invoice_email_import import (  # noqa: E402
    fetch_and_save_invoices_range,
    load_invoice_sheet,
    invoice_sheet_name,
    save_invoices_to_sheet,
    update_sales_executives,
    reenrich_sales_executives,
    diagnose_sales_executive_lookup,
    configured_invoice_inboxes,
    _filter_invoices_by_month,
)

from services.bill_assignment import (  # noqa: E402
    BILL_CATEGORIES,
    assign_bills,
    canonical_person,
)

_sr_load_invoice_sheet = load_invoice_sheet

# ── Target-tracker service imports ────────────────────────────────────────────
try:
    from services.incentive_store import (
        get_targets_df as _sr_get_iq_targets_df,
        upsert_target as _sr_upsert_iq_target,
        get_store_target_lakh as _sr_get_store_target_lakh,
        plan_store_target_split as _sr_plan_store_target_split,
        apply_monthly_store_target as _sr_apply_monthly_store_target,
        apply_quarterly_store_target as _sr_apply_quarterly_store_target,
        STORE_TARGET_STANDARDS as _SR_STORE_STANDARDS,
        QUARTER_MONTHS as _SR_QUARTER_MONTHS_MAP,
        get_monthly_store_setting as _sr_get_monthly_store_setting,
        set_monthly_store_target as _sr_set_monthly_store_target,
        set_store_target_mode as _sr_set_store_target_mode,
        reapply_store_mode as _sr_reapply_store_mode,
        TARGET_MODES as _SR_TARGET_MODES,
        MODE_STRETCH as _SR_MODE_STRETCH,
        MODE_CUSTOM as _SR_MODE_CUSTOM,
        ASPIRED_TARGET_PCT as _SR_ASPIRED_PCT,
        set_aspired_target_pct as _sr_set_aspired_target_pct,
    )
    _SR_IQ_AVAILABLE = True
except Exception:
    _SR_IQ_AVAILABLE = False
    _SR_STORE_STANDARDS = {"90%": 0.90, "100%": 1.00, "110%": 1.10}
    _SR_TARGET_MODES = {"ASPIRED": None, "100%": 1.00, "CUSTOM": 0.90}
    _SR_MODE_STRETCH = "ASPIRED"
    _SR_MODE_CUSTOM = "CUSTOM"
    _SR_ASPIRED_PCT = 110.0
    _SR_QUARTER_MONTHS_MAP = {
        "Q1": ["APRIL", "MAY", "JUNE"],
        "Q2": ["JULY", "AUGUST", "SEPTEMBER"],
        "Q3": ["OCTOBER", "NOVEMBER", "DECEMBER"],
        "Q4": ["JANUARY", "FEBRUARY", "MARCH"],
    }

def _sr_fmt_lakh(v) -> str:
    """42 -> '42 L', 56.7 -> '56.7 L', 1234.5 -> '1,234.5 L' (never 4.2e+06)."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        n = 0.0
    txt = f"{n:,.2f}".rstrip("0").rstrip(".")
    return f"{txt} L"


def _sr_target_input_to_lakh(v) -> float:
    """Typed target -> Lakh. Accepts rupees (900000) or Lakh (9): an amount
    below 1,000 can only be Lakh, as no monthly target is under ₹1,000."""
    n = float(v or 0)
    return n if n < 1_000 else n / 100_000


_SR_MONTH_NAMES = {
    1: "JANUARY", 2: "FEBRUARY", 3: "MARCH", 4: "APRIL",
    5: "MAY", 6: "JUNE", 7: "JULY", 8: "AUGUST",
    9: "SEPTEMBER", 10: "OCTOBER", 11: "NOVEMBER", 12: "DECEMBER",
}

_SR_QUOTES = [
    ("Champions keep playing until they get it right.", "Billie Jean King"),
    ("Success is not final, failure is not fatal — it is the courage to continue that counts.", "Winston Churchill"),
    ("The secret of getting ahead is getting started.", "Mark Twain"),
    ("Great salespeople are relationship builders who provide value and help their customers win.", "Jeffrey Gitomer"),
    ("Your attitude, not your aptitude, will determine your altitude.", "Zig Ziglar"),
    ("Don't watch the clock; do what it does — keep going.", "Sam Levenson"),
    ("The difference between ordinary and extraordinary is that little extra.", "Jimmy Johnson"),
    ("Every sale has five basic obstacles: no need, no money, no hurry, no desire, no trust.", "Zig Ziglar"),
    ("Ninety percent of selling is conviction and ten percent is persuasion.", "Shiv Khera"),
    ("Opportunities don't happen. You create them.", "Chris Grosser"),
]
_sr_quote_text, _sr_quote_author = _SR_QUOTES[date.today().timetuple().tm_yday % len(_SR_QUOTES)]


def _sr_get_fy_str(month_int: int, year_int: int) -> str:
    if month_int >= 4:
        return f"{str(year_int)[2:]}-{str(year_int + 1)[2:]}"
    return f"{str(year_int - 1)[2:]}-{str(year_int)[2:]}"


def _sr_iq_target_rupees(sales_person: str, month_int: int, year_int: int) -> float:
    if not _SR_IQ_AVAILABLE:
        return 0.0
    try:
        iq_df = _sr_get_iq_targets_df()
        if iq_df is None or iq_df.empty:
            return 0.0
        fy  = _sr_get_fy_str(month_int, year_int)
        mon = _SR_MONTH_NAMES.get(month_int, "").upper()
        match = iq_df[
            (iq_df["SALES PERSON"].map(canonical_person) == canonical_person(sales_person)) &
            (iq_df["FY"] == fy) &
            (iq_df["MONTH"].str.upper() == mon)
        ]
        if not match.empty:
            # Effective target = adjusted UPDATED TARGET where set, else TARGET.
            _col = "EFFECTIVE TARGET" if "EFFECTIVE TARGET" in match.columns else "TARGET"
            # One row per name; a person listed under both their names adds up.
            _rows = match.drop_duplicates(subset=["SALES PERSON"])
            return money(sum((to_money(v) for v in _rows[_col]), to_money(0)) * 100_000)
    except Exception:
        pass
    return 0.0


@st.cache_data(ttl=120)
def _sr_load_iq_sales_people() -> list:
    if not _SR_IQ_AVAILABLE:
        return []
    try:
        df = _sr_get_iq_targets_df()
        if df is None or df.empty:
            return []
        return sorted(
            df["SALES PERSON"].dropna().astype(str).str.strip().str.upper()
            .replace("", pd.NA).dropna().unique().tolist()
        )
    except Exception:
        return []


@st.cache_data(ttl=120)
def _sr_load_invoice_achievement(month_name: str) -> pd.DataFrame:
    empty = pd.DataFrame(columns=["SALES PERSON", "AMOUNT"])
    if month_name == "":
        return empty
    try:
        df = _sr_load_invoice_sheet(month_name)
    except Exception:
        return empty
    if df is None or df.empty:
        return empty
    df.columns = [str(c).strip() for c in df.columns]
    if "Sales Executive" not in df.columns or "Taxable Value" not in df.columns:
        return empty
    if "Customer Code Name" in df.columns:
        wfx_mask = (
            df["Customer Code Name"].fillna("").astype(str).str.strip().str.upper()
            .str.startswith("WFX")
        )
        df = df[wfx_mask].copy()
    if df.empty:
        return empty
    df["AMOUNT"] = df["Taxable Value"].map(money)
    df["SALES PERSON"] = df["Sales Executive"].astype(str).str.strip().str.upper()
    # Every sales invoice belongs to an order that has a salesperson, so this
    # branch should not normally trigger. As a worst-case safety net, any invoice
    # whose Sales Executive is blank/nan is attributed to "UNKNOWN" rather than
    # being dropped — that keeps the sum of achievement equal to the total sales
    # invoice amount for the month (an exact match), and surfaces the gap so it
    # can be fixed on the sheet.
    df.loc[df["SALES PERSON"].isin(["", "NAN", "NONE"]), "SALES PERSON"] = "UNKNOWN"
    # Invoices of B2B / FREE STOCK orders go to their own category instead of the
    # salesperson (see services/bill_assignment.py). The total is unchanged.
    df["SALES PERSON"] = assign_bills(df, _sr_load_iq_sales_people())
    # Exact (Decimal) per-salesperson sum, so the parts add up to the month
    # total to the paisa.
    return df.groupby("SALES PERSON", as_index=False)["AMOUNT"].agg(money_sum)


def _sr_compute_achievement(sales_person: str, month: int, year: int) -> float:
    grp = _sr_load_invoice_achievement(calendar.month_name[month])
    if grp is None or grp.empty:
        return 0.0
    match = grp[grp["SALES PERSON"] == sales_person.strip().upper()]
    return money_sum(match["AMOUNT"]) if not match.empty else 0.0


def _sr_fmt_money(v) -> str:
    # Exact to the paisa — never rounded to whole rupees.
    return fmt_inr(v, symbol=False)


def _sr_fmt_money_rs(v) -> str:
    return fmt_inr(v)

st.set_page_config(page_title="Sales Reports and Strategy", layout="wide")

# =========================================================
# DAILY MOTIVATION QUOTE (light, non-spammy)
# =========================================================
QUOTES = [
    "“90% of selling is conviction and 10% is persuasion.” – Shiv Khera",
    "“Your attitude, not your aptitude, will determine your altitude.” – Zig Ziglar",
    "“Great salespeople are relationship builders who help customers win.” – Jeffrey Gitomer",
    "“Don't watch the clock; do what it does. Keep going.” – Sam Levenson",
    "“Action is the foundational key to all success.” – Pablo Picasso",
    "“Quality is not an act, it is a habit.” – Aristotle",
    "“People don’t buy what you do; they buy why you do it.” – Simon Sinek",
]
st.markdown(
    f"""
    <div style="background:#f0f2f6;padding:18px;border-radius:10px;
                border-left:5px solid #2e7d32;margin-bottom:18px">
        <h4 style="margin:0;color:#2e7d32">🌟 Team Morale Booster</h4>
        <p style="font-size:16px;font-style:italic;color:#333;margin:6px 0 0">
            {QUOTES[datetime.now().timetuple().tm_yday % len(QUOTES)]}</p>
    </div>
    """,
    unsafe_allow_html=True,
)

st.title("💡 Sales Reports and Strategy")
st.caption(
    "Comprehensive sales analytics + festival-aware activation calendar for "
    "Interio by Godrej Patia, Bhubaneswar."
)

# Financial Year start — all KPIs are filtered to FY 2026-27 (Apr 2026 onwards)
FY_START = date(2026, 4, 1)

# =========================================================
# DATA LOADING (unified across legacy + new format)
# =========================================================
@st.cache_data(ttl=120)
def load_all_data() -> pd.DataFrame:
    config_df = get_df("SHEET_DETAILS")
    if config_df is None or config_df.empty:
        return pd.DataFrame()

    config_df.columns = [str(c).strip() for c in config_df.columns]
    sheet_list = []
    for col in ("Franchise_sheets", "four_s_sheets"):
        if col in config_df.columns:
            sheet_list += config_df[col].dropna().tolist()
    sheet_list = list({str(s).strip() for s in sheet_list if str(s).strip()})

    frames = []
    for sheet in sheet_list:
        df = get_df(sheet)
        if df is None or df.empty:
            continue
        df.columns = [str(c).strip().upper() for c in df.columns]
        df = df.loc[:, ~df.columns.duplicated()]
        df["SOURCE_SHEET"] = sheet
        frames.append(df)

    if not frames:
        return pd.DataFrame()

    crm = pd.concat(frames, ignore_index=True, sort=False)

    rename = {
        "ORDER UNIT PRICE=(AFTER DISC + TAX)": "ORDER VALUE",
        "ORDER AMOUNT":                        "ORDER VALUE",
        "DATE":                                "ORDER DATE",
        "DELIVERY REMARKS(DELIVERED/PENDING)": "DELIVERY STATUS",
        "DELIVERY REMARKS":                    "DELIVERY STATUS",
        "CUSTOMER DELIVERY DATE (TO BE)":      "DELIVERY DATE",
        "SALES REP":                           "SALES PERSON",
        "GMB RATING":                          "REVIEW",
        "GMB RATINGS":                         "REVIEW",
    }
    for src, dst in rename.items():
        if src in crm.columns and dst not in crm.columns:
            crm.rename(columns={src: dst}, inplace=True)

    if "ORDER VALUE" not in crm.columns:
        crm["ORDER VALUE"] = 0
    if "ORDER DATE" not in crm.columns:
        crm["ORDER DATE"] = pd.NaT

    crm["ORDER VALUE"] = pd.to_numeric(
        crm["ORDER VALUE"].astype(str).str.replace(r"[₹,]", "", regex=True),
        errors="coerce").fillna(0)

    crm["ORDER DATE"] = pd.to_datetime(crm["ORDER DATE"], errors="coerce", dayfirst=True)
    crm = crm[crm["ORDER VALUE"] > 0].copy()

    return crm


crm_all = load_all_data()
if crm_all.empty:
    st.error("No sales data found.")
    st.stop()

now      = datetime.now()
today_dt = now.date()

# ── Filter to FY 2026-27 only (1 Apr 2026 onwards) ─────────────────────────
crm = crm_all[
    crm_all["ORDER DATE"].notna() & (crm_all["ORDER DATE"].dt.date >= FY_START)
].copy()
if crm.empty:
    st.warning("No sales data for FY 2026-27 (from 1 Apr 2026). Showing all available data.")
    crm = crm_all.copy()

# Derived columns
crm["MONTH"]    = crm["ORDER DATE"].dt.to_period("M").astype(str)
crm["MONTH_DT"] = crm["ORDER DATE"].dt.to_period("M").dt.to_timestamp()
crm["DAY_NAME"] = crm["ORDER DATE"].dt.day_name()
crm["WEEKDAY"]  = crm["ORDER DATE"].dt.dayofweek         # 0=Mon
crm["YEAR"]     = crm["ORDER DATE"].dt.year

# =========================================================
# CRM-wide number formatter — integers no decimals, floats up to 2 dp.
# (used by the leaderboard / category / cohort sections below)
# =========================================================
def _fmt_num(v) -> str:
    try:
        f = float(v)
    except Exception:
        return str(v) if v is not None else ""
    if pd.isna(f):
        return ""
    if float(f).is_integer():
        return to_indian_number_string(f, 0)
    s = to_indian_number_string(f, 2)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s

# =========================================================
# CURRENT-MONTH SALES REPORTS (refreshed every month)
# Mirrors the figures shown on the "Monthly Sales Target vs
# Achievement" page and the "MIS Update" page.
# =========================================================
_month_full = now.strftime("%B %Y")   # e.g. "June 2026"
_month_name = now.strftime("%B")      # e.g. "June"

st.subheader(f"📋 Sales Reports — {_month_full}")
st.caption(
    f"Live monthly figures for **{_month_full}**. These reports cover the "
    "current month only and refresh automatically at the start of every month."
)

with st.spinner("Loading current-month sales figures…"):
    _monthly_target    = mm.get_monthly_target(_month_name)
    _invoice_value     = mm.get_current_sales_invoice_value(_month_name)
    _pending_order     = mm.get_pending_order_value()
    _pending_order_crm = mm.get_pending_order_value_crm()
    _pending_target    = money(to_money(_monthly_target) - to_money(_invoice_value))

rA, rB, rC = st.columns(3)
rA.metric(
    "🎯 Monthly Sales Target",
    fmt_inr(_monthly_target),
    help=f"Sum of all sales-person targets for {_month_full} from "
         "Incentive_Quarterly_Targets. Same figure as the Monthly Sales Target "
         "vs Achievement page.",
)
rB.metric(
    "✅ Current Sales Invoice Value",
    fmt_inr(_invoice_value),
    help=f"Total WFX invoice value (without tax) booked in {_month_full}. "
         "Same as 'Current Sales Achievement' on the Monthly Sales Target vs "
         "Achievement page.",
)
rC.metric(
    "⏳ Pending Target Value",
    fmt_inr(_pending_target),
    help="Monthly Sales Target − Current Sales Invoice Value.",
)

st.caption("🧮 **Pending Target Value** = Monthly Sales Target − Current Sales Invoice Value")

rD, rE, _ = st.columns(3)
rD.metric(
    "📦 Pending Order Value (MIS)",
    fmt_inr(_pending_order),
    help="Total Net Basic of all pending MIS orders. Same figure as the "
         "Pending Order Value on the MIS Update page.",
)
rE.metric(
    "🧾 Pending Order value(as per CRM)",
    fmt_inr(_pending_order_crm),
    help="Total order value **without GST** of every franchise order still in "
         "the PENDING delivery state, read straight from the CRM sheets. Covers "
         "all Franchise tabs plus the ordering-app sheet (B2C FRANCHISE APP "
         "ORDER DETAILS 26-27); 4S orders are excluded. Uses the "
         "'CROSS CHECK GROSS AMT (ORDER VALUE WITHOUT TAX)' column.",
)

st.divider()

# =========================================================
# SECTION — Monthly Sales from Invoices (without Tax)
# =========================================================

st.subheader("🧾 Monthly Sales from Invoices (without Tax)")

if "inv_status_msg" not in st.session_state:
    st.session_state.inv_status_msg = ""
if "inv_last_fetched_month" not in st.session_state:
    st.session_state.inv_last_fetched_month = ""

_IST = timezone(timedelta(hours=5, minutes=30))

def _invoice_month_year_map(count: int = 12) -> dict[str, int]:
    """
    Map each of the last `count` month names to the year it belongs to.

    Walking back from today, a month name appears at most once (the most
    recent occurrence wins), so "September" resolves to the current
    September's year — not a same-named month from a previous year.
    """
    _now = datetime.now(_IST)
    mapping: dict[str, int] = {}
    yr, mo = _now.year, _now.month
    for _ in range(count):
        name = date(yr, mo, 1).strftime("%B")
        mapping.setdefault(name, yr)
        mo -= 1
        if mo == 0:
            mo, yr = 12, yr - 1
    return mapping

def _invoice_month_options(count: int = 12) -> list[str]:
    """Return last `count` month names, most recent first."""
    _now = datetime.now(_IST)
    names = []
    yr, mo = _now.year, _now.month
    for _ in range(count):
        names.append(date(yr, mo, 1).strftime("%B"))
        mo -= 1
        if mo == 0:
            mo, yr = 12, yr - 1
    seen: set[str] = set()
    unique = []
    for n in names:
        if n not in seen:
            seen.add(n)
            unique.append(n)
    return unique

_inv_month_options  = _invoice_month_options()
_inv_month_year_map = _invoice_month_year_map()

inv_selected_month = st.selectbox(
    "Filter by Month",
    options=_inv_month_options,
    index=0,
    key="inv_month_select_sr",
    help="Loads data from the corresponding 'SALE INVOICE- <Month>' sheet.",
)

_inv_today = datetime.now().date()
_inv_default_start = _inv_today.replace(day=1)

_inv_inboxes = configured_invoice_inboxes()
if _inv_inboxes:
    st.caption(
        f"📬 Reading invoices from **{len(_inv_inboxes)}** inbox(es): "
        + ", ".join(_inv_inboxes)
    )
else:
    st.warning(
        "📬 No invoice inbox configured. Set EMAIL_SENDER / EMAIL_PASSWORD "
        "(and EMAIL_SENDER_2 / EMAIL_PASSWORD_2 for a second account) in secrets."
    )

ic1, ic2 = st.columns([3, 1.6])
with ic1:
    inv_date_range = st.date_input(
        "Select date range to fetch invoices from Gmail",
        value=(_inv_default_start, _inv_today),
        max_value=_inv_today,
        key="inv_date_range_sr",
        format="DD/MM/YYYY",
        help=(
            "Reads 'invoice information' emails received in this date range and "
            "saves each invoice to the month sheet matching its invoice date. "
            "Invoices already present in a sheet are left unchanged."
        ),
    )
with ic2:
    st.write("")
    st.write("")
    fetch_range_clicked = st.button(
        "📥 Fetch Invoices",
        key="inv_fetch_range_sr",
        use_container_width=True,
    )

if fetch_range_clicked:
    if isinstance(inv_date_range, (list, tuple)):
        _range_start = inv_date_range[0] if len(inv_date_range) >= 1 else None
        _range_end   = inv_date_range[1] if len(inv_date_range) >= 2 else _range_start
    else:
        _range_start = _range_end = inv_date_range

    if not _range_start or not _range_end:
        st.warning("Please select both a start and an end date, then click Fetch Invoices.")
    else:
        with st.spinner(
            f"Fetching invoice emails from {_range_start:%d %b %Y} to {_range_end:%d %b %Y}…"
        ):
            _, _msg = fetch_and_save_invoices_range(_range_start, _range_end)
        st.session_state.inv_status_msg        = _msg
        st.session_state.inv_last_fetched_month = _range_end.strftime("%B")
        try:
            get_df.clear()
            _load_invoice_data_sr.clear()
        except Exception:
            pass
        st.rerun()

if st.session_state.inv_status_msg:
    msg = st.session_state.inv_status_msg
    if "✅" in msg:
        st.success(msg)
    elif "❌" in msg:
        st.error(msg)
    else:
        st.warning(msg)

@st.cache_data(ttl=120)
def _load_invoice_data_sr(month: str) -> pd.DataFrame:
    return load_invoice_sheet(month)

inv_df = _load_invoice_data_sr(inv_selected_month)

# Guard against wrong-year rows in the month sheet. "SALE INVOICE- September"
# can accumulate invoices dated in a previous year's September (e.g. an invoice
# dated 25-09-2025 lingering in the sheet while the selected September belongs
# to 2026). Only keep rows whose invoice date matches BOTH the selected month
# and the year that month resolves to, so the table and its Total reflect the
# current year alone. Rows with an unparseable/empty date are kept (see
# _filter_invoices_by_month).
_inv_expected_year = _inv_month_year_map.get(inv_selected_month)
if _inv_expected_year is not None:
    try:
        _inv_expected_month = datetime.strptime(inv_selected_month, "%B").month
    except ValueError:
        _inv_expected_month = None
    if _inv_expected_month is not None and inv_df is not None and not inv_df.empty:
        inv_df, _inv_year_skip_msg = _filter_invoices_by_month(
            inv_df, _inv_expected_year, _inv_expected_month
        )
        if _inv_year_skip_msg:
            st.warning(_inv_year_skip_msg)

st.markdown(
    f"<h4 style='margin-top:16px;'>Monthly Sales from Invoices(without Tax) "
    f"<span style='color:#1a5276;'>{inv_selected_month} {_inv_expected_year or ''}</span></h4>",
    unsafe_allow_html=True,
)
st.caption(
    f"Source sheet: **{invoice_sheet_name(inv_selected_month)}**  ·  "
    "Automatic fetch runs daily at 8:00 PM IST."
)

@st.cache_data(ttl=300)
def _load_sales_persons_sr() -> list[str]:
    try:
        df = get_df("Sales Team")
        if df is None or df.empty:
            return []
        df.columns = [str(c).strip().upper() for c in df.columns]
        name_col = next((c for c in df.columns if c in ("NAME", "EMPLOYEE", "FULL NAME")), None)
        role_col = next((c for c in df.columns if c in ("ROLE", "DESIGNATION")), None)
        if not name_col:
            return []
        if role_col:
            df = df[df[role_col].str.strip().str.upper() == "SALES"]
        names = (
            df[name_col]
            .dropna()
            .astype(str)
            .str.strip()
            .pipe(lambda s: s[s.str.len() > 0])
            .unique()
            .tolist()
        )
        return sorted(names)
    except Exception:
        return []

if "inv_save_msg_sr" not in st.session_state:
    st.session_state.inv_save_msg_sr = ""

_inv_col_map = {
    "Sales Invoice No":   "Purchase Invoice",
    "Date":               "Dated",
    "Customer Code Name": "Bill Code",
    "Sales Order No":     "So No",
    "Taxable Value":      "Amount without GST",
    "Sales Executive":    "Sales Executive",
}

if inv_df is None or inv_df.empty:
    st.info(
        f"No invoice data found for **{inv_selected_month}**. "
        "Use the buttons above to fetch from email, or wait for the automatic 8 PM fetch."
    )
else:
    if "Customer Code Name" in inv_df.columns:
        _wfx_mask = (
            inv_df["Customer Code Name"]
            .fillna("").astype(str).str.strip().str.upper()
            .str.startswith("WFX")
        )
        inv_df_wfx = inv_df[_wfx_mask].copy().reset_index(drop=True)
    else:
        inv_df_wfx = inv_df.copy().reset_index(drop=True)

    _total_records = len(inv_df)
    _wfx_records   = len(inv_df_wfx)
    st.caption(
        f"Showing **{_wfx_records}** WFX record(s) "
        f"(filtered from {_total_records} total invoice(s) in {inv_selected_month}). "
        "Only rows whose Customer Code starts with **WFX** are displayed."
    )

    if inv_df_wfx.empty:
        st.info(
            f"No WFX customer records found for **{inv_selected_month}**. "
            f"All {_total_records} invoice(s) have non-WFX customer codes."
        )
    else:
        inv_display = pd.DataFrame()
        for sheet_col, display_col in _inv_col_map.items():
            if sheet_col in inv_df_wfx.columns:
                inv_display[display_col] = inv_df_wfx[sheet_col].fillna("").astype(str)
            else:
                inv_display[display_col] = ""

        _sales_persons_sr = _load_sales_persons_sr()

        _team_hint = (
            ("Sales Team names: " + ", ".join(_sales_persons_sr) + ". ")
            if _sales_persons_sr else ""
        )

        st.caption(
            "✏️ **Sales Executive column is editable** — type any salesperson name "
            "(names outside the Sales Team are allowed), then click "
            "**💾 Save Sales Executive** to write back to the sheet."
        )

        edited_inv = st.data_editor(
            inv_display,
            column_config={
                "Purchase Invoice": st.column_config.TextColumn(
                    "Purchase Invoice", disabled=True, width="medium"
                ),
                "Dated": st.column_config.TextColumn(
                    "Dated", disabled=True, width="small"
                ),
                "Bill Code": st.column_config.TextColumn(
                    "Bill Code", disabled=True, width="medium"
                ),
                "So No": st.column_config.TextColumn(
                    "So No", disabled=True, width="small"
                ),
                "Amount without GST": st.column_config.TextColumn(
                    "Amount without GST", disabled=True, width="small"
                ),
                "Sales Executive": st.column_config.TextColumn(
                    "Sales Executive",
                    required=False,
                    width="medium",
                    help=(
                        "Type the Sales Executive responsible for this invoice. "
                        "Any name is allowed — the person need not be on the Sales "
                        "Team. " + _team_hint
                    ).strip(),
                ),
            },
            hide_index=True,
            use_container_width=True,
            num_rows="fixed",
            key="inv_editor_sr",
        )

        _save_col, _spacer = st.columns([1.5, 6])
        with _save_col:
            if st.button("💾 Save Sales Executive", type="primary", use_container_width=True, key="inv_save_exec_sr"):
                # Collect only the names actually typed in the editor and persist
                # them with update_sales_executives — an upsert that writes the
                # typed name onto the existing invoice row. save_invoices_to_sheet
                # is NOT used here: it is an append-only merge for the email fetch
                # and skips every invoice already in the sheet, so it would
                # silently discard a hand-typed name on an existing row.
                # Blank cells are left out of the map, so clearing a field never
                # wipes a salesperson name that is already saved.
                _exec_by_invoice: dict[str, str] = {}
                for _, edited_row in edited_inv.iterrows():
                    inv_no   = str(edited_row.get("Purchase Invoice", "")).strip()
                    exec_val = str(edited_row.get("Sales Executive", "")).strip()
                    if inv_no and exec_val:
                        _exec_by_invoice[inv_no] = exec_val

                _smsg = update_sales_executives(inv_selected_month, _exec_by_invoice)
                st.session_state.inv_save_msg_sr = _smsg
                try:
                    get_df.clear()
                    _load_invoice_data_sr.clear()
                except Exception:
                    pass
                st.rerun()

        if st.session_state.inv_save_msg_sr:
            _sm = st.session_state.inv_save_msg_sr
            if "✅" in _sm:
                st.success(_sm)
            else:
                st.error(_sm)

        _total_inv = money_sum(edited_inv["Amount without GST"])

        st.markdown(
            f"""
            <div style="background:#eaf4fb;border:2px solid #1a5276;border-radius:8px;
                        padding:14px;margin-top:12px;">
                <h4 style="margin:0;color:#1a5276;">
                    🧾 Total Month Sales (without Tax) — {inv_selected_month}:
                    &nbsp;{fmt_inr(_total_inv)}
                </h4>
                <p style="margin:6px 0 0;color:#555;font-size:12px;">
                    Sum of <b>Taxable Value (without GST)</b> for all
                    <b>{_wfx_records}</b> WFX invoice(s) shown above.
                </p>
            </div>
            """,
            unsafe_allow_html=True,
        )

        # ── Diagnostic: why a Sales Executive is / isn't resolved ──────────────
        _blank_exec_mask = (
            edited_inv["Sales Executive"].fillna("").astype(str).str.strip() == ""
        )
        _blank_exec_count = int(_blank_exec_mask.sum())
        with st.expander(
            f"🔍 Salesperson lookup diagnostics"
            + (f" — {_blank_exec_count} invoice(s) still missing a name" if _blank_exec_count else ""),
            expanded=bool(_blank_exec_count),
        ):
            st.caption(
                "Matches each invoice's **So No (Godrej SO No)** against the "
                "**GODREJ SO NO** column in the Franchise/4S sheets and shows "
                "where the salesperson came from — or why it couldn't be found."
            )
            _diag_col1, _diag_col2 = st.columns([1, 3])
            with _diag_col1:
                _run_diag = st.button(
                    "🔎 Run lookup diagnostics",
                    key="inv_diag_run_sr",
                    use_container_width=True,
                )
            if _run_diag:
                _diag_sos = (
                    edited_inv["So No"].fillna("").astype(str).str.strip().tolist()
                    if "So No" in edited_inv.columns else []
                )
                _diag_sos = [s for s in _diag_sos if s]
                with st.spinner("Checking Franchise/4S sheets…"):
                    _diag_df = diagnose_sales_executive_lookup(_diag_sos)
                if _diag_df.empty:
                    st.info("No Sales Order numbers to diagnose.")
                else:
                    _n_not_found = int((_diag_df["Status"] == "not found").sum())
                    _n_blank = int((_diag_df["Status"] == "found, name blank").sum())
                    _n_ok = int((_diag_df["Status"] == "matched").sum())
                    st.markdown(
                        f"**{_n_ok}** matched  ·  **{_n_blank}** found but salesperson "
                        f"cell blank  ·  **{_n_not_found}** not found in any sheet."
                    )

                    def _diag_style(row):
                        if row["Status"] == "matched":
                            return ["background-color:#c8e6c9"] * len(row)
                        if row["Status"] == "found, name blank":
                            return ["background-color:#fff3e0"] * len(row)
                        return ["background-color:#ffcdd2"] * len(row)

                    st.dataframe(
                        _diag_df.style.apply(_diag_style, axis=1),
                        use_container_width=True, hide_index=True,
                    )
                    if _n_not_found:
                        st.warning(
                            "🔴 **Not found** — this Godrej SO No is not present in any "
                            "Franchise/4S sheet configured in SHEET_DETAILS / "
                            "OLD_SHEET_DETAILS. Add the order (with its GODREJ SO NO "
                            "and SALES PERSON) to the correct franchise tab, then click "
                            "**🔄 Refresh Achievement** to back-fill."
                        )
                    if _n_blank:
                        st.warning(
                            "🟠 **Found but blank** — the order row exists but its "
                            "salesperson cell is empty. Fill the SALES PERSON on that "
                            "franchise tab, then click **🔄 Refresh Achievement**."
                        )

st.divider()

# =========================================================
# SECTION — Week-over-Week Comparison
# =========================================================
st.subheader("📈 Week-over-Week Comparison")

_sr_today_d  = today_dt
_sr_this_mon = _sr_today_d - timedelta(days=_sr_today_d.weekday())
_sr_last_mon = _sr_this_mon - timedelta(weeks=1)
_sr_last_sun = _sr_this_mon - timedelta(days=1)

if "ORDER DATE" in crm_all.columns:
    _sr_crm_raw = crm_all.copy()
    _sr_crm_raw["_DATE_DT"] = _sr_crm_raw["ORDER DATE"].dt.date
    _sr_this_week_data = _sr_crm_raw[
        (_sr_crm_raw["_DATE_DT"] >= _sr_this_mon) & (_sr_crm_raw["_DATE_DT"] <= _sr_today_d)
    ]
    _sr_last_week_data = _sr_crm_raw[
        (_sr_crm_raw["_DATE_DT"] >= _sr_last_mon) & (_sr_crm_raw["_DATE_DT"] <= _sr_last_sun)
    ]

    _sr_this_week_total = money_sum(_sr_this_week_data["ORDER VALUE"])
    _sr_last_week_total = money_sum(_sr_last_week_data["ORDER VALUE"])
    _sr_wow_delta       = money(to_money(_sr_this_week_total) - to_money(_sr_last_week_total))
    _sr_wow_pct         = ((_sr_wow_delta / _sr_last_week_total) * 100) if _sr_last_week_total > 0 else 0.0

    _sr_w1, _sr_w2, _sr_w3 = st.columns(3)
    _sr_w1.metric(
        f"This Week ({_sr_this_mon.strftime('%d %b')} – {_sr_today_d.strftime('%d %b')})",
        f"₹{_sr_fmt_money(_sr_this_week_total)}",
    )
    _sr_w2.metric(
        f"Last Week ({_sr_last_mon.strftime('%d %b')} – {_sr_last_sun.strftime('%d %b')})",
        f"₹{_sr_fmt_money(_sr_last_week_total)}",
    )
    _sr_w3.metric(
        "Change",
        f"₹{_sr_fmt_money(abs(_sr_wow_delta))}",
        delta=f"{_sr_wow_pct:+.1f}%",
        delta_color="normal",
    )

    _sr_day_abbrs = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    _sr_this_week_labels = [
        f"{_sr_day_abbrs[i]}<br>{(_sr_this_mon + timedelta(days=i)).strftime('%d %b')}"
        for i in range(7)
    ]
    _sr_last_week_labels = [
        f"{_sr_day_abbrs[i]}<br>{(_sr_last_mon + timedelta(days=i)).strftime('%d %b')}"
        for i in range(7)
    ]

    def _sr_daily_by_dow(data, ref_monday):
        out = [0.0] * 7
        for _, row in data.iterrows():
            dow = (row["_DATE_DT"] - ref_monday).days
            if 0 <= dow <= 6:
                out[dow] += row["ORDER VALUE"]
        return out

    _sr_this_vals = _sr_daily_by_dow(_sr_this_week_data, _sr_this_mon)
    _sr_last_vals = _sr_daily_by_dow(_sr_last_week_data, _sr_last_mon)

    _sr_fig_wow = go.Figure()
    _sr_fig_wow.add_trace(go.Bar(name="Last Week", x=_sr_last_week_labels, y=_sr_last_vals,
                                 marker_color="#90caf9", opacity=0.8))
    _sr_fig_wow.add_trace(go.Bar(name="This Week", x=_sr_this_week_labels, y=_sr_this_vals,
                                 marker_color="#1a237e", opacity=0.9))
    _sr_fig_wow.update_layout(
        barmode="group", height=300, margin=dict(t=20, b=20),
        yaxis_title="Order Value (₹)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    _sr_fig_wow.update_yaxes(tickprefix="₹", tickformat=",.0f")
    st.plotly_chart(_sr_fig_wow, use_container_width=True)
else:
    st.info("Week-over-Week data not available.")

st.divider()

# =========================================================
# SECTION — Sales Targets & Achievement
# =========================================================

with st.expander("🎯 Sales Targets & Achievement Tracker", expanded=True):

    st.markdown(f"""
    <div style="background:linear-gradient(135deg,#1a237e,#283593);
                padding:20px 28px;border-radius:10px;margin-bottom:24px">
      <div style="font-size:20px;font-weight:bold;color:#fff;margin-bottom:6px">
        \U0001f4aa Today's Motivation for the Team
      </div>
      <div style="font-size:16px;font-style:italic;color:#c5cae9;line-height:1.5">
        "{_sr_quote_text}"
      </div>
      <div style="font-size:13px;color:#9fa8da;margin-top:8px">
        — {_sr_quote_author}
      </div>
    </div>
    """, unsafe_allow_html=True)

    _sr_sales_people = _sr_load_iq_sales_people()

    if not _sr_sales_people:
        st.warning(
            "No salespeople found in the 'Incentive_Quarterly_Targets' sheet. "
            "Add target rows there first."
        )
    else:
        st.subheader("✏️ Set / Update Monthly Target")

        # These pickers stay OUTSIDE the form: the amount box is prefilled from
        # them, and inside a form that prefill only refreshes on Save, which
        # replaced the amount just typed with the old target (or 0).
        _sr_fc1, _sr_fc2, _sr_fc3 = st.columns([2, 1, 1])
        with _sr_fc1:
            _sr_selected_sp = st.selectbox(
                "Sales Person", options=_sr_sales_people,
                help="Salespeople are read from the Incentive_Quarterly_Targets sheet",
            )
        with _sr_fc2:
            _sr_today_form = datetime.now().date()
            _sr_selected_month = st.selectbox(
                "Month",
                options=list(range(1, 13)),
                index=_sr_today_form.month - 1,
                format_func=lambda m: calendar.month_name[m],
            )
        with _sr_fc3:
            _sr_year_opts = list(range(2026, _sr_today_form.year + 2))
            _sr_selected_year = st.selectbox(
                "Year",
                options=_sr_year_opts,
                index=_sr_year_opts.index(_sr_today_form.year),
            )

        with st.form("sr_set_target_form", clear_on_submit=False):
            _sr_existing_target = _sr_iq_target_rupees(_sr_selected_sp, _sr_selected_month, _sr_selected_year)
            _sr_target_value = st.number_input(
                "Target (₹ or Lakh)", min_value=0.0,
                value=float(_sr_existing_target), step=50000.0, format="%.2f",
                key=f"sr_target_{_sr_selected_sp}_{_sr_selected_year}_{_sr_selected_month}",
                help="Type rupees (e.g. 900000) or Lakh (e.g. 9). Any amount "
                     "below 1,000 is read as Lakh.",
            )
            st.caption("For ₹9 Lakh type either **9** or **900000**.")

            _sr_submitted = st.form_submit_button("💾 Save Target", use_container_width=True, type="primary")
            if _sr_submitted:
                if not _SR_IQ_AVAILABLE:
                    st.error("❌ Incentive_Quarterly_Targets service is unavailable.")
                else:
                    _sr_target_lakh = _sr_target_input_to_lakh(_sr_target_value)
                    _sr_fy = _sr_get_fy_str(_sr_selected_month, _sr_selected_year)
                    _sr_mon_name = _SR_MONTH_NAMES.get(_sr_selected_month, "")
                    try:
                        _sr_msg = _sr_upsert_iq_target(_sr_selected_sp, _sr_fy, _sr_mon_name, _sr_target_lakh)
                    except Exception as _sr_exc:
                        _sr_msg = f"❌ Failed to save target: {_sr_exc}"
                    if _sr_msg.startswith("✅"):
                        st.success(_sr_msg)
                        # If the month is on 100% / custom % mode, re-split so the
                        # changed individual target is reflected in the split.
                        try:
                            _sr_re = _sr_reapply_store_mode(_sr_fy, _sr_mon_name)
                            if _sr_re and _sr_re.get("ok"):
                                st.info("🔁 " + _sr_re.get("msg", ""))
                            elif _sr_re:
                                st.warning(_sr_re.get("msg", ""))
                        except Exception as _sr_re_exc:
                            st.warning(f"Could not re-split targets: {_sr_re_exc}")
                        st.cache_data.clear()
                    else:
                        st.error(_sr_msg)

        st.divider()

        # ── Monthly store target (100%) + Aspired / 100% / Custom % switch ─
        st.subheader("🎯 Monthly Target & Target Mode")
        st.caption(
            "**Monthly Target** = the store's official **100%** figure for the "
            "month. Salespeople are given individual targets which may add up to "
            "*more* than this. The **Aspired Target** is the target in force for "
            "the month: the individual targets, the monthly target or the custom "
            "target. The achieved % is **always** worked out on the Monthly "
            "Target. Depending on the month's "
            "performance, switch the team to **100%** or a **Custom %** of the "
            "monthly target: every salesperson's target is then rescaled in the "
            "same proportion (written to `UPDATED TARGET <MONTH>`; the original "
            "individual targets are kept). Switch back to **Aspired Target** any "
            "time to restore the individual targets. Use **Set Aspired Target = "
            "110%** to reset the individual targets so they add up to 110% of "
            "the monthly target."
        )

        _sr_st_today = datetime.now().date()
        _sc1, _sc2 = st.columns(2)
        with _sc1:
            _sr_st_month = st.selectbox(
                "Month",
                options=list(range(1, 13)),
                index=_sr_st_today.month - 1,
                format_func=lambda m: calendar.month_name[m],
                key="sr_store_month",
            )
        with _sc2:
            _sr_st_years = list(range(2026, _sr_st_today.year + 2))
            _sr_st_year = st.selectbox(
                "Year",
                options=_sr_st_years,
                index=(_sr_st_years.index(_sr_st_today.year)
                       if _sr_st_today.year in _sr_st_years else 0),
                key="sr_store_year",
            )

        _sr_st_fy  = _sr_get_fy_str(_sr_st_month, _sr_st_year)
        _sr_st_mon = _SR_MONTH_NAMES.get(_sr_st_month, "")
        _sr_scope_lbl = f"{_sr_st_mon.title()} {_sr_st_year}"

        if not _SR_IQ_AVAILABLE:
            st.error("❌ Incentive_Quarterly_Targets service is unavailable.")
        else:
            _sr_setting = _sr_get_monthly_store_setting(_sr_st_fy, _sr_st_mon)
            _sr_monthly_tgt = float(_sr_setting["monthly_target"])
            _sr_active_mode = _sr_setting["mode"]
            _sr_custom_pct = float(_sr_setting.get("custom_pct", 90.0) or 90.0)

            # Salesperson targets for the month.
            _sr_iq_all = _sr_get_iq_targets_df()
            _sr_cur_map: dict = {}
            _sr_eff_map: dict = {}
            if _sr_iq_all is not None and not _sr_iq_all.empty:
                _sr_mrows = _sr_iq_all[
                    (_sr_iq_all["FY"] == _sr_st_fy)
                    & (_sr_iq_all["MONTH"] == _sr_st_mon)
                ]
                for _, _r in _sr_mrows.iterrows():
                    _p = str(_r["SALES PERSON"]).strip().upper()
                    if float(_r["TARGET"]) > 0:
                        _sr_cur_map[_p] = float(_r["TARGET"])
                    _sr_eff_map[_p] = float(_r.get("EFFECTIVE TARGET", _r["TARGET"]))
            _sr_stretch = round(sum(_sr_cur_map.values()), 2)
            _sr_live = round(sum(_sr_eff_map.values()), 2)

            # ── 2) Summary ────────────────────────────────────────────────
            _sr_ach_grp = _sr_load_invoice_achievement(calendar.month_name[_sr_st_month])
            _sr_ach_lakh = (
                float(money_sum(_sr_ach_grp["AMOUNT"])) / 100_000
                if _sr_ach_grp is not None and not _sr_ach_grp.empty else 0.0
            )
            _sr_mode_lbl = {
                _SR_MODE_STRETCH: "Aspired Target",
                "100%": "100% of monthly target",
                _SR_MODE_CUSTOM: f"{_sr_custom_pct:g}% of monthly target (custom)",
            }.get(_sr_active_mode, _sr_active_mode)

            # Aspired Target = the target in force for the month: the Monthly
            # Target (100%), the Custom % of it, or the sum of the individual
            # targets. Same rule as the ordering app's 4S Premier League.
            _sr_aspired = (
                round(_sr_monthly_tgt * (1.0 if _sr_active_mode == "100%"
                                         else _sr_custom_pct / 100), 2)
                if _sr_monthly_tgt > 0 and _sr_active_mode in ("100%", _SR_MODE_CUSTOM)
                else _sr_live
            )

            _sm1, _sm2, _sm3, _sm4 = st.columns(4)
            _sm1.metric("Monthly Target (100%)",
                        _sr_fmt_lakh(_sr_monthly_tgt) if _sr_monthly_tgt > 0 else "Not set")
            _sm2.metric(
                "Aspired Target",
                _sr_fmt_lakh(_sr_aspired),
                (f"{_sr_aspired / _sr_monthly_tgt * 100:.1f}% of monthly target"
                 if _sr_monthly_tgt > 0 else None),
                delta_color="off",
            )
            _sm3.metric("Active mode", _sr_mode_lbl,
                        f"Team target now {_sr_fmt_lakh(_sr_live)}", delta_color="off")
            _sm4.metric(
                "Achieved so far",
                f"{_sr_ach_lakh:.2f} L",
                (f"{_sr_ach_lakh / _sr_monthly_tgt * 100:.1f}% of monthly target"
                 if _sr_monthly_tgt > 0 else None),
                delta_color="off",
            )
            if _sr_monthly_tgt > 0:
                st.progress(
                    min(max(_sr_ach_lakh / _sr_monthly_tgt, 0.0), 1.0),
                    text=(f"Achieved {_sr_ach_lakh / _sr_monthly_tgt * 100:.1f}% of the "
                          f"Monthly Target {_sr_fmt_lakh(_sr_monthly_tgt)} · "
                          f"Aspired Target = {_sr_fmt_lakh(_sr_aspired)} · "
                          f"Custom {_sr_custom_pct:g}% = "
                          f"{_sr_fmt_lakh(_sr_monthly_tgt * _sr_custom_pct / 100)}"),
                )

            # ── 3) Salesperson breakdown ──────────────────────────────────
            if not _sr_cur_map:
                st.warning(
                    f"No individual salesperson targets for {_sr_scope_lbl} yet. "
                    "Use 'Set / Update Monthly Target' above to give each "
                    "salesperson their target."
                )
            else:
                _sr_plan100 = (_sr_plan_store_target_split(_sr_cur_map, _sr_monthly_tgt)
                               if _sr_monthly_tgt > 0 else {})
                _sr_plan_custom = (_sr_plan_store_target_split(
                                       _sr_cur_map,
                                       round(_sr_monthly_tgt * _sr_custom_pct / 100, 2))
                                   if _sr_monthly_tgt > 0 else {})
                _sr_custom_col = f"At {_sr_custom_pct:g}% custom (L)"
                _sr_bd_rows = []
                for _p, _v in sorted(_sr_cur_map.items(), key=lambda kv: -kv[1]):
                    _sr_bd_rows.append({
                        "Sales Person": _p,
                        "Individual (Aspired) Target (L)": round(_v, 2),
                        "Share %": round(_v / _sr_stretch * 100, 1) if _sr_stretch else 0.0,
                        "At 100% (L)": _sr_plan100.get(_p, None),
                        _sr_custom_col: _sr_plan_custom.get(_p, None),
                        "Active Target (L)": round(_sr_eff_map.get(_p, _v), 2),
                    })
                _sr_bd_rows.append({
                    "Sales Person": "TOTAL",
                    "Individual (Aspired) Target (L)": _sr_stretch,
                    "Share %": 100.0,
                    "At 100% (L)": round(sum(_sr_plan100.values()), 2) if _sr_plan100 else None,
                    _sr_custom_col: (round(sum(_sr_plan_custom.values()), 2)
                                     if _sr_plan_custom else None),
                    "Active Target (L)": _sr_live,
                })
                st.dataframe(pd.DataFrame(_sr_bd_rows),
                             use_container_width=True, hide_index=True)

            if _sr_setting.get("updated_at"):
                st.caption(
                    f"🔒 Saved target for {_sr_scope_lbl} — last changed "
                    f"{_sr_setting['updated_at']}. It stays the same for everyone "
                    "until it is edited below."
                )

            # ── 4) Set / change the monthly target & mode (hidden) ───────────
            # Everything that CHANGES targets lives behind this toggle, off by
            # default. The saved values live in Google Sheets, so they stay the
            # same for every user and every session until someone edits them here.
            # A toggle (not an expander) because this already sits inside the
            # "Sales Targets & Achievement Tracker" expander and Streamlit
            # does not allow nested expanders on older versions.
            if st.toggle(
                "⚙️ Set / Change Monthly Target & Target Mode",
                value=False,
                key="sr_show_target_editor",
                help="Hidden by default. Turn on to edit the saved monthly "
                     "target or switch Aspired Target / 100% / Custom %.",
            ):
                # ── 1) Set the monthly (100%) target ──────────────────────────
                with st.form("sr_monthly_target_form"):
                    _mf1, _mf2 = st.columns([3, 1])
                    with _mf1:
                        _sr_mt_input = st.number_input(
                            f"Monthly Target (100%) for {_sr_scope_lbl} — ₹",
                            min_value=0.0,
                            value=float(round(_sr_monthly_tgt * 100_000, 2)),
                            step=100000.0,
                            format="%.2f",
                            help="Enter the store's official 100% target in rupees "
                                 "(e.g. 4200000 for ₹42 Lakh), or just in Lakh (42). "
                                 "Any amount below 1,000 is read as Lakh.",
                        )
                        st.caption(f"= {_sr_fmt_lakh(_sr_target_input_to_lakh(_sr_mt_input))}")
                    with _mf2:
                        st.write("")
                        st.write("")
                        _sr_mt_save = st.form_submit_button(
                            "💾 Save Monthly Target", use_container_width=True,
                            type="primary",
                        )
                if _sr_mt_save:
                    try:
                        _sr_mt_res = _sr_set_monthly_store_target(
                            _sr_st_fy, _sr_st_mon,
                            _sr_target_input_to_lakh(_sr_mt_input))
                    except Exception as _sr_exc:
                        _sr_mt_res = {"ok": False, "msg": f"Failed to save: {_sr_exc}"}
                    if _sr_mt_res.get("ok"):
                        st.success("✅ " + _sr_mt_res["msg"])
                        st.cache_data.clear()
                        st.rerun()
                    else:
                        st.error("❌ " + _sr_mt_res.get("msg", "Could not save."))

                # ── 2) Reset the Aspired Target to 110% of the monthly target ─
                if _sr_cur_map and _sr_monthly_tgt > 0:
                    _sr_asp_new = round(_sr_monthly_tgt * _SR_ASPIRED_PCT / 100, 2)
                    st.markdown(
                        f"**Aspired Target → {_SR_ASPIRED_PCT:g}% of monthly target** "
                        f"({_sr_fmt_lakh(_sr_monthly_tgt)} × {_SR_ASPIRED_PCT:g}% = "
                        f"**{_sr_fmt_lakh(_sr_asp_new)}**, currently "
                        f"{_sr_fmt_lakh(_sr_stretch)}). Each salesperson's individual "
                        "target is rescaled in the same proportion."
                    )
                    _sr_asp_plan = _sr_plan_store_target_split(_sr_cur_map, _sr_asp_new)
                    if _sr_asp_plan:
                        st.dataframe(
                            pd.DataFrame([
                                {"Sales Person": _p,
                                 "Current Individual Target (L)": round(_sr_cur_map[_p], 2),
                                 f"New at {_SR_ASPIRED_PCT:g}% (L)": _v}
                                for _p, _v in sorted(_sr_asp_plan.items(),
                                                     key=lambda kv: -kv[1])
                            ]),
                            use_container_width=True, hide_index=True,
                        )
                    if st.button(
                        f"🎯 Set Aspired Target = {_SR_ASPIRED_PCT:g}% of Monthly Target "
                        f"({_sr_fmt_lakh(_sr_asp_new)})",
                        use_container_width=True,
                        key="sr_aspired_110",
                        disabled=abs(_sr_asp_new - _sr_stretch) < 0.01,
                    ):
                        with st.spinner("Rescaling individual targets…"):
                            try:
                                _sr_ares = _sr_set_aspired_target_pct(
                                    _sr_st_fy, _sr_st_mon, _SR_ASPIRED_PCT)
                            except Exception as _sr_exc:
                                _sr_ares = {"ok": False, "msg": f"Failed: {_sr_exc}"}
                        if _sr_ares.get("ok"):
                            st.success("✅ " + _sr_ares.get("msg", "Updated."))
                            st.cache_data.clear()
                            st.rerun()
                        else:
                            st.error("❌ " + _sr_ares.get("msg", "Could not update."))
                elif _sr_cur_map:
                    st.info(f"Save the monthly target first to set the Aspired "
                            f"Target to {_SR_ASPIRED_PCT:g}%.")

                if _sr_cur_map:
                    # ── 4) Switch mode ────────────────────────────────────────
                    _sr_mode_opts = list(_SR_TARGET_MODES.keys())
                    _sr_mode_names = {
                        _SR_MODE_STRETCH: f"Aspired Target — individual targets ({_sr_fmt_lakh(_sr_stretch)})",
                        "100%": (f"100% — {_sr_fmt_lakh(_sr_monthly_tgt)}"
                                 if _sr_monthly_tgt > 0 else "100% (set monthly target)"),
                        _SR_MODE_CUSTOM: "Custom %",
                    }
                    _sr_new_mode = st.radio(
                        "Measure salespeople against",
                        _sr_mode_opts,
                        index=(_sr_mode_opts.index(_sr_active_mode)
                               if _sr_active_mode in _sr_mode_opts else 0),
                        format_func=lambda m: _sr_mode_names.get(m, m),
                        horizontal=True,
                        key=f"sr_mode_{_sr_st_fy}_{_sr_st_mon}",
                    )
                    _sr_new_custom = None
                    if _sr_new_mode == _SR_MODE_CUSTOM:
                        _cp1, _cp2 = st.columns([1, 2])
                        with _cp1:
                            _sr_new_custom = float(st.number_input(
                                "Custom % of monthly target",
                                min_value=1.0, max_value=300.0,
                                value=_sr_custom_pct, step=1.0, format="%.1f",
                                key=f"sr_custom_pct_{_sr_st_fy}_{_sr_st_mon}",
                                help="e.g. 90 for 90%, 95 for 95%. Every salesperson's "
                                     "target is rescaled in the same proportion.",
                            ))
                        with _cp2:
                            if _sr_monthly_tgt > 0:
                                st.write("")
                                st.markdown(
                                    f"= **{_sr_fmt_lakh(_sr_monthly_tgt * _sr_new_custom / 100)}** "
                                    f"({_sr_fmt_lakh(_sr_monthly_tgt)} × {_sr_new_custom:g}%)"
                                )
                    _sr_need_mt = (_SR_TARGET_MODES.get(_sr_new_mode) is not None
                                   and _sr_monthly_tgt <= 0)
                    if _sr_need_mt:
                        st.info("Save the monthly target first to use 100% / Custom %.")
                    _sr_unchanged = (_sr_new_mode == _sr_active_mode and (
                        _sr_new_mode != _SR_MODE_CUSTOM
                        or abs((_sr_new_custom or 0) - _sr_custom_pct) < 0.005))
                    _sr_apply_lbl = (f"{_sr_new_custom:g}% (custom)"
                                     if _sr_new_mode == _SR_MODE_CUSTOM
                                     else ("Aspired Target" if _sr_new_mode == _SR_MODE_STRETCH
                                           else _sr_new_mode))
                    if st.button(
                        f"🔁 Apply '{_sr_apply_lbl}' to {_sr_scope_lbl}",
                        type="primary",
                        use_container_width=True,
                        key="sr_mode_apply",
                        disabled=_sr_unchanged or _sr_need_mt,
                    ):
                        with st.spinner("Updating salesperson targets…"):
                            try:
                                _sr_mres = _sr_set_store_target_mode(
                                    _sr_st_fy, _sr_st_mon, _sr_new_mode, _sr_new_custom)
                            except Exception as _sr_exc:
                                _sr_mres = {"ok": False, "msg": f"Failed: {_sr_exc}"}
                        if _sr_mres.get("ok"):
                            st.success("✅ " + _sr_mres.get("msg", "Updated."))
                            st.cache_data.clear()
                            st.rerun()
                        else:
                            st.error("❌ " + _sr_mres.get("msg", "Could not switch mode."))


        st.divider()

        st.subheader("📊 Target vs Achievement (BILL SALES without GST)")

        _sr_today_tgt = datetime.now().date()
        _sr_tfc1, _sr_tfc2 = st.columns(2)
        with _sr_tfc1:
            _sr_view_from = st.date_input(
                "From (Month Start)", value=_sr_today_tgt.replace(day=1),
                min_value=FY_START, max_value=_sr_today_tgt, key="sr_tgt_from",
                help="Defaults to current month. Change to view earlier months.",
            )
            _sr_view_from = _sr_view_from.replace(day=1)
        with _sr_tfc2:
            _sr_view_to = st.date_input(
                "To (Month End)", value=_sr_today_tgt,
                min_value=FY_START, max_value=_sr_today_tgt, key="sr_tgt_to",
            )
            _sr_last_day = calendar.monthrange(_sr_view_to.year, _sr_view_to.month)[1]
            _sr_view_to  = _sr_view_to.replace(day=_sr_last_day)

        _sr_month_list = []
        _sr_cur = _sr_view_from.replace(day=1)
        while _sr_cur <= _sr_view_to:
            _sr_month_list.append((_sr_cur.month, _sr_cur.year))
            _sr_nm = _sr_cur.month + 1
            _sr_ny = _sr_cur.year
            if _sr_nm > 12:
                _sr_nm = 1
                _sr_ny += 1
            _sr_cur = date(_sr_ny, _sr_nm, 1)

        _sr_refresh_col, _sr_refresh_info = st.columns([1, 3])
        with _sr_refresh_col:
            _sr_refresh_ach_clicked = st.button(
                "🔄 Refresh Achievement",
                type="secondary",
                use_container_width=True,
                key="sr_refresh_achievement",
                help=(
                    "Reloads achievement directly from the SALE INVOICE- <Month> "
                    "sheet (OPS) for each selected month and re-sums the Taxable "
                    "Value (without GST) per salesperson. Invoices are populated "
                    "into that sheet by the daily invoice fetch — this button only "
                    "re-reads and re-totals what is already stored there."
                ),
            )
        with _sr_refresh_info:
            st.caption(
                "Achievement = total **Taxable Value (without GST)** of WFX invoices, "
                "grouped by Sales Executive — same source as *Monthly Sales from "
                "Invoices* above."
            )

        if _sr_refresh_ach_clicked:
            with st.spinner(
                "Refreshing achievement from the SALE INVOICE- <Month> sheet(s)…"
            ):
                # Read the achievement DIRECTLY from each month's
                # "SALE INVOICE- <Month>" sheet in OPS. Those sheets are already
                # populated by the daily invoice fetch, so this button never
                # touches email — it only re-reads the stored invoices and
                # re-sums the Taxable Value (without GST) per salesperson.

                # 1) Drop the Google-Sheet cache so we read the latest rows.
                try:
                    get_df.clear()
                except Exception:
                    pass

                # 2) Back-fill any blank Sales Executive from the OPS order
                #    sheets so every invoice is attributed to the salesperson
                #    whose name belongs to it (never lost as "UNKNOWN").
                _sr_enrich_by_month: dict[str, str] = {}
                _sr_seen_refresh: set[str] = set()
                for _sr_rm, _sr_ry in _sr_month_list:
                    _sr_mname = calendar.month_name[_sr_rm]
                    if _sr_mname in _sr_seen_refresh:
                        continue
                    _sr_seen_refresh.add(_sr_mname)
                    _sr_enrich_by_month[_sr_mname] = reenrich_sales_executives(_sr_mname)

                # 3) Clear the derived caches so the re-sum reads the freshly
                #    back-filled sheet.
                try:
                    get_df.clear()
                    _sr_load_invoice_achievement.clear()
                    _load_invoice_data_sr.clear()
                except Exception:
                    pass

                # 4) Re-sum achievement per salesperson straight from the sheet.
                _sr_refresh_msgs = []
                for _sr_rm, _sr_ry in _sr_month_list:
                    _sr_mname = calendar.month_name[_sr_rm]
                    _sr_grp = _sr_load_invoice_achievement(_sr_mname)
                    _sr_enrich_msg = _sr_enrich_by_month.get(_sr_mname, "")
                    if _sr_grp is None or _sr_grp.empty:
                        _sr_refresh_msgs.append(
                            f"**{_sr_mname} {_sr_ry}**: no WFX invoices stored in "
                            f"the SALE INVOICE- {_sr_mname} sheet yet."
                        )
                    else:
                        _sr_month_total = money_sum(_sr_grp["AMOUNT"])
                        _sr_refresh_msgs.append(
                            f"**{_sr_mname} {_sr_ry}**: {len(_sr_grp)} salesperson(s) · "
                            f"₹{_sr_fmt_money(_sr_month_total)} total achievement"
                            + (f" — {_sr_enrich_msg}" if _sr_enrich_msg else "")
                        )

            st.success("✅ Achievement refreshed from the SALE INVOICE- <Month> sheet(s).")
            for _sr_rm_msg in _sr_refresh_msgs:
                st.write(_sr_rm_msg)
            st.rerun()

        # Union of salespeople with a target set AND anyone who appears as a
        # Sales Executive on an invoice in the selected months, even if they
        # aren't in the Sales Team sheet / dropdown.
        _sr_invoice_sp: set[str] = set()
        _sr_seen_month_names: set[str] = set()
        for _sr_m3, _sr_y3 in _sr_month_list:
            _sr_mname = calendar.month_name[_sr_m3]
            if _sr_mname in _sr_seen_month_names:
                continue
            _sr_seen_month_names.add(_sr_mname)
            _sr_inv_grp = _sr_load_invoice_achievement(_sr_mname)
            if _sr_inv_grp is not None and not _sr_inv_grp.empty:
                _sr_invoice_sp.update(_sr_inv_grp["SALES PERSON"].tolist())

        # B2B / FREE STOCK categories are listed after the people.
        _sr_all_sp = sorted(
            set(canonical_person(s, _sr_sales_people) for s in _sr_sales_people) | _sr_invoice_sp,
            key=lambda s: (s in BILL_CATEGORIES, s),
        )

        _sr_rows = []
        for _sr_sp in _sr_all_sp:
            for _sr_m, _sr_y in _sr_month_list:
                _sr_target      = _sr_iq_target_rupees(_sr_sp, _sr_m, _sr_y)
                _sr_achievement = _sr_compute_achievement(_sr_sp, _sr_m, _sr_y)
                _sr_rows.append({
                    "Month":            f"{calendar.month_name[_sr_m]} {_sr_y}",
                    "_month":           _sr_m,
                    "_year":            _sr_y,
                    "_category":        _sr_sp in BILL_CATEGORIES,
                    "Sales Person":     _sr_sp,
                    "Target (₹)":       _sr_target,
                    "Achievement (₹)":  _sr_achievement,
                    "Achieved %":       round((_sr_achievement / _sr_target * 100), 1) if _sr_target > 0 else 0.0,
                })

        _sr_result_df = pd.DataFrame(_sr_rows)
        _sr_result_df = _sr_result_df[
            # != 0 (not > 0): a salesperson whose month nets negative (credit
            # notes) must still be listed, or the table total drifts from the
            # invoice total.
            (_sr_result_df["Target (₹)"] != 0) | (_sr_result_df["Achievement (₹)"] != 0)
        ].copy()
        _sr_result_df = _sr_result_df.sort_values(
            ["_year", "_month", "_category", "Sales Person"]
        ).reset_index(drop=True)

        if _sr_result_df.empty:
            st.info("No targets set or sales recorded in this date range. Use the form above to set targets.")
        else:
            _sr_achieved_count  = int((_sr_result_df["Achieved %"] >= 100).sum())
            _sr_total_sp_months = int((~_sr_result_df["_category"]).sum())
            _sr_total_target      = money_sum(_sr_result_df["Target (₹)"])
            _sr_total_achievement = money_sum(_sr_result_df["Achievement (₹)"])
            # Overall % is ALWAYS on the store's Monthly Target (100%), whichever
            # target is active. Months with no Monthly Target saved are left out.
            _sr_store_tgt, _sr_store_ach, _sr_no_store_tgt = 0.0, 0.0, []
            for _sr_m4, _sr_y4 in _sr_month_list:
                _sr_mt_lakh = 0.0
                if _SR_IQ_AVAILABLE:
                    _sr_mt_lakh = float(_sr_get_monthly_store_setting(
                        _sr_get_fy_str(_sr_m4, _sr_y4),
                        _SR_MONTH_NAMES[_sr_m4])["monthly_target"])
                if _sr_mt_lakh <= 0:
                    _sr_no_store_tgt.append(f"{calendar.month_name[_sr_m4]} {_sr_y4}")
                    continue
                _sr_store_tgt += _sr_mt_lakh * 100_000
                _sr_store_ach += float(money_sum(_sr_result_df.loc[
                    (_sr_result_df["_month"] == _sr_m4)
                    & (_sr_result_df["_year"] == _sr_y4), "Achievement (₹)"]))
            _sr_has_store_tgt = _sr_store_tgt > 0
            _sr_overall_pct = (_sr_store_ach / _sr_store_tgt * 100
                               if _sr_has_store_tgt else 0.0)
            _sr_team_at = (f"The team is at {_sr_overall_pct:.1f}% of the Monthly Target"
                           if _sr_has_store_tgt else "The Monthly Target is not set yet")

            if 0 < _sr_total_sp_months == _sr_achieved_count:
                _sr_mc, _sr_mi = "#2e7d32", "🏆"
                _sr_mt = (f"Outstanding! Every salesperson has hit their target. "
                          f"The entire team is firing on all cylinders — keep this momentum going!")
            elif _sr_achieved_count > 0:
                _sr_mc, _sr_mi = "#1565c0", "🌟"
                _sr_mt = (f"{_sr_achieved_count} out of {_sr_total_sp_months} salesperson-months have crossed "
                          f"their target! {_sr_team_at} — "
                          f"push harder and bring everyone across the finish line!")
            elif _sr_overall_pct >= 80:
                _sr_mc, _sr_mi = "#e65100", "💪"
                _sr_mt = (f"So close! {_sr_team_at}. "
                          f"One final push this month can make all the difference — you've got this!")
            else:
                _sr_mc, _sr_mi = "#b71c1c", "🔥"
                _sr_mt = (f"{_sr_team_at}. "
                          f"Every conversation is an opportunity — believe in yourselves and make it happen!")

            st.markdown(f"""
            <div style="background:{_sr_mc}18;border-left:5px solid {_sr_mc};
                        padding:14px 20px;border-radius:6px;margin-bottom:16px">
                <span style="font-size:20px">{_sr_mi}</span>
                <span style="font-size:15px;color:{_sr_mc};font-weight:600;margin-left:8px">
                    {_sr_mt}
                </span>
            </div>
            """, unsafe_allow_html=True)

            _sr_sk0, _sr_sk1, _sr_sk2, _sr_sk3, _sr_sk4 = st.columns(5)
            _sr_sk0.metric("🎯 Monthly Target",
                           fmt_inr(_sr_store_tgt) if _sr_has_store_tgt else "Not set")
            _sr_sk1.metric("🚀 Aspired Target",    fmt_inr(_sr_total_target),
                           help="Sum of the salespeople's active targets.")
            _sr_sk2.metric("💰 Total Achievement", fmt_inr(_sr_total_achievement))
            _sr_sk3.metric("📈 Overall %",
                           f"{_sr_overall_pct:.1f}%" if _sr_has_store_tgt else "—",
                           help="Achievement ÷ Monthly Target (100%), whichever "
                                "target mode is active.")
            _sr_sk4.metric("🏅 Targets Hit",       f"{_sr_achieved_count} / {_sr_total_sp_months}")
            if _sr_no_store_tgt:
                st.caption("Overall % leaves out months with no Monthly Target saved: "
                           + ", ".join(_sr_no_store_tgt) + ".")

            def _sr_row_style(row):
                pct = row["Achieved %"]
                tgt = row["Target (₹)"]
                if tgt == 0:
                    return ["background-color:#f5f5f5"] * len(row)
                if pct >= 100:
                    return ["background-color:#c8e6c9;font-weight:bold"] * len(row)
                if pct >= 80:
                    return ["background-color:#fff3e0"] * len(row)
                return ["background-color:#ffcdd2"] * len(row)

            _sr_styled_df = (
                _sr_result_df[["Month", "Sales Person", "Target (₹)", "Achievement (₹)", "Achieved %"]]
                .copy()
                .style
                .apply(_sr_row_style, axis=1)
                .format({
                    "Target (₹)":      _sr_fmt_money_rs,
                    "Achievement (₹)": _sr_fmt_money_rs,
                    "Achieved %":      lambda v: f"{v:.1f}% ✅" if v >= 100 else f"{v:.1f}%",
                })
            )

            st.dataframe(_sr_styled_df, use_container_width=True, hide_index=True)
            st.caption(
                "🟢 Green = Target achieved (≥100%)  ·  "
                "🟠 Orange = Close (80–99%)  ·  "
                "🔴 Red = Needs attention (<80%)"
            )
            st.caption(
                "Target source: **Incentive_Quarterly_Targets** (Lakh).  "
                "Achievement source: **Taxable Value (without GST)** of WFX "
                "invoices from the *SALE INVOICE- <Month>* sheets, grouped by "
                "Sales Executive. Invoices of **B2B** orders are under **B2B** "
                "(except those of NAZRIN, SKS and BKD) and invoices of **FREE "
                "STOCK** orders under **FREE STOCK**, not under a salesperson."
            )

            _sr_cur_m, _sr_cur_y = _sr_today_tgt.month, _sr_today_tgt.year
            _sr_chart_df = _sr_result_df[
                (_sr_result_df["_month"] == _sr_cur_m) & (_sr_result_df["_year"] == _sr_cur_y)
            ].copy()

            if not _sr_chart_df.empty:
                _sr_has_achievement = _sr_chart_df["Achievement (₹)"].sum() > 0
                st.subheader(f"📊 {calendar.month_name[_sr_cur_m]} {_sr_cur_y} — Team Snapshot")
                if _sr_has_achievement:
                    _sr_fig2 = go.Figure()
                    _sr_fig2.add_trace(go.Bar(
                        name="Target",
                        x=_sr_chart_df["Sales Person"],
                        y=_sr_chart_df["Target (₹)"],
                        marker_color="#90caf9",
                        opacity=0.85,
                    ))
                    _sr_fig2.add_trace(go.Bar(
                        name="Achievement",
                        x=_sr_chart_df["Sales Person"],
                        y=_sr_chart_df["Achievement (₹)"],
                        marker_color=[
                            "#2e7d32" if v >= t else ("#e65100" if v >= 0.8 * t else "#c62828")
                            for v, t in zip(_sr_chart_df["Achievement (₹)"], _sr_chart_df["Target (₹)"])
                        ],
                        opacity=0.9,
                    ))
                    _sr_fig2.update_layout(
                        barmode="group",
                        height=350,
                        yaxis_title="Amount (₹)",
                        margin=dict(t=20, b=40),
                        legend=dict(
                            orientation="h", yanchor="bottom", y=1.02,
                            xanchor="right", x=1,
                        ),
                    )
                    _sr_fig2.update_yaxes(tickprefix="₹", tickformat=",.0f")
                    st.plotly_chart(_sr_fig2, use_container_width=True)
                else:
                    st.info(
                        f"No sales recorded yet for {calendar.month_name[_sr_cur_m]} {_sr_cur_y}. "
                        "The chart will appear once achievement data is available."
                    )

st.divider()

# =========================================================
# SECTION — Sales Person leaderboard + GMB
# =========================================================
st.subheader("🏆 Sales Person Leaderboard")

if "SALES PERSON" in crm.columns:
    _sp_crm = crm.copy()   # already FY-filtered
    _has_order_no = "ORDER NO" in _sp_crm.columns

    def _sp_agg(g):
        rev = g["ORDER VALUE"].sum()
        ord_cnt = g["ORDER NO"].nunique() if _has_order_no else len(g)
        return pd.Series({"REVENUE": rev, "ORDERS": ord_cnt})

    sp_df = (
        _sp_crm.assign(SP=lambda d: d["SALES PERSON"].astype(str).str.strip().str.title())
               .query("SP != '' and SP != 'Nan' and SP != 'None'")
               .groupby("SP")
               .apply(_sp_agg)
               .reset_index()
               .sort_values("REVENUE", ascending=False)
    )
    if not sp_df.empty:
        st.caption(
            f"FY 2026-27 · {FY_START.strftime('%d %b %Y')} to {today_dt.strftime('%d %b %Y')}"
        )
        _display_sp = sp_df.copy()
        _display_sp["REVENUE"] = _display_sp["REVENUE"].apply(lambda v: f"₹{_fmt_num(v)}")
        st.dataframe(
            _display_sp.rename(columns={"SP": "Sales Person",
                                        "REVENUE": "Revenue (₹)",
                                        "ORDERS": "Orders"}),
            use_container_width=True, hide_index=True,
        )
        chart_sp = alt.Chart(sp_df.head(10)).mark_bar().encode(
            x=alt.X("REVENUE:Q", title="Revenue (₹)"),
            y=alt.Y("SP:N", sort="-x", title="Sales Person"),
            tooltip=["SP",
                     alt.Tooltip("REVENUE:Q", format=",.0f"),
                     "ORDERS"],
        ).properties(height=320)
        st.altair_chart(chart_sp, use_container_width=True)

# GMB ratings (REVIEW column — typical values 1..5)
if "REVIEW" in crm.columns and "SALES PERSON" in crm.columns:
    rev = crm.copy()
    rev["RATING"] = pd.to_numeric(rev["REVIEW"], errors="coerce")
    rev = rev.dropna(subset=["RATING"])
    if not rev.empty:
        st.subheader("⭐ GMB Ratings by Sales Person")
        gmb = (
            rev.assign(SP=rev["SALES PERSON"].astype(str).str.strip().str.title())
               .groupby("SP")
               .agg(AVG_RATING=("RATING", "mean"),
                    REVIEWS=("RATING", "count"))
               .reset_index()
               .query("REVIEWS >= 1")
               .sort_values(["AVG_RATING", "REVIEWS"], ascending=[False, False])
        )
        if not gmb.empty:
            top_gmb = gmb.iloc[0]
            st.success(
                f"🏅 Highest-rated sales person: **{top_gmb['SP']}** "
                f"(avg ⭐ {top_gmb['AVG_RATING']:.2f} from {int(top_gmb['REVIEWS'])} reviews)"
            )
            st.dataframe(
                gmb.rename(columns={"SP": "Sales Person",
                                    "AVG_RATING": "Avg ⭐",
                                    "REVIEWS": "Reviews"}),
                use_container_width=True, hide_index=True,
            )

st.divider()

# =========================================================
# SECTION 5 — Category & Product mix
# =========================================================
st.subheader("🛋️ Category & Product Mix")

if "CATEGORY" in crm.columns:
    _CAT_ALIASES = {"HF": "HOME FURNITURE", "HS": "HOME STORAGE"}
    cat_df = (
        crm.assign(CAT=lambda d: d["CATEGORY"].astype(str).str.upper().str.strip()
                                               .map(lambda v: _CAT_ALIASES.get(v, v)))
           .query("CAT != '' and CAT != 'NAN' and CAT != 'NONE'")
           .groupby("CAT")
           .agg(REVENUE=("ORDER VALUE", "sum"),
                ORDERS=("ORDER VALUE", "count"))
           .reset_index()
           .sort_values("REVENUE", ascending=False)
    )
    if not cat_df.empty:
        chart_cat = alt.Chart(cat_df).mark_arc(innerRadius=60).encode(
            theta="REVENUE:Q",
            color="CAT:N",
            tooltip=["CAT", alt.Tooltip("REVENUE:Q", format=",.0f"), "ORDERS"],
        ).properties(height=320, title="Revenue Share by Category")
        cA, cB = st.columns([1, 1])
        cA.altair_chart(chart_cat, use_container_width=True)
        cB.dataframe(
            cat_df.rename(columns={"CAT": "Category",
                                   "REVENUE": "Revenue (₹)",
                                   "ORDERS": "Orders"}),
            use_container_width=True, hide_index=True,
        )

prod_col = "PRODUCT NAME" if "PRODUCT NAME" in crm.columns else None
if prod_col:
    # Best product per month
    pm = (
        crm.dropna(subset=[prod_col, "MONTH"])
           .groupby(["MONTH", prod_col])
           .agg(REVENUE=("ORDER VALUE", "sum"))
           .reset_index()
    )
    if not pm.empty:
        pm = pm.loc[pm.groupby("MONTH")["REVENUE"].idxmax()].reset_index(drop=True)
        pm = pm.sort_values("MONTH", ascending=False).head(12)
        pm.columns = ["Month", "Best-Selling Product", "Revenue (₹)"]
        st.markdown("**🏆 Best-Selling Product Each Month (last 12 months)**")
        st.dataframe(pm, use_container_width=True, hide_index=True)

st.divider()

# =========================================================
# SECTION 6 — Customer cohort summary
# =========================================================
st.subheader("👥 Customer Cohort Snapshot")

if "CUSTOMER NAME" in crm.columns:
    cust = (
        crm.groupby("CUSTOMER NAME")
           .agg(TOTAL_VALUE=("ORDER VALUE", "sum"),
                ORDERS=("ORDER VALUE", "count"),
                LAST_ORDER=("ORDER DATE", "max"))
           .reset_index()
    )
    cust["DAYS_SINCE"] = (pd.Timestamp(today_dt) - cust["LAST_ORDER"]).dt.days

    def _seg(r):
        if r["TOTAL_VALUE"] >= 500_000:        return "💎 High-Value"
        if r["DAYS_SINCE"] is pd.NaT:          return "Unknown"
        if r["DAYS_SINCE"] >= 180:             return "💤 Dormant"
        if r["DAYS_SINCE"] >= 90:              return "⚠️ At-Risk"
        if r["ORDERS"] >= 2:                   return "🔁 Loyal"
        return "✨ New / Active"
    cust["COHORT"] = cust.apply(_seg, axis=1)

    cohort_summary = (
        cust.groupby("COHORT")
            .agg(CUSTOMERS=("CUSTOMER NAME", "count"),
                 REVENUE=("TOTAL_VALUE", "sum"))
            .reset_index()
            .sort_values("REVENUE", ascending=False)
    )
    cA, cB = st.columns([1, 1])
    cA.dataframe(
        cohort_summary.rename(columns={"COHORT": "Cohort",
                                       "CUSTOMERS": "Customers",
                                       "REVENUE": "Revenue (₹)"}),
        use_container_width=True, hide_index=True,
    )
    chart_coh = alt.Chart(cohort_summary).mark_bar().encode(
        x=alt.X("REVENUE:Q", title="Revenue (₹)"),
        y=alt.Y("COHORT:N", sort="-x"),
        color="COHORT:N",
        tooltip=["COHORT", "CUSTOMERS",
                 alt.Tooltip("REVENUE:Q", format=",.0f")],
    ).properties(height=240)
    cB.altair_chart(chart_coh, use_container_width=True)

st.divider()

# =========================================================
# SECTION 7 — Odia Festival Calendar (live + offline fallback)
# =========================================================
st.subheader("🪔 Odia Festival Calendar — Plan Your Year")

# ── Static fallback list (curated) ──────────────────────────────────────────
STATIC_FALLBACK = [
    {"date": "2026-04-14", "festival": "Pana Sankranti / Odia New Year",
     "type": "Major Cultural", "decoration": "Marigold flowers, jhoti pattern, sandalwood paste at the entrance"},
    {"date": "2026-04-26", "festival": "Akshaya Tritiya",
     "type": "Auspicious — Big buying day",
     "decoration": "Gold-themed tassels, brass diyas, red & gold drapes"},
    {"date": "2026-06-14", "festival": "Raja Parba (Day 1)",
     "type": "Regional — Women's festival, peak footfall",
     "decoration": "Floral swings (Doli), pithapithia rangoli, leaf garlands"},
    {"date": "2026-07-16", "festival": "Ratha Yatra / Car Festival",
     "type": "Massive Peak — City celebration",
     "decoration": "Mini chariot motifs, red/yellow fabrics, Jagannath patachitra"},
    {"date": "2026-08-09", "festival": "Sawan / Sravana",
     "type": "Cultural", "decoration": "Green drapes, mango leaf toran, terracotta artefacts"},
    {"date": "2026-09-15", "festival": "Ganesh Chaturthi",
     "type": "Buying day", "decoration": "Modak motifs, red hibiscus garlands"},
    {"date": "2026-10-20", "festival": "Durga Puja / Dussehra",
     "type": "Shopping Peak — week-long",
     "decoration": "Pandal-themed drapes, terracotta Durga miniatures, marigold curtains"},
    {"date": "2026-10-25", "festival": "Kumar Purnima",
     "type": "Cultural — Women's festival",
     "decoration": "Moon-themed lighting, white-and-gold tassels, betel leaf trays"},
    {"date": "2026-11-08", "festival": "Diwali",
     "type": "Mega Sale", "decoration": "Diyas, rangoli mats, fairy lights, brass artefacts"},
    {"date": "2026-11-13", "festival": "Kartika Purnima / Boita Bandana",
     "type": "Cultural — Coastal heritage",
     "decoration": "Paper boats with diyas at entrance, blue/white drapes"},
    {"date": "2026-11-25", "festival": "Prathamastami",
     "type": "Family-buying day",
     "decoration": "Child-friendly displays, kids' room corner spotlight"},
]


@st.cache_data(ttl=24 * 3600)
def fetch_odia_festivals_live() -> list[dict]:
    """
    Try to pull the festival list from the public web. We attempt a small
    set of source URLs; the first one returning something usable wins.

    The function NEVER raises — it returns an empty list on failure so the
    static fallback is used.
    """
    sources = [
        "https://en.wikipedia.org/wiki/Public_holidays_in_Odisha",
        "https://en.wikipedia.org/wiki/Odia_calendar",
    ]
    parsed: list[dict] = []
    try:
        import urllib.request

        for url in sources:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    html = resp.read().decode("utf-8", errors="ignore")
            except Exception:
                continue

            # crude regex: <td>Festival</td> ... date string
            for m in re.finditer(
                r"<tr[^>]*>\s*<td[^>]*>([^<]+)</td>\s*<td[^>]*>([^<]+)</td>",
                html, flags=re.IGNORECASE,
            ):
                fest = re.sub(r"<[^>]+>", "", m.group(1)).strip()
                date_text = re.sub(r"<[^>]+>", "", m.group(2)).strip()
                if not fest or len(fest) > 80:
                    continue
                d = pd.to_datetime(date_text, errors="coerce")
                if pd.isna(d) or d.year < datetime.now().year:
                    continue
                parsed.append({"date": d.strftime("%Y-%m-%d"),
                               "festival": fest,
                               "type": "Web-sourced",
                               "decoration": ""})
            if parsed:
                break
    except Exception:
        return []
    return parsed[:25]


def get_festivals() -> pd.DataFrame:
    live = fetch_odia_festivals_live()
    data = live if live else STATIC_FALLBACK
    df = pd.DataFrame(data)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    return df


festivals = get_festivals()
upcoming  = festivals[festivals["date"] >= pd.Timestamp(today_dt)].head(10)

if upcoming.empty:
    st.info("No upcoming festivals in our calendar — falling back to next year.")
    upcoming = festivals.tail(10)

display = upcoming.copy()
display["Date"] = display["date"].dt.strftime("%a, %d-%b-%Y")
st.dataframe(
    display[["Date", "festival", "type", "decoration"]].rename(
        columns={"festival": "Festival", "type": "Type", "decoration": "Decoration Theme"}),
    use_container_width=True, hide_index=True,
)

next_fest = upcoming.iloc[0]
days_to   = (next_fest["date"].date() - today_dt).days

st.success(
    f"🚀 **Next big day:** **{next_fest['festival']}** in **{days_to} days** "
    f"({next_fest['date'].strftime('%d-%b-%Y')}). "
    f"Start showroom prep ~ {(next_fest['date'] - timedelta(days=4)).strftime('%d-%b')}."
)

# =========================================================
# SECTION 8 — Activation Strategies (no offers / discounts)
# =========================================================
st.markdown("### 🎯 Strategy Playbook for the Next Festival")
tab1, tab2, tab3 = st.tabs(["🎨 Showroom Decoration", "📣 Activation Plan", "🎮 In-Showroom Customer Games"])

with tab1:
    st.markdown(f"""
* **Theme:** Use the *“{next_fest['festival']}”* visual language — {next_fest['decoration'] or 'curated traditional Odia motifs'}.
* **Hero Display:** Create a 3-piece *Festival Living Room* set near the entrance — sofa + coffee table + accent lamp.
* **Sensory Branding:** Diffuse a sandalwood-jasmine fragrance + soft Odissi instrumental music.
* **Lighting:** Warm 2700 K spot-lights on premium upholstery; clay-diya rim around the storefront window.
* **Storytelling Walls:** Print 3 panels showing how each product looks during the festival in a real Odia home.
""")

with tab2:
    st.markdown(f"""
* **Pre-Festival WhatsApp Outreach:** From the *Customer Intelligence Engine* page, bulk-launch the High-Value + Loyal cohorts ~5 days before the festival with a personalised invite to a *“Private Festival Preview”*.
* **Showroom Walk-Through:** Block 2 evening slots for invitation-only walk-throughs of the new arrivals during festival week.
* **Cross-Promotions:** Tie up with 2–3 nearby premium stores (sweets, ethnic wear, jewellery) for a co-branded *“Festival Trail”* — customers showing a bill from any partner get a complimentary tea/sweet at our showroom.
* **Local Influencer Reels:** Commission 2 local micro-influencers (≤50 K followers) to shoot a 30 s Reel inside the festival display.
* **GMB Push:** Post 1 fresh photo of the festival display every 2 days on Google Business Profile + ask every walk-in for a 5-star review.
""")

with tab3:
    st.markdown(f"""
* **“Spin the Heritage Wheel”:** A wheel with 8 wedges (carved Odisha motifs). Walk-ins spin once → the wheel decides a *non-monetary* prize (free design consultation, complimentary delivery slot, free home-styling tip session, an Odia handicraft showpiece).
* **“Match the Motif”:** Print 12 cards with classic Odisha patterns (Pipili appliqué, Pattachitra, Tarakasi). Customer matches 4 in 60 s — winner gets a *home-design walk-through* with our designer.
* **“Pick Your Pithapithia”:** A jar of coloured rice powder; customer guesses the count → closest gets their next purchase delivery on priority.
* **Selfie Wall:** A festival-styled corner with hashtag *#FestivalAtInterio* — every selfie posted on Instagram & tagged earns a small Odia handicraft thank-you.
* **Kids' Corner during {next_fest['festival']}:** Mini activity (paper-boat painting for Kartika Purnima, lantern making for Diwali, etc.) → drives family footfall on a weekend afternoon.
""")

st.markdown(
    "---\n"
    "🛈 *Decoration & games are deliberately **non-discount** strategies, "
    "designed to drive footfall, brand recall and emotional connection — the "
    "long-tail growth levers for a premium showroom.*"
)
