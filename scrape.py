# scrape.py — descarcă, extrage și curăță conținutul HTML
import re
import time
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException

# ─────────────────────────────────────────────────────────────
# 1️⃣ Descarcă o pagină web completă (inclusiv JavaScript)
# ─────────────────────────────────────────────────────────────
def scrape_website(url: str, timeout: int = 15) -> str:
    """Descarcă HTML complet (inclusiv randare JavaScript) folosind Selenium."""
    options = Options()
    options.add_argument("--headless")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--ignore-certificate-errors")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36")

    try:
        driver = webdriver.Chrome(options=options)
    except WebDriverException as e:
        print(f"[Eroare Selenium] ChromeDriver nu a putut fi pornit: {e}")
        return ""

    html = ""
    try:
        driver.set_page_load_timeout(timeout)
        driver.get(url)

        # mic delay ca să încarce complet
        time.sleep(0.8)
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(0.8)
        driver.execute_script("window.scrollTo(0, 0)")
        time.sleep(0.4)

        # așteaptă până când textul e stabil
        deadline = time.time() + 3.0
        last_len = 0
        while time.time() < deadline:
            try:
                inner_len = driver.execute_script(
                    "return document.body && document.body.innerText ? document.body.innerText.length : 0;"
                )
                if inner_len and abs(inner_len - last_len) < 50 and inner_len > 500:
                    break
                last_len = inner_len
            except Exception:
                pass
            time.sleep(0.25)

        html = driver.page_source

    except TimeoutException:
        print(f"[Timeout] Pagina {url} nu s-a încărcat complet.")
    except Exception as e:
        print(f"[Eroare scrape_website] {e}")
    finally:
        driver.quit()

    return html or ""

# ─────────────────────────────────────────────────────────────
# 2️⃣ Extrage doar corpul HTML (<body>)
# ─────────────────────────────────────────────────────────────
def extract_body_content(html: str) -> str:
    """Extrage doar conținutul <body> din HTML-ul complet."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    body = soup.body
    if body:
        return str(body)
    return html  # fallback

# ─────────────────────────────────────────────────────────────
# 3️⃣ Curăță HTML: scoate script-uri, stiluri, whitespace excesiv
# ─────────────────────────────────────────────────────────────
def clean_body_content(body_html: str) -> str:
    """Curăță tagurile HTML și textul inutil."""
    if not body_html:
        return ""

    soup = BeautifulSoup(body_html, "html.parser")

    # elimină elementele non-informative
    for tag in soup(["script", "style", "noscript", "iframe", "svg", "meta", "link"]):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)

    # curăță spațiile multiple și entitățile HTML
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"&[a-z]+;", " ", text)
    text = text.strip()

    return text

# ─────────────────────────────────────────────────────────────
# 4️⃣ (opțional) împarte textul în bucăți mai mici (pentru LLM)
# ─────────────────────────────────────────────────────────────
def split_dom_content(text: str, max_len: int = 8000):
    """Împarte textul lung în bucăți de dimensiuni aproximativ egale."""
    if not text:
        return []
    text = text.strip()
    return [text[i:i + max_len] for i in range(0, len(text), max_len)]
