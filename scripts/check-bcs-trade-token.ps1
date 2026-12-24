# Windows PowerShell 5.1. One-shot by default. Local persistence requires -Manage and an explicit save.
[CmdletBinding()]
param([switch]$CheckOnly, [switch]$Manage)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$docker = (Get-Command docker.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source

function Get-LocalDockerPipe {
    $pipe = (& $docker context inspect --format '{{.Endpoints.docker.Host}}' 2>$null)
    if ($LASTEXITCODE -ne 0 -or $pipe -notin @('npipe:////./pipe/dockerDesktopLinuxEngine', 'npipe:////./pipe/docker_engine')) {
        throw 'Для проверки нужен локальный Docker Desktop.'
    }
    return $pipe
}

function Test-BcsWorkerAbsent {
    # Include stopped containers, which may still have the old bind mount.
    $workers = & $docker --host $localPipe ps -aq --filter 'label=com.docker.compose.service=order-worker' 2>$null
    return ($LASTEXITCODE -eq 0 -and -not $workers)
}

function Invoke-IsolatedBcsCheck {
    param([byte[]]$Data, [switch]$CanRemove)
    $probe = if ($CanRemove) { 'bcs-token-check --can-remove' }
        elseif ($null -eq $Data) { '--build bcs-token-check --check-only' }
        else { 'bcs-token-check --stdin' }
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $docker
    $start.WorkingDirectory = $root
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.Arguments = "--host $localPipe compose -f compose.yaml run --rm --no-deps -T $probe"
    foreach ($key in @('DOCKER_HOST','DOCKER_CONTEXT','COMPOSE_FILE','COMPOSE_PROFILES','COMPOSE_PROJECT_NAME')) {
        $start.EnvironmentVariables.Remove($key)
    }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        if ($null -ne $Data) {
            $process.StandardInput.BaseStream.Write($Data, 0, $Data.Length)
        }
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(180000)) {
            $process.Kill()
            return 'check_failed'
        }
        $code = ($output.Result.Trim() -split "\r?\n")[-1]
        $expected = if ($CanRemove) { 'removal_allowed' }
            elseif ($null -eq $Data) { 'ready_without_token' } else { 'match_read_only_check' }
        if ($process.ExitCode -eq 0 -and $code -ceq $expected) { return $expected }
        if ($code -in @('invalid_input','not_ready','account_mismatch','access_denied','broker_unavailable')) { return $code }
        return 'check_failed'
    } catch {
        return 'check_failed'
    } finally {
        $process.Dispose()
    }
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$messages = @{
    'ready_without_token' = 'Локальная проверка готова. Токен не использовался.'
    'match_read_only_check' = 'БКС принял токен. Счёт совпадает, лимиты доступны. Отправка не проверялась и не включена.'
    'invalid_input' = 'Введите один refresh-токен без пробелов и переносов строк.'
    'same_token' = 'Это токен чтения. Используйте отдельный токен для торговли и чтения на том же счёте.'
    'not_ready' = 'Нет свежей привязки счёта или торговый процесс активен. Проверьте обычный запуск и обновите портфель.'
    'account_mismatch' = 'Не удалось подтвердить совпадение счетов. Подключение прекращено.'
    'access_denied' = 'БКС не подтвердил доступ. Проверьте тип токена и срок его действия.'
    'broker_unavailable' = 'Не получен однозначный ответ БКС. Доступ не подтверждён.'
    'saved' = 'Счёт и лимиты проверены. Токен сохранён для следующих запусков. Отправка заявок не включена.'
    'removed' = 'Локальная копия удалена. Чтобы отозвать токен, удалите его также в БКС.'
    'storage_changed' = 'Состояние изменилось. Откройте окно заново.'
    'storage_error' = 'Файл недоступен. Проверьте права в Windows и доступность .env. Торговля не включалась.'
    'path_conflict' = 'Уже задан другой путь к токену. Проверьте BCS_TRADE_TOKEN_FILE. Файл не изменён.'
    'worker_present' = 'Удалите контейнер order-worker после завершения всех заявок. Сохранение и удаление заблокированы.'
    'check_failed' = 'Проверка недоступна. Проверьте локальный Docker Desktop и запуск приложения.'
}

try {
    if (-not $CheckOnly) { Write-Host 'Подготовка окна БКС. Дождитесь его открытия. В консоль ничего вводить не нужно.' }
    $localPipe = Get-LocalDockerPipe
    $ready = Invoke-IsolatedBcsCheck
} catch { $ready = 'check_failed' }
if ($CheckOnly) {
    Write-Output $ready
    if ($ready -ne 'ready_without_token') { exit 1 }
    exit 0
}

[System.Windows.Forms.Application]::EnableVisualStyles()
if ($ready -ne 'ready_without_token' -and -not ($Manage -and $ready -eq 'not_ready')) {
    [void][System.Windows.Forms.MessageBox]::Show($messages[$ready], 'Проверка БКС')
    exit 1
}
if ($Manage) {
    . (Join-Path $PSScriptRoot 'bcs-token-store.ps1')
    $store = Get-BcsTradeStore $root ([Environment]::GetFolderPath('LocalApplicationData'))
    $mutex = [Threading.Mutex]::new($false, ('Local\Investproject.BcsToken.' + $store.User.Value))
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) {
        [void][Windows.Forms.MessageBox]::Show('Окно управления уже открыто.', 'Токен БКС')
        exit 1
    }
}

. (Join-Path $PSScriptRoot 'bcs-token-dialog.ps1')
try {
    Update-BcsTokenStatus
    [void]$form.ShowDialog()
} finally {
    $box.Clear()
    $box.ClearUndo()
    $form.Dispose()
    if ($Manage) { $mutex.ReleaseMutex(); $mutex.Dispose() }
}
