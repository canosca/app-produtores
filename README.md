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

## 3. Segredos do repositório (Settings > Secrets and variables > Actions)

| Nome | Conteúdo |
| --- | --- |
| `TENANT_ID` | ID do locatário (Directory/Tenant ID) do Microsoft Entra |
| `CLIENT_ID` | ID do aplicativo (Application/Client ID) registrado no Entra |
| `CLIENT_SECRET` | Valor do segredo do cliente (vence em no máximo 24 meses) |
| `SENHA_FROTA` | Senha que os motoristas digitam no primeiro acesso |

## 4. Manutenção

4.1. **Atualizar na hora:** aba Actions > "Atualizar e publicar" > Run workflow.
4.2. **Trocar a senha da frota** (ex.: desligamento de motorista): altere o segredo `SENHA_FROTA` e execute o item 4.1. Os celulares continuam com a lista antiga até a nova senha ser digitada.
4.3. **Renovar o segredo do Entra** antes do vencimento: gere um novo segredo no Entra e substitua `CLIENT_SECRET`.
4.4. **Alterar o app:** depois de mudar `index.html`, aumente `VERSAO` em `sw.js`.
4.5. O GitHub desativa rotinas agendadas após 60 dias sem atividade no repositório. A rotina grava `data/versao.json` uma vez por dia para evitar isso.

## 5. Segurança e privacidade (LGPD)

5.1. O código é público; os dados dos produtores só existem criptografados.
5.2. O log da rotina mostra apenas contagens, nunca nomes.
5.3. Quem tiver a senha da frota consegue ler a lista. Por isso a senha deve ser trocada quando alguém deixar a empresa.
5.4. O aplicativo Entra só lê o site Central (Sites.Selected), sem acesso aos demais sites.
