#!/usr/bin/env python
# export_primarii_by_judet.py
#
# Rulare din linia de comandă:
#   python export_primarii_by_judet.py
#
# Exemple:
#   # toate județele din municipalities_full.csv
#   python export_primarii_by_judet.py
#
#   # doar Alba
#   python export_primarii_by_judet.py --only Alba
#
#   # doar Alba și Timiș
#   python export_primarii_by_judet.py --only "Alba,Timis"
#
# Cerințe:
#   - employees_extractor.py în același folder
#   - municipalities_full.csv cu coloanele: Judet, Tip, Localitate, Website
#   - pip install pandas openpyxl

import os
import time
import argparse
from typing import List, Dict, Any, Tuple, Set

import pandas as pd

from employees_extractor import crawl_and_extract_all_employees


# --------------------- Helpers pentru CSV municipalități ---------------------


def load_municipalities(csv_path: str) -> pd.DataFrame:
    """Încarcă municipalitățile și normalizează coloanele."""
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Nu găsesc fișierul '{csv_path}' în folderul curent: {os.getcwd()}")

    # încercăm cu utf-8-sig ca să mâncăm eventualul BOM
    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    # Curățăm headerele de coloane
    df.columns = [c.strip() for c in df.columns]

    expected = {"Judet", "Tip", "Localitate", "Website"}
    missing = expected - set(df.columns)
    if missing:
        raise ValueError(f"Lipsesc coloane în CSV: {missing}. Aștept: {expected}, am: {set(df.columns)}")

    for c in ["Judet", "Tip", "Localitate", "Website"]:
        df[c] = df[c].astype(str).str.strip()

    return df


def slugify_judet(judet: str) -> str:
    """Transformă numele de județ în slug pt fișier: 'Timiș' -> 'timis'."""
    s = judet.strip().lower()
    # înlocuim spații și liniuțe cu underscore
    for ch in [" ", "-", "/"]:
        s = s.replace(ch, "_")
    # diacritice simple
    repl = {
        "ă": "a",
        "â": "a",
        "î": "i",
        "ș": "s",
        "ş": "s",
        "ț": "t",
        "ţ": "t",
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    return s


# --------------------- Crawl pentru un singur județ ---------------------


def crawl_one_county(
    muni_df: pd.DataFrame,
    judet: str,
    *,
    max_pages: int,
    min_chars: int,
    deep_crawl: bool,
    force_dynamic: bool,
    ignore_keyword_filter: bool,
    debug: bool,
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """
    Rulează crawl pe toate localitățile dintr-un județ.
    Returnează:
      - lista de employees (dict-uri)
      - set cu toate URL-urile scanate
    """
    # Filtrăm doar județul curent + URL-uri care încep cu http/https
    sub = muni_df[
        (muni_df["Judet"] == judet)
        & (muni_df["Website"].str.startswith(("http://", "https://")))
    ].copy()

    if sub.empty:
        print(f"[!] Județul '{judet}' nu are niciun URL valid în CSV.")
        return [], set()

    all_employees: List[Dict[str, Any]] = []
    all_scanned: Set[str] = set()

    print(f"\n=== J U D E Ț :  {judet}  ===")
    print(f"   Localități cu URL valid: {len(sub)}")

    for _, row in sub.iterrows():
        loc = row["Localitate"]
        tip = row["Tip"]
        site = str(row["Website"]).strip()

        print(f"\n[>] {loc} ({tip})")
        print(f"    URL: {site}")

        try:
            t0 = time.time()
            result = crawl_and_extract_all_employees(
                site,
                max_pages=max_pages,
                min_chars=min_chars,
                ignore_keyword_filter=ignore_keyword_filter,
                force_dynamic=force_dynamic,
                deep_crawl=deep_crawl,
                include_councillors=True,
                debug=debug,
            )
            elapsed = time.time() - t0
        except Exception as e:
            print(f"    [E] Eroare la crawl: {e}")
            continue

        employees_loc = result.get("employees", [])
        scanned_loc = result.get("scanned", [])

        # Adăugăm context (județ / localitate / tip) în fiecare înregistrare
        for emp in employees_loc:
            emp["Judet"] = judet
            emp["Localitate"] = loc
            emp["Tip"] = tip

        all_employees.extend(employees_loc)
        all_scanned.update(scanned_loc)

        print(
            f"    [OK] Găsite {len(employees_loc)} persoane | "
            f"pagini scanate: {len(scanned_loc)} | {elapsed:.1f}s"
        )

    return all_employees, all_scanned


# --------------------- Funcția principală (CLI) ---------------------


def main():
    print("=== START export_primarii_by_judet ===")

    parser = argparse.ArgumentParser(
        description=(
            "Crawl pentru județele din CSV și generare Excel "
            "de forma 'primarii_<judet>.xlsx' pentru fiecare județ."
        )
    )
    parser.add_argument(
        "--csv",
        default="municipalities_full.csv",
        help="Calea către CSV-ul cu municipalități (default: municipalities_full.csv)",
    )
    parser.add_argument(
        "--out-dir",
        default="export_primarii",
        help="Directorul unde se vor salva fișierele .xlsx (default: export_primarii)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=60,
        help="Numărul maxim de pagini de scanat per site (default: 60)",
    )
    parser.add_argument(
        "--min-chars",
        type=int,
        default=150,
        help="Prag minim caractere de text/pagină pentru a fi considerată relevantă (default: 150)",
    )
    parser.add_argument(
        "--no-deep-crawl",
        action="store_true",
        help="Dacă este setat, dezactivează căutarea adâncă (BFS complet) și scanează doar câteva pagini.",
    )
    parser.add_argument(
        "--no-dynamic",
        action="store_true",
        help="Dacă este setat, NU folosește randare dinamică (Selenium/headless).",
    )
    parser.add_argument(
        "--respect-keywords",
        action="store_true",
        help="Dacă este setat, NU mai ignoră filtrul de cuvinte-cheie (deci devine mai strict).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Activează loguri de debug detaliate.",
    )
    parser.add_argument(
        "--only",
        type=str,
        default=None,
        help=(
            "Listează județele de procesat, separate prin virgulă. "
            'Exemple: --only Alba  sau  --only "Alba,Timis"'
        ),
    )

    args = parser.parse_args()

    csv_path = args.csv
    out_dir = args.out_dir
    max_pages = args.max_pages
    min_chars = args.min_chars
    deep_crawl = not args.no_deep_crawl
    force_dynamic = not args.no_dynamic
    ignore_keyword_filter = not args.respect_keywords
    debug = args.debug
    only_arg = args.only

    print(f"[INFO] CSV municipalități: {csv_path}")
    print(f"[INFO] Director output:   {out_dir}")
    os.makedirs(out_dir, exist_ok=True)

    try:
        muni_df = load_municipalities(csv_path)
    except Exception as e:
        print(f"[FATAL] Nu am putut încărca '{csv_path}': {e}")
        return

    judete_all = sorted(muni_df["Judet"].unique().tolist())

    # Filtrare după --only, dacă a fost specificat
    if only_arg:
        requested = [j.strip() for j in only_arg.split(",") if j.strip()]
        # păstrăm doar județele care există efectiv în CSV
        judete = [j for j in judete_all if j in requested]

        missing = [j for j in requested if j not in judete_all]
        if missing:
            print(f"[WARN] Următoarele județe nu există în CSV și vor fi ignorate: {missing}")

        if not judete:
            print(f"[FATAL] Niciunul dintre județele cerute prin --only nu există în CSV. Opțiune: {requested}")
            return
    else:
        judete = judete_all

    print(f"[INFO] Județe detectate în CSV: {len(judete_all)} (din care se procesează acum: {len(judete)})")
    print("       Lista completă în CSV:")
    for j in judete_all:
        print(f"         - {j}")
    if only_arg:
        print("\n[INFO] Județe selectate prin --only:")
        for j in judete:
            print(f"         -> {j}")

    total_start = time.time()

    # Pentru fiecare județ -> Excel separat
    for judet in judete:
        county_start = time.time()

        employees, scanned = crawl_one_county(
            muni_df,
            judet,
            max_pages=max_pages,
            min_chars=min_chars,
            deep_crawl=deep_crawl,
            force_dynamic=force_dynamic,
            ignore_keyword_filter=ignore_keyword_filter,
            debug=debug,
        )

        elapsed_county = time.time() - county_start

        if not employees:
            print(f"\n[!] Niciun angajat găsit pentru județul '{judet}'. Sari peste fișier Excel.")
            continue

        df_emp = pd.DataFrame(employees)
        slug = slugify_judet(judet)
        out_path = os.path.join(out_dir, f"primarii_{slug}.xlsx")

        # Salvăm în Excel (necesită openpyxl instalat)
        df_emp.to_excel(out_path, index=False)
        print(
            f"\n[✓] Județ '{judet}': salvat {len(df_emp)} rânduri în '{out_path}'. "
            f"Pagini unice scanate: {len(scanned)} | {elapsed_county:.1f}s"
        )

    total_elapsed = time.time() - total_start
    print(f"\nGATA. Durata totală: {total_elapsed:.1f}s")
    print("=== END export_primarii_by_judet ===")


if __name__ == "__main__":
    main()
