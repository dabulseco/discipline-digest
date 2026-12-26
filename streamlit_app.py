"""Start with: streamlit run streamlit_app.py"""

import streamlit as st

from app_pages import working
from cybernews import ui
from cybernews.settings import load_settings

st.set_page_config(page_title="Cybersecurity news", page_icon=":material/security:", layout="wide")

ready = not ui.setup_missing(load_settings())
page = st.navigation(
    [
        st.Page("app_pages/library.py", title="Library", icon=":material/library_books:", default=ready),
        st.Page("app_pages/add.py", title="Add", icon=":material/add_link:"),
        st.Page("app_pages/briefs.py", title="Briefs", icon=":material/article:"),
        st.Page("app_pages/topics.py", title="Topics", icon=":material/category:"),
        st.Page("app_pages/settings.py", title="Settings", icon=":material/settings:", default=not ready),
    ],
    position="top",
)
working.show()
page.run()
