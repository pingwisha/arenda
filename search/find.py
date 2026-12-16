#!/usr/bin/env python3
"""Поиск квартир в Белграде по must_have.md на всех доступных сайтах.

Каждая найденная квартира пишется в отдельный файл в папку found/
(ссылка + статус + сводка + сообщение о желании аренды на RU/SR/EN).

Запуск:  python3 search/find.py [--sites cityexpert,4zida,oglasi,imovina,airbnb]
Ничего никому не отправляет.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "found"
MAX_PRICE_EUR = 1000  # лимит аренды без депозита, EUR в месяц (must_have.md)
MAX_PRICE_WITH_DEPOSIT_EUR = 850  # если есть депозит — лимит ниже
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "sr,en;q=0.8"})


def get(url: str, **kw) -> requests.Response | None:
    for attempt in range(3):
        try:
            r = S.get(url, timeout=30, **kw)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 503):
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 403:
                return None
        except requests.RequestException:
            time.sleep(1 + attempt)
    return None


# ---------------------------------------------------------------- анализ текста
RX = {
    "pets_yes": r"ljubimc\w*\s+(su\s+)?(dozvoljen|dobrodo)|dozvoljen\w*\s+(su\s+)?(kuć\w+\s+)?ljubimc|pets?[- ]friendly|pets? (are )?allowed|ljubimci\s*[:\-]?\s*da\b|(psi|pas|mačk\w+|macke|kuce|kućni)\s+(su\s+)?dozvolj",
    "pets_no": r"nisu\s+dozvoljen\w*\s+(kuć\w+\s+)?ljubimc|nije\s+dozvoljen\w*\s+(kuć\w+\s+)?ljubimc|ljubimci\s+nisu|zabranjen\w*\s+(su\s+)?(kuć\w+\s+)?ljubimc|ljubimci\s+(nisu|ne)\b|bez\s+(kuć\w+\s+)?ljubimac|no pets|pets? (are )?not allowed|ne\s+(primamo|dozvoljavamo|prihvatamo)\s+(kuć\w+\s+)?ljubimc|ne\s+dozvoljava\w*\s+(kuć\w+\s+)?ljubimc|ljubimci\s*[:\-]?\s*ne\b",
    "fridge_yes": r"fri[žz]ider|fridge|refrigerator|kombinovan\w+ fri",
    "fridge_no": r"nema\s+fri[žz]ider|bez\s+fri[žz]idera|no fridge",
    "short": r"kratkoro[čc]n|kratkotrajn|stan\s+na\s+dan\b|izdavanje\s+(kao\s+)?(stan\s+)?na\s+dan\b|short[- ]term|na\s+kratak\s+rok|bez\s+minimalnog",
    "long_only": r"minimalno\s+(trajanje\s+)?(zakupa\s+)?(je\s+)?(\d+|jedn\w+)\s*(mesec|godin)|minimum\s+(6|12|24)\s*mes|min\.?\s*(6|12|24)\s*mes|na\s+godinu\s+dana|dugoro[čc]n|ugovor\s+na\s+(godinu|12)|(6|12)\s*mesec\w*\s+minimum|minimum\s+(1|jedn\w+)\s+godin",
    "furnished": r"name[sš]ten|furnished|opremljen",
    "beds": r"(\b[1-9]\b|tri|dva|četiri|cetiri|dve)\s*(?:odvojen\w+\s+)?(kreveta|krevet|ležaj\w*|lezaj\w*|beds?)\b",
}


def analyse(text: str) -> dict:
    t = text.lower()
    f = {k: bool(re.search(v, t)) for k, v in RX.items() if k != "beds"}
    m = re.findall(RX["beds"], t)
    f["beds_mentioned"] = ", ".join(sorted({" ".join(x) if isinstance(x, tuple) else x for x in m})) if m else ""
    return f


def eur(v) -> str:
    return f"{int(v)} EUR" if v else "?"


# ---------------------------------------------------------------- модель
def make(site, id_, url, title, **kw) -> dict:
    d = dict(site=site, id=str(id_), url=url, title=title, price=None, price_note="", rooms=None, area=None,
             district="", address="", pets=None, fridge=None, beds=None, short=None, furnished=None,
             min_lease="", deposit=None, deposit_note="", notes=[], blockers=[], extra={})
    d.update(kw)
    return d


# ---------------------------------------------------------------- CityExpert (JSON API)
def src_cityexpert() -> list[dict]:
    out, page = [], 1
    while True:
        req = {"ptId": [1], "cityId": 1, "rentOrSale": "r", "currentPage": page, "resultsPerPage": 60,
               "searchSource": "regular", "sort": "datedsc"}
        r = get("https://cityexpert.rs/api/Search?req=" + urllib.parse.quote(json.dumps(req)))
        if not r:
            break
        j = r.json()
        for p in j["result"]:
            try:
                rooms = float(str(p.get("structure") or 0).rstrip("+"))
            except ValueError:  # "OTHER" и т.п.
                continue
            if rooms < 3:
                continue
            pets = p.get("petsArray") or []
            fur = p.get("furnishingArray") or []
            ml = p.get("minLeaseArray") or []
            url = f"https://cityexpert.rs/en/property/{p['propId']}/{(p.get('street') or 'apartment').lower().replace(' ', '-')}"
            d = make("CityExpert", p["propId"], f"https://cityexpert.rs/en/property/{p['propId']}", f"{p.get('street','')} ({p.get('municipality','')}), {p.get('structure')} rooms",
                     price=p.get("price"), rooms=rooms, area=p.get("size"), district=p.get("municipality", ""),
                     address=p.get("street", ""))
            d["pets"] = None if not pets else (1 in pets or 2 in pets)
            if pets:
                names = {1: "собака", 2: "кошка", 3: "аквариум", 4: "клетка", 5: "террариум"}
                d["notes"].append("животные по объявлению: " + ", ".join(names[x] for x in pets if x in names))
            d["fridge"] = True if "furFridge" in fur else (None if not fur else False)
            d["beds"] = None  # число кроватей CityExpert не даёт
            d["furnished"] = {1: True, 2: False, 3: None}.get(p.get("furnished"))  # 1=furnished,2=empty,3=semi?
            if "furBed" in fur:
                d["notes"].append("кровати в списке мебели (количество не указано)")
            if "furPullOutBed" in fur:
                d["notes"].append("есть раскладной диван/кровать")
            d["min_lease"] = f"{min(ml)} мес." if ml else ""
            if ml:
                d["short"] = False if min(ml) >= 6 else (True if min(ml) <= 1 else None)
            d["extra"] = {"bedrooms": p.get("bedroomsArray"), "available_from": (p.get("availableFrom") or "")[:10]}
            out.append(d)
        if j["info"]["isLastPage"]:
            break
        page += 1
    return out


# ---------------------------------------------------------------- 4zida
ROOM_SLUG = r"(trosoban|troiposoban|cetvorosoban|cetvoroiposoban|petosoban|petoiposoban|sestosoban)"


def _detail_text(url: str) -> str:
    r = get(url)
    if not r:
        return ""
    s = BeautifulSoup(r.text, "html.parser")
    for t in s(["script", "style", "nav", "footer"]):
        t.decompose()
    return s.get_text(" ", strip=True)


def parse_deposit(text: str) -> tuple[bool | None, str]:
    """(True=есть, False=нет, None=не указан), пояснение."""
    t = text.lower()
    if re.search(r"bez\s+depozit|no\s+deposit|without\s+(a\s+)?deposit|depozit\s+(nije|ne)\s+(potreb|se\s+plać|treba)|nema\s+depozit|depozit\s*[:\-]?\s*(0|nema|ne)\b", t):
        return False, "без депозита"
    m = re.search(r"(depozit|kaucij\w*|security deposit|deposit)[^\d\n]{0,25}(\d[\d\.\,]*)\s*(€|eur|evra|e\b)?", t)
    if m:
        amt = m.group(2).rstrip(".,")
        return True, f"депозит {amt}" + (" EUR" if m.group(3) else "")
    m2 = re.search(r"(\d[\d\.\,]*)\s*(€|eur|evra)?\s*(depozit|kaucij)", t)
    if m2:
        return True, f"депозит {m2.group(1).rstrip('.,')} EUR"
    if re.search(r"depozit|kaucij|deposit", t):
        return True, "депозит упомянут (сумма не указана)"
    return None, ""


def _fill_from_text(d: dict, text: str) -> None:
    d["deposit"], d["deposit_note"] = parse_deposit(text)
    if re.search(r"\b(izdat[oa]?|izdan[oa]?|rezervisan\w*|rented)\b", d["title"].lower()):
        d["blockers"].append("уже сдана (в заголовке «izdato»)")
    a = analyse(text)
    if a["pets_no"]:
        d["pets"] = False
        d["blockers"].append("животные запрещены (по тексту объявления)")
    elif a["pets_yes"]:
        d["pets"] = True
    if a["fridge_no"]:
        d["fridge"] = False
        d["blockers"].append("нет холодильника (по тексту объявления)")
    elif a["fridge_yes"]:
        d["fridge"] = True
    d["short"] = True if a["short"] and not a["long_only"] else (False if a["long_only"] else None)
    if a["beds_mentioned"]:
        d["notes"].append("кровати в тексте: " + a["beds_mentioned"])
    if a["furnished"]:
        d["furnished"] = True


def src_4zida(max_pages: int = 40) -> list[dict]:
    seen: dict[str, dict] = {}
    for page in range(1, max_pages + 1):
        r = get(f"https://www.4zida.rs/izdavanje-stanova/beograd?strana={page}")
        if not r:
            break
        urls = re.findall(r"https://www\.4zida\.rs/izdavanje-stanova/[a-z0-9\-]+/[a-z\-]+/[0-9a-f]{24}", r.text)
        urls += ["https://www.4zida.rs" + u for u in re.findall(r'href="(/izdavanje-stanova/[a-z0-9\-]+/[a-z\-]+/[0-9a-f]{24})"', r.text)]
        new = [u for u in dict.fromkeys(urls) if u not in seen]
        if not new:
            break
        for u in new:
            seen[u] = {}
    cands = [u for u in seen if re.search(r"/" + ROOM_SLUG + r"-stan/", u)]
    print(f"  4zida: {len(seen)} объявлений в выдаче, {len(cands)} с 3+ комнатами", file=sys.stderr)

    def one(u: str):
        r = get(u)
        if not r:
            return None
        s = BeautifulSoup(r.text, "html.parser")
        title = (s.find("title").get_text() if s.find("title") else u).split("|")[0].strip()
        for t in s(["script", "style", "nav", "footer"]):
            t.decompose()
        text = s.get_text(" ", strip=True)
        m = re.search(r",\s*([\d\.]+)\s*€\s*,", title) or re.search(r"([\d\.]+)\s*€\s*mesečno", text)
        price = int(m.group(1).replace(".", "")) if m else None
        area = re.search(r"(\d+)\s*m²", title)
        d = make("4zida", u.rsplit("/", 1)[1], u, title, price=price, area=int(area.group(1)) if area else None)
        mm = re.search(r"(\d(?:,\d)?) sob", text)
        d["rooms"] = float(mm.group(1).replace(",", ".")) if mm else 3.0
        d["district"] = u.split("/")[4].replace("-", " ").title()
        i = text.find("Oglas ažuriran")
        _fill_from_text(d, text[max(0, i - 600): i + 4000] if i > 0 else text)
        return d

    done: dict[str, dict] = {}
    todo = list(cands)
    for rnd in range(4):  # 4zida иногда режет частые запросы -> дочитываем упавшие страницы
        if not todo:
            break
        if rnd:
            time.sleep(5 * rnd)
        with ThreadPoolExecutor(3 if rnd == 0 else 1) as ex:
            for u, d in zip(todo, ex.map(one, todo)):
                if d:
                    done[u] = d
        todo = [u for u in todo if u not in done]
    if todo:
        print(f"  4zida: не удалось прочитать {len(todo)} страниц", file=sys.stderr)
    return list(done.values())


# ---------------------------------------------------------------- oglasi.rs
def src_oglasi(max_pages: int = 15) -> list[dict]:
    links: dict[str, str] = {}
    for room in ("trosoban", "cetvorosoban", "petosoban"):
        for page in range(1, max_pages + 1):
            r = get(f"https://www.oglasi.rs/nekretnine/izdavanje-stanova/beograd/{room}?p={page}")
            if not r:
                break
            s = BeautifulSoup(r.text, "html.parser")
            found = 0
            for art in s.select("article[itemprop=itemListElement]"):
                a = art.select_one("a[href^='/oglas/']")
                if a and a["href"] not in links:
                    links[a["href"]] = room
                    found += 1
            if not found:
                break
    print(f"  oglasi.rs: {len(links)} объявлений 3+ комнат", file=sys.stderr)

    def one(item):
        href, room = item
        url = "https://www.oglasi.rs" + href
        r = get(url)
        if not r:
            return None
        s = BeautifulSoup(r.text, "html.parser")
        title = s.find("h1").get_text(strip=True) if s.find("h1") else href
        art = s.find("article")
        text = art.get_text(" ", strip=True) if art else ""
        pe = s.select_one("[itemprop=price]")
        try:
            price = int(float(pe.get_text(strip=True).replace(".", "").replace(",", "."))) if pe else None
        except ValueError:
            price = None
        d = make("oglasi.rs", href.split("/")[2], url, title, price=price,
                 rooms={"trosoban": 3.0, "cetvorosoban": 4.0, "petosoban": 5.0}[room])
        lm = re.search(r"Lokacija:\s*(.*?)\s*(Ulica|Kvadratura|Cena|$)", text)
        d["district"] = lm.group(1) if lm else ""
        am = re.search(r"Kvadratura:\s*(\d+)", text)
        d["area"] = int(am.group(1)) if am else None
        _fill_from_text(d, text)
        return d

    with ThreadPoolExecutor(3) as ex:
        return [d for d in ex.map(one, links.items()) if d]


# ---------------------------------------------------------------- imovina.net
def src_imovina(max_pages: int = 10) -> list[dict]:
    links: dict[str, str] = {}
    for page in range(1, max_pages + 1):
        r = get(f"https://imovina.net/nekretnine/beograd/stanovi/izdavanje/{page}/l1-t39-c2-p1.html")
        if not r:
            break
        found = 0
        for u in re.findall(r'href="(/nekretnine/[^"]*/\d+/[^"]*|/[^"]*oglas[^"]*\.html|https://imovina\.net/[^"]*-\d+\.html)"', r.text):
            pass
        s = BeautifulSoup(r.text, "html.parser")
        for a in s.find_all("a", href=True):
            h = a["href"]
            if re.search(r"/nekretnina/izdavanje/(trosoban|troiposoban|cetvorosoban|cetvoroiposoban|petosoban|petoiposoban|sestosoban)[^/]*/\d{5,}/?$", h):
                u = urllib.parse.urljoin("https://imovina.net", h)
                if u not in links:
                    links[u] = a.get_text(" ", strip=True)
                    found += 1
        if not found:
            break
    print(f"  imovina.net: {len(links)} ссылок", file=sys.stderr)

    def one(item):
        url, _ = item
        r = get(url)
        if not r:
            return None
        s = BeautifulSoup(r.text, "html.parser")
        title = s.find("h1").get_text(" ", strip=True) if s.find("h1") else url
        for t in s(["script", "style", "nav", "footer", "header"]):
            t.decompose()
        text = s.get_text(" ", strip=True)
        rm = re.search(r"(\d(?:[.,]\d)?)\s*(?:sob|-?soban)", (title + " " + text[:1500]).lower())
        rooms = float(rm.group(1).replace(",", ".")) if rm else None
        if rooms is None:
            words = {"trosoban": 3, "troiposoban": 3.5, "cetvorosoban": 4, "četvorosoban": 4, "petosoban": 5}
            for w, v in words.items():
                if w in (title + text[:1500]).lower():
                    rooms = v
        if not rooms or rooms < 3:
            return None
        m = re.search(r"([\d\.]+)\s*(?:€|EUR)", text)
        price = int(m.group(1).replace(".", "")) if m else None
        d = make("imovina.net", re.search(r"(\d{5,})", url).group(1), url, title, price=price, rooms=rooms)
        _fill_from_text(d, text)
        return d

    with ThreadPoolExecutor(6) as ex:
        return [d for d in ex.map(one, links.items()) if d]


# ---------------------------------------------------------------- Airbnb (краткосрок)
def _curl(url: str) -> str:
    """Airbnb отдаёт заглушку python-requests по TLS-отпечатку, поэтому через curl."""
    import subprocess
    try:
        r = subprocess.run(["curl", "-s", "-L", "-m", "40", "-A", UA, "-H", "Accept-Language: en-US,en;q=0.9", url],
                           capture_output=True, text=True, timeout=60)
        return r.stdout
    except Exception:
        return ""


# Окна дат для Airbnb: одинаковые для всех объявлений, иначе цены несравнимы.
AIRBNB_START = "2026-12-17"
AIRBNB_SHORT_NIGHTS = 5
AIRBNB_LONG_NIGHTS = 30


def _money(label: str) -> float | None:
    m = re.search(r"€\s*([\d,\.]+)", label or "")
    return float(m.group(1).replace(",", "")) if m else None


def src_airbnb() -> list[dict]:
    import base64
    from datetime import timedelta
    start = date.fromisoformat(AIRBNB_START)
    windows = {"long": (start, start + timedelta(days=AIRBNB_LONG_NIGHTS), AIRBNB_LONG_NIGHTS)}  # только месяц
    base = "https://www.airbnb.com/s/Belgrade--Serbia/homes?pets=1&min_beds=3&room_types%5B%5D=Entire%20home%2Fapt"
    out: dict[str, dict] = {}
    for kind, (ci, co, nights) in windows.items():
        # Airbnb отдаёт ~18 результатов на запрос -> режем выдачу ценовыми диапазонами (цена за месяц)
        for adults, pmin, pmax in [(3, None, None), (3, None, 1400), (3, 1400, 1700),
                                   (3, 1700, 2000), (3, 2000, 2400), (3, 2400, 3000), (3, 3000, None)]:
            rng = (f"&price_min={pmin}" if pmin else "") + (f"&price_max={pmax}" if pmax else "")
            html = _curl(f"{base}&adults={adults}&checkin={ci}&checkout={co}{rng}")
            m = re.search(r'<script id="data-deferred-state-0"[^>]*>(.*?)</script>', html, re.S)
            if not m:
                continue
            found: list = []

            def walk(o):
                if isinstance(o, dict):
                    if isinstance(o.get("searchResults"), list):
                        found.extend(o["searchResults"])
                    for v in o.values():
                        walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)
            walk(json.loads(m.group(1)))
            for x in found:
                lid = x.get("propertyId")
                if not lid:
                    try:
                        lid = base64.b64decode((x.get("demandStayListing") or {}).get("id", "")).decode().split(":")[-1]
                    except Exception:
                        continue
                lid = str(lid)
                info = [m_.get("body", "") for m_ in ((x.get("structuredContent") or {}).get("primaryLine") or [])]
                beds = 0
                for i_ in info:
                    bm = re.search(r"(\d+)\s+beds?\b", i_)
                    if bm:
                        beds = int(bm.group(1))
                if beds < 3:
                    continue
                pl = (x.get("structuredDisplayPrice") or {}).get("primaryLine") or {}
                amount = _money(pl.get("discountedPrice") or pl.get("price") or pl.get("accessibilityLabel"))
                qual = (pl.get("qualifier") or "").lower()
                d = out.get(lid)
                if d is None:
                    title = x.get("subtitle") or (x.get("nameLocalized") or {}).get("localizedStringWithTranslationPreference") or "Airbnb"
                    d = make("Airbnb", lid, f"https://www.airbnb.com/rooms/{lid}?adults=3&pets=1&checkin={start}&checkout={start + timedelta(days=AIRBNB_LONG_NIGHTS)}", title)
                    d["pets"] = True  # выдача отфильтрована Airbnb по питомцам (pets=1)
                    d["short"] = True
                    d["deposit"], d["deposit_note"] = False, "Airbnb обычно без депозита (проверить на странице: плата за питомца/уборку)"
                    d["beds"] = beds
                    d["district"] = x.get("title", "")
                    d["notes"].append("кровати: " + ", ".join(i_ for i_ in info if i_))
                    d["notes"].append("питомцы: найдено фильтром Airbnb «с питомцем»; правила (лимит, плата) — в «Правилах дома» на странице")
                    out[lid] = d
                if amount is None:
                    continue
                ex = d["extra"]
                if qual.startswith("month"):
                    ex.setdefault("month", amount)
                elif qual == "night":
                    ex["night"] = amount
                elif kind == "short":  # "total" за окно short
                    ex["short_total"] = amount
                else:  # "total" за 30 ночей
                    ex["long_total"] = amount
    for d in out.values():
        ex = d["extra"]
        lines = []
        if "month" in ex:
            lines.append(f"€{ex['month']:.0f} за МЕСЯЦ для 3 гостей (30 ночей {AIRBNB_START} +30 дн., цена Airbnb «monthly», со скидкой за месяц)")
        elif "long_total" in ex:
            lines.append(f"€{ex['long_total']:.0f} за 30 ночей ({AIRBNB_START} +30 дн.)")
        if "short_total" in ex:
            lines.append(f"€{ex['short_total']:.0f} за {AIRBNB_SHORT_NIGHTS} ночей ({AIRBNB_START} +{AIRBNB_SHORT_NIGHTS} дн.) = ≈€{ex['short_total'] / AIRBNB_SHORT_NIGHTS:.0f}/ночь")
        if "night" in ex:
            lines.append(f"€{ex['night']:.0f} за ночь")
        ex["price_lines"] = lines
        month = ex.get("month") or ex.get("long_total")
        ex["sort_price"] = month if month else (ex["short_total"] / AIRBNB_SHORT_NIGHTS * 30 if "short_total" in ex else None)
        parts = []
        if month:
            parts.append(f"€{month:.0f}/мес")
        if "short_total" in ex:
            parts.append(f"€{ex['short_total'] / AIRBNB_SHORT_NIGHTS:.0f}/ночь (5 ночей)")
        d["price_note"] = " · ".join(parts) or "цена не получена"
    print(f"  airbnb: {len(out)}", file=sys.stderr)
    return list(out.values())


# ---------------------------------------------------------------- Flatio (среднесрок, цена за 30 дней)
def src_flatio() -> list[dict]:
    ids: list[str] = []
    prices: dict[str, float] = {}
    for q in ("f%5BfullApartment%5D=1", ""):
        r = get("https://www.flatio.com/s/Belgrade" + ("?" + q if q else ""))
        if not r:
            continue
        raw = r.text
        ids += re.findall(r"/rent/apartment/(\d+-belgrade)", raw)
        # JSON-LD выдачи: у каждой квартиры offers.price = минимальная цена за 30 дней
        for m in re.finditer(r'rent\\/apartment\\/(\d+-belgrade)","name".{0,6000}?"offers":\{"@type":"Offer","url":"[^"]*","price":(\d+)', raw, re.S):
            prices.setdefault(m.group(1), float(m.group(2)))
    ids = list(dict.fromkeys(ids))

    def one(slug: str):
        url = f"https://www.flatio.com/rent/apartment/{slug}"
        r = get(url)
        if not r:
            return None
        s_ = BeautifulSoup(r.text, "html.parser")
        for t in s_(["script", "style"]):
            t.decompose()
        text = s_.get_text(" ", strip=True)
        title = s_.find("h1").get_text(" ", strip=True) if s_.find("h1") else slug
        bm = re.search(r"(\d+)\s*bedrooms?", text)
        bedrooms = int(bm.group(1)) if bm else None
        month = prices.get(slug)
        mm = re.search(r"Minimal rent length\s*(\d+)\s*(day|month)", text)
        min_days = (int(mm.group(1)) * (30 if mm.group(2) == "month" else 1)) if mm else None
        d = make("Flatio", slug.split("-")[0], url, title, rooms=(bedrooms + 1) if bedrooms else None)
        d["district"] = "Belgrade"
        d["deposit"], d["deposit_note"] = (False, "без депозита (Flatio)") if "No deposit" in text else (None, "")
        d["pets"] = False if re.search(r"Pets not allowed", text) else (True if re.search(r"Pets allowed", text) else None)
        if d["pets"] is False:
            d["blockers"].append("животные не разрешены (Flatio: Pets not allowed)")
        d["fridge"] = True if re.search(r"\bFridge\b(?! — not available)", text) and "Fridge — not available" not in text else (False if "Fridge — not available" in text else None)
        d["short"] = None if min_days is None else min_days <= 31
        d["min_lease"] = f"{min_days} дн." if min_days else ""
        d["extra"] = {"bedrooms": [f"{bedrooms}"] if bedrooms else None, "sort_price": month, "month": month,
                      "price_lines": [f"€{month:.0f} за 30 дней (цена Flatio «from … / 30 days», коммуналка включена, без депозита — проверить на странице)"] if month else []}
        d["price_note"] = f"€{month:.0f}/мес" if month else ""
        d["notes"].append(f"спален: {bedrooms}; кроватей по тексту не указано" if bedrooms else "спален не указано")
        d["notes"].append(f"мин. срок: {min_days} дн." if min_days else "мин. срок не указан")
        return d

    with ThreadPoolExecutor(3) as ex:
        res = [d for d in ex.map(one, ids) if d]
    print(f"  flatio: {len(ids)} объявлений, {len(res)} прочитано", file=sys.stderr)
    return [d for d in res if (d["rooms"] or 0) >= 3]  # 2+ спальни


SOURCES = {"cityexpert": src_cityexpert, "4zida": src_4zida, "oglasi": src_oglasi, "imovina": src_imovina, "airbnb": src_airbnb, "flatio": src_flatio}
BLOCKED = {
    "halooglasi.com": "HTTP 403 (Cloudflare) — нужен реальный браузер",
    "nekretnine.rs": "HTTP 403 — нужен реальный браузер",
}


# ---------------------------------------------------------------- классификация и сообщения
def classify(d: dict) -> tuple[str, list[str]]:
    ask: list[str] = []
    if d["blockers"]:
        return "НЕ ПОДХОДИТ", ask
    if d["pets"] is not True:
        ask.append("pets")
    if d["fridge"] is not True:
        ask.append("fridge")
    if not (d["beds"] and d["beds"] >= 3):
        ask.append("beds")  # количество кроватей почти нигде не указано явно
    if d["short"] is not True:
        ask.append("short")
    full = d["pets"] is True and d["fridge"] is True and d["short"] is True and d["beds"]
    return ("ПОДХОДИТ" if full else "ПОТЕНЦИАЛЬНО ПОДХОДИТ"), ask


Q = {
    "ru": {"pets": "можно с одним животным", "fridge": "есть ли холодильник", "beds": "сколько спальных мест (нужно 3 кровати)", "short": "можно ли снять на короткий срок"},
    "sr": {"pets": "da li je dozvoljen jedan kućni ljubimac", "fridge": "da li ima frižider", "beds": "koliko ima kreveta (potrebna su 3)", "short": "da li je moguć kratkoročni najam"},
    "en": {"pets": "one pet is allowed", "fridge": "there is a fridge", "beds": "how many beds there are (we need 3)", "short": "short-term rent is possible"},
}


def message(ask: list[str]) -> dict:
    ru = "Здравствуйте! Хочу снять эту квартиру на короткий срок, с одним животным. Нужны 3 кровати. "
    sr = "Zdravo! Želim da iznajmim ovaj stan na kratak rok, sa jednim kućnim ljubimcem. Potrebna su 3 kreveta. "
    en = "Hi! I'd like to rent this apartment short-term, with one pet. I need 3 beds. "
    ru_q = [Q["ru"][k] for k in ask if k != "beds"] + ([Q["ru"]["beds"]] if "beds" in ask else [])
    sr_q = [Q["sr"][k] for k in ask if k != "beds"] + ([Q["sr"]["beds"]] if "beds" in ask else [])
    en_q = [Q["en"][k] for k in ask if k != "beds"] + ([Q["en"]["beds"]] if "beds" in ask else [])
    ru += ("Уточните: " + "; ".join(ru_q) + ". ") if ru_q else ""
    sr += ("Molim da potvrdite: " + "; ".join(sr_q) + ". ") if sr_q else ""
    en += ("Please confirm: " + "; ".join(en_q) + ". ") if en_q else ""
    return {"ru": ru + "Спасибо.", "sr": sr + "Hvala.", "en": en + "Thanks."}


def yn(v) -> str:
    return "да" if v is True else ("нет" if v is False else "?")


def write(d: dict) -> Path:
    status, ask = classify(d)
    slug = f"{d['site'].replace('.', '').replace(' ', '')}_{d['id']}.md"
    p = OUT / slug
    lines = [f"# {d['title']}", "", f"- Ссылка: {d['url']}", f"- Площадка: {d['site']}", f"- Статус: {status}", ""]
    if status == "НЕ ПОДХОДИТ":
        lines += ["НЕ ПОДХОДИТ: " + "; ".join(d["blockers"]), ""]
    else:
        price = eur(d["price"]) if d["price"] else (d["price_note"] or "?")
        lines += [
            "## Сводка",
            *( ["- Цена:"] + [f"  - {l}" for l in d["extra"].get("price_lines", [])] if d["extra"].get("price_lines") else [f"- Цена: {price}"] ),
            f"- Комнат: {d['rooms'] if d['rooms'] else '?'}" + (f" ({d['extra'].get('bedrooms')} спален)" if d["extra"].get("bedrooms") else ""),
            f"- Площадь: {d['area'] or '?'} м²",
            f"- Район: {d['district'] or '?'}",
            "- Требования:",
            f"  - Белград: да",
            f"  - Животное (1): {yn(d['pets'])}",
            f"  - Холодильник: {yn(d['fridge'])}",
            f"  - 3 кровати: {('да, ' + str(d['beds'])) if d['beds'] and d['beds'] >= 3 else '?'}",
            f"  - Депозит: {d['deposit_note'] or 'не указан — спросить'}",
            f"  - Короткий срок: {yn(d['short'])}" + (f" (мин. срок по объявлению: {d['min_lease']})" if d["min_lease"] else ""),
        ]
        for n in d["notes"]:
            lines.append(f"- Примечание: {n}")
        msg = message(ask)
        lines += ["", "## Сообщение (не отправлено)", "### Русский", msg["ru"], "", "### Srpski", msg["sr"], "", "### English", msg["en"], ""]
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def main() -> None:
    global AIRBNB_START, AIRBNB_LONG_NIGHTS
    ap = argparse.ArgumentParser()
    ap.add_argument("--sites", default=",".join(SOURCES))
    ap.add_argument("--start", default=AIRBNB_START, help="дата заезда для Airbnb, YYYY-MM-DD (по умолчанию %(default)s)")
    ap.add_argument("--nights", type=int, default=AIRBNB_LONG_NIGHTS, help="сколько ночей (по умолчанию %(default)s)")
    a = ap.parse_args()
    AIRBNB_START, AIRBNB_LONG_NIGHTS = a.start, a.nights
    OUT.mkdir(exist_ok=True)
    all_: list[dict] = []
    for name in a.sites.split(","):
        print(f"== {name}", file=sys.stderr)
        try:
            res = SOURCES[name]()
        except Exception as e:  # один сайт не должен ронять остальные
            print(f"  ОШИБКА {name}: {e!r}", file=sys.stderr)
            continue
        print(f"  найдено кандидатов: {len(res)}", file=sys.stderr)
        all_ += res
    rows = []
    skipped_pets = skipped_block = skipped_price = skipped_deposit = 0
    for d in all_:
        st, _ = classify(d)
        if st == "НЕ ПОДХОДИТ":
            skipped_block += 1
            continue
        month = d["price"] or d["extra"].get("sort_price")
        if month is None:
            d["notes"].append("цена не распознана — проверить по ссылке")
        elif d["deposit"] is True and month > MAX_PRICE_WITH_DEPOSIT_EUR:
            skipped_deposit += 1
            continue
        elif month > MAX_PRICE_EUR:
            skipped_price += 1
            continue
        if d["pets"] is not True:  # главное требование: животное разрешено — иначе не пишем файл
            skipped_pets += 1
            continue
        p = write(d)
        rows.append((st, d, p.name))
    groups = [("Короткий срок подтверждён", lambda d: d["short"] is True),
              ("Срок не указан — спросить", lambda d: d["short"] is None),
              ("Есть минимальный срок 6+ мес. / только долгосрок — вряд ли подойдёт", lambda d: d["short"] is False)]
    idx = [f"# Найдено ({date.today()})", "",
           "Условия: Белград, 3+ комнаты, животное разрешено, холодильник не исключён, короткий срок. Сообщения НЕ отправлялись.", ""]
    for title, pred in groups:
        part = sorted([r for r in rows if pred(r[1])], key=lambda r: (r[0] != "ПОДХОДИТ", r[1]["price"] or r[1]["extra"].get("sort_price") or 99999))
        idx += [f"## {title} ({len(part)})", "", "| Статус | Площадка | Цена | Комнат | Холодильник | Район | Файл |", "|---|---|---|---|---|---|---|"]
        for st, d, fn in part:
            idx.append(f"| {st} | {d['site']} | {(eur(d['price']) + '/мес') if d['price'] else d['price_note'] or '?'} | {d['rooms'] or '?'} | {yn(d['fridge'])} | {d['district']} | [{fn}]({fn}) |")
        idx.append("")
    idx += [f"Пропущено: {skipped_pets} (в объявлении не указано, что можно с животным), {skipped_block} (прямой запрет: животные/нет холодильника), {skipped_price} (дороже {MAX_PRICE_EUR} EUR в месяц), {skipped_deposit} (с депозитом и дороже {MAX_PRICE_WITH_DEPOSIT_EUR} EUR).", "", "## Не удалось проверить"] + [f"- {k}: {v}" for k, v in BLOCKED.items()]
    (OUT / "INDEX.md").write_text("\n".join(idx), encoding="utf-8")
    print(f"Записано файлов: {len(rows)} -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
