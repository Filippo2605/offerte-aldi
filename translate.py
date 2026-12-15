"""French -> Italian translation for the offers, with a saved store of translations.

* Promo labels, sizes and dates are translated by simple rules (always available).
* Product names and section titles come from data/translations.json. Only names
  not in it yet are sent to the free MyMemory service (about 5,000 characters a
  day without an account), and every answer is saved, so each name is translated
  once. When the daily allowance runs out, the remaining names stay in French
  and are picked up on the next run.
* You can correct any translation by editing data/translations.json by hand.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

CACHE_PATH = Path(__file__).resolve().parent / "data" / "translations.json"
API = "https://api.mymemory.translated.net/get"
DAILY_CHAR_BUDGET = 4500  # stay below MyMemory's anonymous daily allowance
USER_AGENT = "personal-deals-scraper/0.1 (personal, non-commercial use)"

# ------------------------------------------------------------------- rule-based

DAYS = {
    "lundi": "lunedì", "mardi": "martedì", "mercredi": "mercoledì", "jeudi": "giovedì",
    "vendredi": "venerdì", "samedi": "sabato", "dimanche": "domenica",
}


def translate_dates(s: str) -> str:
    """'Promo fraîcheur du lundi 14/12 au samedi 19/12' -> 'Promo fresco da lunedì 14/12 a sabato 19/12'."""
    if not s:
        return s
    out = s
    out = re.sub(r"\bà partir du\b", "a partire da", out, flags=re.I)
    out = re.sub(r"\bà partir de\b", "a partire da", out, flags=re.I)
    out = re.sub(r"\bdu\b", "da", out, flags=re.I)
    out = re.sub(r"\bau\b", "a", out, flags=re.I)
    out = re.sub(r"\bde (?=(?:" + "|".join(DAYS) + r")\b)", "da ", out, flags=re.I)
    for fr, it in DAYS.items():
        out = re.sub(rf"\b{fr}\b", it, out, flags=re.I)
    replacements = [
        (r"\bOffres\b", "Offerte"), (r"\bPromo fraîcheur\b", "Promo freschi"),
        (r"\bApp promo\b", "Promo app"), (r"\bWeekend PRIX MINI\b", "Weekend PREZZI MINI"),
    ]
    for pat, rep in replacements:
        out = re.sub(pat, rep, out)
    return out


def translate_label(s: str) -> str:
    """Promo labels: '1+1 GRATUIT' -> '1+1 GRATIS', '2e à -50%' -> '2° a -50%'."""
    if not s:
        return s
    out = re.sub(r"\bgratuit(?:e|s|es)?\b", "GRATIS", s, flags=re.I)
    out = re.sub(r"^2 pour$", "2 per", out, flags=re.I)
    out = re.sub(r"\bprix choc\b", "PREZZO SHOCK", out, flags=re.I)
    out = re.sub(r"\b2(?:e|ème)\s*à\b", "2° a", out, flags=re.I)
    out = re.sub(r"\bprix mini\b", "PREZZO MINI", out, flags=re.I)
    out = re.sub(r"\bstock limité\b", "SCORTE LIMITATE", out, flags=re.I)
    out = re.sub(r"\bjusqu'à épuisement du stock\b", "fino a esaurimento scorte", out, flags=re.I)
    return out


def translate_unit(s: str) -> str:
    """Sizes: 'par kg' -> 'al kg', '12 pc.' -> '12 pz.', 'la pièce' -> 'al pezzo'."""
    if not s:
        return s
    out = s
    for pat, rep in [
        (r"\bla pièce\b", "al pezzo"), (r"\bpar pièce\b", "al pezzo"), (r"\bpièce\b", "al pezzo"),
        (r"\bpièces\b", "pezzi"), (r"\bpoids variable\b", "peso variabile"),
        (r"\bpar set\b", "al set"), (r"\bpar\b", "al"), (r"\bpc\.", "pz."), (r"\bpc[es]?\b", "pz"),
        (r"\bpaquets?\b", "confezioni"), (r"\bboîtes?\b", "scatole"), (r"\bbouteilles?\b", "bottiglie"),
        (r"\b(?:lavages|cycles)\b", "lavaggi"), (r"\bsachets?\b", "bustine"), (r"\bpaires?\b", "paia"),
        (r"\bensemble\b", "set"), (r"\blitre\b", "litro"),
    ]:
        out = re.sub(pat, rep, out, flags=re.I)
    return out


# ------------------------------------------------------------------- cached + online

def load_cache() -> dict[str, str]:
    if CACHE_PATH.exists():
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    return {}


def save_cache(cache: dict[str, str]) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(
        json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )


class QuotaExhausted(Exception):
    pass


def mymemory(text: str) -> str:
    url = API + "?" + urllib.parse.urlencode({"q": text, "langpair": "fr|it"})
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.load(resp)
    if data.get("quotaFinished") or data.get("responseStatus") == 429:
        raise QuotaExhausted()
    if str(data.get("responseStatus")) != "200":
        raise RuntimeError(f"translation service answered {data.get('responseStatus')}")
    out = (data.get("responseData") or {}).get("translatedText") or ""
    # The service shouts in capitals when the quota is over or the text is odd.
    if not out or "MYMEMORY WARNING" in out.upper():
        raise QuotaExhausted()
    return out


def translate_offers(offers, online: bool = True) -> dict:
    """Fill the *_it fields of every offer in place. Returns simple counts."""
    cache = load_cache()
    used_chars = 0
    online_ok = online
    stats = {"cached": 0, "new": 0, "untranslated": 0}

    def lookup(text: str) -> str:
        nonlocal used_chars, online_ok
        if not text:
            return ""
        if text in cache:
            stats["cached"] += 1
            return cache[text]
        if online_ok and used_chars + len(text) <= DAILY_CHAR_BUDGET:
            try:
                out = mymemory(text)
                used_chars += len(text)
                cache[text] = out
                stats["new"] += 1
                time.sleep(0.5)
                return out
            except QuotaExhausted:
                print("translation: daily allowance used up, the rest stays in French", file=sys.stderr)
                online_ok = False
            except Exception as e:  # network trouble: keep going in French
                print(f"translation failed for {text!r}: {e}", file=sys.stderr)
                online_ok = False
        stats["untranslated"] += 1
        return text

    for o in offers:
        o.name_it = lookup(o.name)
        o.section_it = translate_dates(lookup(o.section) if not re.search(r"\d/\d", o.section) else o.section)
        o.valid_text_it = translate_dates(o.valid_text)
        o.promo_label_it = translate_label(o.promo_label)
        o.unit_it = translate_unit(o.unit)
        o.base_price_it = translate_unit(re.sub(r"\bp\.ex\.", "es.", o.base_price))

    save_cache(cache)
    stats["chars_sent"] = used_chars
    return stats
