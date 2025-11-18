#!/usr/bin/env python
# main.py — rulare din linia de comandă (fără Streamlit)
#
# Funcționalitate:
#   - citește municipalities_full.csv
#   - poți alege:
#       1) să rulezi pentru UN SINGUR județ
#       2) să rulezi pentru TOATE județele din CSV
#   - pentru fiecare județ ales generează:
#       export_primarii/primarii_<judet>.xlsx
#
# Rulare:
#   python main.py
#
# Cerințe:
#   - employees_extractor.py în același folder
#   - municipalities_full.csv cu coloanele: Judet, Tip, Localitate, Website
#   - pip install pandas openpyxl python-dotenv

import os
import time
from typing import List, Dict, Any, Tuple, Set

import pandas as pd
from dotenv import load_dotenv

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
    max_pages: int = 60,
    min_chars: int = 150,
    deep_crawl: bool = True,
    force_dynamic: bool = True,
    ignore_keyword_filter: bool = True,
    debug: bool = False,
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


# --------------------- Funcția principală (interactivă) ---------------------


def main():
    # pentru cheia de OpenAI etc.
    load_dotenv()

    # poți schimba numele CSV-ului aici sau prin variabila de mediu MUNI_CSV
    csv_path = os.getenv("MUNI_CSV", "municipalities_full.csv")
    out_dir = "export_primarii"

    print("=== LASTING — Export primării pe județ (CLI) ===")
    print(f"[INFO] CSV municipalități: {csv_path}")
    print(f"[INFO] Director output:   {out_dir}")
    os.makedirs(out_dir, exist_ok=True)

    try:
        muni_df = load_municipalities(csv_path)
    except Exception as e:
        print(f"[FATAL] Nu am putut încărca '{csv_path}': {e}")
        input("\nApasă Enter pentru a închide...")
        return

    judete_all = sorted(muni_df["Judet"].unique().tolist())

    print("\nJudețe detectate în CSV:")
    for idx, j in enumerate(judete_all, start=1):
        print(f"  {idx:2d}. {j}")

    # ------------------- alegere mod de rulare -------------------
    print("\nAlege modul de rulare:")
    print("  1 = doar UN județ")
    print("  2 = TOATE județele (toată țara)")
    choice = input("Introdu opțiunea (1/2, default 2): ").strip() or "2"

    if choice == "1":
        # alegem un singur județ
        print("\nAlege județul:")
        print("Poți introduce fie numărul din listă, fie numele exact al județului.")
        sel = input("Județ (ex: 1 sau Alba): ").strip()

        judet = None
        if sel.isdigit():
            idx = int(sel)
            if 1 <= idx <= len(judete_all):
                judet = judete_all[idx - 1]
        else:
            # căutăm după nume exact
            for j in judete_all:
                if j.lower() == sel.lower():
                    judet = j
                    break

        if not judet:
            print(f"[FATAL] Nu am găsit județul după inputul: '{sel}'")
            input("\nApasă Enter pentru a închide...")
            return

        judete_de_rulat = [judet]
        print(f"\n[INFO] Se va rula DOAR pentru județul: {judet}")

    else:
        # toate județele
        judete_de_rulat = judete_all
        print("\n[INFO] Se va rula pentru TOATE județele din CSV.")

    total_start = time.time()

    # ------------------- rulăm efectiv pe județe -------------------
    for judet in judete_de_rulat:
        county_start = time.time()

        employees, scanned = crawl_one_county(
            muni_df,
            judet,
            max_pages=60,
            min_chars=150,
            deep_crawl=True,
            force_dynamic=True,
            ignore_keyword_filter=True,
            debug=False,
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
    print("===============================================")
    input("Apasă Enter pentru a închide...")


if __name__ == "__main__":
    main()
