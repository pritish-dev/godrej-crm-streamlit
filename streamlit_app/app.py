"""
app.py - Navigation controller for Interio by Godrej Patia CRM
All page names in the sidebar are defined here via st.navigation().
The first page listed is shown by default when the app loads.
"""
import streamlit as st

from services.mobile import apply_mobile_optimizations
from services.app_login import require_login, sidebar_account_box

st.set_page_config(
    layout="wide",
    page_title="4sInteriors B2C Sales Dashboard",
    page_icon="🛋",
    initial_sidebar_state="expanded",
)

# Phone-only responsive polish for the mobile app / small screens.
# Purely additive CSS — desktop layout is unchanged. See services/mobile.py.
apply_mobile_optimizations()

# One login for web + Android + iPhone apps: same username/password as the
# 4S ordering app (OPS sheet → APP_ORDERING_CREDS). See services/app_login.py.
if require_login() is None:
    st.stop()

if "show_old_data_dashboard" not in st.session_state:
    st.session_state.show_old_data_dashboard = False
if "show_ops_migration" not in st.session_state:
    st.session_state.show_ops_migration = False

with st.sidebar:
    sidebar_account_box()
    st.markdown("---")
    st.markdown("### Page Settings")
    st.toggle(
        "Show Old Data Dashboard (Pre FY 26-27)",
        key="show_old_data_dashboard",
        help=(
            "Turn this on to view the historical (pre FY 26-27) data dashboard. "
            "When off, the page is hidden from the sidebar."
        ),
    )
    st.toggle(
        "Show OPS Migration (one-time admin tool)",
        key="show_ops_migration",
        help="Enable to access the one-time migration page that copies OPS data to the new Sheet 2. Remove this toggle and the page file once migration is done.",
    )
    st.markdown("---")

sales_handbook_pages = [
    st.Page("pages/30_Sales_Reports_and_Strategy.py",  title="Sales Reports and Strategy",          icon="💡"),
    st.Page("pages/28_Franchise_Pending_Orders.py",    title="Franchise Pending Orders",            icon="📥"),
    st.Page("pages/55_Monthend_Sales_Forecast.py",    title="Monthly Sales Target vs Achievement", icon="📅"),
    st.Page("pages/45_Monthly_Godrej_Booking.py",      title="Monthly Godrej Booking",              icon="📒"),
    st.Page("pages/90_Sales_Team_Tasks.py",            title="Sales Team Tasks",                    icon="✅"),
    st.Page("pages/95_Happy_Calling.py",               title="Happy Calling",                       icon="📞"),
    st.Page("pages/70_Leads.py",                       title="Leads",                               icon="🎯"),
    st.Page("pages/25_Godown_Undelivered_Items.py",    title="4s Godown Undelivered Items",         icon="📦"),
    st.Page("pages/27_Sales_Support_System.py",        title="Sales Support System",                icon="🤝"),
    st.Page("pages/29_SOP.py",                         title="SOP",                                 icon="📋"),
]

inventory_pages = [
    st.Page("pages/50_MIS_Update.py",          title="MIS UPDATE",         icon="📦"),
    st.Page("pages/60_Stock.py",               title="STOCK",              icon="🏭"),
    st.Page("pages/63_RPL_Stock.py",           title="RPL STOCK",          icon="🔁"),
    st.Page("pages/64_Create_RPL_List.py",     title="Create RPL LIST",    icon="📝"),
    st.Page("pages/62_34s_Stock.py",           title="34s Stock Details",  icon="📦"),
    st.Page("pages/65_Price_List.py",          title="Price List",         icon="💰"),
    st.Page("pages/40_Products_catalog.py",    title="Product Catalogue",  icon="🪑"),
    st.Page("pages/61_Discontinued_Products.py", title="Discontinued Products", icon="🚫"),
]

# Streamlit always moves the "" (empty-string) section to the TOP of the sidebar,
# regardless of dict insertion order. We use this for the first two pages so they
# appear at the top with no section header. Every other group uses a real, visible
# section name so its pages always render (a blank/zero-width header key caused the
# section's pages to disappear in Streamlit's collapsible nav).
nav_pages = {
    "": [
        st.Page("pages/b2c_dashboard.py",                   title="4sInteriors B2C Sales Dashboard", icon="🛋"),
        st.Page("pages/daily_b2c_sales.py",                 title="Daily B2C Sales",                 icon="📅"),
    ],
    "SALES HANDBOOK": sales_handbook_pages,
    "Inventory and Stocks": inventory_pages,
    "Analytics & Management": [
        st.Page("pages/17_Customer_Intelligence_Engine.py", title="Customer Intelligence Engine",    icon="🧠"),
        st.Page("pages/20_Product_Sales_Analysis.py",       title="Product Sales Analysis",          icon="📊"),
        st.Page("pages/100_Sales_Manager_Dashboard.py",     title="Sales Manager Dashboard",         icon="🏆"),
        st.Page("pages/01_CRM_Feature_Guide.py",            title="CRM FEATURE GUIDE",               icon="🗺️"),
    ],
}

if st.session_state.show_old_data_dashboard:
    nav_pages[""].append(
        st.Page("pages/old_data_dashboard.py", title="Old Data Dashboard", icon="📂")
    )

if st.session_state.show_ops_migration:
    nav_pages[""].append(
        st.Page("pages/00_OPS_Migration.py", title="OPS Data Migration (Admin)", icon="🔧")
    )

pg = st.navigation(nav_pages)
pg.run()
