# main.py — Streamlit UI cu branding LASTING + selecție județ/localitate + scanare
import os
import io
import time
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from employees_extractor import crawl_and_extract_all_employees

# ──────────────────────────────────────────────────────────────
# Config inițial
load_dotenv()
st.set_page_config(
    page_title="LASTING — AI Web Scraper Agent",
    page_icon="🧭",
    layout="wide",
    menu_items=None,
)

# CSS: curățare și styling minimalist
HIDE_DEFAULT = """
<style>
#MainMenu, footer, header {visibility: hidden;}
.block-container {padding-top: 1.2rem; padding-bottom: 2rem;}
.l-card {background: #111318; border: 1px solid #2a2f3a; border-radius: 14px; padding: 18px 18px;}
.l-title {font-size: 1.9rem; font-weight: 700; letter-spacing: 0.2px;}
.l-sub {color: #b7c0cd;}
.l-badge {display:inline-block; background:#1e293b; color:#e2e8f0; padding:4px 10px; border-radius:999px; font-size:0.9rem;}
.stButton > button {border-radius: 10px; padding: 0.6rem 1.1rem; font-weight: 600;}
div[data-testid="stDataFrame"] {border: 1px solid #2a2f3a; border-radius: 12px;}
/* footer brand row */
.l-powered {color:#cbd5e1; font-size:0.95rem; text-align:right; margin-bottom:6px;}
</style>
"""
st.markdown(HIDE_DEFAULT, unsafe_allow_html=True)

# ──────────────────────────────────────────────────────────────
# Header cu branding LASTING (logo + titlu)
col_logo, col_title, _ = st.columns([0.12, 0.7, 0.18])
with col_logo:
    try:
        st.image("lasting.jpg", use_container_width=True)
    except Exception:
        st.write("")
with col_title:
    st.markdown(
        '<div class="l-title">AI Web Scraper Agent</div>'
        '<div class="l-sub">Extractor automat pentru site-urile primăriilor din România</div>',
        unsafe_allow_html=True,
    )

st.divider()

# ──────────────────────────────────────────────────────────────
# Încărcare CSV cu municipalități (Judet, Tip, Localitate, Website)
CSV_PATH = os.getenv("MUNICIPALITIES_CSV", "municipalities_full.csv")

@st.cache_data(show_spinner=False)
def load_municipalities(csv_path: str) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    df.columns = [c.strip() for c in df.columns]
    expected = {"Judet", "Tip", "Localitate", "Website"}
    missing = expected - set(df.columns)
    if missing:
        raise ValueError(f"Lipsesc coloane în CSV: {missing}. Aștept: {expected}")
    for c in ["Judet", "Tip", "Localitate", "Website"]:
        df[c] = df[c].astype(str).str.strip()
    return df

try:
    muni_df = load_municipalities(CSV_PATH)
except Exception as e:
    st.error(f"Nu am putut încărca '{CSV_PATH}': {e}")
    st.stop()

# ──────────────────────────────────────────────────────────────
# Panou de selecție Județ → Localitate
with st.container():
    left, mid, right = st.columns([0.34, 0.34, 0.32], gap="large")
    with left:
        judete = sorted(muni_df["Judet"].unique().tolist())
        default_idx = judete.index("Timiș") if "Timiș" in judete else 0
        judet = st.selectbox("Alege județul", judete, index=default_idx)
        muni_j = muni_df[muni_df["Judet"] == judet]
    with mid:
        localitati = sorted(muni_j["Localitate"].unique().tolist(), key=lambda x: x.lower())
        localitate = st.selectbox("Alege localitatea", localitati, index=0)
    with right:
        tip_val = muni_j[muni_j["Localitate"] == localitate]["Tip"].iloc[0]
        url_val = muni_j[muni_j["Localitate"] == localitate]["Website"].iloc[0]
        st.text_input("Tip unitate", tip_val, disabled=True)
        url_input = st.text_input("URL (din CSV, editabil dacă vrei)", url_val)

# Opțiuni de scanare
with st.expander("Opțiuni avansate", expanded=False):
    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        max_pages = st.slider("Max pagini de scanat", 10, 150, 60, step=10)
    with c2:
        min_chars = st.slider("Prag minim text/pagină", 60, 400, 120, step=20)
    with c3:
        deep_crawl = st.checkbox("Căutare adâncă (BFS)", True)
    with c4:
        force_dynamic = st.checkbox(
            "Randare dinamică (Selenium)", True,
            help="Folosește browser headless pentru paginile care se încarcă prin JavaScript."
        )
    with c5:
        ignore_kw = st.checkbox("Ignoră filtrul de cuvinte-cheie", True)

    debug = st.checkbox("Debug logs", False)

# ──────────────────────────────────────────────────────────────
# Acțiune: Scanează
run_col, _ = st.columns([0.18, 0.82])
with run_col:
    run = st.button("🔎 Scanează site-ul", use_container_width=True)

# Rezultate — containere
box_success = st.empty()
box_results = st.container()
box_details = st.container()

def _df_preview(df: pd.DataFrame) -> pd.DataFrame:
    cols = ["name", "role", "email", "phone", "department", "source_url", "confidence"]
    exist = [c for c in cols if c in df.columns]
    others = [c for c in df.columns if c not in exist]
    return df[exist + others]

if run:
    if not url_input or not url_input.startswith(("http://", "https://")):
        st.error("Te rog verifică URL-ul (trebuie să înceapă cu http:// sau https://).")
        st.stop()

    t0 = time.time()
    with st.spinner("Scanez site-ul… poate dura pe paginile dinamice."):
        result = crawl_and_extract_all_employees(
            url_input.strip(),
            max_pages=max_pages,
            min_chars=min_chars,
            ignore_keyword_filter=ignore_kw,
            force_dynamic=force_dynamic,
            deep_crawl=deep_crawl,
            include_councillors=True,
            debug=debug,
        )
    elapsed = time.time() - t0

    employees = result.get("employees", [])
    scanned = result.get("scanned", [])
    logs = result.get("debug_logs", [])

    if employees:
        df = pd.DataFrame(employees)
        df = _df_preview(df)
        box_success.markdown(
            f'<div class="l-card"><span class="l-badge">Găsite {len(df)} persoane</span> '
            f'<span class="l-sub">în {len(scanned)} pagini • {elapsed:.1f}s</span></div>',
            unsafe_allow_html=True
        )
        with box_results:
            st.subheader("Rezultate extrase")
            st.dataframe(df, use_container_width=True, hide_index=True)

            buff = io.StringIO()
            df.to_csv(buff, index=False)
            st.download_button(
                "Descarcă CSV",
                data=buff.getvalue().encode("utf-8"),
                file_name=f"angajati_{localitate.replace(' ','_').lower()}.csv",
                mime="text/csv",
                use_container_width=True
            )
    else:
        box_success.markdown(
            f'<div class="l-card"><span class="l-badge">Nu am găsit persoane</span> '
            f'<span class="l-sub">în {len(scanned)} pagini • {elapsed:.1f}s</span></div>',
            unsafe_allow_html=True
        )

    with box_details:
        det1, det2 = st.columns(2)
        with det1:
            st.markdown("#### Pagini scanate")
            if scanned:
                st.write(scanned)
            else:
                st.info("Nicio pagină scanată (verifică URL-ul și opțiunile).")
        with det2:
            if debug:
                st.markdown("#### Debug logs")
                if logs:
                    st.code("\n".join(logs), language="text")
                else:
                    st.info("Nu există loguri de debug.")

# ──────────────────────────────────────────────────────────────
# Footer — Group branding (LASTING / Lasting Software / SPHINX IT)
st.divider()
col_l, col_r = st.columns([0.55, 0.45])
with col_r:
    st.markdown('<div class="l-powered">Powered by</div>', unsafe_allow_html=True)
    f1, f2, f3 = st.columns([1, 1, 1], gap="large")
    with f1:
        try:
            st.image("lasting.jpg", caption="LASTING", use_container_width=True)
        except Exception:
            st.write("LASTING")
    with f2:
        try:
            st.image("software.jpeg", caption="Lasting Software", use_container_width=True)
        except Exception:
            st.write("Lasting Software")
    with f3:
        try:
            st.image("sphinx.png", caption="SPHINX IT", use_container_width=True)
        except Exception:
            st.write("SPHINX IT")
