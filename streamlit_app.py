"""Start with: streamlit run streamlit_app.py"""

import streamlit as st

from app_pages import disciplines, working
from cybernews import ui
from cybernews.settings import FIRST, Settings

PAGES = {
    "library": ("Library", ":material/library_books:"),
    "add": ("Add", ":material/add_link:"),
    "briefs": ("Briefs", ":material/article:"),
    "topics": ("Topics", ":material/category:"),
    "settings": ("Settings", ":material/settings:"),
}


def show_pages(settings: Settings) -> tuple[st.Page, st.Page]:
    """The page to run, and the one to open first.

    Each discipline has pages with names of their own. Streamlit then keeps what is typed and chosen on them apart.
    """
    first = "settings" if ui.setup_missing(settings) else "library"
    ending = "" if settings.key == FIRST else f"-{settings.key}"
    pages = {
        name: st.Page(f"app_pages/{name}.py", title=title, icon=icon, url_path=name + ending, default=name == first)
        for name, (title, icon) in PAGES.items()
    }
    return st.navigation(list(pages.values()), position="top"), pages[first]


settings = ui.current()
st.set_page_config(page_title=f"{settings.name} news", page_icon=":material/library_books:", layout="wide")
page, _ = show_pages(settings)
if disciplines.picker(settings):
    _, first = show_pages(ui.current())
    st.switch_page(first)
if added := st.session_state.pop("discipline_added", None):
    st.success(f"{ui.plain(added)} is ready. Open the Add page to send it some links.")
with st.bottom:  # always in sight, however far the page is scrolled
    working.show()
page.run()
