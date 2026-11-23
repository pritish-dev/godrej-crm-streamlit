"""
pages/50_MIS_Update.py

MIS UPDATE — Daily BR_MIS Excel data viewer (cached)
Reads the cached MIS data from the 'MIS_Daily' Google Sheet (populated by
the 11 AM scheduled fetch). Avoids hitting Gmail every page-load.

An entire order is highlighted GREEN when every one of its line items has
Sales Order Qty == Sales Order Committed Qty — i.e. the whole order is
committed in MIS and ready for delivery.
"""

import sys
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import streamlit as st
import pandas as pd
from utils.helpers import fmt_inr, money_sum, to_indian_number_string
from services.mis_email_import import (
    MIS_SUBJECT,
    MIS_CACHE_SHEET,
    DISPLAY_COLUMNS,
    load_cached_mis,
    fetch_and_cache_mis,
)
from services.delivery_readiness import (
    ready_so_set,
    ready_mis_row_mask,
)

# ─── Page config ──────────────────────────────────────────────────────────────
st.set_page_config(layout="wide", page_title="MIS Update", page_icon="📦")

st.title("📦 MIS Update")
st.caption(
    f"Source email subject: **{MIS_SUBJECT}**  ·  "
    f"Cached daily at 11 AM into the **{MIS_CACHE_SHEET}** Google Sheet tab."
)

# ─── Session state cache ──────────────────────────────────────────────────────
if "mis_df" not in st.session_state:
    st.session_state.mis_df = pd.DataFrame()
if "mis_status" not in st.session_state:
    st.session_state.mis_status = ""
if "mis_loaded" not in st.session_state:
    st.session_state.mis_loaded = False

# ─── Fetch controls ───────────────────────────────────────────────────────────
col_btn, col_force, col_spacer = st.columns([1.7, 1.7, 5])

with col_btn:
    reload_clicked = st.button("🔁 Reload Cached MIS", use_container_width=True)

with col_force:
    force_fetch = st.button(
        "⚡ Force Fetch Now (Gmail)",
        type="primary",
        use_container_width=True,
        help="Manually re-pull today's MIS email and overwrite the MIS_Daily sheet.",
    )

# Auto-load on first visit
if not st.session_state.mis_loaded or reload_clicked:
    with st.spinner(f"Reading cached MIS data from '{MIS_CACHE_SHEET}'…"):
        df, status = load_cached_mis()
        st.session_state.mis_df     = df
        st.session_state.mis_status = status
        st.session_state.mis_loaded = True

if force_fetch:
    with st.spinner("Fetching today's MIS email and updating cache…"):
        df, status = fetch_and_cache_mis()
        # Re-load from sheet so we display the newly cached version
        if not df.empty:
            df, load_status = load_cached_mis()
            status = f"{status}\n{load_status}"
        st.session_state.mis_df     = df
        st.session_state.mis_status = status
        st.session_state.mis_loaded = True
        try:
            st.cache_data.clear()
        except Exception:
            pass

# ─── Status banner ────────────────────────────────────────────────────────────
status = st.session_state.mis_status
if status.startswith("✅"):
    st.success(status)
elif status.startswith("⚠️"):
    st.warning(status)
elif status.startswith("❌"):
    st.error(status)
    st.stop()
else:
    st.info(status or "Click **Reload Cached MIS** to load.")

df: pd.DataFrame = st.session_state.mis_df

if df.empty:
    st.stop()

# ─── Compute "ready" status for highlighting ──────────────────────────────────
# An entire order is READY (green) when every one of its line items satisfies
# "Sales Order Qty" == "Sales Order Committed Qty". Highlighting is driven
# purely by this whole-order commitment check — every fully-committed order is
# highlighted, regardless of customer/franchise reconciliation.
try:
    ready_sos = ready_so_set(df)
except Exception:
    ready_sos = set()

green_mask = ready_mis_row_mask(df, relevant_so_numbers=ready_sos)

# ─── Summary metrics ──────────────────────────────────────────────────────────
st.markdown("---")
m1, m2, m3, m4 = st.columns(4)
m1.metric("Total Orders", df["Sales Order No."].nunique() if "Sales Order No." in df.columns else len(df))
m2.metric("Total Line Items", len(df))

if "Sales Order Qty" in df.columns:
    try:
        total_qty = pd.to_numeric(df["Sales Order Qty"], errors="coerce").sum()
        m3.metric("Total Order Qty", to_indian_number_string(total_qty, 0))
    except Exception:
        m3.metric("Total Order Qty", "—")
else:
    m3.metric("Total Order Qty", "—")

m4.metric("🟢 Ready Items", int(green_mask.sum()))

# ─── Negative stock & pending value counters ──────────────────────────────────
# Strip whitespace from all column names
df.columns = [c.strip() for c in df.columns]

def _find_col(df_cols, *exact_names):
    """Return first column matching any exact name, then fallback to partial match."""
    exact_lower = [n.lower() for n in exact_names]
    for c in df_cols:
        if c.lower() in exact_lower:
            return c
    # Fallback: partial match (all keywords must appear in the column name)
    for c in df_cols:
        cl = c.lower()
        if all(kw in cl for kw in exact_lower[0].split()):
            return c
    return None

_so_qty_col = _find_col(df.columns, "SO Qty", "Sales Order Qty")
_wh_col     = _find_col(df.columns, "Sales Order Warehouse", "Warehouse")

# Net Basic: try exact names first, then any col with both "net" and "basic"
_net_col = next(
    (c for c in df.columns if c.lower() in ("total net basic", "net basic value", "net basic")),
    next((c for c in df.columns if "net" in c.lower() and "basic" in c.lower()), None)
)

if _so_qty_col:
    so_qty_num = pd.to_numeric(df[_so_qty_col].astype(str).str.strip(), errors="coerce")
else:
    so_qty_num = pd.Series([float("nan")] * len(df), index=df.index)

if _wh_col:
    wh_col = df[_wh_col].astype(str).str.strip()
else:
    wh_col = pd.Series([""] * len(df), index=df.index)

neg_mask       = so_qty_num < 0
zbf11u_mask    = neg_mask & (wh_col == "ZBF11U")
zbf11t_mask    = neg_mask & (wh_col == "ZBF11T")
credited_qty   = int(so_qty_num[zbf11u_mask].sum()) if zbf11u_mask.any() else 0
to_be_credited = int(so_qty_num[zbf11t_mask].sum()) if zbf11t_mask.any() else 0

if _net_col:
    net_basic_num = pd.to_numeric(
        df[_net_col].astype(str).str.strip().str.replace(",", "", regex=False),
        errors="coerce"
    ).fillna(0)
else:
    net_basic_num = pd.Series([0.0] * len(df), index=df.index)

# Sum of ALL Net Basic values — negative SO Qty rows already carry negative Net Basic,
# so they deduct automatically from the total (e.g. 1000+2000-1800+5000 = 6200)
pending_order_val = money_sum(net_basic_num)

# Committed Items Value: sum of Net Basic for rows where Sales Order Committed Qty > 0
_committed_qty_col = _find_col(df.columns, "Sales Order Committed Qty", "Committed Qty")
if _committed_qty_col:
    committed_qty_num = pd.to_numeric(
        df[_committed_qty_col].astype(str).str.strip().str.replace(",", "", regex=False),
        errors="coerce"
    ).fillna(0)
    committed_mask = committed_qty_num > 0
    committed_items_val = money_sum(net_basic_num[committed_mask])
else:
    committed_items_val = 0.0

c1, c2, c3, c4 = st.columns(4)
c1.metric("CREDITED STOCK (ZBF11U)", to_indian_number_string(credited_qty, 0),
          help="Sum of SO Qty for negative stock items under warehouse ZBF11U")
c2.metric("To Be CREDITED STOCK (ZBF11T)", to_indian_number_string(to_be_credited, 0),
          help="Sum of SO Qty for negative stock items under warehouse ZBF11T")
c3.metric("PENDING ORDER VALUE", fmt_inr(pending_order_val),
          help="Total Net Basic (all rows) minus Net Basic of negative SO Qty rows")
# Rendered after the filters are applied — when "Committed Order" is selected it
# shows the value of the filtered committed orders instead of the default.
c4_slot = c4.empty()

# ─── Filters ──────────────────────────────────────────────────────────────────
st.markdown("### 🔍 Filters")

f1, f2, f3 = st.columns(3)

with f1:
    search_order = st.text_input("Search Sales Order No.", placeholder="e.g. SO123456")

with f2:
    search_customer = st.text_input(
        "Search Customer Name",
        placeholder="e.g. Rahul",
    ) if "Customer Name" in df.columns else ""

with f3:
    search_item = st.text_input("Search Item Description", placeholder="e.g. Wardrobe")

# Warehouse filter + Commitment filter
wh_col_ui, commit_col_ui = st.columns(2)

with wh_col_ui:
    if "Sales Order Warehouse" in df.columns:
        warehouses = ["All"] + sorted(df["Sales Order Warehouse"].dropna().unique().tolist())
        selected_wh = st.selectbox("Warehouse", warehouses)
    else:
        selected_wh = "All"

with commit_col_ui:
    commitment_filter = st.selectbox(
        "Commitment Status",
        [
            "All Items",
            "Committed Items Only",
            "Non-Committed Items Only",
            "Committed Order",
        ],
        help=(
            "‘Committed Order’ shows only orders (SO No.) where EVERY line item "
            "is committed — the same orders highlighted green above."
        ),
    )

# Apply filters (also filter the green_mask in lock-step)
filtered     = df.copy()
filtered_msk = green_mask.copy()

if search_order:
    keep = filtered["Sales Order No."].astype(str).str.contains(search_order, case=False, na=False)
    filtered     = filtered[keep]
    filtered_msk = filtered_msk.loc[filtered.index] if not filtered_msk.empty else filtered_msk

if search_customer and "Customer Name" in filtered.columns:
    keep = filtered["Customer Name"].astype(str).str.contains(search_customer, case=False, na=False)
    filtered     = filtered[keep]
    filtered_msk = filtered_msk.loc[filtered.index] if not filtered_msk.empty else filtered_msk

if search_item and "Item Description" in filtered.columns:
    keep = filtered["Item Description"].astype(str).str.contains(search_item, case=False, na=False)
    filtered     = filtered[keep]
    filtered_msk = filtered_msk.loc[filtered.index] if not filtered_msk.empty else filtered_msk

if selected_wh != "All" and "Sales Order Warehouse" in filtered.columns:
    keep = filtered["Sales Order Warehouse"] == selected_wh
    filtered     = filtered[keep]
    filtered_msk = filtered_msk.loc[filtered.index] if not filtered_msk.empty else filtered_msk

if commitment_filter == "Committed Order":
    # Show only orders where EVERY line item is committed (fully-committed SOs).
    # These are exactly the SO numbers in `ready_sos` that drive the green rows.
    if "Sales Order No." in filtered.columns:
        keep = filtered["Sales Order No."].astype(str).str.strip().isin(ready_sos)
        filtered     = filtered[keep]
        filtered_msk = filtered_msk.loc[filtered.index] if not filtered_msk.empty else filtered_msk
elif commitment_filter != "All Items" and _committed_qty_col and _committed_qty_col in filtered.columns:
    comm_num = pd.to_numeric(
        filtered[_committed_qty_col].astype(str).str.strip().str.replace(",", "", regex=False),
        errors="coerce"
    ).fillna(0)
    if commitment_filter == "Committed Items Only":
        keep = comm_num > 0
    else:  # Non-Committed Items Only
        keep = comm_num <= 0
    filtered     = filtered[keep]
    filtered_msk = filtered_msk.loc[filtered.index] if not filtered_msk.empty else filtered_msk

# ─── Committed Items / Order Value metric (label + value follow the Commitment Status filter) ──
if commitment_filter == "Committed Order":
    _committed_order_val = money_sum(net_basic_num.loc[filtered.index]) if len(filtered) else 0.0
    c4_slot.metric(
        "COMMITTED ORDER VALUE", fmt_inr(_committed_order_val),
        help="Sum of Net Basic Value of the fully-committed orders in the current filtered list",
    )
else:
    c4_slot.metric(
        "COMMITTED ITEMS VALUE", fmt_inr(committed_items_val),
        help="Sum of Net Basic Value for all items where Sales Order Committed Qty > 0",
    )

# ─── Data table ───────────────────────────────────────────────────────────────
st.markdown(f"### 📋 PO Data — {to_indian_number_string(len(filtered), 0)} rows  ·  🟢 Green = Ready for Delivery")

# Only show the 16 configured display columns (all columns are saved to the sheet)
show_cols   = [c for c in DISPLAY_COLUMNS if c in filtered.columns]
display_df  = filtered[show_cols].reset_index(drop=True)
display_df.index = range(1, len(display_df) + 1)
# Align the green mask to display_df's 1-based index so styling is looked up by
# label (row.name), NOT positionally. Without this, .iloc[row.name] shifts every
# row's colour by one (each row shows the row-below's readiness).
if not filtered_msk.empty:
    display_msk = filtered_msk.reset_index(drop=True)
else:
    display_msk = pd.Series([False] * len(display_df))
display_msk.index = display_df.index

def _row_style(row):
    try:
        if bool(display_msk.loc[row.name]):
            return ["background-color:#c8e6c9"] * len(row)
    except Exception:
        pass
    return [""] * len(row)

st.dataframe(
    display_df.style.apply(_row_style, axis=1),
    use_container_width=True,
    height=550,
    column_config={
        "Booking Date"              : st.column_config.TextColumn("Booking Date", width="small"),
        "Sales Order No."           : st.column_config.TextColumn("SO No.", width="small"),
        "Sales Order Position"      : st.column_config.TextColumn("SO Pos", width="small"),
        "Item Code"                 : st.column_config.TextColumn("Item Code", width="small"),
        "Item Description"          : st.column_config.TextColumn("Item Description", width="medium"),
        "Sales Order Qty"           : st.column_config.NumberColumn("SO Qty", width="small"),
        "Sales Order Warehouse"     : st.column_config.TextColumn("Warehouse", width="small"),
        "Total Discount"            : st.column_config.NumberColumn("Total Discount", width="small"),
        "Total Net Basic"           : st.column_config.NumberColumn("Total Net Basic", width="small"),
        "Discount Percentage"       : st.column_config.NumberColumn("Discount %", width="small", format="%.2f%%"),
        "Sales Order Committed Qty" : st.column_config.NumberColumn("Committed Qty", width="small"),
        "Customer Name"             : st.column_config.TextColumn("Customer Name", width="small"),
        "Contact No"                : st.column_config.TextColumn("Contact No", width="small"),
        "Inventory Commitment Date" : st.column_config.TextColumn("Inv. Commitment Date", width="small"),
        "Freight Order No"          : st.column_config.TextColumn("FO No.", width="small"),
        "FO Pos"                    : st.column_config.TextColumn("FO Pos", width="small"),
        "FO Firm Commitment Qty"    : st.column_config.NumberColumn("FO Committed", width="small"),
        "Address Line 2(Ship To)"   : st.column_config.TextColumn("Address 2", width="small"),
        "Address Line 3(Ship To)"   : st.column_config.TextColumn("Address 3", width="small"),
        "Address Line 4(Ship To)"   : st.column_config.TextColumn("Address 4", width="small"),
    },
)

# ─── Download ─────────────────────────────────────────────────────────────────
st.markdown("---")
csv_data = filtered.to_csv(index=False).encode("utf-8")
st.download_button(
    label="⬇️ Download Filtered Data as CSV",
    data=csv_data,
    file_name="MIS_PO_Data.csv",
    mime="text/csv",
)
