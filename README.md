# App dos Produtores — Transcanossa

Aplicativo de consulta (somente leitura) para os motoristas localizarem os produtores de abate e de leitão e abrirem a rota no Google Maps. Funciona sem internet depois do primeiro acesso.

## 1. Como funciona

1.1. A fonte única é a lista **Cad_Produtores** do SharePoint (site Central).
1.2. A cada 2 horas, a rotina `.github/workflows/atualizar.yml` executa `scripts/gerar_dados.py`, que:
  1.2.1. lê a lista via Microsoft Graph (aplicativo Entra com permissão **Sites.Selected**, somente leitura do site Central);
  1.2.2. mantém apenas produtores com **Ativo = Sim** e com **Latitude/Longitude** preenchidas;
  1.2.3. criptografa a lista com a **senha da frota** (PBKDF2-SHA256 com 100.000 iterações + AES-256-GCM);
  1.2.4. grava `data/produtores.enc` e `data/versao.json` e publica o site no GitHub Pages.
1.3. O celular baixa o arquivo criptografado, decifra com a senha digitada no primeiro acesso e guarda a última lista para uso offline.

## 2. Regras da lista Cad_Produtores

| Coluna | Uso |
| --- | --- |
| Produtor (Título) | Nome exibido no app |
| Código | Identificador único (PRD-0000) |
| Município | Exibido abaixo do nome quando preenchido |
| Latitude / Longitude | Obrigatórias. Sem elas, o produtor não aparece no app |
| Abate / Leitão | Categorias (pode marcar as duas) |
| Ativo | Desmarcado = fora do app |
| Observação | Uso interno, não vai para o app |

## 3. Acesso ao SharePoint e segredo do repositório

3.1. A rotina entra no Microsoft Entra **sem senha guardada**: o aplicativo "App Produtores - Leitura" confia no GitHub para este repositório e ambiente `github-pages` (credencial federada). Não há segredo que vença.
3.2. Único segredo do repositório (Settings > Secrets and variables > Actions): `SENHA_FROTA`, a senha que os motoristas digitam no primeiro acesso.

## 4. Manutenção

4.1. **Atualizar na hora:** aba Actions > "Atualizar e publicar" > Run workflow.
4.2. **Trocar a senha da frota** (ex.: desligamento de motorista): altere o segredo `SENHA_FROTA` e execute o item 4.1. Os celulares continuam com a lista antiga até a nova senha ser digitada.
4.3. **Renomear o repositório ou a conta do GitHub** quebra a credencial federada: ajuste-a no Entra (Registros de aplicativo > App Produtores - Leitura > Certificados e segredos > Credenciais federadas).
4.4. **Alterar o app:** depois de mudar `index.html`, aumente `VERSAO` em `sw.js`.
4.5. O GitHub desativa rotinas agendadas após 60 dias sem atividade no repositório. A rotina grava `data/versao.json` uma vez por dia para evitar isso.

## 5. Segurança e privacidade (LGPD)

5.1. O código é público; os dados dos produtores só existem criptografados.
5.2. O log da rotina mostra apenas contagens, nunca nomes.
5.3. Quem tiver a senha da frota consegue ler a lista. Por isso a senha deve ser trocada quando alguém deixar a empresa.
5.4. O aplicativo Entra só lê o site Central (Sites.Selected), sem acesso aos demais sites.

## 6. Programação do dia (destaque no app)

6.1. **Envio:** o administrativo seleciona no Excel a área do dia (com o cabeçalho e a coluna de data), imprime a seleção em *Microsoft Print to PDF* e salva o PDF na biblioteca **Programacao_App** do site Central:
  6.1.1. pasta **Abate**: colunas lidas `DATA` e `PRODUTOR`;
  6.1.2. pasta **Leitao**: colunas lidas `Data`, `Origem` e `Destino` (sem `Data`, vale a data do envio).
6.2. **Aviso:** um fluxo do Power Automate ("Quando um arquivo é criado") envia o evento `programacao-enviada` ao GitHub e a rotina roda na hora. A rotina de 2 em 2 horas também confere a pasta.
6.3. **Leitura:** `scripts/gerar_programacao.py` usa o PDF mais recente de cada pasta, casa os nomes com a lista do app (nome igual, depois semelhança acima de 90%, sempre priorizando a categoria) e grava `data/programacao.enc`, criptografado com a senha da frota. Motorista, placa, GTA, lote e tipo não são lidos.
6.4. **No app:** bloco "Programação" no topo (abas Abate e Leitão) e marca "Programado hoje" na lista. Cada dia some sozinho depois das 23h59, pelo relógio do celular, mesmo sem internet.
6.5. **Recusas:** arquivo que não é PDF, PDF sem texto (foto) ou sem o cabeçalho esperado é recusado; o app mostra um aviso na aba correspondente.
6.6. **Situações dos nomes:** casado (botão de rota), "mais de um cadastro" (mostra todos os candidatos), "não encontrado no cadastro" (só texto) e não produtores (UPL, UPD, URL, frigoríficos, RODOPORK), exibidos só como texto.
6.7. **Correção manual:** lista **Programacao_Manual** do site Central (colunas Data, Tipo = Abate/Leitão, Produtor = consulta ao Cad_Produtores, Ação = Destacar/Retirar). Destacar inclui o produtor no dia ("★ Incluído pelo escritório"); Retirar tira o destaque dele naquele dia, mesmo que esteja no PDF. Um fluxo do Power Automate na lista envia o mesmo evento `programacao-enviada`.
6.8. **Teste local:** `python scripts/gerar_programacao.py --teste abate.pdf leitao.pdf --cadastro cadastro.json --hoje 2026-12-08 --saida saida.json [--manual manual.json]`.
