"""
Lê todas as faturas baixadas do SEI (data/faturas_sei/<processo>/faturas/*.pdf).

Cada fatura passa primeiro pelo parser por expressões regulares. Quando ele não
consegue ler a fatura (PDF só com imagem, layout não reconhecido) ou quando a soma
dos itens não fecha com o total, a fatura é enviada ao Gemini, que recebe o PDF
inteiro. A leitura aceita é a que fecha a soma; se nenhuma fechar, fica a do parser
(ou a da IA, se o parser não leu nada) marcada como "nao_fecha" para revisão.

O resultado vai para data/faturas_sei/leituras.json, que funciona como cache:
rodar de novo só processa as faturas que ainda não foram lidas.

Uso (a partir de code/):
    venv/bin/python scripts/processar_faturas_sei.py [--sem-ia] [--limite N]
"""
import argparse
import glob
import json
import os
import sys
import time
from collections import Counter

import pdfplumber

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from backend.parser import parse_pdf, parse_moeda  # noqa: E402
from backend.ai_parser import parse_pdf_ai, get_api_key  # noqa: E402

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "data", "faturas_sei"))
SAIDA = os.path.join(RAIZ, "leituras.json")


def num(v):
    """Aceita formato brasileiro ("1.234,56") e o decimal com ponto que a IA às vezes devolve."""
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("R$", "").replace(" ", "")
    if "," in s:
        return parse_moeda(s)
    if s.count(".") == 1 and len(s.split(".")[1]) != 3:
        try:
            return float(s)
        except ValueError:
            return 0.0
    return parse_moeda(s)


def fecha(d):
    if not d or not d.get("installation_code") or not d.get("reference_month"):
        return False
    total = num(d.get("total_amount"))
    soma = sum(num(i.get("amount")) for i in d.get("items", []))
    return total > 0 and abs(soma - total) < 1.0


def tem_texto(caminho):
    try:
        with pdfplumber.open(caminho) as pdf:
            return sum(len(p.chars) for p in pdf.pages) > 0
    except Exception:
        return None  # PDF inválido


CANONICOS = {
    "energia reativa hfp/único": "Energia Reativa Fora Ponta", "energia reativa hfp/unico": "Energia Reativa Fora Ponta",
    "energia reativa fora ponta": "Energia Reativa Fora Ponta", "energia reativa hp": "Energia Reativa Ponta",
    "energia reativa ponta": "Energia Reativa Ponta",
}


def normaliza_ia(d):
    """Ajusta descrições que a IA devolve fora do padrão e descarta linhas informativas de valor zero."""
    itens = []
    for it in d.get("items", []):
        desc = str(it.get("description") or "").strip()
        desc = CANONICOS.get(desc.lower(), desc)
        if num(it.get("amount")) == 0 and ("ICMS" in desc.upper() or "BANDEIRA" in desc.upper()):
            continue
        it["description"] = desc
        itens.append(it)
    d["items"] = itens
    return d


def ler_ia(caminho, reg):
    res = parse_pdf_ai(caminho)
    reg["ia_tentada"] = True
    if res.get("success") and res.get("data"):
        dados_ia = normaliza_ia(res["data"])
        reg["modelo_ia"] = res.get("model")
        if fecha(dados_ia):
            reg.update(status="ok_ia", dados=dados_ia)
        elif reg["status"] == "nao_lida":
            reg.update(status="nao_fecha", dados=dados_ia, fonte="ia")
        else:
            reg["dados_ia"] = dados_ia
    else:
        reg["erro_ia"] = (res.get("error") or "")[:300]
    return reg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-ia", action="store_true", help="não chama o Gemini")
    ap.add_argument("--limite", type=int, default=0, help="máximo de chamadas à IA nesta execução")
    ap.add_argument("--paralelo", type=int, default=6, help="chamadas simultâneas à IA")
    args = ap.parse_args()

    usar_ia = not args.sem_ia and bool(get_api_key())
    cache = json.load(open(SAIDA)) if os.path.exists(SAIDA) else {}
    arquivos = sorted(glob.glob(os.path.join(RAIZ, "*", "faturas", "*.pdf")))

    # 1. Leitura por expressões regulares
    for n, caminho in enumerate(arquivos):
        chave = os.path.relpath(caminho, RAIZ)
        if chave in cache:
            continue
        texto = tem_texto(caminho)
        if texto is None:
            cache[chave] = {"status": "pdf_invalido", "dados": None}
            continue
        dados = parse_pdf(caminho) if texto else None
        if fecha(dados):
            cache[chave] = {"status": "ok_regex", "dados": dados}
        else:
            cache[chave] = {"status": "nao_fecha" if dados and dados.get("installation_code") else "nao_lida",
                            "dados": dados, "imagem": not texto}
        if n % 100 == 0:
            json.dump(cache, open(SAIDA, "w"), ensure_ascii=False)
    json.dump(cache, open(SAIDA, "w"), ensure_ascii=False)

    # 2. Gemini para o que o regex não resolveu
    if usar_ia:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        pendentes = [k for k, v in cache.items() if v["status"] in ("nao_lida", "nao_fecha") and not v.get("ia_tentada")]
        if args.limite:
            pendentes = pendentes[:args.limite]
        print(f"enviando {len(pendentes)} faturas ao Gemini", flush=True)
        with ThreadPoolExecutor(max_workers=args.paralelo) as ex:
            futuros = {ex.submit(ler_ia, os.path.join(RAIZ, k), dict(cache[k])): k for k in pendentes}
            for n, fut in enumerate(as_completed(futuros), 1):
                k = futuros[fut]
                try:
                    cache[k] = fut.result()
                except Exception as e:  # noqa: BLE001
                    cache[k]["erro_ia"] = str(e)[:300]
                if n % 20 == 0:
                    json.dump(cache, open(SAIDA, "w"), ensure_ascii=False)
                    print(n, len(pendentes), Counter(v["status"] for v in cache.values()), flush=True)

    json.dump(cache, open(SAIDA, "w"), ensure_ascii=False)
    print(Counter(v["status"] for v in cache.values()))


if __name__ == "__main__":
    main()
