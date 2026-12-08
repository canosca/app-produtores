"""
Programação do dia — App dos Produtores (Transcanossa).

O que faz:
  1. Procura, na biblioteca "Programacao_App" do site Central (SharePoint), o PDF mais recente
     de cada pasta: Abate e Leitao. O PDF é a impressão da área selecionada da programação
     (Microsoft Print to PDF), que carrega o texto das células.
  2. Lê a tabela pelo nome do cabeçalho:
       Abate  -> DATA e PRODUTOR
       Leitão -> Data, Origem e Destino
     Motorista, placa, GTA, lote e tipo não são lidos.
  3. Casa cada nome com os produtores do app (lista Cad_Produtores, mesmas regras do gerar_dados.py).
  4. Mantém só os dias de hoje em diante e grava data/programacao.enc, criptografado com a senha da frota.

Regras de segurança:
  - Arquivo que não é PDF, PDF sem texto ou sem o cabeçalho esperado: é recusado e o destaque daquele tipo
    fica vazio (o app não mostra nada errado).
  - Este script nunca imprime nomes no log (o log do repositório público é visível): só contagens.
  - Se a biblioteca não existir, nada é gravado e o app continua como está.

Uso local para teste (sem SharePoint):
  python scripts/gerar_programacao.py --teste abate.pdf leitao.pdf --cadastro cadastro.json
"""
import argparse
import difflib
import hashlib
import hmac
import io
import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime

import requests

sys.path.insert(0, os.path.dirname(__file__))
from gerar_dados import FUSO, GRAPH, PASTA, SITE_HOST, SITE_PATH, criptografar, filtrar, ler_lista, obrigatoria, token  # noqa: E402

BIBLIOTECA = os.environ.get("BIBLIOTECA", "Programacao_App")
PASTAS = {"abate": "Abate", "leitao": "Leitao"}
TAMANHO_MAX = 10 * 1024 * 1024  # 10 MB
SEMELHANCA_MIN = 0.90

# Origens e destinos que não são produtores (unidades da cooperativa, frigoríficos, compradores).
# Comparação pelo início do nome normalizado (sem acentos, espaços e pontuação).
NAO_PRODUTORES = ("UPL", "UPD", "URL", "UPC", "FRIGO", "SAMOLE", "RODOPORK")


# ---------------------------------------------------------------- texto e datas
def normalizar(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", s)


def limpar(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def ler_data(texto, hoje):
    """Aceita 'seg 07/12', 'ter, 08/12/26' e '08/12/2026'. Sem ano: escolhe o ano mais próximo de hoje."""
    m = re.search(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", str(texto or ""))
    if not m:
        return None
    d, mes, ano = int(m.group(1)), int(m.group(2)), m.group(3)
    try:
        if ano:
            ano = int(ano)
            return date(ano + 2000 if ano < 100 else ano, mes, d)
        opcoes = []
        for a in (hoje.year - 1, hoje.year, hoje.year + 1):
            try:
                opcoes.append(date(a, mes, d))
            except ValueError:
                pass
        return min(opcoes, key=lambda x: abs((x - hoje).days)) if opcoes else None
    except ValueError:
        return None


# ---------------------------------------------------------------- leitura do PDF
def linhas_do_pdf(conteudo, colunas):
    """Devolve as linhas da tabela como dicionários {coluna: texto}, localizando as colunas pelo cabeçalho.
    Aceita tabela em várias páginas (cabeçalho só na primeira)."""
    import pdfplumber

    alvo = {normalizar(c): c for c in colunas}
    linhas, indice, largura, tinha_texto = [], None, None, False
    with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
        for pagina in pdf.pages:
            if (pagina.extract_text() or "").strip():
                tinha_texto = True
            for tabela in pagina.extract_tables():
                for i, linha in enumerate(tabela):
                    cab = [normalizar(c) for c in linha]
                    if all(a in cab for a in alvo):
                        indice = {alvo[a]: cab.index(a) for a in alvo}
                        largura = len(linha)
                        continue
                    if indice and len(linha) == largura:
                        linhas.append({c: limpar(linha[j]) for c, j in indice.items()})
    if not tinha_texto:
        raise ValueError("PDF sem texto (imagem). Imprima a seleção do Excel em Microsoft Print to PDF.")
    if indice is None:
        raise ValueError("cabeçalho esperado não encontrado: " + ", ".join(colunas))
    return linhas


# ---------------------------------------------------------------- casamento com o cadastro
class Casador:
    def __init__(self, produtores):
        self.produtores = produtores
        self.norm = [(normalizar(p["n"]), p) for p in produtores]

    def casar(self, nome, categoria):
        """Devolve {'n': nome lido, 's': situação, 'c': [códigos]}.
        Situações: ok (um produtor), verificar (mais de um candidato), fora (não é produtor), nao (não encontrado)."""
        chave = normalizar(nome)
        r = {"n": nome}
        if not chave:
            return None
        if chave.startswith(NAO_PRODUTORES):
            r["s"] = "fora"
            return r
        campo = "a" if categoria == "abate" else "l"
        grupos = [[x for x in self.norm if x[1][campo]], self.norm]  # primeiro a categoria; depois todos
        for grupo in grupos:
            iguais = [p for n, p in grupo if n == chave]
            if iguais:
                r["s"], r["c"] = ("ok" if len(iguais) == 1 else "verificar"), [p["c"] for p in iguais]
                return r
        for grupo in grupos:
            notas = sorted(((difflib.SequenceMatcher(None, chave, n).ratio(), p) for n, p in grupo),
                           key=lambda x: -x[0])
            if notas and notas[0][0] >= SEMELHANCA_MIN:
                parecidos = [p for nota, p in notas if nota >= SEMELHANCA_MIN]
                r["s"], r["c"] = ("ok" if len(parecidos) == 1 else "verificar"), [p["c"] for p in parecidos]
                return r
        r["s"] = "nao"
        return r


def montar_abate(linhas, casador, hoje):
    dias, data_ant = {}, None
    for ln in linhas:
        d = ler_data(ln["DATA"], hoje) or data_ant
        data_ant = d
        if not d or not ln["PRODUTOR"]:
            continue
        itens = dias.setdefault(d, {})
        chave = normalizar(ln["PRODUTOR"])
        if chave in itens:
            itens[chave]["q"] += 1
        else:
            item = casador.casar(ln["PRODUTOR"], "abate")
            if item:
                item["q"] = 1
                itens[chave] = item
    return [{"d": d.isoformat(), "itens": list(v.values())} for d, v in sorted(dias.items()) if d >= hoje]


def montar_leitao(linhas, casador, hoje, data_envio):
    dias, data_ant = {}, None
    for ln in linhas:
        d = ler_data(ln.get("Data"), hoje) or data_ant or data_envio
        data_ant = d
        if not ln["Origem"] and not ln["Destino"]:
            continue
        pares = dias.setdefault(d, {})
        chave = normalizar(ln["Origem"]) + "|" + normalizar(ln["Destino"])
        if chave in pares:
            pares[chave]["q"] += 1
        else:
            pares[chave] = {"o": casador.casar(ln["Origem"], "leitao") or {"n": "", "s": "nao"},
                            "d": casador.casar(ln["Destino"], "leitao") or {"n": "", "s": "nao"}, "q": 1}
    return [{"d": d.isoformat(), "pares": list(v.values())} for d, v in sorted(dias.items()) if d >= hoje]


def processar(tipo, conteudo, casador, hoje, data_envio):
    if tipo == "abate":
        return montar_abate(linhas_do_pdf(conteudo, ["DATA", "PRODUTOR"]), casador, hoje)
    # Leitão: a coluna Data é recomendada; sem ela, vale a data do envio.
    try:
        linhas = linhas_do_pdf(conteudo, ["Data", "Origem", "Destino"])
    except ValueError:
        linhas = linhas_do_pdf(conteudo, ["Origem", "Destino"])
    return montar_leitao(linhas, casador, hoje, data_envio)


def resumo(tipo, dias):
    """Contagens para o log, sem nomes."""
    cont = {"ok": 0, "verificar": 0, "nao": 0, "fora": 0}
    for dia in dias:
        nomes = dia.get("itens") or [x for p in dia.get("pares", []) for x in (p["o"], p["d"])]
        for n in nomes:
            cont[n["s"]] = cont.get(n["s"], 0) + 1
    return f"{tipo}: {len(dias)} dia(s) | casados {cont['ok']} | verificar {cont['verificar']} | não encontrados {cont['nao']} | não produtores {cont['fora']}"


# ---------------------------------------------------------------- SharePoint
def arquivos_recentes(tk):
    """Devolve {tipo: (bytes, data_envio, nome)} com o arquivo mais recente de cada pasta, ou None se a biblioteca não existe."""
    h = {"Authorization": f"Bearer {tk}"}
    site = requests.get(f"{GRAPH}/sites/{SITE_HOST}:{SITE_PATH}", headers=h, timeout=30)
    site.raise_for_status()
    drives = requests.get(f"{GRAPH}/sites/{site.json()['id']}/drives", headers=h, timeout=30)
    drives.raise_for_status()
    drive = next((d for d in drives.json().get("value", []) if d.get("name") == BIBLIOTECA), None)
    if not drive:
        return None
    saida = {}
    for tipo, pasta in PASTAS.items():
        r = requests.get(f"{GRAPH}/drives/{drive['id']}/root:/{pasta}:/children",
                         params={"$top": 200}, headers=h, timeout=30)
        if r.status_code == 404:
            continue
        r.raise_for_status()
        arquivos = [a for a in r.json().get("value", []) if "file" in a]
        if not arquivos:
            continue
        a = max(arquivos, key=lambda x: x.get("lastModifiedDateTime", ""))
        enviado = datetime.fromisoformat(a["lastModifiedDateTime"].replace("Z", "+00:00")).astimezone(FUSO).date()
        if not a["name"].lower().endswith(".pdf") or a.get("size", 0) > TAMANHO_MAX:
            saida[tipo] = (None, enviado, "formato")
            continue
        conteudo = requests.get(a["@microsoft.graph.downloadUrl"], timeout=60).content
        saida[tipo] = (conteudo, enviado, a.get("lastModifiedDateTime"))
    return saida


# ---------------------------------------------------------------- gravação
def gravar(prog, senha):
    conteudo = json.dumps(prog, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    digital = hmac.new(senha.encode(), conteudo.encode(), hashlib.sha256).hexdigest()[:24]
    caminho_ver = os.path.join(PASTA, "programacao_versao.json")
    anterior = {}
    if os.path.exists(caminho_ver):
        with open(caminho_ver, encoding="utf-8") as fh:
            anterior = json.load(fh)
    if anterior.get("digital") == digital:
        return False
    pacote = criptografar(conteudo, senha)
    os.makedirs(PASTA, exist_ok=True)
    with open(os.path.join(PASTA, "programacao.enc"), "w", encoding="utf-8") as fh:
        json.dump(pacote, fh)
    with open(caminho_ver, "w", encoding="utf-8") as fh:
        json.dump({"digital": digital}, fh)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--teste", nargs=2, metavar=("ABATE_PDF", "LEITAO_PDF"), help="teste local sem SharePoint")
    ap.add_argument("--cadastro", help="JSON com a lista de produtores no formato do app (teste local)")
    ap.add_argument("--hoje", help="data de referência AAAA-MM-DD (teste local)")
    ap.add_argument("--saida", help="grava o JSON aberto neste caminho (teste local)")
    args = ap.parse_args()

    agora = datetime.now(FUSO)
    hoje = date.fromisoformat(args.hoje) if args.hoje else agora.date()

    if args.teste:
        with open(args.cadastro, encoding="utf-8") as fh:
            produtores = json.load(fh)
        arquivos = {}
        for tipo, caminho in zip(("abate", "leitao"), args.teste):
            with open(caminho, "rb") as fh:
                arquivos[tipo] = (fh.read(), hoje, caminho)
    else:
        senha = obrigatoria("SENHA_FROTA")
        tk = token(obrigatoria("TENANT_ID"), obrigatoria("CLIENT_ID"), os.environ.get("CLIENT_SECRET", "").strip())
        arquivos = arquivos_recentes(tk)
        if arquivos is None:
            print(f"Biblioteca {BIBLIOTECA} não encontrada no site. Nada a fazer.")
            return
        produtores, _, _ = filtrar(ler_lista(tk))

    casador = Casador(produtores)
    prog = {"gerado": agora.isoformat(timespec="minutes"), "abate": [], "leitao": [], "erros": {}}
    for tipo in ("abate", "leitao"):
        if tipo not in arquivos:
            print(f"{tipo}: nenhum arquivo na pasta.")
            continue
        conteudo, enviado, _ = arquivos[tipo]
        if conteudo is None:
            prog["erros"][tipo] = "O último arquivo enviado não é PDF ou passa de 10 MB."
            print(f"{tipo}: recusado (formato ou tamanho).")
            continue
        try:
            prog[tipo] = processar(tipo, conteudo, casador, hoje, enviado)
            print(resumo(tipo, prog[tipo]))
        except Exception as e:  # PDF ilegível ou sem cabeçalho: recusa só este tipo
            prog["erros"][tipo] = "O último PDF enviado não pôde ser lido. Confira se é a impressão da seleção, com o cabeçalho."
            print(f"{tipo}: recusado ({type(e).__name__}).")

    if args.teste:
        if args.saida:
            with open(args.saida, "w", encoding="utf-8") as fh:
                json.dump(prog, fh, ensure_ascii=False, indent=1)
        return
    # "gerado" muda a cada execução; fica fora da comparação para não gravar sem necessidade.
    base = {k: v for k, v in prog.items() if k != "gerado"}
    base["gerado"] = prog["gerado"][:10]
    print("Programação gravada." if gravar(base, senha) else "Programação sem mudanças.")


if __name__ == "__main__":
    main()
