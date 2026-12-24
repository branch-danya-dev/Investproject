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

. (Join-Path $PSScriptRoot 'bcs-token-transport.ps1')

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$messages = @{
    'ready_without_token' = 'Локальная проверка готова. Токен не использовался.'
    'match_read_only_check' = 'БКС принял токен. Счёт совпадает, лимиты доступны. Отправка не проверялась и не включена.'
    'empty_input' = 'Вставьте refresh-токен из личного кабинета БКС.'
    'input_spaces' = 'В тексте есть пробел или перенос строки. Скопируйте токен целиком одной строкой.'
    'long_input' = 'Слишком длинная строка. Проверьте, что скопирован только один токен.'
    'invalid_input' = 'Недопустимый символ. Скопируйте refresh-токен без кавычек, подписей и префикса Bearer.'
    'transfer_error' = 'При передаче в контейнер изменился формат данных. Закройте окно и откройте его заново. Токен не сохранён.'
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
