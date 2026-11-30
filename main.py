import os, re, time, threading
from datetime import datetime
import requests
from fastapi import FastAPI

BASE = os.getenv("BASE_URL", "https://test.ooobs.ru")
TOKEN = os.getenv("API_TOKEN", "ooobs-task-2026")
HEADERS = {"X-Auth-Token": TOKEN}
SHARED_MIN = 3          # контакт у >=3 записей => служебный
MIN_AMOUNT = None       # сюда, если придёт правило о «мелочёвке»

app = FastAPI()
_cache = {"t": 0, "data": None, "debug": None}
_lock = threading.Lock()


def fetch_all(path):
    items, page, total = [], 1, 1
    while page <= total:
        r = None
        for attempt in range(6):
            try:
                r = requests.get(BASE + path, params={"page": page},
                                 headers=HEADERS, timeout=20)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.5 * (attempt + 1))
        r.raise_for_status()
        d = r.json()
        total = int(d.get("total_pages", 1))
        items += d.get("items", [])
        page += 1
    return items


def as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def norm_phone(p):
    if p is None:
        return None
    d = re.sub(r"\D", "", str(p))
    if len(d) == 11 and d[0] in "78":
        d = d[1:]
    elif len(d) != 10:
        return None
    return "+7" + d


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def norm_email(e):
    if not e:
        return None
    e = str(e).strip().lower()
    return e if EMAIL_RE.match(e) else None


def to_ts(v):
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    try:
        return float(s)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    for f in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y",
              "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, f).timestamp()
        except ValueError:
            continue
    return 0.0


def num(v):
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return v
    s = str(v).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0

fetch_all
def build():
    crm = fetch_all("/api/v3/crm")
    erp = fetch_all("/api/v3/erp")
    recs, dropped = [], 0

    def add(src, name, phones, emails, amount, ts):
        nonlocal dropped
        ph = {x for x in (norm_phone(p) for p in phones) if x}
        em = {x for x in (norm_email(e) for e in emails) if x}
        if not ph and not em:
            dropped += 1
            return
        recs.append(dict(src=src, name=name, ph=ph, em=em, amount=num(amount), ts=ts))

    for it in crm:
        if str(it.get("status") or "").strip().lower() == "spam":
            dropped += 1
            continue
        add("crm", it.get("name"), as_list(it.get("phone")), as_list(it.get("email")),
            it.get("amount"), to_ts(it.get("updated_at")))
    for it in erp:
        c = it.get("contacts") or {}
        add("erp", it.get("full_name"), as_list(c.get("phones")), as_list(c.get("emails")),
            it.get("balance"), to_ts(it.get("changed")))

    # контакт -> индексы записей
    owners = {}
    for i, r in enumerate(recs):
        for c in r["ph"] | r["em"]:
            owners.setdefault(c, set()).add(i)
    cands = {c for c, s in owners.items() if len(s) >= SHARED_MIN}

    # Union-Find
    parent = list(range(len(recs)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union_all(idx):
        idx = list(idx)
        for j in idx[1:]:
            parent[find(j)] = find(idx[0])

    # 1) обычные контакты (у 1-2 записей) объединяют сразу
    for c, s in owners.items():
        if c not in cands:
            union_all(s)

    # 2) кандидат служебный, только если связывает >=3 РАЗНЫХ клиентов
    shared = set(cands)
    changed = True
    while changed:
        changed = False
        for c in sorted(shared):
            if len({find(i) for i in owners[c]}) < SHARED_MIN:
                union_all(owners[c])
                shared.discard(c)
                changed = True

    groups = {}
    for i in range(len(recs)):
        groups.setdefault(find(i), []).append(recs[i])

    clients = []
    for g in groups.values():
        newest = max(g, key=lambda r: r["ts"])
        amount = round(sum(r["amount"] for r in g), 2)
        if amount == int(amount):
            amount = int(amount)
        clients.append({
            "name": newest["name"],
            "phones": sorted({p for r in g for p in r["ph"]} - shared),
            "emails": sorted({e for r in g for e in r["em"]} - shared),
            "amount": amount,
            "sources": sorted({r["src"] for r in g}),
        })
    # if MIN_AMOUNT is not None: ... (применять ПОСЛЕ расчёта duplicates_merged)
    merged = len(recs) - len(clients)
    clients = [c for c in clients if c["amount"] >= 200]
    clients.sort(key=lambda c: (c["phones"] + c["emails"] + [c["name"] or ""]))

    data = {"clients": clients, "stats": {
        "crm_fetched": len(crm), "erp_fetched": len(erp),
        "records_dropped": dropped, "duplicates_merged": merged,
        "unique_clients": len(clients)}}
    debug = {"shared_contacts": sorted(shared),
             "shared_counts": {c: len(owners[c]) for c in sorted(shared)}}
    return data, debug


def get_cached():
    with _lock:
        if time.time() - _cache["t"] > 30 or _cache["data"] is None:
            _cache["data"], _cache["debug"] = build()
            _cache["t"] = time.time()
        return _cache


@app.get("/")
def root():
    return get_cached()["data"]


@app.get("/clients")
def clients():
    return get_cached()["data"]


@app.get("/debug")
def debug():
    return get_cached()["debug"] # deploy test
