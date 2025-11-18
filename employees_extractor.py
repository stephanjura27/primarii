# employees_extractor.py — Crawl BFS + LLM pentru nume + email/telefon per-persoană (DOM-aware + profile crawl)
import os
import re
import json
import time
import asyncio
from typing import List, Dict, Optional, Tuple, Set, Any
from urllib.parse import urljoin, urlparse, urldefrag

import httpx
from bs4 import BeautifulSoup, Tag, NavigableString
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

GENERIC_EMAIL_HINTS = re.compile(r"(contact|office|secretariat|info|primarie|primaria)@", re.I)
HEADER_FOOTER_HINT = re.compile(r"(header|footer|topbar|navbar|site\-footer|site\-header|menu|nav)", re.I)

# ───────────────────────── LLM OpenAI (doar pentru persoane) ─────────────────────────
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
    r"([A-Z0-9._%+-]+)\s*\(?(?:at|AROND|arond|[à@]|\[at\])\)?\s*([A-Z0-9.-]+)\s*(?:\.|dot|\[dot\])\s*([A-Z]{2,})",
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
    try:
        resp = _llm.invoke(PROMPT.format(fragment=fragment, url=url))
        raw = getattr(resp, "content", str(resp))
    except Exception:
        return []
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

# ───────────────────────── HTTP concurent ─────────────────────────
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

# ───────────────────────── Proximitate DOM pentru persoană ─────────────────────────
def _is_header_or_footer(node: Optional[Tag]) -> bool:
    if not isinstance(node, Tag):
        return False
    nm = (node.name or "").lower()
    if nm in ("header", "footer", "nav"):
        return True
    classes = " ".join(node.get("class", [])).lower()
    cid = (node.get("id") or "").lower()
    if HEADER_FOOTER_HINT.search(classes) or HEADER_FOOTER_HINT.search(cid):
        return True
    return False

def _extract_contacts_from_node(node: Tag) -> Dict[str, List[str]]:
    emails, phones = set(), set()

    # mailto/tel în nod
    for a in node.find_all("a", href=True):
        href = (a["href"] or "").strip().lower()
        if href.startswith("mailto:"):
            emails.add(href.split(":", 1)[1])
        elif href.startswith("tel:"):
            phones.add(href.split(":", 1)[1])

    # cloudflare
    for tag in node.select("[data-cfemail]"):
        dec = _cf_deobfuscate(tag.get("data-cfemail", ""))
        if dec:
            emails.add(dec)

    # text din nod
    txt = node.get_text(" ", strip=True)
    for e in _normalize_email_text(txt):
        emails.add(e)
    for p in _normalize_phones(txt):
        phones.add(p)

    # normalize
    em = []
    for e in emails:
        e = e.strip().lower().replace(" ", "")
        e = e.replace("..", ".").strip(" .;,:/)|(")
        if "@" in e and "." in e.split("@")[-1]:
            em.append(e)
    ph = []
    for p in phones:
        p = re.sub(r"[^\d+]", "", p)
        if p.startswith("00"): p = "+" + p[2:]
        if p.startswith("40") and not p.startswith("+"): p = "+" + p
        ph.append(p)

    return {"emails": sorted(set(em)), "phones": sorted(set(ph))}

def _find_name_node(soup: BeautifulSoup, name: str) -> Optional[Tag]:
    if not name:
        return None
    try:
        # întâi exact (case-insensitive)
        el = soup.find(string=re.compile(rf"\b{re.escape(name)}\b", re.I))
        if el:
            return el.parent if hasattr(el, "parent") else None
        # apoi parțial (nume/prenume)
        parts = [p for p in re.split(r"\s+", name.strip()) if p]
        if len(parts) >= 2:
            pattern = rf"{re.escape(parts[0])}.*{re.escape(parts[-1])}"
            el = soup.find(string=re.compile(pattern, re.I))
            if el:
                return el.parent if hasattr(el, "parent") else None
    except Exception:
        return None
    return None

def _contacts_near_name_node(node: Optional[Tag]) -> Dict[str, List[str]]:
    if not isinstance(node, Tag):
        return {"emails": [], "phones": []}

    # 1) același nod + până la 3 părinți
    cur = node
    emails, phones = set(), set()
    hop = 0
    while cur is not None and hop < 3:
        if not _is_header_or_footer(cur):
            scope = _extract_contacts_from_node(cur)
            emails.update(scope["emails"])
            phones.update(scope["phones"])
            if emails or phones:
                break
        cur = getattr(cur, "parent", None)
        hop += 1

    # 2) frați apropiați dacă e gol
    if (not emails and not phones) and node.parent:
        siblings = [s for s in node.parent.children if isinstance(s, Tag)]
        if node in siblings:
            idx = siblings.index(node)
            around = siblings[max(0, idx-3): idx] + siblings[idx+1: idx+4]
            for sib in around:
                if _is_header_or_footer(sib):
                    continue
                sc = _extract_contacts_from_node(sib)
                emails.update(sc["emails"])
                phones.update(sc["phones"])
                if emails or phones:
                    break

    return {"emails": sorted(emails), "phones": sorted(phones)}

# ───────────────────────── Profile crawl (pagina persoanei) ─────────────────────────
def _find_profile_links_for_person(name: str, soup: BeautifulSoup, base_url: str) -> List[str]:
    links: List[str] = []
    if not name:
        return links

    # 1) <a> cu textul numelui
    for a in soup.find_all("a", href=True):
        txt = a.get_text(" ", strip=True)
        if not txt:
            continue
        if re.search(rf"\b{re.escape(name)}\b", txt, flags=re.I):
            absu = _normalize(urljoin(base_url, a["href"]))
            links.append(absu)

    # 2) <a> în același container cu numele
    nnode = _find_name_node(soup, name)
    if nnode:
        container = nnode.parent if nnode and nnode.parent else nnode
        for a in container.find_all("a", href=True):
            absu = _normalize(urljoin(base_url, a["href"]))
            links.append(absu)

    # filtrăm doar pe același host
    links = [u for u in links if _same_host(base_url, u)]
    # dedup
    return list(dict.fromkeys(links))

def _fetch_html(url: str) -> Optional[str]:
    try:
        r = httpx.get(url, timeout=HTTP_TIMEOUT, follow_redirects=True, headers={"User-Agent": DEFAULT_UA})
        r.raise_for_status()
        ct = (r.headers.get("content-type") or "").lower()
        if "application/pdf" in ct:
            return None
        return r.text
    except Exception:
        return None

def _fetch_html_robust(url: str, dynamic: bool = False, min_chars: int = 120) -> Optional[str]:
    html = _fetch_html(url)
    txt = _to_text(html) if html else ""
    if (not html or len(txt) < min_chars) and dynamic:
        sel = _selenium_fallback(url)
        if sel:
            return sel
    return html

def _extract_contacts_from_profile(url: str, dynamic: bool = False) -> Dict[str, List[str]]:
    html = _fetch_html_robust(url, dynamic=dynamic)
    if not html:
        return {"emails": [], "phones": []}
    soup = BeautifulSoup(html, "html.parser")
    # NU folosim header/footer
    for bad in soup.find_all(_is_header_or_footer):
        bad.decompose()
    return _extract_contacts_from_node(soup)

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
    Crawl intern (BFS) + OpenAI pentru persoane + contacte per-persoană (DOM-aware) + profile crawl.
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
    if not html_map:
        html_map = {base_url: home_html}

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

    # 6) Extragere pe fragmente + asocieri per-persoană + profile crawl
    for url, (text, html) in page_texts.items():
        text_lower = text.lower()
        soup = BeautifulSoup(html or "", "html.parser")

        # extragem liste brute de contacte la nivel de pagină (NU le atribuim automat!)
        page_contacts = _extract_contacts_from_html(html)

        # fragmente „relevante”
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

                name = (it.get("name") or "").strip()
                # A) proximitate DOM pe pagina curentă
                nnode = _find_name_node(soup, name) if name else None
                near = _contacts_near_name_node(nnode) if nnode else {"emails": [], "phones": []}

                if near["emails"]:
                    # evită emailuri generice tip contact@ dacă există >1 persoană pe pagină
                    e_specific = [e for e in near["emails"] if not GENERIC_EMAIL_HINTS.search(e)]
                    if e_specific:
                        it["email"] = e_specific[0]
                    else:
                        # dacă e singura persoană detectată în fragment, acceptă genericul
                        it["email"] = near["emails"][0] if len(items) == 1 else it.get("email", "")
                if near["phones"]:
                    it["phone"] = near["phones"][0]

                # B) dacă încă lipsesc contacte → încearcă profile link-uri
                if (not it.get("email") and not it.get("phone")) and name:
                    prof_links = _find_profile_links_for_person(name, soup, url)
                    for pl in prof_links[:3]:  # limită prudentială
                        pc = _extract_contacts_from_profile(pl, dynamic=force_dynamic)
                        e_spec = [e for e in pc["emails"] if not GENERIC_EMAIL_HINTS.search(e)]
                        if e_spec and not it.get("email"):
                            it["email"] = e_spec[0]
                            it["source_url"] = pl  # sursa devine pagina profilului
                            it["confidence"] = max(float(it["confidence"]), 0.8)
                        if pc["phones"] and not it.get("phone"):
                            it["phone"] = pc["phones"][0]
                            it["source_url"] = pl
                            it["confidence"] = max(float(it["confidence"]), 0.75)
                        if it.get("email") or it.get("phone"):
                            break

                # C) NICIODATĂ nu mai punem „primul email al paginii” la toți.
                # (dacă vrei totuși fallback când există o singură persoană reală pe pagină,
                #  poți debloca mai jos)
                # if not it.get("email") and len(items) == 1 and len(page_contacts["emails"]) == 1:
                #     it["email"] = page_contacts["emails"][0]
                # if not it.get("phone") and len(items) == 1 and len(page_contacts["phones"]) == 1:
                #     it["phone"] = page_contacts["phones"][0]

                if _validate_item(it, text_lower):
                    page_items.append(it)

            time.sleep(sleep_s)

        # dacă LLM nu a găsit persoane dar avem contacte → intrare generică
        if not page_items and (page_contacts["emails"] or page_contacts["phones"]):
            collected.append({
                "name": "",
                "role": "contact",
                "department": "",
                "email": page_contacts["emails"][0] if page_contacts["emails"] else "",
                "phone": page_contacts["phones"][0] if page_contacts["phones"] else "",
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
