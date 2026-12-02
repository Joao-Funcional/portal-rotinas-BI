# Cadastra as rotinas no Agendador de Tarefas do Windows, rodando com o usuário atual
# (o mesmo que tem as variáveis GESTTA_*, GRAPH_* e SMTP_*), mesmo sem ninguém logado.
#
#   powershell -ExecutionPolicy Bypass -File agendar.ps1 [-HoraChamados 06:00]
#
# Pode ser executado de novo: substitui as tarefas existentes com o mesmo nome.

param([string]$HoraChamados = "06:00")

$ErrorActionPreference = "Stop"
$pasta = $PSScriptRoot
$python = Join-Path $pasta ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Não encontrei $python. Crie o venv antes (ver README)." }

$hora = [datetime]::ParseExact($HoraChamados, "HH:mm", $null)
$tarefas = @(
    @{ Nome = "Rotinas BI - Chamados";   Args = "executar.py chamados";              Hora = $hora },
    @{ Nome = "Rotinas BI - Satisfacao"; Args = "executar.py satisfacao --agendado"; Hora = $hora.AddMinutes(60) },
    @{ Nome = "Rotinas BI - Volumetria"; Args = "executar.py volumetria --agendado"; Hora = $hora.AddMinutes(75) }
)

$usuario = "$env:USERDOMAIN\$env:USERNAME"
$cred = Get-Credential -UserName $usuario -Message "Senha de $usuario (para as tarefas rodarem sem ninguém logado)"

$config = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 30)

foreach ($t in $tarefas) {
    $acao = New-ScheduledTaskAction -Execute $python -Argument $t.Args -WorkingDirectory $pasta
    $gatilho = New-ScheduledTaskTrigger -Daily -At $t.Hora
    Register-ScheduledTask -TaskName $t.Nome -TaskPath "\Rotinas BI\" -Action $acao -Trigger $gatilho -Settings $config `
        -User $usuario -Password $cred.GetNetworkCredential().Password -Force | Out-Null
    "{0,-26} todo dia às {1:HH:mm}  ->  {2}" -f $t.Nome, $t.Hora, $t.Args
}
"`nTarefas na pasta 'Rotinas BI' do Agendador de Tarefas. Para testar agora: Start-ScheduledTask -TaskPath '\Rotinas BI\' -TaskName 'Rotinas BI - Chamados'"
