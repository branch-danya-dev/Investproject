# Windows PowerShell 5.1. No credential arguments, files, environment variables or clipboard access.
[CmdletBinding()]
param([switch]$CheckOnly)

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

function Invoke-IsolatedBcsCheck {
    param([System.Windows.Forms.TextBox]$TokenBox)
    $probe = if ($null -eq $TokenBox) { '--build bcs-token-check --check-only' } else { 'bcs-token-check --stdin' }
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
        if ($null -ne $TokenBox) {
            # Never send input through PowerShell's command pipeline or the docker command line.
            $bytes = [Text.Encoding]::ASCII.GetBytes($TokenBox.Text)
            $TokenBox.Clear()
            $TokenBox.ClearUndo()
            try { $process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length) }
            finally { [Array]::Clear($bytes, 0, $bytes.Length) }
        }
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(180000)) {
            $process.Kill()
            return 'check_failed'
        }
        $code = ($output.Result.Trim() -split "\r?\n")[-1]
        if ($process.ExitCode -eq 0 -and $code -in @('ready_without_token','match_read_only_check')) { return $code }
        if ($code -in @('invalid_input','not_ready','account_mismatch','access_denied','broker_unavailable')) { return $code }
        return 'check_failed'
    } catch {
        return 'check_failed'
    } finally {
        if ($null -ne $TokenBox) { $TokenBox.Clear(); $TokenBox.ClearUndo() }
        $process.Dispose()
    }
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$messages = @{
    'ready_without_token' = 'Локальная проверка готова. Токен не использовался.'
    'match_read_only_check' = 'БКС принял токен. Счёт совпадает, лимиты доступны. Отправка не проверялась и не включена.'
    'invalid_input' = 'Введите один refresh-токен без пробелов и переносов строк.'
    'not_ready' = 'Нет свежей привязки счёта или торговый процесс активен. Проверьте обычный запуск и обновите портфель.'
    'account_mismatch' = 'Не удалось подтвердить совпадение счетов. Подключение прекращено.'
    'access_denied' = 'БКС не подтвердил доступ. Проверьте тип токена и срок его действия.'
    'broker_unavailable' = 'Не получен однозначный ответ БКС. Доступ не подтверждён.'
    'check_failed' = 'Проверка недоступна. Проверьте локальный Docker Desktop и запуск приложения.'
}

try {
    $localPipe = Get-LocalDockerPipe
    $ready = Invoke-IsolatedBcsCheck
} catch { $ready = 'check_failed' }
if ($CheckOnly) {
    Write-Output $ready
    if ($ready -ne 'ready_without_token') { exit 1 }
    exit 0
}

[System.Windows.Forms.Application]::EnableVisualStyles()
if ($ready -ne 'ready_without_token') {
    [void][System.Windows.Forms.MessageBox]::Show($messages[$ready], 'Проверка БКС')
    exit 1
}
$form = New-Object System.Windows.Forms.Form
$form.Text = 'БКС · разовая проверка без заявок'
$form.ClientSize = New-Object Drawing.Size(565, 264)
$form.Font = New-Object Drawing.Font('Segoe UI', 10)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.AutoScaleMode = 'Dpi'
$label = New-Object Windows.Forms.Label
$label.SetBounds(18, 14, 530, 84)
$label.Text = "Вставьте refresh-токен БКС для торговли и чтения. Он будет передан только БКС для авторизации. Проверим счёт и лимиты. Токен не сохраняется. Заявки не создаются и не отменяются."
$box = New-Object Windows.Forms.TextBox
$box.SetBounds(18, 101, 527, 30)
$box.MaxLength = 16385
$box.UseSystemPasswordChar = $true
$box.AutoCompleteMode = 'None'
$show = New-Object Windows.Forms.CheckBox
$show.SetBounds(18, 135, 250, 28)
$show.Text = 'Показать токен'
$show.Add_CheckedChanged({ $box.UseSystemPasswordChar = -not $show.Checked })
$form.Add_Deactivate({ $show.Checked = $false })
$run = New-Object Windows.Forms.Button
$run.SetBounds(18, 182, 256, 47)
$run.Text = 'Проверить без заявок'
$cancel = New-Object Windows.Forms.Button
$cancel.SetBounds(291, 182, 254, 47)
$cancel.Text = 'Закрыть'
$cancel.DialogResult = 'Cancel'
$form.CancelButton = $cancel
$run.Add_Click({
    if ($box.Text -cnotmatch '\A[A-Za-z0-9._~+/:=-]{1,16384}\z') {
        [void][Windows.Forms.MessageBox]::Show($messages['invalid_input'], 'Проверка БКС')
        return
    }
    $show.Checked = $false
    $run.Enabled = $false
    $run.Text = 'Идёт проверка…'
    $form.Refresh()
    $code = Invoke-IsolatedBcsCheck -TokenBox $box
    [void][Windows.Forms.MessageBox]::Show($messages[$code], 'Проверка БКС')
    $form.Close()
})
$form.Controls.AddRange(@($label, $box, $show, $run, $cancel))
try { [void]$form.ShowDialog() }
finally { $box.Clear(); $box.ClearUndo(); $form.Dispose() }
