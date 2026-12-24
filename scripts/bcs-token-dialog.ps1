# Shared by the one-shot check and the local token manager. No GUI event runs on construction.
$form = New-Object Windows.Forms.Form
$form.Text = if ($Manage) { 'БКС · торговый токен' } else { 'БКС · разовая проверка без заявок' }
$form.ClientSize = [Drawing.Size]::new(610, $(if ($Manage) { 423 } else { 304 }))
$form.Font = [Drawing.Font]::new('Segoe UI', 10)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.AutoScaleMode = 'Dpi'

function Add-BcsControl {
    param([Windows.Forms.Control]$Control, [string]$Caption, [int]$X, [int]$Y, [int]$Width, [int]$Height)
    $Control.SetBounds($X, $Y, $Width, $Height)
    $Control.Text = $Caption
    $form.Controls.Add($Control)
    return $Control
}

$hint = if ($Manage) {
    'Вставьте новый refresh-токен для торговли и чтения. После сверки счёта и лимитов токен сохранится в личной папке Windows. В .env попадёт только путь. Заявки не отправляются.'
} else {
    'Вставьте refresh-токен для торговли и чтения. Проверим счёт и лимиты через БКС. Токен не сохраняется. Заявки не создаются и не отменяются.'
}
$label = Add-BcsControl ([Windows.Forms.Label]::new()) $hint 20 16 570 74
$box = Add-BcsControl ([Windows.Forms.TextBox]::new()) '' 20 94 570 30
$box.MaxLength = 16385
$box.UseSystemPasswordChar = $true
$box.AutoCompleteMode = 'None'
$show = Add-BcsControl ([Windows.Forms.CheckBox]::new()) 'Показать введённый токен' 20 127 360 28
$show.Add_CheckedChanged({ $box.UseSystemPasswordChar = -not $show.Checked })
$form.Add_Deactivate({ $show.Checked = $false })
$run = Add-BcsControl ([Windows.Forms.Button]::new()) 'Проверить без заявок' 20 165 360 43
$cancel = Add-BcsControl ([Windows.Forms.Button]::new()) 'Закрыть' 394 165 196 43
$cancel.DialogResult = 'Cancel'
$form.CancelButton = $cancel
if ($Manage) {
    $status = Add-BcsControl ([Windows.Forms.Label]::new()) '' 20 226 570 48
    $recheck = Add-BcsControl ([Windows.Forms.Button]::new()) 'Проверить сохранённый токен' 20 275 360 43
    $remove = Add-BcsControl ([Windows.Forms.Button]::new()) 'Удалить с ПК' 394 275 196 43
    $remove.ForeColor = [Drawing.Color]::DarkRed
}
$result = Add-BcsControl ([Windows.Forms.Label]::new()) $messages[$ready] 20 $(if ($Manage) { 338 } else { 224 }) 570 76

function Update-BcsTokenStatus {
    if (-not $Manage) { return }
    try {
        $present = Test-BcsTradeFile $store
        $status.Text = if ($present) {
            'Токен сохранён на этом ПК. Для проверки связи с БКС нажмите кнопку ниже.'
        } else { 'На этом ПК нет сохранённого токена.' }
        $run.Text = if ($present) { 'Проверить и заменить токен' } else { 'Проверить и сохранить токен' }
        $run.Tag = if ($present) { 'Replace' } else { 'Save' }
        $recheck.Enabled = $remove.Enabled = $present
        $run.Enabled = $true
        try {
            $linked = Sync-BcsTradePath $store
            if ($present -and -not $linked) { $status.Text = 'Файл есть. Проверьте сохранённый токен, чтобы восстановить путь в .env.' }
        } catch {
            $status.Text = $messages['path_conflict']
            $run.Enabled = $recheck.Enabled = $false
        }
    } catch {
        $status.Text = $messages['storage_error']
        $run.Enabled = $recheck.Enabled = $remove.Enabled = $false
    }
}

function Invoke-BcsDialogAction {
    param([string]$Action)
    $show.Checked = $false
    if ($Action -in @('Check','Save','Replace')) {
        if (-not $box.TextLength) { $result.Text = $messages['empty_input']; return }
        if ($box.TextLength -gt 16384) { $result.Text = $messages['long_input']; return }
        if ($box.Text -cmatch '\s') { $result.Text = $messages['input_spaces']; return }
        if ($box.Text -cnotmatch '\A[A-Za-z0-9._~+/:=-]+\z') {
            $result.Text = $messages['invalid_input']
            return
        }
    }
    if ($Action -in @('Replace','Remove')) {
        $question = if ($Action -eq 'Replace') {
            'После успешной проверки заменить сохранённый токен? Старый токен останется действующим в БКС до отзыва или истечения срока.'
        } else {
            'Удалить торговый токен с этого компьютера? Это не отзывает его в БКС и не отменяет заявки.'
        }
        if ([Windows.Forms.MessageBox]::Show($form, $question, 'Токен БКС', 'YesNo', 'Warning', 'Button2') -ne 'Yes') { return }
    }
    $bytes = $null
    try {
        $form.Enabled = $false
        $result.Text = 'Идёт проверка…'
        if ($Action -in @('Check','Save','Replace')) { $bytes = [Text.Encoding]::ASCII.GetBytes($box.Text) }
        $box.Clear()
        $box.ClearUndo()
        $form.Refresh()
        $code = if ($Manage) { Invoke-BcsTradeAction $store $Action $bytes } else { Invoke-IsolatedBcsCheck -Data $bytes }
        $result.Text = $messages[$code]
    } catch {
        $result.Text = $messages['check_failed']
    } finally {
        if ($null -ne $bytes) { [Array]::Clear($bytes, 0, $bytes.Length) }
        $form.Enabled = $true
        Update-BcsTokenStatus
    }
}

$run.Tag = 'Check'
$run.Add_Click({ Invoke-BcsDialogAction $run.Tag })
if ($Manage) {
    $recheck.Add_Click({ Invoke-BcsDialogAction 'Recheck' })
    $remove.Add_Click({ Invoke-BcsDialogAction 'Remove' })
}
