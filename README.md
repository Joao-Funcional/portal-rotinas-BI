# Portal de Rotinas BI

Executa as rotinas de dados do BI (Satisfação Onvio, Volumetria TP, Chamados Onvio e Gestta diário) e confere cada arquivo gerado.

**Versão atual: produção.** Cada arquivo é gravado numa cópia local em `C:\RotinasBI\saida` e enviado ao
SharePoint (site PowerBI › Documentos › `Outsourcing/Fontes de Dados`), substituindo o anterior.
A entrega só conta como feita depois de conferida no próprio SharePoint: tamanho e quickXorHash iguais
ao gerado. Nas planilhas, o SharePoint acrescenta as propriedades da biblioteca; nesse caso a conferência
compara as partes com os dados (planilhas, textos e estilos), que precisam ser idênticas.
Para voltar a gravar só localmente: `destino: pasta` no `config.yaml`.
Endpoints descobertos: [docs/descobertas_api.md](docs/descobertas_api.md).

## Instalação no servidor
```powershell
git clone https://github.com/Joao-Funcional/portal-rotinas-BI.git C:\RotinasBI\portal
cd C:\RotinasBI\portal
python -m venv .venv
.venv\Scripts\python -m pip install --only-binary=:all: -r requirements.txt
.venv\Scripts\python -m playwright install chromium
```
Atualizar depois: `git pull` na mesma pasta.

## Credenciais (variáveis de ambiente do usuário que roda as rotinas)
| Variável | Uso |
|---|---|
| `GESTTA_USUARIO`, `GESTTA_SENHA` | login no Onvio/Gestta |
| `SMTP_HOST`, `SMTP_PORTA`, `SMTP_USUARIO`, `SMTP_SENHA`, `SMTP_REMETENTE` | e-mails de resultado (`SMTP_REMETENTE`: remetente autorizado na conta SMTP, `suporte@funcional.com`) |
| `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET` | envio ao SharePoint (app "Portal Rotinas BI") |

Nunca vão para o repositório: `dados/` (sessão do Onvio) e `descoberta/` (capturas com dados de clientes).

## Agendamento
```powershell
powershell -ExecutionPolicy Bypass -File agendar.ps1 -HoraChamados 06:00
```
Cria, na pasta "Rotinas BI" do Agendador de Tarefas, as tarefas diárias com o usuário atual (pede a senha dele
para rodar sem ninguém logado):

| Tarefa | Horário | O que faz |
|---|---|---|
| Chamados | `-HoraChamados` | sincroniza e envia os 8 arquivos |
| Satisfação | +30 min | gera o mês anterior no dia 1; nos outros dias não faz nada |
| Volumetria | +45 min | gera o mês anterior no 6º dia útil; antes e depois não faz nada |
| Gestta completa | 07:00 | Tarefas do mês + Tarefas, Horas e Clientes do semestre (+ histórico em 01–02 de jan/jul) |
| Gestta mes | 09, 10, 11, 14, 15, 16 e 17h | Tarefas do mês (BI_MONITOR_GUIAS) |

Satisfação e Volumetria usam `--agendado`: cada competência entregue fica registrada em
`C:\RotinasBI\dados\entregas`. Se der erro, a rotina tenta de novo no dia seguinte, até entregar.
Para gerar de novo uma competência já entregue, rode manualmente (sem `--agendado`).

## Execução manual
```powershell
.venv\Scripts\python executar.py satisfacao                 # mês anterior; --competencia 2026-11 para outro
.venv\Scripts\python executar.py volumetria                 # só a partir do 6º dia útil; --forcar para testar antes
.venv\Scripts\python executar.py chamados                   # 1ª vez: carga completa; depois incremental
.venv\Scripts\python executar.py chamados --completa        # baixa todos os chamados de novo
.venv\Scripts\python executar.py todas
.venv\Scripts\python executar.py gestta --modo completa    # ou --modo mes / --modo historico
.venv\Scripts\python executar.py email                      # só testa o envio de e-mail
```
`--sem-email` não envia e-mails. Registro: `C:\RotinasBI\logs\rotinas.log`. Base dos chamados: `C:\RotinasBI\dados\chamados.db`.

Se o login do Onvio pedir verificação (MFA, dispositivo novo): `.venv\Scripts\python conectores\onvio_auth.py --novo --visivel`.

## Saída
| Rotina | Arquivo |
|---|---|
| Satisfação | `BI_SATISFACAO_ONVIO\RELATORIO_*\MMAAAA.pdf` (8 pastas). Mês sem avaliações: só informa, sem arquivo. |
| Volumetria | `BI_SATISFACAO_ONVIO\VOLUMETRIA_TAREFAS\Gestta_Tarefas MM-AAAA.xlsx` |
| Chamados | `BI_SATISFACAO_ONVIO\CHAMADOS\` 8 arquivos (`solicitações_gerais.xlsx`, `empregados.xlsx`...) |
| Gestta | `BI_MONITOR_GUIAS\Gestta_Tarefas.xlsx` e `BI_ATIVIDADES\` (`Gestta_Tarefas`, `Gestta_Horas`, `gestta-clientes`, históricos) |

### Gestta: virada da rotina antiga
`gestta.destino` no `config.yaml` começa como `pasta`: a rotina nova grava só em `C:\RotinasBI\saida`, para
comparar com `C:\Gestta` enquanto a rotina antiga continua rodando. Para virar:
1. desativar as tarefas antigas do Gestta no Agendador;
2. trocar `gestta.destino` para `sharepoint` (e conferir `atividades`/`guias`, caminhos dentro de "Fontes de Dados");
3. fazer a troca no repositório e dar `git pull` no servidor (editar só no servidor gera conflito no próximo pull).

O histórico é incremental: lê o arquivo atual do destino, acrescenta o semestre que fechou e guarda a versão
anterior em `C:\RotinasBI\dados\backup`.
