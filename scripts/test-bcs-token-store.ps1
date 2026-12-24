# Windows PowerShell 5.1. Temporary fixtures. Optional offline Docker checks, no broker.
param([switch]$IncludeLocalDocker)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'bcs-token-store.ps1')
$parseErrors = $null
[void][Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot 'check-bcs-trade-token.ps1'), [ref]$null, [ref]$parseErrors)
if ($parseErrors) { throw $parseErrors[0] }

function Assert-StorageResult($Condition, $Message) {
    if (-not $Condition) { throw $Message }
}

function Test-BcsWorkerAbsent { return $script:absent }
function Invoke-IsolatedBcsCheck {
    param([byte[]]$Data, [switch]$CanRemove)
    if ($CanRemove) {
        if ($script:busy) { return 'not_ready' }
        return 'removal_allowed'
    }
    $script:probes++
    if ([Text.Encoding]::ASCII.GetString($Data) -cne $script:expected) { throw 'Unexpected probe input' }
    return $script:answer
}

function Invoke-SyntheticAction($Kind, $Value, $Outcome) {
    $payload = $null
    if ($Value) { $payload = [Text.Encoding]::ASCII.GetBytes($Value) }
    $actual = Invoke-BcsTradeAction $store $Kind $payload
    Assert-StorageResult ($actual -ceq $Outcome) "Unexpected result for $Kind ($actual)"
}

function Assert-SyntheticMount($Store, [ValidateSet('fixture1','fixture2')][string]$Expected) {
    $docker = (Get-Command docker.exe -CommandType Application | Select-Object -First 1).Source
    $pipe = & $docker context inspect --format '{{.Endpoints.docker.Host}}'
    if ($LASTEXITCODE -ne 0 -or $pipe -notin @('npipe:////./pipe/dockerDesktopLinuxEngine', 'npipe:////./pipe/docker_engine')) {
        throw 'Local Docker Desktop required'
    }
    $base = Split-Path -Parent $PSScriptRoot
    # Parse the real overlay with a synthetic .env. Do not start any Compose service.
    $config = & $docker --host $pipe compose --env-file $Store.EnvFile -f (Join-Path $base 'compose.yaml') `
        -f (Join-Path $base 'compose.trading.yaml') config --format json | ConvertFrom-Json
    Assert-StorageResult ($LASTEXITCODE -eq 0) 'Compose config'
    $consumers = @($config.services.PSObject.Properties | Where-Object { $_.Value.secrets.source -contains 'bcs_trade' })
    Assert-StorageResult ($consumers.Count -eq 1 -and $consumers[0].Name -eq 'order-worker') 'Unexpected secret consumer'
    $source = $config.secrets.bcs_trade.file.Replace('/','\')
    Assert-StorageResult ($source -eq $Store.File) 'Incorrect mount source'
    # Same non-root image user and mount target as the worker, no network and no worker entry point.
    & $docker --host $pipe run --rm --pull never --network none --read-only --cap-drop ALL `
        --mount "type=bind,source=$source,target=/run/secrets/bcs_trade,readonly" `
        --entrypoint python investment-app-backend:latest -c `
        "from pathlib import Path; assert Path('/run/secrets/bcs_trade').read_text() == '$Expected'"
    Assert-StorageResult ($LASTEXITCODE -eq 0) 'Container could not read fixture'
    Write-Output 'PASS isolated Docker fixture mount and Compose service isolation'
}

function Assert-SyntheticPipe {
    . (Join-Path $PSScriptRoot 'bcs-token-transport.ps1')
    $child = [Diagnostics.Process]::new()
    $child.StartInfo.FileName = Join-Path $PSHOME 'powershell.exe'
    $child.StartInfo.Arguments = '-NoLogo -NoProfile -NonInteractive -Command "[Console]::OpenStandardInput().CopyTo([Console]::OpenStandardOutput())"'
    $child.StartInfo.UseShellExecute = $false
    $child.StartInfo.CreateNoWindow = $true
    $child.StartInfo.RedirectStandardInput = $true
    $child.StartInfo.RedirectStandardOutput = $true
    $initial = [Console]::InputEncoding
    $received = [IO.MemoryStream]::new()
    try {
        # Reproduce Windows PowerShell with a UTF-8 console that emits a preamble.
        [Console]::InputEncoding = [Text.Encoding]::UTF8
        $before = [Console]::InputEncoding
        Start-BcsProbeProcess $child
        Assert-StorageResult ($before.Equals([Console]::InputEncoding)) 'Console encoding changed'
        $fixture = [Text.Encoding]::ASCII.GetBytes('fixture-ok')
        $child.StandardInput.BaseStream.Write($fixture, 0, $fixture.Length)
        $child.StandardInput.Close()
        Assert-StorageResult ($child.WaitForExit(15000) -and $child.ExitCode -eq 0) 'Pipe fixture failed'
        # Use the raw stream. A StreamReader would hide a BOM from this assertion.
        $child.StandardOutput.BaseStream.CopyTo($received)
        Assert-StorageResult ([Text.Encoding]::ASCII.GetString($received.ToArray()) -ceq 'fixture-ok') 'Unexpected bytes in pipe'
    } finally {
        [Console]::InputEncoding = $initial
        $received.Dispose()
        $child.Dispose()
    }
    Write-Output 'PASS Windows redirected input is byte-exact under UTF-8'
}

function Assert-SyntheticTransport([string]$root) {
    . (Join-Path $PSScriptRoot 'bcs-token-transport.ps1')
    $docker = (Get-Command docker.exe -CommandType Application | Select-Object -First 1).Source
    $localPipe = & $docker context inspect --format '{{.Endpoints.docker.Host}}'
    if ($LASTEXITCODE -ne 0 -or $localPipe -notin @('npipe:////./pipe/dockerDesktopLinuxEngine', 'npipe:////./pipe/docker_engine')) {
        throw 'Local Docker Desktop required'
    }
    $path = Join-Path $root 'compose.yaml'
    $fixture = @'
name: bcs-input-test
services:
  bcs-token-check:
    image: investment-app-backend:latest
    pull_policy: never
    network_mode: none
    read_only: true
    cap_drop: [ALL]
    entrypoint:
      - python
      - -c
      - |
        import sys
        ok = sys.argv[1:] == ['--stdin'] and sys.stdin.buffer.read() == b'fixture-ok'
        print('match_read_only_check' if ok else 'invalid_input')
        sys.exit(0 if ok else 1)
'@
    try {
        [IO.File]::WriteAllText($path, $fixture)
        $outcome = Invoke-IsolatedBcsCheck -Data ([Text.Encoding]::ASCII.GetBytes('fixture-ok'))
        Assert-StorageResult ($outcome -ceq 'match_read_only_check') 'Incorrect input at container'
        $outcome = Invoke-IsolatedBcsCheck -Data ([Text.Encoding]::ASCII.GetBytes('other'))
        Assert-StorageResult ($outcome -ceq 'transfer_error') 'Incorrect input error classification'
    } finally { [IO.File]::Delete($path) }
    Write-Output 'PASS isolated Docker input and error reporting'
}

function Assert-SyntheticDialog([bool]$Manage, [string]$ExpectedAction) {
    $ready = 'ready_without_token'
    $messages = @{ready_without_token='Fixture'; storage_error='Blocked'; path_conflict='Conflict'}
    . (Join-Path $PSScriptRoot 'bcs-token-dialog.ps1')
    try {
        Update-BcsTokenStatus
        Assert-StorageResult ($form.Text.StartsWith([string][char]0x411)) 'Window title encoding'
        Assert-StorageResult ($box.UseSystemPasswordChar -and -not $box.Text) 'Unexpected prefilled input'
        Assert-StorageResult ($run.Enabled -and $run.Tag -eq $ExpectedAction) 'Incorrect dialog state'
        if ($Manage) {
            $saved = $ExpectedAction -eq 'Replace'
            Assert-StorageResult ($recheck.Enabled -eq $saved -and $remove.Enabled -eq $saved) 'Incorrect actions'
        }
        if (-not $Manage) {
            function Invoke-IsolatedBcsCheck([byte[]]$Data) {
                if ([Text.Encoding]::ASCII.GetString($Data) -ceq 'fixture-ok') { return 'match_read_only_check' }
                throw 'Unexpected call'
            }
            $messages += @{empty_input='missing'; input_spaces='spacing'; invalid_input='character';
                long_input='length'; match_read_only_check='accepted'; check_failed='error'}
            foreach ($case in @(@('', 'missing'), @('x y','spacing'), @('x@','character'),
                                @(('x'*16385),'length'), @('fixture-ok','accepted'))) {
                $box.Text = $case[0]
                Invoke-BcsDialogAction 'Check'
                Assert-StorageResult ($result.Text -ceq $case[1]) 'Wrong message for synthetic input'
            }
            Assert-StorageResult (-not $box.Text) 'Input should be cleared'
        }
        foreach ($control in $form.Controls) {
            Assert-StorageResult ($form.ClientRectangle.Contains($control.Bounds)) 'Control outside window'
        }
    } finally { $form.Dispose() }
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$absent = $true
$busy = $false
$probes = 0
$expected = 'fixture1'
$answer = 'account_mismatch'
$here = Join-Path ([IO.Path]::GetTempPath()) ('bcs-test-' + [Guid]::NewGuid().ToString('N'))
$project = Join-Path $here 'project'
[void][IO.Directory]::CreateDirectory($project)
$store = Get-BcsTradeStore $project $here
$initial = "APP_DB_PASSWORD=fixture`r`nAPP_PORT=8080`r`nBCS_READ_ONLY_REFRESH_TOKEN='read-fixture'"
$oldPath = $env:BCS_TRADE_TOKEN_FILE
try {
    $env:BCS_TRADE_TOKEN_FILE = $null
    [IO.File]::WriteAllText($store.EnvFile, $initial)
    Assert-SyntheticPipe
    if ($IncludeLocalDocker) { Assert-SyntheticTransport $project }
    Assert-SyntheticDialog $false 'Check'
    Assert-SyntheticDialog $true 'Save'
    Invoke-SyntheticAction 'Save' 'invalid token' 'invalid_input'
    Invoke-SyntheticAction 'Save' 'read-fixture' 'same_token'
    Assert-StorageResult ($probes -eq 0) 'Invalid input reached broker'
    Invoke-SyntheticAction 'Save' 'fixture1' 'account_mismatch'
    Assert-StorageResult (-not (Test-Path -LiteralPath $store.File)) 'Saved before validation'
    Assert-StorageResult ([IO.File]::ReadAllText($store.EnvFile) -ceq $initial) 'Changed .env on refusal'

    $answer = 'match_read_only_check'
    $env:BCS_TRADE_TOKEN_FILE = 'C:\fixture\external'
    Invoke-SyntheticAction 'Save' 'fixture1' 'path_conflict'
    $env:BCS_TRADE_TOKEN_FILE = $null
    [IO.File]::AppendAllText($store.EnvFile, "`nBCS_TRADE_TOKEN_FILE=external`n")
    Invoke-SyntheticAction 'Save' 'fixture1' 'path_conflict'
    [IO.File]::WriteAllText($store.EnvFile, $initial)
    Invoke-SyntheticAction 'Save' 'fixture1' 'saved'
    Assert-StorageResult (Test-BcsTradeFile $store) 'File missing or permissions unsafe'
    Assert-SyntheticDialog $true 'Replace'
    if ($IncludeLocalDocker) { Assert-SyntheticMount $store 'fixture1' }
    Assert-StorageResult ([IO.File]::ReadAllText($store.File) -ceq $expected) 'Unexpected file'
    $after = [IO.File]::ReadAllText($store.EnvFile)
    Assert-StorageResult ($after -ceq ($initial + "`r`nBCS_TRADE_TOKEN_FILE='" + $store.File.Replace('\','/') + "'`r`n")) 'Unexpected .env change'
    $store = Get-BcsTradeStore $project $here
    Invoke-SyntheticAction 'Recheck' $null 'match_read_only_check'
    Invoke-SyntheticAction 'Save' 'fixture2' 'storage_changed'

    $expected = 'fixture2'
    $answer = 'access_denied'
    Invoke-SyntheticAction 'Replace' 'fixture2' 'access_denied'
    Assert-StorageResult ([IO.File]::ReadAllText($store.File) -ceq 'fixture1') 'Lost original on denial'
    $answer = 'match_read_only_check'
    $absent = $false
    Invoke-SyntheticAction 'Replace' 'fixture2' 'worker_present'
    Invoke-SyntheticAction 'Remove' $null 'worker_present'
    $absent = $true
    $busy = $true
    Invoke-SyntheticAction 'Remove' $null 'not_ready'
    $busy = $false
    $lock = [IO.File]::Open($store.File, 'Open', 'Read', 'Read')
    try { Invoke-SyntheticAction 'Replace' 'fixture2' 'storage_error' } finally { $lock.Dispose() }
    Assert-StorageResult ([IO.File]::ReadAllText($store.File) -ceq 'fixture1') 'Lost original on IO failure'
    Invoke-SyntheticAction 'Replace' 'fixture2' 'saved'
    if ($IncludeLocalDocker) { Assert-SyntheticMount $store 'fixture2' }
    Assert-StorageResult ([IO.Directory]::GetFiles($store.Folder).Length -eq 1) 'Stale temporary file'
    Assert-StorageResult ([IO.File]::ReadAllText($store.EnvFile) -ceq $after) 'Duplicate path'
    Invoke-SyntheticAction 'Recheck' $null 'match_read_only_check'
    $count = $probes
    Invoke-SyntheticAction 'Remove' $null 'removed'
    Assert-SyntheticDialog $true 'Save'
    Assert-StorageResult (-not (Test-Path -LiteralPath $store.File)) 'Local file not removed'
    Assert-StorageResult ($probes -eq $count) 'Removal contacted broker'
    Assert-StorageResult ([IO.File]::ReadAllText($store.EnvFile) -ceq $after) 'Read settings changed'
    [IO.Directory]::Delete($store.Folder)
    [void][IO.Directory]::CreateDirectory($store.Folder)
    Invoke-SyntheticAction 'Save' 'fixture2' 'storage_error'
    Assert-StorageResult (-not (Test-Path -LiteralPath $store.File)) 'Accepted inherited ACLs'
    Write-Output 'PASS Windows token manager: isolated fixtures, validation, ACL, restart, replacement, cleanup and guard checks'
} finally {
    $env:BCS_TRADE_TOKEN_FILE = $oldPath
    # Delete only the individual fixtures created in this unique test directory.
    [IO.File]::Delete($store.File)
    [IO.File]::Delete($store.EnvFile)
    foreach ($folder in @($store.Folder, $store.Parent, $project, $here)) {
        if ([IO.Directory]::Exists($folder)) { [IO.Directory]::Delete($folder) }
    }
}
