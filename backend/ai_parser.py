"""
Módulo de Integração com Google AI Studio (Gemini) para Leitura Estruturada de Faturas de Energia Elétrica.
"""

import os
import json
import re
from typing import Dict, Any, Optional, List
import pdfplumber
from dotenv import load_dotenv

load_dotenv()

# Modelos recomendados no Google AI Studio
DEFAULT_MODEL = "gemini-flash-latest"
FALLBACK_MODEL = "gemini-flash-lite-latest"

SYSTEM_PROMPT = """Você é um Engenheiro Eletricista especialista em tarifação do Grupo A e B da concessionária Light S.A. e regulação da ANEEL (Resolução Normativa nº 1.000/2021).
Sua missão é extrair com precisão cirúrgica e absoluta integridade todos os dados de faturamento da fatura de energia elétrica da UFRJ (Universidade Federal do Rio de Janeiro).

Instruções Críticas para a Concessionária Light:
1. installation_code: O Código da Instalação da Light costuma ter 9 a 10 dígitos (ex: 400103438 ou 0020007122). Não confunda com Código do Cliente ou CNPJ.
2. contract_account: A Conta Contrato normalmente possui 11 dígitos e começa com 700... (ex: 70000007581).
3. reference_month: Mês e ano de competência no formato MMM/AAAA (ex: JAN/2025).
4. due_date: Data de vencimento no formato DD/MM/AAAA (ex: 10/03/2025).
5. total_amount: Valor Total a pagar da fatura no formato decimal brasileiro (ex: "30.329,39").
6. building_name: Nome do prédio, instituto ou instalação da UFRJ. Muitas vezes aparece no rodapé da fatura ou cabeçalho (ex: "Residência Estudantil", "Centro de Tecnologia", "HUCFF").
7. tariff_modality: "Verde" ou "Azul" (Grupo A), ou null se for Grupo B / tarifa convencional.
8. contracted_demand_kw e contracted_demand_peak_kw: demanda contratada fora de ponta (ou única) e de ponta, em kW, formato brasileiro (ex: "98,00"); null se não houver.
9. measured_demand_kw e measured_demand_peak_kw: demanda ativa medida (registrada) fora de ponta (ou única) e de ponta, em kW; null se não houver.
10. items: Extraia TODAS as linhas da tabela "Itens de fatura" cujos valores compõem o total a pagar, sem omitir nenhuma.
   Use EXATAMENTE estas descrições quando o item corresponder a uma delas:
   "Demanda Ativa", "Demanda Ativa Ponta", "Ultrapassagem de Demanda Fora Ponta", "Ultrapassagem de Demanda Ponta",
   "Energia Ativa Fora Ponta", "Energia Ativa Ponta", "Energia Elétrica" (tarifa monômia, sem posto),
   "Energia Reativa Fora Ponta", "Energia Reativa Ponta", "Demanda Reativa Excedente Fora Ponta", "Demanda Reativa Excedente Ponta",
   "Custo de Disponibilidade kWh", "Contribuição Iluminação Pública",
   "Imposto Retido IRPJ (Demanda)", "Imposto Retido PIS (Demanda)", "Imposto Retido COFINS (Demanda)", "Imposto Retido CSLL (Demanda)",
   "Imposto Retido IRPJ (Energia)", "Imposto Retido PIS (Energia)", "Imposto Retido COFINS (Energia)", "Imposto Retido CSLL (Energia)",
   "Débito Var IPCA", "Variação IGPM", "Compensação de Continuidade", "Energia Injetada (compensação)", "Energia Fornecida (compensação)",
   "Multas e Juros".
   Quando a energia ativa vier dividida por bandeira (ex.: uma linha Verde e outra Amarela no mesmo posto), some as linhas em um único item do posto.
   Itens que não se encaixem em nenhuma dessas descrições devem manter o texto original da fatura.
   NÃO inclua: o quadro "Adicional Bandeiras - Já incluído no Valor a Pagar" (o valor já está embutido na energia),
   o "ICMS dispensado / isenção" (informativo), as colunas de PIS/COFINS/ICMS embutidos nem o histórico de consumo.
   Tributos retidos têm valor negativo. A soma dos itens deve ser igual ao total a pagar.

IMPORTANTE: Retorne APENAS um JSON estritamente válido seguindo o formato solicitado, sem explicações adicionais ou markdown fora do bloco json.
"""

JSON_SCHEMA_EXAMPLE = {
    "installation_code": "400103438",
    "contract_account": "70000007581",
    "reference_month": "JAN/2025",
    "due_date": "10/03/2025",
    "total_amount": "30.329,39",
    "building_name": "Residência Estudantil",
    "tariff_modality": "Verde",
    "contracted_demand_kw": "98,00",
    "contracted_demand_peak_kw": None,
    "measured_demand_kw": "84",
    "measured_demand_peak_kw": None,
    "items": [
        {
            "description": "Demanda Ativa",
            "quantity": "98",
            "unit_price": "28,61378799",
            "amount": "2.804,15"
        },
        {
            "description": "Energia Ativa Fora Ponta",
            "quantity": "39.204",
            "unit_price": "0,52088319",
            "amount": "20.420,70"
        }
    ]
}

def get_api_key(override_key: Optional[str] = None) -> Optional[str]:
    """Obtém a chave da API do Google AI Studio."""
    return (
        override_key 
        or os.getenv("GEMINI_API_KEY") 
        or os.getenv("GOOGLE_API_KEY")
    )

def extract_text_from_pdf(pdf_path: str) -> str:
    """Extrai o texto completo de todas as páginas do PDF via pdfplumber."""
    full_text = ""
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages):
            text = page.extract_text() or ""
            full_text += f"--- PÁGINA {i+1} ---\n{text}\n\n"
    return full_text.strip()

def parse_pdf_ai(pdf_path: str, api_key: Optional[str] = None, model_name: Optional[str] = None) -> Dict[str, Any]:
    """
    Lê a fatura pelo Gemini, tentando de novo quando o serviço está sobrecarregado
    (503/429) e, se o modelo principal continuar indisponível, usando o modelo reserva.
    """
    import time
    modelos = [model_name or DEFAULT_MODEL]
    if FALLBACK_MODEL not in modelos:
        modelos.append(FALLBACK_MODEL)
    res: Dict[str, Any] = {}
    for modelo in modelos:
        for tentativa in range(4):
            res = _parse_pdf_ai_once(pdf_path, api_key, modelo)
            erro = str(res.get("error") or "")
            if res.get("success") or not any(c in erro for c in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "high demand")):
                return res
            time.sleep(5 * 2 ** tentativa)
    return res


def _parse_pdf_ai_once(pdf_path: str, api_key: Optional[str] = None, model_name: Optional[str] = None) -> Dict[str, Any]:
    """
    Realiza a extração estruturada do PDF utilizando a API Gemini do Google AI Studio.
    """
    key = get_api_key(api_key)
    if not key:
        return {
            "success": False,
            "error": "Chave da API do Google AI Studio não configurada. Defina GEMINI_API_KEY ou informe sua chave.",
            "data": None
        }

    # O PDF vai inteiro para o modelo, que lê tanto o texto quanto faturas digitalizadas
    # (só imagem, sem camada de texto).
    with open(pdf_path, "rb") as fh:
        pdf_bytes = fh.read()

    user_prompt = f"""Extraia todos os dados da fatura de energia elétrica da Light / UFRJ anexada.

Retorne um objeto JSON estrito com os campos:
- installation_code (string ou null)
- contract_account (string ou null)
- reference_month (string ex: 'JAN/2025' ou null)
- due_date (string ex: '10/03/2025' ou null)
- total_amount (string ex: '30.329,39' ou null)
- building_name (string ou null)
- tariff_modality (string 'Verde', 'Azul' ou null)
- contracted_demand_kw, contracted_demand_peak_kw, measured_demand_kw, measured_demand_peak_kw (string ou null)
- items (lista de objetos com 'description', 'quantity', 'unit_price', 'amount')

Exemplo de formato: {json.dumps(JSON_SCHEMA_EXAMPLE, ensure_ascii=False)}
"""

    model_to_use = model_name or DEFAULT_MODEL

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=key)

        response = client.models.generate_content(
            model=model_to_use,
            contents=[SYSTEM_PROMPT, types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"), user_prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            )
        )
        
        response_text = response.text.strip()
        # Limpar eventuais blocos markdown ```json ... ``` se existirem
        if response_text.startswith("```"):
            response_text = re.sub(r"^```[a-zA-Z]*\n?", "", response_text)
            response_text = re.sub(r"\n?```$", "", response_text)
            response_text = response_text.strip()

        parsed_json = json.loads(response_text)
        
        # Validação básica e normalização da estrutura
        result_data = {
            "installation_code": parsed_json.get("installation_code"),
            "contract_account": parsed_json.get("contract_account"),
            "reference_month": parsed_json.get("reference_month"),
            "due_date": parsed_json.get("due_date"),
            "total_amount": parsed_json.get("total_amount"),
            "building_name": parsed_json.get("building_name"),
            "tariff_modality": parsed_json.get("tariff_modality"),
            "contracted_demand_kw": parsed_json.get("contracted_demand_kw"),
            "contracted_demand_peak_kw": parsed_json.get("contracted_demand_peak_kw"),
            "measured_demand_kw": parsed_json.get("measured_demand_kw"),
            "measured_demand_peak_kw": parsed_json.get("measured_demand_peak_kw"),
            "items": []
        }
        
        for item in parsed_json.get("items", []):
            desc = str(item.get("description", "")).strip()
            amount = item.get("amount")
            if desc and amount is not None:
                result_data["items"].append({
                    "description": desc,
                    "quantity": str(item.get("quantity")) if item.get("quantity") is not None else None,
                    "unit_price": str(item.get("unit_price")) if item.get("unit_price") is not None else None,
                    "amount": str(amount).strip()
                })

        return {
            "success": True,
            "model": model_to_use,
            "data": result_data
        }

    except Exception as e:
        # Tenta fallback para requests direto via REST API caso ocorra erro no SDK
        return _fallback_rest_api(key, user_prompt, model_to_use, str(e), pdf_bytes)

def _fallback_rest_api(api_key: str, prompt: str, model: str, original_error: str, pdf_bytes: Optional[bytes] = None) -> Dict[str, Any]:
    """Fallback direto via chamada REST HTTP caso o SDK encontre alguma incompatibilidade."""
    import requests
    
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": SYSTEM_PROMPT},
                    *([{"inline_data": {"mime_type": "application/pdf", "data": __import__("base64").b64encode(pdf_bytes).decode()}}] if pdf_bytes else []),
                    {"text": prompt}
                ]
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1
        }
    }
    
    try:
        resp = requests.post(url, json=payload, timeout=90)
        if resp.status_code != 200:
            return {
                "success": False,
                "error": f"Erro na API Google AI Studio ({resp.status_code}): {resp.text}",
                "original_sdk_error": original_error,
                "data": None
            }
            
        data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            return {"success": False, "error": "Nenhuma resposta gerada pelo modelo Gemini.", "data": None}
            
        text_out = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
        if text_out.startswith("```"):
            text_out = re.sub(r"^```[a-zA-Z]*\n?", "", text_out)
            text_out = re.sub(r"\n?```$", "", text_out)
            text_out = text_out.strip()
            
        parsed_json = json.loads(text_out)
        return {
            "success": True,
            "model": f"{model} (REST)",
            "data": parsed_json
        }
    except Exception as ex:
        return {
            "success": False,
            "error": f"Falha na comunicação com Google AI Studio: {str(ex)} (Original: {original_error})",
            "data": None
        }
