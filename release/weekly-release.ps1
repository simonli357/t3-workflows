param([Parameter(Mandatory)][string]$Task)
# The weekly update copies this beside release.cmd in a job on the Windows computer. A Windows
# release needs the signed-in desktop session, so release.cmd runs as an interactive task.
$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/d /c "' + (Join-Path $PSScriptRoot 'release.cmd') + '"') -WorkingDirectory $PSScriptRoot
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3)
$settings.Priority = 4
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
Register-ScheduledTask -TaskName $Task -Action $action -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $Task
