# parse.py — folosind OpenAI în loc de Ollama
import os
from typing import List

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

load_dotenv()

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

# Prompt “map-reduce”: pe fiecare chunk extragem, apoi combinăm
CHUNK_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "Primești un fragment de text extras de pe un site oficial. "
     "Răspunde STRICT din acest text. Dacă nu găsești informația cerută, întoarce []. "
     "Preferă răspuns JSON (listă de obiecte) când e natural."),
    ("human", "Instrucțiune: {instruction}\n\nFragment:\n{chunk}")
])

COMBINE_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "Primești rezultate parțiale (posibil liste JSON) din mai multe fragmente. "
     "Combină-le într-un singur răspuns coerent. Elimină duplicatele. "
     "Răspunde, pe cât posibil, în JSON (listă de obiecte). "
     "Dacă nu există rezultate, întoarce []."),
    ("human", "Instrucțiune: {instruction}\n\nRezultate parțiale:\n{partials}")
])

def parse_with_ollama(chunks: List[str], instruction: str) -> str:
    """
    API compatibil cu vechiul nume, dar implementat cu OpenAI.
    Rulează LLM pe fiecare chunk și apoi combină rezultatele într-un singur răspuns.
    """
    llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0.1)
    out_parser = StrOutputParser()

    # 1) Map: rulăm pe fiecare fragment
    partials: List[str] = []
    for ch in chunks:
        chain = CHUNK_PROMPT | llm | out_parser
        try:
            resp = chain.invoke({"instruction": instruction, "chunk": ch})
        except Exception as e:
            resp = "[]"
        partials.append(resp if resp else "[]")

    # 2) Reduce: combinăm rezultatele
    combine_chain = COMBINE_PROMPT | llm | out_parser
    try:
        combined = combine_chain.invoke({"instruction": instruction, "partials": "\n\n".join(partials)})
    except Exception:
        combined = "[]"

    return combined
