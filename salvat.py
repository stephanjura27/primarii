# employees_extractor.py — Crawl BFS + email/telefon contextual + consilieri (OpenAI)
import os
import re
import json
import time
import asyncio
from typing import List, Dict, Optional, Tuple, Set, Any
from urllib.parse import urljoin, urlparse, urldefrag

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from scrape import scrape_website, extract_body_content, clean_body_content

# ───────────────────────── Config din .env ─────────────────────────
load_dotenv()

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
FAST_MODE = os.getenv("FAST_MODE", "1") == "1"

CONCURRENCY = int(os.getenv("FAST_CONCURRENCY", "8"))
HTTP_TIMEOUT = float(os.getenv("FAST_HTTP_TIMEOUT", "8"))
MAX_PAGES_DEFAULT = int(os.getenv("FAST_MAX_PAGES", "30"))
CHUNK_SIZE = int(os.getenv("FAST_CHUNK_SIZE", "9000"))

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)

# ───────────────────────── Cuvinte-cheie ─────────────────────────
KEYWORDS = [
    "primar", "primărie", "primarie", "viceprimar", "consiliu", "consiliul local", "consilieri", "consilier",
    "conducere", "aparat", "aparatul", "aparatul de specialitate", "organigrama", "organigramă",
    "direcții", "directii", "direcție", "directie", "director", "directori", "șef", "sef",
    "servicii", "serviciu", "compartimente", "compartiment",
    "departamente", "departament", "contact", "email", "telefon",
    "echipa", "echipă", "personal", "resurse umane", "transparență", "transparenta"
]

# ───────────────────────── LLM OpenAI ─────────────────────────
_llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0.1)

PROMPT = (
    "Primești un fragment de text extras de pe site-ul unei primării din România.\n"
    "Extrage TOATE persoanele menționate ca angajați sau aleși (primar/viceprimari, directori, șefi servicii, funcționari, consilieri locali etc.).\n"
    "Reguli OBLIGATORII:\n"
    "- NU inventa. Include NUMAI persoane care apar textual în fragmentul primit.\n"
    "- Returnează STRICT un JSON (listă) cu obiecte având EXACT cheile:\n"
    '  [\"name\",\"role\",\"email\",\"phone\",\"department\",\"source_url\",\"evidence_snippet\",\"confidence\"]\n'
    "- \"evidence_snippet\" = citat scurt (≤200 caractere) copiat din text.\n"
    "- \"confidence\" în [0.0, 1.0].\n"
    "- Dacă nu există persoane în fragment, răspunde cu [].\n\n"
    "URL: {url}\n"
    "TEXT:\n{fragment}\n\n"
    "JSON doar:"
)

# ───────────────────────── Utilitare URL / text ─────────────────────────
def _normalize(u: str) -> str:
    return urldefrag(u)[0].rstrip("/")

def _same_host(base: str, url: str) -> bool:
    try:
        b, u = urlparse(base), urlparse(url)
        return (u.scheme in ("http", "https")) and (u.netloc == b.netloc)
    except Exception:
        return False

def _to_text(html: str) -> str:
    return clean_body_content(extract_body_content(html or ""))

def _chunk(text: str, size: int = CHUNK_SIZE) -> List[str]:
    t = (text or "").strip()
    if not t:
        return []
    return [t[i:i + size] for i in range(0, len(t), size)]

def _score_url_or_text(s: str) -> int:
    low = (s or "").lower()
    return sum(1 for k in KEYWORDS if k in low)

# ───────────────────────── Regex e-mail / telefon ─────────────────────────
EMAIL_OBFUSC_PATTERNS = [
    r"([A-Z0-9._%+-]+)\s*\(?(?:at|AROND|[à@]|\[at\])\)?\s*([A-Z0-9.-]+)\s*(?:\.|dot|\[dot\])\s*([A-Z]{2,})",
    r"([A-Z0-9._%+-]+)\s*(?:\[at\]|\(at\)|@)\s*([A-Z0-9.-]+)\s*(?:\[dot\]|\.|dot)\s*([A-Z]{2,})",
]
EMAIL_STD_PATTERN = r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}"
PHONE_PATTERN = r"(?:\+?40|0)\s?[1-9]\d(?:[\s\-.()]*\d){7,8}"

def _normalize_email_text(text: str) -> List[str]:
    t = text or ""
    emails = set()
    for m in re.finditer(EMAIL_STD_PATTERN, t, flags=re.I):
        emails.add(m.group(0))
    for pat in EMAIL_OBFUSC_PATTERNS:
        for m in re.finditer(pat, t, flags=re.I):
            user, dom, tld = m.group(1), m.group(2), m.group(3)
            e = f"{user}@{dom}.{tld}"
            e = re.sub(r"\s+", "", e)
            emails.add(e)
    out: List[str] = []
    for e in emails:
        e = e.replace("..", ".").strip(" .;,:/)|(")
        if "@" in e and "." in e.split("@")[-1]:
            out.append(e.lower())
    return sorted(set(out))

def _normalize_phones(text: str) -> List[str]:
    phones = set()
    for m in re.finditer(PHONE_PATTERN, text or "", flags=re.I):
        p = m.group(0)
        p = re.sub(r"[^\d+]", "", p)
        if p.startswith("00"):
            p = "+" + p[2:]
        if p.startswith("40") and not p.startswith("+"):
            p = "+" + p
        phones.add(p)
    return sorted(phones)

# Cloudflare email obfuscation
def _cf_deobfuscate(hexstr: str) -> Optional[str]:
    try:
        data = bytes.fromhex(hexstr)
        key = data[0]
        decoded = bytes([b ^ key for b in data[1:]]).decode("utf-8")
        return decoded if "@" in decoded else None
    except Exception:
        return None

def _extract_contacts_from_html(html: str) -> Dict[str, List[str]]:
    emails, phones = set(), set()
    soup = BeautifulSoup(html or "", "html.parser")

    # mailto / tel
    for a in soup.find_all("a", href=True):
        href = (a["href"] or "").strip()
        if href.lower().startswith("mailto:"):
            emails.add(href.split(":", 1)[1])
        if href.lower().startswith("tel:"):
            phones.add(href.split(":", 1)[1])

    # Cloudflare data-cfemail
    for tag in soup.select("[data-cfemail]"):
        dec = _cf_deobfuscate(tag.get("data-cfemail", ""))
        if dec:
            emails.add(dec)

    # text integral pentru obfuscate
    text = _to_text(html)
    for e in _normalize_email_text(text):
        emails.add(e)
    for p in _normalize_phones(text):
        phones.add(p)

    # normalizare
    norm_emails: List[str] = []
    for e in emails:
        e = e.strip().lower().replace(" ", "")
        e = e.replace("..", ".").strip(" .;,:/)|(")
        if "@" in e and "." in e.split("@")[-1]:
            norm_emails.append(e)
    norm_emails = sorted(set(norm_emails))

    norm_phones: List[str] = []
    for p in phones:
        p = re.sub(r"[^\d+]", "", p)
        if p.startswith("00"):
            p = "+" + p[2:]
        if p.startswith("40") and not p.startswith("+"):
            p = "+" + p
        norm_phones.append(p)
    norm_phones = sorted(set(norm_phones))

    return {"emails": norm_emails, "phones": norm_phones}

# ───────────────────────── LLM helper ─────────────────────────
def _extract_from_fragment(fragment: str, url: str) -> List[Dict[str, Any]]:
    resp = _llm.invoke(PROMPT.format(fragment=fragment, url=url))
    raw = getattr(resp, "content", str(resp))
    try:
        s, e = raw.find("["), raw.rfind("]")
        if s == -1 or e == -1 or e <= s:
            return []
        data = json.loads(raw[s:e + 1])
        return data if isinstance(data, list) else []
    except Exception:
        return []

def _validate_item(item: Dict[str, Any], page_text_lower: str) -> bool:
    name = (item.get("name") or "").strip()
    role = (item.get("role") or "").strip()
    quote = (item.get("evidence_snippet") or "").strip()
    if not name or not role:
        return False
    return (not quote) or (quote.lower() in page_text_lower)

def _dedup_best(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    best: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for p in items:
        key = (p.get("name", "").strip().lower(), p.get("role", "").strip().lower())
        cur = best.get(key)
        if (not cur) or float(p.get("confidence", 0)) > float(cur.get("confidence", 0)):
            best[key] = p
    return list(best.values())

# ───────────────────────── Fetch concurent ─────────────────────────
async def _fetch_html_async(client: httpx.AsyncClient, url: str) -> Optional[str]:
    try:
        r = await client.get(url, timeout=HTTP_TIMEOUT, follow_redirects=True)
        r.raise_for_status()
        ctype = (r.headers.get("content-type") or "").lower()
        if "application/pdf" in ctype or r.url.path.lower().endswith(".pdf"):
            return None
        return r.text
    except Exception:
        return None

async def _fetch_many_html(urls: List[str]) -> Dict[str, Optional[str]]:
    out: Dict[str, Optional[str]] = {}
    limits = httpx.Limits(max_keepalive_connections=CONCURRENCY, max_connections=CONCURRENCY)
    async with httpx.AsyncClient(
        headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"},
        limits=limits, http2=True, follow_redirects=True
    ) as client:
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(u: str) -> None:
            async with sem:
                out[u] = await _fetch_html_async(client, u)

        await asyncio.gather(*[one(u) for u in urls])
    return out

def _selenium_fallback(url: str) -> Optional[str]:
    try:
        return scrape_website(url)
    except Exception:
        return None

# ───────────────────────── Descoperire link-uri (BFS) ─────────────────────────
def _discover_links_from_html(base_url: str, html: str) -> List[str]:
    links: List[str] = []
    soup = BeautifulSoup(html or "", "html.parser")
    for a in soup.find_all("a", href=True):
        absu = _normalize(urljoin(base_url, a["href"]))
        if _same_host(base_url, absu):
            links.append(absu)
    return links

def _bfs_internal_links(base_url: str, start_html: str, max_pages: int, debug_log) -> List[str]:
    seen: Set[str] = set()
    queue: List[str] = []

    seed_paths = [
        "/", "/contact", "/contacte", "/conducere", "/primar", "/viceprimari",
        "/organigrama", "/organigrama/", "/aparat", "/aparatul",
        "/transparenta", "/transparență",
        "/consiliu", "/consiliul-local", "/consilieri", "/consilierii-locali",
        "/primaria/conducere", "/primaria/organigrama", "/primaria/consiliul-local",
        "/aparatul-de-specialitate", "/departamente", "/directii", "/servicii"
    ]
    for p in seed_paths:
        try:
            queue.append(_normalize(urljoin(base_url, p)))
        except Exception:
            pass

    for u in _discover_links_from_html(base_url, start_html):
        queue.append(u)

    queue = [u for u in dict.fromkeys([u for u in queue if _same_host(base_url, u)])]

    scored: List[Tuple[int, str]] = []
    for u in queue:
        scored.append((_score_url_or_text(u), u))
    scored.sort(key=lambda t: (-t[0], t[1]))

    frontier = [u for _, u in scored][: max_pages * 4]
    pages: List[str] = []
    for u in frontier:
        if len(pages) >= max_pages:
            break
        if u in seen:
            continue
        seen.add(u)
        pages.append(u)

    debug_log(f"[bfs] frontier={len(frontier)} picked={len(pages)}")
    return pages

# ───────────────────────── API principal ─────────────────────────
def crawl_and_extract_all_employees(
    base_url: str,
    max_pages: int = MAX_PAGES_DEFAULT,
    sleep_s: float = 0.05,
    *,
    force_dynamic: bool = False,
    ignore_keyword_filter: bool = False,
    min_chars: int = 150,
    debug: bool = False,
    deep_crawl: bool = True,
    include_councillors: bool = True,
) -> Dict[str, Any]:
    """
    Crawl intern (BFS) + OpenAI extraction + regex contacte + fallback Selenium.
    Returnează: {"employees": [...], "scanned": [urls...], "debug_logs": [...]}
    """
    debug_logs: List[str] = []

    def log(msg: str) -> None:
        if debug:
            debug_logs.append(msg)

    base_url = _normalize(base_url)
    collected: List[Dict[str, Any]] = []
    scanned: List[str] = []

    # 1) Fetch home
    home_html: Optional[str] = None
    try:
        r = httpx.get(base_url, timeout=HTTP_TIMEOUT, follow_redirects=True, headers={"User-Agent": DEFAULT_UA})
        ctype = (r.headers.get("content-type") or "").lower()
        if "application/pdf" not in ctype:
            home_html = r.text
    except Exception as e:
        log(f"[home] httpx fail: {e}")

    if (not home_html) and (not FAST_MODE or force_dynamic):
        home_html = _selenium_fallback(base_url)
        if home_html:
            log("[home] selenium fallback OK")

    if not home_html:
        home_html = _selenium_fallback(base_url) or ""
        if not home_html:
            return {"employees": [], "scanned": [], "debug_logs": debug_logs + ["[fatal] nu am putut obține home html"]}

    # 2) Listează paginile candidate
    if deep_crawl:
        candidates = _bfs_internal_links(base_url, home_html, max_pages=max_pages, debug_log=log)
    else:
        seeds = _bfs_internal_links(base_url, home_html, max_pages=min(max_pages, 10), debug_log=log)
        candidates = seeds[:max_pages]
    candidates = [u for u in dict.fromkeys(candidates)]

    # 3) Fetch concurent
    html_map = asyncio.run(_fetch_many_html(candidates))

    # 4) Fallback Selenium punctual
    if not FAST_MODE or force_dynamic:
        for u, html in list(html_map.items()):
            if html is None or len(_to_text(html)) < min_chars:
                sel = _selenium_fallback(u)
                if sel:
                    html_map[u] = sel
                    log(f"[selenium] fallback used: {u}")

    # 5) Transformă în text + (opțional) filtrează
    page_texts: Dict[str, Tuple[str, str]] = {}  # url -> (text_curat, html)
    for u, html in html_map.items():
        if len(scanned) >= max_pages:
            break
        if not html:
            log(f"[skip] empty html: {u}")
            continue

        text = _to_text(html)
        if not text or len(text) < min_chars:
            log(f"[skip] too short ({len(text) if text else 0} chars): {u}")
            continue

        if not ignore_keyword_filter:
            score = _score_url_or_text(u) + _score_url_or_text(text)
            if include_councillors and any(k in u.lower() for k in ["consiliu", "consilieri", "consiliul-local"]):
                score += 2
            if score == 0:
                log(f"[skip] no keywords: {u}")
                continue

        page_texts[u] = (text, html)
        scanned.append(u)

    # fallback: procesează măcar home
    if not page_texts and home_html:
        t = _to_text(home_html)
        if t and len(t) >= min_chars:
            page_texts[base_url] = (t, home_html)
            scanned.append(base_url)
            log("[fallback] only homepage processed due to filters")

    # 6) Extragere pe fragmente + asociere contextuală email/telefon
    for url, (text, html) in page_texts.items():
        text_lower = text.lower()

        if ignore_keyword_filter:
            fragments = _chunk(text)
        else:
            fragments = []
            for frag in _chunk(text):
                if any(k in frag.lower() for k in KEYWORDS) or ("@" in frag) or (" tel" in frag.lower()):
                    fragments.append(frag)
            if not fragments:
                fragments = [text[:CHUNK_SIZE]]
                log(f"[frag] forced minimal fragment: {url}")

        contacts_page = _extract_contacts_from_html(html)

        page_items: List[Dict[str, Any]] = []
        for frag in fragments:
            items = _extract_from_fragment(frag, url)
            if not items:
                continue

            for it in items:
                it.setdefault("source_url", url)
                it.setdefault("department", "")
                it.setdefault("evidence_snippet", "")
                it.setdefault("confidence", 0.65)

                # asociere contextuală: cel mai apropiat email/telefon față de nume
                name = (it.get("name") or "").strip()
                name_lower = name.lower()
                name_pos = text_lower.find(name_lower) if name_lower else -1

                near_email = ""
                near_phone = ""

                if contacts_page["emails"] and name_pos != -1:
                    best_dist = 10**9
                    for e in contacts_page["emails"]:
                        pos = text_lower.find(e.lower())
                        if pos != -1:
                            dist = abs(pos - name_pos)
                            if dist < best_dist:
                                best_dist = dist
                                near_email = e
                    if near_email:
                        it["email"] = near_email

                if contacts_page["phones"] and name_pos != -1:
                    best_dist = 10**9
                    for p in contacts_page["phones"]:
                        p_norm = re.sub(r"[^\d+]", "", p)
                        pos = text_lower.find(p_norm)
                        if pos != -1:
                            dist = abs(pos - name_pos)
                            if dist < best_dist:
                                best_dist = dist
                                near_phone = p
                    if near_phone:
                        it["phone"] = near_phone

                # fallback global (dacă nu s-a găsit contextual)
                if not it.get("email") and contacts_page["emails"]:
                    it["email"] = contacts_page["emails"][0]
                if not it.get("phone") and contacts_page["phones"]:
                    it["phone"] = contacts_page["phones"][0]

                if _validate_item(it, text_lower):
                    page_items.append(it)

            time.sleep(sleep_s)

        # dacă LLM nu a găsit persoane dar avem contacte → intrare generica
        if not page_items and (contacts_page["emails"] or contacts_page["phones"]):
            collected.append({
                "name": "",
                "role": "contact",
                "department": "",
                "email": contacts_page["emails"][0] if contacts_page["emails"] else "",
                "phone": contacts_page["phones"][0] if contacts_page["phones"] else "",
                "source_url": url,
                "evidence_snippet": "",
                "confidence": 0.4,
            })
        else:
            collected.extend(page_items)

    employees = _dedup_best(collected)

    # ordonare: primar → viceprimar → directori/șefi → consilieri → rest
    def role_rank(r: str) -> int:
        rl = (r or "").lower()
        if rl.startswith("primar"):
            return 0
        if rl.startswith("viceprimar"):
            return 1
        if "director" in rl or "șef" in rl or "sef" in rl:
            return 2
        if "consilier" in rl:
            return 3
        return 4

    employees.sort(key=lambda x: (role_rank(x.get("role", "")), x.get("role", ""), x.get("name", "")))
    return {"employees": employees, "scanned": scanned, "debug_logs": debug_logs}
