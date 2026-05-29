from turtle import delay

import requests
import json
import gspread
from google.oauth2.service_account import Credentials
from unidecode import unidecode
from datetime import datetime, date
import calendar
import time
import os

# ================= CONFIG =================

ARQUIVO_CREDENCIAIS = "credenciais.json"
PLANILHA_ID         = "1XXayakPXoGQsglzDdIXpiiJmrF24tfgu9wXmituZO_o"
GH_PAT = os.getenv("GH_PAT")
OWNER  = "ic-ouroverde-bioextrato"
REPO   = "Bioextratus"
BASE_URL = "https://api.bling.com.br/Api/v3"

ANO     = 2026
MES     = 5
ABA_MES = "MAIO 2026"

IDS_PARA_IGNORAR = [99, 1009048, 1041381, 3353408, 6968798]

PALAVRAS_IGNORAR = [
    "TRANSFERENCIA", "SALDO", "APORTE", "EMPRESTIMO",
    "INVESTIMENTO", "DESPESA", "COMPRA", "DEVOLUCAO", "TROCO"
]

EMPRESAS = [
    {
        "nome": "NOTA MIL",
        "token_file": "token_notamil.json",
        "client_id": "2d22901bfae21ea4aeaf5a17a0a9475e4a6773cd",
        "client_secret": "06b1aa9d3af067a7bb9dc6dfa2cf547ce34ef01e38cd316b53351ad89cb9"
    },
    {
        "nome": "OURO VERDE",
        "token_file": "token_ouroverde.json",
        "client_id": "82df77255653085018cb9d8cdf6f378f85648e5e",
        "client_secret": "67221e2619d05ee8247c23262ad34b59da7a4f4a7e052629775c63063d0e"
    }
]

CIDADE_PADRAO = "ARACAJU"

# Situações PERMITIDAS por número:
# 2 = Recebido (Pago)
# 3 = Recebido parcialmente (Parcial)
# 1 = Em aberto → NÃO entra
SITUACOES_PERMITIDAS = {1, 2, 3}

# Datas derivadas de ANO e MES
DATA_INICIO = date(ANO, MES, 1).strftime("%Y-%m-%d")
DATA_FIM    = min(
    date(ANO, MES, calendar.monthrange(ANO, MES)[1]),
    date.today()
).strftime("%Y-%m-%d")

cache_clientes = {}

# ================= AUTH =================

def conectar():
    creds = Credentials.from_service_account_file(
        ARQUIVO_CREDENCIAIS,
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive"
        ]
    )
    return gspread.authorize(creds)

# ================= TOKEN =================

def renovar_token(emp):
    with open(emp["token_file"]) as f:
        tokens = json.load(f)

    r = requests.post(
        f"{BASE_URL}/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=(emp["client_id"], emp["client_secret"])
    )

    if r.status_code != 200:
        print(f"  ⚠️  Falha ao renovar token de {emp['nome']} (HTTP {r.status_code}), usando token atual.")
        return tokens["access_token"]
    if r.status_code == 200:
        novo = r.json()
        with open(emp["token_file"], "w") as f:
            json.dump(novo, f)
        print(f"✅ Token de {emp['nome']} renovado com sucesso.")
        return novo["access_token"]
    else:
        print(f"⚠️ Falha ao renovar token de {emp['nome']} (HTTP {r.status_code}): {r.text}")
        return tokens["access_token"]

# ================= AUX =================

def normalizar(txt):
    return unidecode(str(txt)).upper().strip() if txt else ""

def normalizar_cidade(c):
    if not c:
        return None
    c = normalizar(c)
    if "CEDRO" in c:
        return "CEDRO DE SAO JOAO"
    return c

# ================= CLIENTE =================

def buscar_cidade(id_contato, headers):
    if not id_contato:
        return None

    if id_contato in cache_clientes:
        return cache_clientes[id_contato]

    try:
        r = requests.get(
            f"{BASE_URL}/contatos/{id_contato}",
            headers=headers,
            timeout=10
        )

        if r.status_code == 404:
            cache_clientes[id_contato] = None
            return None

        if r.status_code == 429:
            print(f"  ⏳ Rate limit ao buscar contato {id_contato}, aguardando 2s...")
            time.sleep(2)
            return buscar_cidade(id_contato, headers)

        if r.status_code != 200:
            print(f"  ⚠️  Contato {id_contato} retornou HTTP {r.status_code}")
            cache_clientes[id_contato] = None
            return None

        d = r.json().get("data", {})
        cidade = (
            d.get("endereco", {}).get("geral", {}).get("municipio")
            or d.get("municipio")
        )
        cidade = normalizar_cidade(cidade) if cidade else None

        cache_clientes[id_contato] = cidade
        return cidade

    except requests.exceptions.Timeout:
        print(f"  ⚠️  Timeout ao buscar contato {id_contato}")
        cache_clientes[id_contato] = None
        return None
    except Exception as e:
        print(f"  ⚠️  Erro ao buscar contato {id_contato}: {e}")
        cache_clientes[id_contato] = None
        return None

# ================= PROCESSAR EMPRESA =================

def processar_empresa(emp,retries=3):
    print(f"\n📥 {emp['nome']}")

    token   = renovar_token(emp)
    headers = {"Authorization": f"Bearer {token}"}

    resultado       = {}
    pagina          = 1
    total_lidos     = 0
    total_aceitos   = 0

    desc_situacao   = 0
    desc_data       = 0
    desc_forma      = 0
    desc_categoria  = 0
    desc_cidade     = 0

    while True:
        for tentativa in range(retries):
            try:
                
                r = requests.get(
                f"{BASE_URL}/contas/receber",
                headers=headers,
                params=[
                    ("pagina", pagina),
                    ("limite", 50),
                    ("situacoes[]", 1),   # aguardando pagamento
                    ("situacoes[]", 2),   # recebido (pago)
                    ("situacoes[]", 3),   # recebido parcialmente
                ]
                )

                if r.status_code == 429:
                    print(f"  ⏳ Rate limit na página {pagina}, aguardando 3s...")
                    time.sleep(3)
                    continue

                if r.status_code != 200:
                    print(f"  ⚠️  Página {pagina} retornou HTTP {r.status_code}: {r.text[:200]}")
                    break
            except requests.exceptions.Timeout:
                print(f"  ⚠️ Timeout de conexão na página {pagina}, tentativa {tentativa+1}/{retries}")
                time.sleep(delay)

        dados = r.json().get("data", [])
        if not dados:
            print(f"  ℹ️  Sem mais dados na página {pagina}, encerrando.")
            break

        print(f"  Página {pagina} — {len(dados)} registros recebidos")
        total_lidos += len(dados)

        for c in dados:
            # ── Filtro 1: situação (garantia extra, já filtrado na query)
            if c.get("situacao") not in SITUACOES_PERMITIDAS:
                desc_situacao += 1
                continue

            # ── Filtro 2: data de emissão dentro do período
            data = c.get("dataEmissao") or c.get("data") or ""
            if not data:
                desc_data += 1
                continue
            data_curta = data[:10]
            if not (DATA_INICIO <= data_curta <= DATA_FIM):
                desc_data += 1
                continue

            # ── Filtro 3: forma de pagamento ignorada por ID
            forma = c.get("formaPagamento", {}) or {}
            if forma.get("id") in IDS_PARA_IGNORAR:
                desc_forma += 1
                continue

            # ── Filtro 4: categoria com palavra ignorada
            cat_nome = str(c.get("categoria", {}).get("nome", "") or "")
            cat_norm = normalizar(cat_nome)
            if any(p in cat_norm for p in PALAVRAS_IGNORAR):
                desc_categoria += 1
                continue

            # ── Cidade
            contato = c.get("contato", {}) or {}
            cidade  = buscar_cidade(contato.get("id"), headers)

            if not cidade:
                cidade = normalizar_cidade(contato.get("municipio") or contato.get("cidade"))

            if not cidade:
                cidade = CIDADE_PADRAO

            # ── Filtro 5: cidades excluídas
            if "FEIRA" in cidade and "SANTANA" in cidade:
                desc_cidade += 1
                continue

            valor = float(c.get("valor") or 0)
            resultado[cidade] = resultado.get(cidade, 0) + valor
            total_aceitos += 1

        pagina += 1

    print(f"\n  📊 Resumo {emp['nome']}:")
    print(f"     Lidos:            {total_lidos}")
    print(f"     Aceitos:          {total_aceitos}")
    print(f"     Desc. por sit.:   {desc_situacao}")
    print(f"     Desc. por data:   {desc_data}")
    print(f"     Desc. por forma:  {desc_forma}")
    print(f"     Desc. por cat:    {desc_categoria}")
    print(f"     Desc. por cidade: {desc_cidade}")
    print(f"     Cidades únicas:   {len(resultado)}")
    print(f"     Total R$:         {sum(resultado.values()):,.2f}")

    return resultado

# ================= ATUALIZAR ABA MÊS =================

def atualizar_aba(dados):
    client = conectar()
    aba    = client.open_by_key(PLANILHA_ID).worksheet(ABA_MES)

    coluna_c = aba.col_values(3)
    batch    = []
    sem_match = []

    for i, cidade_raw in enumerate(coluna_c):
        cidade = normalizar_cidade(cidade_raw)
        if not cidade or "TOTAL" in cidade:
            continue

        valor = dados.get(cidade, 0)
        batch.append(gspread.Cell(i + 1, 8, valor))

        if valor == 0 and cidade_raw.strip():
            sem_match.append(cidade)

    if batch:
        aba.update_cells(batch)

    agora = datetime.now().strftime("%d/%m %H:%M")
    aba.update([[f"Atualizado: {agora}"]], "H8")

    print(f"\n  ✅ {len(batch)} células escritas na aba '{ABA_MES}'")

    if sem_match:
        print(f"  ⚠️  {len(sem_match)} cidades ficaram com R$ 0:")
        for c in sem_match:
            print(f"       → '{c}'")

    cidades_planilha = {normalizar_cidade(c) for c in coluna_c if c.strip()}
    cidades_dados    = set(dados.keys())
    fora_planilha    = cidades_dados - cidades_planilha
    if fora_planilha:
        print(f"\n  ℹ️  {len(fora_planilha)} cidades nos dados NÃO estão na planilha:")
        for c in sorted(fora_planilha):
            print(f"       → '{c}': R$ {dados[c]:,.2f}")

# ================= MAIN =================

if __name__ == "__main__":

    cache_clientes.clear()
    total = {}

    for emp in EMPRESAS:
        dados = processar_empresa(emp)
        for cidade, valor in dados.items():
            total[cidade] = total.get(cidade, 0) + valor

    print(f"\n📤 Atualizando aba '{ABA_MES}'...")
    atualizar_aba(total)

    print("\n✅ FINALIZADO")
    print(f"   → Cidades processadas: {len(total)}")
    print(f"   → Total geral:         R$ {sum(total.values()):,.2f}")
