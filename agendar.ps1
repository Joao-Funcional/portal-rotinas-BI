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
$h = { param($t) [datetime]::ParseExact($t, "HH:mm", $null) }
# Gestta: os mesmos horários de rotinas\gestta.py (HORARIOS), que numeram as Tarefas Diárias (1x8, 2x8...).
$tarefas = @(
    @{ Nome = "Rotinas BI - Chamados";        Args = "executar.py chamados --origem agendador";              Horas = @($hora) },
    @{ Nome = "Rotinas BI - Satisfacao";      Args = "executar.py satisfacao --agendado --origem agendador"; Horas = @($hora.AddMinutes(30)) },
    @{ Nome = "Rotinas BI - Volumetria";      Args = "executar.py volumetria --agendado --origem agendador"; Horas = @($hora.AddMinutes(45)) },
    @{ Nome = "Rotinas BI - Gestta completa"; Args = "executar.py gestta --modo completa --origem agendador"; Horas = @(& $h "07:00") },
    @{ Nome = "Rotinas BI - Gestta mes";      Args = "executar.py gestta --modo mes --origem agendador"
       Horas = "09:00", "10:00", "11:00", "14:00", "15:00", "16:00", "17:00" | ForEach-Object { & $h $_ } }
)

$usuario = "$env:USERDOMAIN\$env:USERNAME"
$cred = Get-Credential -UserName $usuario -Message "Senha de $usuario (para as tarefas rodarem sem ninguém logado)"

$config = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 30)

foreach ($t in $tarefas) {
    $acao = New-ScheduledTaskAction -Execute $python -Argument $t.Args -WorkingDirectory $pasta
    $gatilhos = @($t.Horas | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ })
    Register-ScheduledTask -TaskName $t.Nome -TaskPath "\Rotinas BI\" -Action $acao -Trigger $gatilhos -Settings $config `
        -User $usuario -Password $cred.GetNetworkCredential().Password -Force | Out-Null
    "{0,-30} todo dia às {1}  ->  {2}" -f $t.Nome, (($t.Horas | ForEach-Object { $_.ToString("HH:mm") }) -join ", "), $t.Args
}
# Portal web: sobe com o servidor e fica rodando (reinicia sozinho se cair)
$acao = New-ScheduledTaskAction -Execute $python -Argument "painel.py" -WorkingDirectory $pasta
$portal = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
try {
    Register-ScheduledTask -TaskName "Rotinas BI - Portal" -TaskPath "\Rotinas BI\" -Action $acao `
        -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $portal `
        -User $usuario -Password $cred.GetNetworkCredential().Password -Force | Out-Null
    Stop-ScheduledTask -TaskPath "\Rotinas BI\" -TaskName "Rotinas BI - Portal" -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskPath "\Rotinas BI\" -TaskName "Rotinas BI - Portal"
    "{0,-30} ao ligar o servidor (iniciado agora)  ->  painel.py" -f "Rotinas BI - Portal"
} catch {
    "Rotinas BI - Portal: NÃO cadastrado ($($_.Exception.Message)). Rode este script como administrador."
}
"`nTarefas na pasta 'Rotinas BI' do Agendador de Tarefas. Para testar agora: Start-ScheduledTask -TaskPath '\Rotinas BI\' -TaskName 'Rotinas BI - Chamados'"
