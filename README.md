# Portal de Rotinas BI

Executa as rotinas de dados do BI (Gestta, Satisfação Onvio, Volumetria TP, Chamados Onvio) e acompanha cada entrega até a confirmação no SharePoint.

Em construção. Endpoints descobertos: [docs/descobertas_api.md](docs/descobertas_api.md).

## Credenciais
Ficam em variáveis de ambiente do Windows, nunca no repositório:
- `GESTTA_USUARIO`, `GESTTA_SENHA`: conta do Onvio
- `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET`: app "Portal Rotinas BI" no Entra

A pasta `dados/` (sessão do Onvio, cache, banco) e a pasta `descoberta/` (capturas com dados de clientes) não são versionadas.
