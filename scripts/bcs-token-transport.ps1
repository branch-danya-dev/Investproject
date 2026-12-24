# Windows PowerShell 5.1 creates an auto-flushing StreamWriter when it starts a
# redirected process. With code page 65001 the writer can emit a BOM before
# the first BaseStream.Write. Select a BOM-free encoding only during Start.
function Start-BcsProbeProcess {
    param([Diagnostics.Process]$Process)
    $utf8 = [Text.UTF8Encoding]::new($false)
    if ($Process.StartInfo.PSObject.Properties['StandardInputEncoding']) {
        $Process.StartInfo.StandardInputEncoding = $utf8
        [void]$Process.Start()
        return
    }

    $previous = [Console]::InputEncoding
    if ($previous.GetPreamble().Length -eq 0) {
        [void]$Process.Start()
        return
    }
    try {
        [Console]::InputEncoding = $utf8
        [void]$Process.Start()
    } finally { [Console]::InputEncoding = $previous }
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
        Start-BcsProbeProcess $process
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
        # The local input already passed validation. A malformed stream is a separate error.
        if ($code -eq 'invalid_input') { return 'transfer_error' }
        if ($code -in @('not_ready','account_mismatch','access_denied','broker_unavailable')) { return $code }
        return 'check_failed'
    } catch {
        return 'check_failed'
    } finally {
        $process.Dispose()
    }
}
