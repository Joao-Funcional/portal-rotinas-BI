# APIs internas do Onvio e do Gestta (descoberta em 01/12/2026)

Todas as chamadas abaixo funcionam por HTTP puro. O navegador só é usado para obter a sessão, como já acontece em `conectores/onvio_auth.py`.

## Autenticação
| Sistema | Header | Origem |
|---|---|---|
| Onvio / Portal do Cliente | `Authorization: UDSLongToken <uds>` + cookies do Onvio | `ler_cache()["uds"]` e `["cookies"]`, renovados por `obter_jwt_onvio()` |
| Gestta | `Authorization: JWT <token>` | `obter_token_gestta()` |

Headers usados no Portal do Cliente:
- `Accept: application/json, text/plain, */*`
- `Referer: https://onvio.com.br/br-portal-do-cliente/`

## Satisfação Onvio: PDFs "Solicitação de Serviço por Avaliação"
`GET ...?filter=<json>&timezone=-3`. A resposta é o `application/pdf` direto.

- **Geral:** `https://onvio.com.br/api/service-requesting/v1/tickets/generic/service-requests-group-by/evaluation`
- **Demais 7:** `https://onvio.com.br/api/br-payroll-sr/v1/reports/service-requests-group-by/evaluation`

Filtro (sem `requestWay`, que corresponde a "Meio de solicitação: Todos"):
```json
{"groups":[{"useOr":false,"items":[
  {"by":"requestType","op":"EQ","value":"<TIPO>"},
  {"by":"created","op":"GE","value":"2026-11-01T00:00:00"},
  {"by":"created","op":"LE","value":"2026-11-30T23:59:59"}]}]}
```
O item `requestType` não existe no Geral.

| Relatório | `requestType` |
|---|---|
| Geral | — (endpoint próprio) |
| Aviso Prévio de Férias | `PRIOR_NOTICE_OF_VACATION` |
| Cálculo de Férias | `VACATION_CALCULATION` |
| Aviso Prévio de Rescisão | `PRIOR_NOTICE_OF_TERMINATION` |
| Cálculo de Rescisão | `TERMINATION_CALCULATION` |
| Afastamento de Empregado | `EMPLOYEE_LEAVE` |
| Cadastro de Funcionários na Folha | `PAYROLL_REGISTRATION` |
| Lançamentos de Rubricas na Folha | `PAYROLL_ENTRIES` |

**Período sem avaliações:** a API responde HTTP 400 com o corpo abaixo, e não há PDF.
```json
{"error":{"errors":[{"reason":"EmptyReport","message":"No found data"}]}}
```
Exemplo: Afastamento de Empregado em 11/2026.

O texto do PDF traz `Tipo de solicitação: <nome>` e `Período: dd/mm/aaaa até dd/mm/aaaa`, o que permite validar se o arquivo vai para a pasta certa.

## Volumetria Tarefas TP
Mesma chamada do `gestta.py`, com um campo a mais:
```
POST https://api.gestta.com.br/core/customer/task/report
{"type":"CUSTOMER_TASK","filter":"CURRENT_MONTH",
 "dates":{"startDate":"2026-11-01T00:00:00-03:00","endDate":"2026-11-30T23:59:59-03:00"},
 "based_on_competence":true}
```
Resultado em 11/2026: 5.996 linhas (`X-Total-Records` igual), com vencimento concentrado no mês seguinte.

## Chamados Onvio: listas
Parâmetros comuns, todos obrigatórios:
- `itemsPerPage=100`
- `pageIndex=N`
- `startIndex=(N-1)*100`: sem ele a API devolve sempre a página 1.
- `orderBy=lastUpdated desc` ou `identifier desc`
- `assignedtome=false`: não vale para `payroll-entries`.
- `expand=...`

A resposta é `{items, totalItems, totalPages, pageIndex, ...}`.

Base `https://onvio.com.br/api/`:

| Arquivo destino | Endpoint | expand |
|---|---|---|
| solicitações gerais | `service-requesting/v1/tickets/generic` | `clientExpanded,staffResponsibleExpanded,requesterExpanded` |
| empregados (aba EMPREGADOS) | `br-payroll-sr/v1/employees-registrations` | `clientExpanded,staffResponsibleExpanded` |
| (aba CONTRIBUINTES) | `br-payroll-sr/v1/taxpayers-registrations` | idem |
| (aba ESTAGIÁRIOS) | `br-payroll-sr/v1/interns-registrations` | idem |
| aviso prévio de férias | `br-payroll-sr/v1/prior-notice-vacations` | `clientEmployeeExpanded,clientExpanded,staffResponsibleExpanded` |
| cálculo férias | `br-payroll-sr/v1/vacation-calculations` | idem |
| aviso prévio de rescisão | `br-payroll-sr/v1/prior-notice-terminations` | idem |
| cálculo rescisão | `br-payroll-sr/v1/termination-calculations` | idem |
| afastamento de empregado | `br-payroll-sr/v1/employee-leave` | idem |
| lançamento de rubricas | `br-payroll-sr/v1/payroll-entries` | `clientExpanded,staffResponsibleExpanded` |

Departamentos (coluna "Departamento" do Geral): `GET br-default-department/v1/department?itemsPerPage=100&pageIndex=1`. A resposta traz `content[].departmentId` e `content[].name`.

### Colunas → campos
| Coluna | Campo |
|---|---|
| ID | `identifier` |
| Situação | `genericStatus` (tabela abaixo) |
| Último Trâmite | `lastUpdated` em UTC, converter para −03:00. Em `payroll-entries` o campo é `genericLastUpdated`. |
| Departamento | `departmentId` → nome |
| Assunto | `subject` |
| Empregado | `clientEmployeeExpanded.name`; nos cadastros, `name` |
| Apelido / Cliente | `clientExpanded.nickname` / `clientExpanded.name` |
| Responsável | `staffResponsibleExpanded.name` (ausente quando não há responsável) |
| Expectativa de Conclusão | `dueDate` |
| Data de admissão | `admissionDate` |
| Competência | `effectiveDate` |
| Tipo de Lançamento | `entryType` (`MONTHLY` → Mensal) |

### `genericStatus` → Situação
Cruzado com a grade da tela em 01/12/2026. **Os códigos variam por endpoint.**

| Código | Geral, Férias, Rescisão, Afastamento | Cadastros (empregados, contribuintes, estagiários) | Rubricas |
|---|---|---|---|
| 1 | Sem análise | — | Sem análise |
| 2 | Em análise | Enviado para o escritório | Em análise |
| 3 | Aguardando resposta | Aguardando o cliente | Importação realizada |
| 4 | Respondido | Respondido pelo Cliente | — |
| 5 | **Concluído** | Cadastro efetuado | Aguardando resposta |
| 6 | — | **Concluído** | Aguardando correção |
| 7 | Encaminhado para outro usuário | Encaminhado para outro usuário | — |
| 8 | Em análise interna | — | **Concluído** |

Rubricas código 4: ainda sem nome confirmado (9 chamados em 01/12/2026, ex.: ID 4837). Sai como "Código desconhecido 4" com alerta.
Tipo de Lançamento: `MONTHLY` = Mensal, `WAGE_ADVANCE` = Adiantamento.
Datas digitadas com ano errado existem no Onvio (ex.: 5202): o xlsx grava como data do Python, sem o pandas.
Planilha manual antiga de empregados: do ID 3720 em diante o nome do funcionário estava na coluna "Apelido"; a rotina grava no padrão correto (Empregado = nome).

Código desconhecido = alerta no portal. Não se assume nenhum nome para ele.

**Regra de fechamento (definida pelo usuário):** só "Concluído" é situação final. Um chamado concluído nunca é reaberto pela sincronização. Todas as outras situações continuam sendo atualizadas.

**Satisfação sem dados (`EmptyReport`):** apenas registra "sem avaliações no período" e fecha a pendência, sem gerar arquivo.

## SharePoint (Microsoft Graph), validado só com leitura em 01/12/2026
- App `Portal Rotinas BI` (client credentials, `Sites.Selected` + escrita concedida só ao site). Variáveis: `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET`.
- Site: `GET /sites/funcionalx.sharepoint.com:/sites/PowerBI`. Biblioteca: `Documentos`.
- Raiz das rotinas: `/Outsourcing/Fontes de Dados/BI_SATISFACAO_ONVIO/` com as pastas `CHAMADOS`, `VOLUMETRIA_TAREFAS`, `RELATORIO_GERAL`, `RELATORIO_AFASTAMENTO_EMPREGADO`, `RELATORIO_AVISO_PREVIO_FERIAS`, `RELATORIO_AVISO_PREVIO_RESCISAO`, `RELATORIO_CADASTRO_FUNCIONARIOS_FOLHA`, `RELATORIO_CALCULO_FERIAS`, `RELATORIO_CALCULO_RESCISAO`, `RELATORIO_LANCAMENTOS_RUBRICAS_FOLHA`.

### Sincronização incremental
- A ordenação por `lastUpdated desc` funciona. Basta paginar até passar da marca d'água da última sincronização.
- Chamados parados nunca são consultados.
- Comparação com as planilhas atuais: 14 chamados aparecem como "Respondido" na planilha e "Concluído" na API. Isso confirma que o processo manual não atualizava os chamados antigos.
