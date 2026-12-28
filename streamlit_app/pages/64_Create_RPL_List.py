"""
pages/64_Create_RPL_List.py

CREATE RPL LIST — items booked at least twice in the last 6 months, kept in the
OPS tab "Create_RPL_list". Sub-page under "Inventory and Stocks".

Each item is categorised as Home Furniture / Home Storage / Kreation from the
Product Catalogue, with a category filter above the table.

Staff can change the Booking Quantity (− / +; 0 removes the item), add items from the Product
Catalogue, tick items and either save an Excel list as a Gmail draft
(Create RPL) or download it. Logic: services/create_rpl_service.py.
"""
import importlib
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import pandas as pd
import streamlit as st

from services import create_rpl_service as rpl

# Streamlit can keep an older copy of the service in memory after an update.
if not hasattr(rpl, "active_items"):
    rpl = importlib.reload(rpl)
COL_CODE, COL_DESC, COL_CAT = rpl.COL_CODE, rpl.COL_DESC, rpl.COL_CAT
COL_FREQ, COL_QTY = rpl.COL_FREQ, rpl.COL_QTY

st.set_page_config(layout="wide", page_title="Create RPL LIST", page_icon="📝")

st.title("📝 Create RPL LIST")
st.caption(
    f"Items booked in **{rpl.MIN_BOOKINGS} or more orders** in the last "
    f"**{rpl.WINDOW_MONTHS} months** (Franchise + 4S, cancelled items excluded)  ·  "
    f"Saved in the **{rpl.RPL_LIST_SHEET}** OPS Google Sheet tab."
)

ss = st.session_state
ss.setdefault("crpl_sel", set())      # keys of ticked items
ss.setdefault("crpl_nonce", 0)        # bumped to rebuild the row widgets
ss.setdefault("crpl_dirty", False)    # quantities changed but not yet saved


@st.cache_data(show_spinner=False)
def _catalogue_items() -> pd.DataFrame:
    return rpl.load_catalogue_items()


def _keys(df: pd.DataFrame) -> list[str]:
    return [rpl.item_key(c, d) for c, d in zip(df[COL_CODE], df[COL_DESC])]


def _set_list(df: pd.DataFrame) -> None:
    ss.crpl_df = df
    ss.crpl_sel &= set(_keys(df))
    ss.crpl_dirty = False
    ss.crpl_nonce += 1


# ─── Load / refresh ───────────────────────────────────────────────────────────
c1, c2, _ = st.columns([2, 2, 4])
refresh = c1.button("🔄 Refresh 6-month analysis", use_container_width=True,
                    disabled=ss.crpl_dirty,
                    help="Recount the bookings. Quantities and added items are kept.")
save_slot = c2.empty()

if "crpl_df" in ss and COL_CAT not in ss.crpl_df.columns:
    del ss.crpl_df                    # session opened before Category existed
if "crpl_df" not in ss or refresh:
    with st.spinner("Analysing the bookings of the last 6 months…"):
        try:
            if refresh:
                st.cache_data.clear()
            merged, booked, failed = rpl.refresh_list()
            ss.crpl_booked = dict(zip(_keys(booked), booked[COL_FREQ]))
            _set_list(merged)
            if failed:
                st.warning("⚠️ Could not read: " + ", ".join(failed)
                           + ". Booking frequencies may be incomplete — try Refresh again.")
        except Exception as e:
            st.error(f"❌ Could not refresh the RPL list: {e}")
            if "crpl_df" not in ss:
                try:
                    _set_list(rpl.read_list())
                    ss.crpl_booked = {}
                    st.info("Showing the last saved list.")
                except Exception:
                    st.stop()

df: pd.DataFrame = ss.crpl_df         # everything in the sheet
live = rpl.active_items(df)           # without the removed items (quantity 0)


def _save(new_df: pd.DataFrame) -> bool:
    try:
        rpl.save_list(new_df)
    except Exception as e:
        st.error(f"❌ Could not save to '{rpl.RPL_LIST_SHEET}': {e}")
        return False
    return True


if save_slot.button("💾 Save quantities to sheet", use_container_width=True,
                    type="primary" if ss.crpl_dirty else "secondary",
                    disabled=not ss.crpl_dirty):
    if _save(df):
        ss.crpl_dirty = False
        ss.crpl_msg = "✅ Quantities saved."
        st.rerun()

if ss.get("crpl_msg"):
    st.success(ss.pop("crpl_msg"))
if ss.crpl_dirty:
    st.warning("Quantities changed — click **💾 Save quantities to sheet** to keep them.")

# ─── Add items from the Product Catalogue ─────────────────────────────────────
st.markdown("### ➕ Add items from the Product Catalogue")
cat = _catalogue_items()
present = set(_keys(live))
labels = {r[COL_CODE]: f"{r[COL_CODE]} — {r[COL_DESC]} ({r['Product']})"
          for r in cat.to_dict("records") if r[COL_CODE] not in present}
a1, a2 = st.columns([5, 1], vertical_alignment="bottom")
to_add = a1.multiselect(
    "Type an item code or item description", list(labels),
    format_func=lambda c: labels.get(c, c), key=f"crpl_add_{ss.crpl_nonce}",
    placeholder="e.g. 30161803SD01119 or Slimline",
)
if a2.button("➕ Add to list", use_container_width=True, disabled=not to_add):
    extra = cat[cat[COL_CODE].isin(to_add)][[COL_CODE, COL_DESC, COL_CAT]].copy()
    extra[COL_FREQ] = [int(ss.crpl_booked.get(c, 0)) for c in extra[COL_CODE]]
    extra[COL_QTY] = 1
    # A removed item that is added again replaces its quantity-0 row.
    keep = df[[k not in to_add for k in _keys(df)]]
    new_df = rpl.clean_list(pd.concat([keep, extra], ignore_index=True))
    if _save(new_df):
        _set_list(new_df)
        ss.crpl_sel |= set(to_add)
        ss.crpl_msg = f"✅ Added and selected {len(to_add)} item(s)."
        st.rerun()

# ─── Table ────────────────────────────────────────────────────────────────────
st.markdown(f"### 📋 RPL List — {len(live)} items")
st.caption("To remove an item, press **−** until its Booking Quantity is 0.")

removed = df[df[COL_QTY] == 0]
if not removed.empty:
    with st.expander(f"🗑️ Removed items ({len(removed)})"):
        names = dict(zip(_keys(removed), (removed[COL_CODE] + " " + removed[COL_DESC]).str.strip()))
        back = st.multiselect("Put items back in the list", list(names),
                              format_func=lambda k: names.get(k, k),
                              key=f"crpl_back_{ss.crpl_nonce}")
        if st.button("↩️ Restore", disabled=not back):
            new_df = df.copy()
            new_df.loc[[k in back for k in _keys(df)], COL_QTY] = 1
            if _save(new_df):
                _set_list(new_df)
                ss.crpl_msg = f"✅ Restored {len(back)} item(s)."
                st.rerun()

if live.empty:
    st.info("There are no items in the list.")
    st.stop()

view = live.assign(_key=_keys(live))
t0, t1, t2, t3, t4 = st.columns([1.8, 2.4, 1, 1.4, 1.3], vertical_alignment="bottom")
counts = view[COL_CAT].value_counts()
category = t0.selectbox(
    "🗂️ Category", ["All"] + [c for c in rpl.CATEGORIES if c != rpl.CAT_OTHERS or c in counts],
    format_func=lambda c: f"{c} ({len(live) if c == 'All' else counts.get(c, 0)})",
    key="crpl_category",
)
if category != "All":
    view = view[view[COL_CAT] == category]
search = t1.text_input("🔎 Find in list", placeholder="Item code or description…").strip()
if search:
    hit = pd.Series(False, index=view.index)
    for c in (COL_CODE, COL_DESC):
        hit |= view[c].astype(str).str.contains(search, case=False, regex=False)
    view = view[hit]

per_page = t2.selectbox("Rows per page", [25, 50, 100])
if t3.button("☑️ Select all shown", use_container_width=True, disabled=view.empty,
             help="Ticks every item matching the category and search, on all pages."):
    ss.crpl_sel |= set(view["_key"])
    ss.crpl_nonce += 1
    st.rerun()
if t4.button("✖️ Clear selection", use_container_width=True, disabled=not ss.crpl_sel):
    ss.crpl_sel = set()
    ss.crpl_nonce += 1
    st.rerun()

pages = max(1, -(-len(view) // per_page))
page = 1
if pages > 1:
    page = st.selectbox("Page", range(1, pages + 1), format_func=lambda p: f"{p} of {pages}",
                        key=f"crpl_page_{category}_{search}_{per_page}")


def _toggle(key: str, widget: str) -> None:
    (ss.crpl_sel.add if ss[widget] else ss.crpl_sel.discard)(key)


def _change_qty(idx: int, key: str, widget: str) -> None:
    qty = int(ss[widget])
    ss.crpl_df.at[idx, COL_QTY] = qty
    ss.crpl_dirty = True
    if qty == 0:                      # removed: save at once, like adding an item
        ss.crpl_sel.discard(key)
        if _save(ss.crpl_df):
            ss.crpl_dirty = False
            ss.crpl_msg = f"🗑️ Removed {ss.crpl_df.at[idx, COL_DESC]} from the list."


WIDTHS = [0.6, 2, 3.4, 1.6, 1.6, 1.8]
if view.empty:
    st.info("No items match this category / search.")
with st.container(border=True):
    for col, title in zip(st.columns(WIDTHS),
                          ["Select", COL_CODE, COL_DESC, COL_CAT, "Booking Frequency (6 months)", COL_QTY]):
        col.markdown(f"**{title}**")
    for idx, row in view.iloc[(page - 1) * per_page: page * per_page].iterrows():
        key = row["_key"]
        w_sel = f"crpl_s_{ss.crpl_nonce}_{key}"
        w_qty = f"crpl_q_{ss.crpl_nonce}_{key}"
        ss.setdefault(w_sel, key in ss.crpl_sel)
        ss.setdefault(w_qty, int(row[COL_QTY]))
        cols = st.columns(WIDTHS, vertical_alignment="center")
        cols[0].checkbox(f"Select {row[COL_DESC]}", key=w_sel, label_visibility="collapsed",
                         on_change=_toggle, args=(key, w_sel))
        cols[1].text(row[COL_CODE] or "— no code —")
        cols[2].text(row[COL_DESC])
        cols[3].text(row[COL_CAT])
        cols[4].text(str(row[COL_FREQ]))
        cols[5].number_input(f"Quantity {row[COL_DESC]}", min_value=0, step=1, key=w_qty,
                             label_visibility="collapsed", on_change=_change_qty,
                             args=(idx, key, w_qty))

# ─── Create RPL / download ────────────────────────────────────────────────────
chosen = live[[k in ss.crpl_sel for k in _keys(live)]]
st.markdown(f"### 🧾 Selected — {len(chosen)} item(s)")
if chosen.empty:
    st.info("Tick one or more items in the table to create the RPL.")
else:
    st.dataframe(chosen[rpl.EXPORT_COLUMNS], hide_index=True, use_container_width=True)
    no_code = chosen[chosen[COL_CODE] == ""]
    if not no_code.empty:
        st.warning("⚠️ No item code found for: " + ", ".join(no_code[COL_DESC])
                   + ". The Item Code cell will be blank in the Excel file.")

b1, b2, _ = st.columns([2, 2, 4])
if b1.button("📧 Create RPL", type="primary", use_container_width=True, disabled=chosen.empty,
             help="Saves a Gmail draft with the Excel list attached. Nothing is sent."):
    with st.spinner("Saving the draft in Gmail…"):
        try:
            account = rpl.save_rpl_draft(chosen)
            st.success(f"✅ Draft with {len(chosen)} item(s) saved in the Gmail Drafts of "
                       f"**{account}** — open Gmail to add the recipient and send it.")
        except Exception as e:
            st.error(f"❌ Could not save the draft: {e}")
b2.download_button("⬇️ Download Excel", use_container_width=True, disabled=chosen.empty,
                   data=rpl.build_excel(chosen) if not chosen.empty else b"",
                   file_name=rpl.export_filename(), mime=rpl.XLSX_MIME)
