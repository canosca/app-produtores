"""
Rotina de atualização do App dos Produtores — Transcanossa.

O que faz:
  1. Obtém um token do Microsoft Entra (aplicativo com permissão Sites.Selected, só leitura do site Central).
     Sem senha guardada: o GitHub prova a identidade da rotina ao Entra (credencial federada / OIDC).
  2. Lê a lista Produtores (antiga Cad_Produtores) do SharePoint via Microsoft Graph, localizada pelo ID
     da lista: o nome exibido pode ser trocado sem parar a rotina.
  3. Mantém só os produtores com Ativo = Sim e com latitude/longitude válidas.
  4. Criptografa a lista com a senha da frota (PBKDF2-SHA256 + AES-256-GCM).
  5. Grava data/produtores.enc e data/versao.json, somente se algo mudou.

Variáveis de ambiente:
  TENANT_ID, CLIENT_ID  (identificadores públicos, definidos no workflow)
  SENHA_FROTA           (segredo do repositório)
  CLIENT_SECRET         (opcional; só se a credencial federada for substituída por segredo)
Variáveis opcionais: SITE_HOST, SITE_PATH, LISTA

Privacidade: este script nunca imprime nomes de produtores no log (o log do repositório público é visível).
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import unicodedata
from datetime import datetime, timezone, timedelta

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

GRAPH = "https://graph.microsoft.com/v1.0"
SITE_HOST = os.environ.get("SITE_HOST", "transcanossa.sharepoint.com")
SITE_PATH = os.environ.get("SITE_PATH", "/sites/Central")
# ID da lista Produtores (antiga Cad_Produtores). O ID nunca muda, mesmo se a lista for renomeada.
LISTA = os.environ.get("LISTA", "36ed7351-1064-4332-aa93-d7685520806b")
ITERACOES = 100000  # equilíbrio entre proteção e velocidade em celulares simples
PASTA = os.path.join(os.path.dirname(__file__), "..", "data")
FUSO = timezone(timedelta(hours=-3))  # America/Sao_Paulo (sem horário de verão)


def obrigatoria(nome):
    valor = os.environ.get(nome, "").strip()
    if not valor:
        sys.exit(f"ERRO: segredo {nome} não configurado no GitHub.")
    return valor


def token_github():
    """Pede ao GitHub um token de identidade da rotina (OIDC), aceito pelo Entra pela credencial federada."""
    url, bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        sys.exit("ERRO: token de identidade do GitHub indisponível (permissão id-token: write no workflow).")
    r = requests.get(url, params={"audience": "api://AzureADTokenExchange"},
                     headers={"Authorization": f"Bearer {bearer}"}, timeout=30)
    r.raise_for_status()
    return r.json()["value"]


def token(tenant, client_id, secret=None):
    dados = {"client_id": client_id, "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"}
    if secret:
        dados["client_secret"] = secret
    else:
        dados["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        dados["client_assertion"] = token_github()
    r = requests.post(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data=dados, timeout=30)
    if r.status_code != 200:
        codigo = r.json().get("error_codes", []) if r.headers.get("content-type", "").startswith("application/json") else []
        sys.exit(f"ERRO ao obter token do Entra ({r.status_code}, códigos {codigo}). Verifique a credencial federada do aplicativo.")
    return r.json()["access_token"]


def ler_lista(tk):
    h = {"Authorization": f"Bearer {tk}"}
    site = requests.get(f"{GRAPH}/sites/{SITE_HOST}:{SITE_PATH}", headers=h, timeout=30)
    if site.status_code != 200:
        sys.exit(f"ERRO ao acessar o site ({site.status_code}). A permissão Sites.Selected foi concedida ao site?")
    site_id = site.json()["id"]
    campos = "Title,Codigo,Municipio,Latitude,Longitude,Abate,Leitao,Operacao,TiposSuino,Ativo"
    url = f"{GRAPH}/sites/{site_id}/lists/{LISTA}/items?$expand=fields($select={campos})&$top=999"
    itens = []
    while url:
        r = requests.get(url, headers=h, timeout=60)
        if r.status_code != 200:
            sys.exit(f"ERRO ao ler a lista {LISTA} ({r.status_code}).")
        j = r.json()
        itens += [i.get("fields", {}) for i in j.get("value", [])]
        url = j.get("@odata.nextLink")
    return itens


def coord(v, minimo, maximo):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x == 0 or not (minimo <= x <= maximo):
        return None
    return round(x, 6)


def lista_escolhas(v):
    """Coluna de escolha múltipla: o Graph devolve uma lista de textos (ou nada, se vazia)."""
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str) and v.strip():
        return [x.strip() for x in v.split(";") if x.strip()]
    return []


def operacoes(f):
    """Abate/Leitão pela coluna Operação (escolha múltipla). Enquanto ela estiver vazia, usa as colunas Sim/Não antigas."""
    ops = [normalizar(x) for x in lista_escolhas(f.get("Operacao"))]
    if ops:
        return "ABATE" in ops, "LEITAO" in ops
    return bool(f.get("Abate")), bool(f.get("Leitao"))


def normalizar(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.upper()) if unicodedata.category(c) != "Mn")


def filtrar(itens):
    saida, sem_coord, inativos = [], 0, 0
    for f in itens:
        if f.get("Ativo") is False:
            inativos += 1
            continue
        lat, lng = coord(f.get("Latitude"), -90, 90), coord(f.get("Longitude"), -180, 180)
        if lat is None or lng is None:
            sem_coord += 1
            continue
        nome = (f.get("Title") or "").strip()
        if not nome:
            continue
        abate, leitao = operacoes(f)
        p = {
            "c": f.get("Codigo") or "",
            "n": nome,
            "m": (f.get("Municipio") or "").strip(),
            "la": lat,
            "lo": lng,
            "a": abate,
            "l": leitao,
        }
        tipos = lista_escolhas(f.get("TiposSuino"))
        if tipos:
            p["t"] = tipos
        saida.append(p)
    saida.sort(key=lambda p: p["n"])
    return saida, sem_coord, inativos


def criptografar(texto, senha):
    sal, iv = os.urandom(16), os.urandom(12)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=sal, iterations=ITERACOES)
    chave = kdf.derive(senha.encode("utf-8"))
    ct = AESGCM(chave).encrypt(iv, texto.encode("utf-8"), None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "it": ITERACOES, "sal": b64(sal), "iv": b64(iv), "ct": b64(ct)}


def main():
    tenant, cid = obrigatoria("TENANT_ID"), obrigatoria("CLIENT_ID")
    secret, senha = os.environ.get("CLIENT_SECRET", "").strip(), obrigatoria("SENHA_FROTA")
    agora = datetime.now(FUSO)

    itens = ler_lista(token(tenant, cid, secret))
    produtores, sem_coord, inativos = filtrar(itens)
    if not produtores:
        sys.exit("ERRO: nenhum produtor válido. Publicação cancelada para não apagar a lista dos motoristas.")

    conteudo = json.dumps(produtores, ensure_ascii=False, separators=(",", ":"))
    # Impressão digital do conteúdo + senha: muda se a lista ou a senha mudar, sem revelar o conteúdo.
    digital = hmac.new(senha.encode(), conteudo.encode(), hashlib.sha256).hexdigest()[:24]

    os.makedirs(PASTA, exist_ok=True)
    caminho_versao = os.path.join(PASTA, "versao.json")
    anterior = {}
    if os.path.exists(caminho_versao):
        with open(caminho_versao, encoding="utf-8") as fh:
            anterior = json.load(fh)

    mudou = anterior.get("digital") != digital
    versao = {
        "digital": digital,
        "atualizado": anterior.get("atualizado") if not mudou else agora.isoformat(timespec="minutes"),
        "verificado": agora.date().isoformat(),
        "total": len(produtores),
    }

    if mudou:
        pacote = criptografar(conteudo, senha)
        pacote["atualizado"] = versao["atualizado"]
        with open(os.path.join(PASTA, "produtores.enc"), "w", encoding="utf-8") as fh:
            json.dump(pacote, fh)
    # versao.json só é regravado se a lista mudou ou mudou o dia (mantém o repositório ativo, no máximo 1 registro por dia).
    if mudou or anterior.get("verificado") != versao["verificado"]:
        with open(caminho_versao, "w", encoding="utf-8") as fh:
            json.dump(versao, fh, ensure_ascii=False, indent=1)

    print(f"Itens lidos: {len(itens)} | No app: {len(produtores)} | Sem coordenada: {sem_coord} | Inativos: {inativos} | Mudou: {'sim' if mudou else 'não'}")


if __name__ == "__main__":
    main()
