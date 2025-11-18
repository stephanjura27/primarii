# web_tools.py
from typing import List, Dict, Optional
import httpx
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup

from scrape import scrape_website, extract_body_content, clean_body_content


# ───────────────────────── Helpers ─────────────────────────

def _same_host(base: str, url: str) -> bool:
    """True dacă url are același host ca base (și e http/https)."""
    try:
        b, u = urlparse(base), urlparse(url)
        return (u.scheme in ("http", "https")) and (u.netloc == b.netloc)
    except Exception:
        return False


def _fetch_text_httpx(url: str) -> Optional[str]:
    """Fetch rapid cu httpx + curățare HTML; None dacă textul e prea scurt."""
    r = httpx.get(
        url,
        timeout=15,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    r.raise_for_status()
    html = r.text
    text = clean_body_content(extract_body_content(html))
    return text if text and len(text) > 100 else None


def _discover_links(base_url: str, html: str, max_links: int = 30) -> List[str]:
    """Descoperă link-uri interne (aceeași gazdă) din HTML-ul dat."""
    soup = BeautifulSoup(html, "html.parser")
    links: List[str] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        absu = urljoin(base_url, href)
        if _same_host(base_url, absu) and absu not in seen:
            seen.add(absu)
            links.append(absu)
            if len(links) >= max_links:
                break
    return links


# ───────────────────────── Public tools ─────────────────────────

def fetch_url_tool(url: str) -> str:
    """
    Descarcă și întoarce TEXTUL curățat al paginii.
    1) încearcă httpx (rapid, pt. pagini statice)
    2) fallback: Selenium (scrape_website) pt. pagini dinamice
    Returnează "" (string gol) dacă nu poate extrage.
    """
    # httpx mai întâi
    try:
        text = _fetch_text_httpx(url)
        if text:
            return text
    except Exception:
        pass

    # fallback Selenium
    try:
        html = scrape_website(url)
        return clean_body_content(extract_body_content(html))
    except Exception:
        return ""


def site_search_tool(base_url: str, query: str, max_pages: int = 20) -> List[Dict]:
    """
    Caută 'query' direct pe site (același domeniu):
      - descarcă homepage (HTML pt link discovery, + text pt scor/snippet)
      - descoperă linkuri interne
      - scanează până la max_pages pagini (httpx -> fallback Selenium)
      - întoarce [{url, snippet, score}] unde query apare textual (case-insensitive)
    """
    results: List[Dict] = []

    # pregătește termeni (split simplu, fără regex)
    terms = [t.strip().lower() for t in query.split() if t.strip()]

    def score_text(txt: str) -> int:
        low = txt.lower()
        return sum(1 for t in terms if t in low)

    # 1) homepage – ia HTML pentru link discovery
    try:
        r = httpx.get(
            base_url,
            timeout=15,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        r.raise_for_status()
        home_html = r.text
    except Exception:
        # fallback: randare dinamică via Selenium
        home_html = scrape_website(base_url)

    # textul homepage-ului
    home_text = clean_body_content(extract_body_content(home_html))
    if home_text:
        s = score_text(home_text)
        if s:
            idx0 = home_text.lower().find(terms[0]) if terms else 0
            snippet = (
                home_text[max(0, idx0 - 120) : idx0 + 120] if idx0 != -1 else home_text[:240]
            )
            results.append({"url": base_url, "snippet": snippet, "score": s})

    # 2) link-uri interne din homepage
    links = _discover_links(base_url, home_html, max_links=max_pages * 2)

    # 3) scanează până la max_pages pagini
    scanned = 0
    for u in links:
        if scanned >= max_pages:
            break
        scanned += 1

        text = None
        # httpx mai întâi
        try:
            text = _fetch_text_httpx(u)
        except Exception:
            pass

        # fallback Selenium
        if not text:
            try:
                html = scrape_website(u)
                text = clean_body_content(extract_body_content(html))
            except Exception:
                text = None

        if not text or len(text) < 100:
            continue

        s = score_text(text)
        if s:
            idx0 = text.lower().find(terms[0]) if terms else 0
            snippet = (
                text[max(0, idx0 - 120) : idx0 + 120] if idx0 != -1 else text[:240]
            )
            results.append({"url": u, "snippet": snippet, "score": s})

    # ordonează descrescător după relevanță
    results.sort(key=lambda x: (-x["score"], x["url"]))
    return results

# web_tools.py (patch robust)
import re
import time
import httpx
from urllib.parse import urljoin
from bs4 import BeautifulSoup

from scrape import scrape_website, extract_body_content, clean_body_content

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)

HTML_MIN_CHARS = 200          # prag minim ca să considerăm că e conținut util
FETCH_TIMEOUT_S = 12
RETRY = 2

def _looks_like_html(resp: httpx.Response) -> bool:
    ctype = (resp.headers.get("content-type") or "").lower()
    # acceptăm și 'text/html; charset=utf-8' etc.
    return "text/html" in ctype or ("application/xhtml+xml" in ctype)

def _is_pdf(resp: httpx.Response) -> bool:
    ctype = (resp.headers.get("content-type") or "").lower()
    return "application/pdf" in ctype or resp.url.path.lower().endswith(".pdf")

def _clean_html(html: str) -> str:
    return clean_body_content(extract_body_content(html or ""))

def fetch_url_tool(url: str) -> str:
    """
    1) httpx (rapid, cu retry, anteturi corecte)
    2) dacă nu pare HTML sau e prea puțin text -> fallback Selenium (scrape_website)
    3) returnează DOAR textul curățat (fără tag-uri)
    """
    last_exc = None
    for attempt in range(RETRY + 1):
        try:
            with httpx.Client(follow_redirects=True, http2=True, timeout=FETCH_TIMEOUT_S,
                              headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"}) as client:
                resp = client.get(url)
                # PDF? nu încercăm să-l „cititm” aici; îl tratezi separat dacă vrei
                if _is_pdf(resp):
                    return ""  # semnalăm gol -> extractorul poate sări peste
                if not _looks_like_html(resp):
                    # unele site-uri trimit text/plain dar conțin HTML
                    text = resp.text or ""
                    if "<html" in text.lower():
                        cleaned = _clean_html(text)
                        if len(cleaned) >= HTML_MIN_CHARS:
                            return cleaned
                        # altfel mergem la fallback
                    else:
                        # nu e HTML
                        return ""
                # HTML standard
                html = resp.text or ""
                cleaned = _clean_html(html)
                if len(cleaned) >= HTML_MIN_CHARS:
                    return cleaned
                # prea puțin conținut? mai încercăm
        except Exception as e:
            last_exc = e
        time.sleep(0.3)

    # Fallback: randare dinamică cu Selenium
    try:
        html = scrape_website(url)
        cleaned = _clean_html(html)
        return cleaned if len(cleaned) >= 50 else ""
    except Exception:
        return ""

def site_search_tool(base_url: str, query: str, max_pages: int = 20):
    """
    Caută linkuri interne relevante pe același domeniu. Heuristici simple.
    """
    try:
        with httpx.Client(follow_redirects=True, http2=True, timeout=FETCH_TIMEOUT_S,
                          headers={"User-Agent": DEFAULT_UA}) as client:
            resp = client.get(base_url)
            html = resp.text if resp.text else ""
    except Exception:
        html = ""

    soup = BeautifulSoup(html, "html.parser")
    scores = []
    q = (query or "").lower()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        url = urljoin(base_url, href)
        txt = (a.get_text() or "").strip().lower()
        s = 0
        for token in [q] + ["primar","viceprimar","conducere","organigrama","contact","aparat","directii","servicii","compartimente","departamente","transparenta"]:
            if token and token in url.lower(): s += 2
            if token and token in txt: s += 1
        if s > 0:
            scores.append((s, url, txt[:120]))
    scores.sort(key=lambda t: (-t[0], t[1]))
    out = []
    for s, u, snippet in scores[:max_pages]:
        out.append({"url": u, "snippet": snippet, "score": s})
    return out
