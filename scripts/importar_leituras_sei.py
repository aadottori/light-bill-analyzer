"""
Grava no banco (DATABASE_URL) as faturas lidas por processar_faturas_sei.py.

- Uma fatura por (instalação, mês): se o mesmo mês aparece em mais de um processo
  do SEI, fica a leitura que fecha a soma.
- Faturas que já existem no banco (mesma instalação e mês) não são tocadas.
- A fatura é ligada à unidade pelo código antigo ou pelo número novo da UC.
- imported_by = "import-sei" quando a soma dos itens fecha com o total e
  "import-sei (revisar)" quando não fecha.

Uso (a partir de code/):
    DATABASE_URL=... venv/bin/python scripts/importar_leituras_sei.py [--aplicar]
Sem --aplicar, só mostra o que seria gravado.
"""
import argparse
import json
import os
import sys
from datetime import datetime

import psycopg2

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "data", "faturas_sei"))
DEMANDAS = ["contracted_demand_kw", "contracted_demand_peak_kw", "measured_demand_kw", "measured_demand_peak_kw"]


def num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("R$", "").replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")  # formato brasileiro
    elif s.count(".") == 1 and len(s.split(".")[1]) != 3:
        pass  # decimal com ponto (ex.: "2804.15", vindo da IA)
    else:
        s = s.replace(".", "")  # só separador de milhar (ex.: "10.314")
    try:
        return float(s)
    except ValueError:
        return None


def data(v):
    try:
        return datetime.strptime(str(v), "%d/%m/%Y").date()
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true")
    ap.add_argument("--incluir-revisar", action="store_true", help="grava também as que não fecham a soma")
    args = ap.parse_args()

    leituras = json.load(open(os.path.join(RAIZ, "leituras.json")))
    melhores = {}
    for arq, reg in leituras.items():
        d = reg.get("dados")
        if not d or not d.get("installation_code") or not d.get("reference_month") or num(d.get("total_amount")) is None:
            continue
        ok = reg["status"] in ("ok_regex", "ok_ia")
        if not ok and not args.incluir_revisar:
            continue
        chave = (d["installation_code"].strip(), d["reference_month"].strip().upper())
        atual = melhores.get(chave)
        if atual is None or (ok and not atual[1]):
            melhores[chave] = (arq, ok, d)

    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    con = psycopg2.connect(url, connect_timeout=20)
    cur = con.cursor()
    cur.execute("select installation_code, upper(reference_month) from bills")
    existentes = {(a, b) for a, b in cur.fetchall()}
    cur.execute("select id, installation_code, new_installation_code from units")
    unidades = {}
    for uid, antigo, novo in cur.fetchall():
        for c in (antigo, novo):
            if c:
                unidades[c] = uid

    novas = [(k, v) for k, v in melhores.items() if k not in existentes]
    print(f"leituras válidas: {len(melhores)}  já no banco: {len(melhores) - len(novas)}  novas: {len(novas)}")
    print(f"  das novas, fecham a soma: {sum(1 for _, v in novas if v[1])}  "
          f"ligadas a unidade: {sum(1 for k, _ in novas if k[0] in unidades)}")
    if not args.aplicar:
        return

    from psycopg2.extras import execute_values
    agora = datetime.utcnow().isoformat()
    LOTE = 200
    for ini in range(0, len(novas), LOTE):
        lote = novas[ini:ini + LOTE]
        linhas = [
            (inst, d.get("contract_account"), mes, data(d.get("due_date")), num(d.get("total_amount")),
             unidades.get(inst), agora, "import-sei" if ok else "import-sei (revisar)",
             "SEI " + arq.replace(os.sep, " / "), d.get("tariff_modality"),
             *[num(d.get(c)) for c in DEMANDAS])
            for (inst, mes), (arq, ok, d) in lote
        ]
        ids = execute_values(
            cur,
            """insert into bills (installation_code, contract_account, reference_month, due_date, total_amount,
                   unit_id, imported_at, imported_by, original_file_name, tariff_modality,
                   contracted_demand_kw, contracted_demand_peak_kw, measured_demand_kw, measured_demand_peak_kw)
               values %s returning id""",
            linhas, page_size=LOTE, fetch=True,
        )
        itens = []
        for (bid,), (_, (_, _, d)) in zip(ids, lote):
            for it in d.get("items", []):
                valor = num(it.get("amount"))
                if valor is not None:
                    itens.append((bid, it.get("description"), num(it.get("quantity")), num(it.get("unit_price")), valor))
        execute_values(cur, "insert into bill_items (bill_id, description, quantity, unit_price, amount) values %s",
                       itens, page_size=1000)
        con.commit()
        print(min(ini + LOTE, len(novas)), len(novas), flush=True)
    print("gravadas", len(novas))


if __name__ == "__main__":
    main()
