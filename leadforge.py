#!/usr/bin/env python3
"""leadforge — mini-Explee para Angola.

collect  -> recolhe negócios do Google Maps (precisa de GOOGLE_API_KEY)
osm      -> recolhe do OpenStreetMap (grátis, sem chave nem cartão)
importar -> importa um CSV teu (Instagram, Facebook, directórios, etc.)
qualify  -> a IA dá nota (fit), gancho e mensagem personalizada, 1 chamada por lead
send     -> abre o WhatsApp com a mensagem pronta; tu carregas em enviar
mark     -> regista respostas (respondeu / reuniao / ganho / perdido)
stats    -> funil e taxa de resposta por nicho (aprende o que funciona)
export   -> CSV
"""

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import webbrowser
from urllib.parse import quote

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

DB = os.getenv("LEADS_DB", "leads.db")
OFFER = os.getenv("OFFER", "criação de sites e sistemas à medida para negócios")
SENDER = os.getenv("SENDER_NAME", "")
PROVIDER = os.getenv("LLM_PROVIDER", "anthropic").lower()
MODEL = os.getenv("LLM_MODEL", "")
DAILY_LIMIT = int(os.getenv("DAILY_LIMIT", "25"))
ESTADOS = ["novo", "enviado", "respondeu", "reuniao", "ganho", "perdido", "descartado"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  place_id TEXT UNIQUE, nome TEXT, telefone TEXT UNIQUE, site TEXT, morada TEXT,
  rating REAL, avaliacoes INTEGER, maps TEXT, nicho TEXT, cidade TEXT,
  fit INTEGER, gancho TEXT, mensagem TEXT,
  estado TEXT DEFAULT 'novo', enviado_em TEXT
);
"""

PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELDS = ",".join(
    [
        "nextPageToken",
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.internationalPhoneNumber",
        "places.nationalPhoneNumber",
        "places.websiteUri",
        "places.rating",
        "places.userRatingCount",
        "places.googleMapsUri",
        "places.businessStatus",
    ]
)


# ---------- utilitários ----------
def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def norm_phone(raw):
    """Devolve 244XXXXXXXXX ou None."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("00"):
        d = d[2:]
    if len(d) == 9:
        d = "244" + d
    return d if (d.startswith("244") and len(d) == 12) else None


def is_mobile(tel):
    return tel[3] == "9"  # telemóveis angolanos começam por 9


def parse_json(txt):
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        raise ValueError("resposta sem JSON")
    return json.loads(m.group(0))


def need(var):
    v = os.getenv(var)
    if not v:
        sys.exit(f"Falta {var} no ficheiro .env")
    return v


# ---------- IA (anthropic | gemini | groq) ----------
def llm(system, prompt):
    if PROVIDER == "anthropic":
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": need("ANTHROPIC_API_KEY"),
                "anthropic-version": "2023-06-01",
            },
            json={
                "model": MODEL or "claude-haiku-5-5",
                "max_tokens": 500,
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=60,
        )
        r.raise_for_status()
        return r.json()["content"][0]["text"]
    if PROVIDER == "gemini":
        model = MODEL or "gemini-flash-latest"
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": need("GEMINI_API_KEY")},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            },
            timeout=60,
        )
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    if PROVIDER == "groq":
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {need('GROQ_API_KEY')}"},
            json={
                "model": MODEL or "llama-3.3-70b-versatile",
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
            },
            timeout=60,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    sys.exit("LLM_PROVIDER inválido (anthropic | gemini | groq)")


SYSTEM = (
    "És um especialista em prospecção B2B em Angola. Respondes APENAS com um objecto JSON "
    'com as chaves "fit" (inteiro 0-100), "gancho" (string) e "mensagem" (string).'
)


def build_prompt(l):
    google = (
        f"{l['rating']}★ ({l['avaliacoes']} avaliações)" if l["rating"] else "sem dados"
    )
    return f"""A minha oferta: {OFFER}.
Assinatura da mensagem: {SENDER or "(sem nome)"}.

Ficha do negócio:
Nome: {l["nome"]}
Nicho: {l["nicho"]} | Cidade: {l["cidade"]}
Morada: {l["morada"]}
Site: {l["site"] or "NÃO TEM"}
Google: {google}

Devolve JSON:
- fit: 0-100, probabilidade deste negócio precisar mesmo da minha oferta.
- gancho: UMA observação concreta e verdadeira sobre este negócio (ex.: boa avaliação mas sem site).
- mensagem: WhatsApp em português de Angola, 2-3 frases, tom humano e directo, começa com saudação,
  usa o gancho, termina com UMA pergunta fácil de responder. Sem links, sem pitch longo, no máximo 1 emoji."""


# ---------- comandos ----------
def cmd_collect(a):
    key = need("GOOGLE_API_KEY")
    con = db()
    body = {
        "textQuery": f"{a.nicho} em {a.cidade}, Angola",
        "languageCode": "pt-PT",
        "regionCode": "AO",
        "pageSize": 20,
    }
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": PLACES_FIELDS}
    total_novos = 0
    for pagina in range(a.paginas):
        r = requests.post(PLACES_URL, json=body, headers=headers, timeout=30)
        if r.status_code != 200:
            sys.exit(f"Erro Google {r.status_code}: {r.text[:300]}")
        data = r.json()
        for p in data.get("places", []):
            if p.get("businessStatus", "OPERATIONAL") != "OPERATIONAL":
                continue
            tel = norm_phone(
                p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber")
            )
            if not tel or not is_mobile(tel):
                continue  # sem WhatsApp possível
            site = p.get("websiteUri")
            if a.sem_site and site:
                continue
            cur = con.execute(
                "INSERT OR IGNORE INTO leads(place_id,nome,telefone,site,morada,rating,avaliacoes,maps,nicho,cidade)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    p["id"],
                    p.get("displayName", {}).get("text", ""),
                    tel,
                    site,
                    p.get("formattedAddress"),
                    p.get("rating"),
                    p.get("userRatingCount"),
                    p.get("googleMapsUri"),
                    a.nicho,
                    a.cidade,
                ),
            )
            total_novos += cur.rowcount
        con.commit()
        token = data.get("nextPageToken")
        if not token:
            break
        body["pageToken"] = token
        time.sleep(2)
    print(f"✔ {total_novos} leads novos com telemóvel guardados em {DB}")


def sem_acentos(t):
    return "".join(
        c
        for c in unicodedata.normalize("NFD", t.lower())
        if unicodedata.category(c) != "Mn"
    )


def melhor_telemovel(*campos):
    for campo in campos:
        for parte in re.split(r"[;,/]", campo or ""):
            tel = norm_phone(parte)
            if tel and is_mobile(tel):
                return tel
    return None


def guardar(
    con, place_id, nome, tel, site, morada, rating, avaliacoes, maps, nicho, cidade
):
    cur = con.execute(
        "INSERT OR IGNORE INTO leads(place_id,nome,telefone,site,morada,rating,avaliacoes,maps,nicho,cidade)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (place_id, nome, tel, site, morada, rating, avaliacoes, maps, nicho, cidade),
    )
    return cur.rowcount


# nicho (início da palavra, sem acentos) -> etiquetas do OpenStreetMap
OSM_NICHOS = {
    "clinic": ["amenity=clinic", "amenity=doctors", "amenity=dentist"],
    "hospital": ["amenity=hospital"],
    "farmaci": ["amenity=pharmacy"],
    "restaurante": ["amenity=restaurant", "amenity=fast_food", "amenity=cafe"],
    "hotel": ["tourism=hotel", "tourism=guest_house", "tourism=hostel"],
    "hotei": ["tourism=hotel", "tourism=guest_house", "tourism=hostel"],
    "escola": ["amenity=school", "amenity=kindergarten", "amenity=college"],
    "supermercado": ["shop=supermarket", "shop=convenience"],
    "loja": ["shop"],
    "oficina": ["shop=car_repair"],
    "salo": ["shop=hairdresser", "shop=beauty"],
    "advogado": ["office=lawyer"],
    "contabilista": ["office=accountant"],
    "imobiliaria": ["office=estate_agent"],
    "ginasio": ["leisure=fitness_centre"],
    "empresa": ["office=company"],
}


def cmd_osm(a):
    n = sem_acentos(a.nicho)
    tags = (
        a.tags.split(",")
        if a.tags
        else next((v for k, v in OSM_NICHOS.items() if n.startswith(k)), None)
    )
    if not tags:
        sys.exit(
            "Nicho desconhecido. Usa um destes: clínicas, hospitais, farmácias, restaurantes, hotéis, "
            "escolas, supermercados, lojas, oficinas, salões, advogados, contabilistas, imobiliárias, "
            "ginásios, empresas — ou define --tags amenity=clinic,shop=hairdresser"
        )
    H = {"User-Agent": "leadforge/1.0 (uso pessoal)"}
    g = requests.get(
        "https://nominatim.openstreetmap.org/search",
        params={"q": f"{a.cidade}, Angola", "format": "json", "limit": 1},
        headers=H,
        timeout=30,
    ).json()
    if not g:
        sys.exit("Cidade não encontrada no OpenStreetMap.")
    sul, norte, oeste, este = g[0]["boundingbox"]
    bbox = f"{sul},{oeste},{norte},{este}"
    filtros = ""
    for t in tags:
        k, _, v = t.partition("=")
        f = f'["{k}"="{v}"]' if v else f'["{k}"]'
        filtros += f"nwr{f}({bbox});"
    r = requests.post(
        "https://overpass-api.de/api/interpreter",
        data={"data": f"[out:json][timeout:90];({filtros});out center tags;"},
        headers=H,
        timeout=120,
    )
    if r.status_code != 200:
        sys.exit(f"Erro Overpass {r.status_code}: {r.text[:200]}")
    elementos = r.json().get("elements", [])
    con = db()
    novos = sem_tel = 0
    for el in elementos:
        t = el.get("tags", {})
        if not t.get("name"):
            continue
        tel = melhor_telemovel(
            t.get("mobile"),
            t.get("contact:mobile"),
            t.get("phone"),
            t.get("contact:phone"),
        )
        if not tel:
            sem_tel += 1
            continue
        site = t.get("website") or t.get("contact:website")
        if a.sem_site and site:
            continue
        morada = ", ".join(
            x
            for x in [t.get("addr:street"), t.get("addr:suburb"), t.get("addr:city")]
            if x
        )
        novos += guardar(
            con,
            f"osm:{el['type']}/{el['id']}",
            t["name"],
            tel,
            site,
            morada,
            None,
            None,
            f"https://www.openstreetmap.org/{el['type']}/{el['id']}",
            a.nicho,
            a.cidade,
        )
    con.commit()
    print(
        f"✔ {len(elementos)} negócios no mapa · {sem_tel} sem telemóvel · {novos} leads novos guardados"
    )
    if novos < 5:
        print(
            "  (Poucos? O OSM em Angola tem telefones raros. Complementa com 'importar'.)"
        )


def cmd_importar(a):
    """CSV com colunas: nome, telefone  (opcionais: site, morada, nicho, cidade)."""
    con = db()
    with open(a.ficheiro, newline="", encoding="utf-8-sig") as f:
        amostra = f.read(2048)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(amostra, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        novos = invalidos = 0
        for row in csv.DictReader(f, dialect=dialect):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            tel = melhor_telemovel(
                row.get("telefone"), row.get("telemovel"), row.get("whatsapp")
            )
            if not tel or not row.get("nome"):
                invalidos += 1
                continue
            novos += guardar(
                con,
                f"imp:{tel}",
                row["nome"],
                tel,
                row.get("site") or None,
                row.get("morada"),
                None,
                None,
                None,
                row.get("nicho") or a.nicho,
                row.get("cidade") or a.cidade,
            )
    con.commit()
    print(
        f"✔ {novos} leads importados · {invalidos} ignorados (sem nome ou sem telemóvel angolano)"
    )


def cmd_qualify(a):
    con = db()
    rows = con.execute(
        "SELECT * FROM leads WHERE fit IS NULL ORDER BY id LIMIT ?", (a.limite,)
    ).fetchall()
    if not rows:
        print("Nada por qualificar.")
        return
    for l in rows:
        try:
            out = parse_json(llm(SYSTEM, build_prompt(l)))
            fit = max(0, min(100, int(out["fit"])))
            con.execute(
                "UPDATE leads SET fit=?, gancho=?, mensagem=? WHERE id=?",
                (fit, out["gancho"], out["mensagem"], l["id"]),
            )
            con.commit()
            print(f"[{l['id']:>4}] {fit:>3}  {l['nome'][:40]:<40} {out['gancho'][:60]}")
        except Exception as e:  # um lead falhado não pára o resto
            print(f"[{l['id']:>4}] erro: {e}")
        time.sleep(0.3)


def cmd_send(a):
    con = db()
    hoje = time.strftime("%Y-%m-%d")
    feitos = con.execute(
        "SELECT COUNT(*) FROM leads WHERE enviado_em=?", (hoje,)
    ).fetchone()[0]
    restam = min(a.max, DAILY_LIMIT - feitos)
    if restam <= 0:
        print(
            f"Limite diário atingido ({DAILY_LIMIT}). Volta amanhã — protege o teu número."
        )
        return
    rows = con.execute(
        "SELECT * FROM leads WHERE estado='novo' AND fit>=? AND mensagem IS NOT NULL "
        "ORDER BY fit DESC LIMIT ?",
        (a.min_fit, restam),
    ).fetchall()
    if not rows:
        print("Sem leads prontos. Corre 'collect' e 'qualify' primeiro.")
        return
    for l in rows:
        print(f"\n━━ [{l['id']}] {l['nome']}  (fit {l['fit']})  +{l['telefone']}")
        print(l["mensagem"])
        webbrowser.open(f"https://wa.me/{l['telefone']}?text={quote(l['mensagem'])}")
        op = input("[Enter]=enviei  s=saltar  x=descartar  q=sair > ").strip().lower()
        if op == "q":
            break
        if op == "s":
            continue
        estado = "descartado" if op == "x" else "enviado"
        con.execute(
            "UPDATE leads SET estado=?, enviado_em=? WHERE id=?",
            (estado, hoje if estado == "enviado" else None, l["id"]),
        )
        con.commit()


def cmd_mark(a):
    con = db()
    cur = con.execute("UPDATE leads SET estado=? WHERE id=?", (a.estado, a.id))
    con.commit()
    print("✔ actualizado" if cur.rowcount else "ID não encontrado")


def cmd_stats(_):
    con = db()
    print("\nFunil:")
    for estado in ESTADOS:
        n = con.execute(
            "SELECT COUNT(*) FROM leads WHERE estado=?", (estado,)
        ).fetchone()[0]
        print(f"  {estado:<11} {n}")
    print("\nResposta por nicho/cidade:")
    rows = con.execute("""
        SELECT nicho, cidade,
          SUM(estado IN ('enviado','respondeu','reuniao','ganho','perdido')) AS env,
          SUM(estado IN ('respondeu','reuniao','ganho')) AS resp,
          SUM(estado IN ('reuniao','ganho')) AS reun
        FROM leads GROUP BY nicho, cidade ORDER BY resp DESC""").fetchall()
    for r in rows:
        taxa = f"{100 * r['resp'] / r['env']:.0f}%" if r["env"] else "-"
        print(
            f"  {r['nicho']} / {r['cidade']}: enviados {r['env']}, respostas {r['resp']} ({taxa}), reuniões {r['reun']}"
        )
    print()


def cmd_export(a):
    con = db()
    rows = con.execute("SELECT * FROM leads ORDER BY fit DESC").fetchall()
    with open(a.ficheiro, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(rows[0].keys() if rows else [])
        w.writerows([tuple(r) for r in rows])
    print(f"✔ {len(rows)} leads exportados para {a.ficheiro}")


def main():
    p = argparse.ArgumentParser(description="leadforge — prospecção assistida por IA")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="recolher leads do Google Maps")
    c.add_argument("nicho")
    c.add_argument("cidade")
    c.add_argument("--paginas", type=int, default=3, help="até 3 (≈60 resultados)")
    c.add_argument("--sem-site", action="store_true", help="só negócios sem website")
    c.set_defaults(fn=cmd_collect)

    o = sub.add_parser("osm", help="recolher do OpenStreetMap (grátis)")
    o.add_argument("nicho")
    o.add_argument("cidade")
    o.add_argument(
        "--tags", help="etiquetas OSM manuais, ex.: amenity=clinic,shop=hairdresser"
    )
    o.add_argument("--sem-site", action="store_true")
    o.set_defaults(fn=cmd_osm)

    i = sub.add_parser("importar", help="importar CSV (nome, telefone, ...)")
    i.add_argument("ficheiro")
    i.add_argument("--nicho", default="geral")
    i.add_argument("--cidade", default="Angola")
    i.set_defaults(fn=cmd_importar)

    q = sub.add_parser("qualify", help="IA: fit, gancho e mensagem")
    q.add_argument("--limite", type=int, default=50)
    q.set_defaults(fn=cmd_qualify)

    s = sub.add_parser("send", help="envio assistido por WhatsApp")
    s.add_argument("--max", type=int, default=DAILY_LIMIT)
    s.add_argument("--min-fit", type=int, default=70)
    s.set_defaults(fn=cmd_send)

    m = sub.add_parser("mark", help="registar estado de um lead")
    m.add_argument("id", type=int)
    m.add_argument("estado", choices=ESTADOS)
    m.set_defaults(fn=cmd_mark)

    sub.add_parser("stats", help="funil e taxas").set_defaults(fn=cmd_stats)

    e = sub.add_parser("export", help="exportar CSV")
    e.add_argument("ficheiro", nargs="?", default="leads.csv")
    e.set_defaults(fn=cmd_export)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
