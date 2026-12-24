# Windows PowerShell 5.1. Loaded only by the local dialog, never by the web app.
# Store a single user-owned file at a fixed location. Never follow a path supplied by .env.
function Get-BcsTradeStore {
    param([string]$Project, [string]$LocalData)
    if ($LocalData -notmatch '^[A-Za-z]:\\' -or $LocalData -match "['\r\n]") { throw 'unsafe_location' }
    $parent = Join-Path $LocalData 'Investproject'
    $folder = Join-Path $parent 'secrets'
    $file = Join-Path $folder 'bcs-trade.txt'
    if ($file.StartsWith(([IO.Path]::GetFullPath($Project).TrimEnd('\') + '\'), [StringComparison]::OrdinalIgnoreCase)) {
        throw 'inside_project'
    }
    return [PSCustomObject]@{
        Parent = $parent
        Folder = $folder
        File = $file
        EnvFile = Join-Path $Project '.env'
        User = [Security.Principal.WindowsIdentity]::GetCurrent().User
    }
}

function Assert-BcsPrivateItem {
    param($Store, [string]$Path, [switch]$Directory)
    $item = Get-Item -Force -LiteralPath $Path -ErrorAction Stop
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.PSIsContainer -ne $Directory.IsPresent) {
        throw 'unexpected_item'
    }
    $acl = $item.GetAccessControl()
    $sid = [Security.Principal.SecurityIdentifier]
    $rules = @($acl.GetAccessRules($true, $true, $sid))
    if ($acl.GetOwner($sid) -ne $Store.User -or $rules.Count -ne 1 -or
        $rules[0].IdentityReference -ne $Store.User -or $rules[0].AccessControlType -ne 'Allow' -or
        $rules[0].FileSystemRights -ne 'FullControl' -or -not $acl.AreAccessRulesProtected) {
        throw 'unsafe_permissions'
    }
}

function Test-BcsTradeFile {
    param($Store, [switch]$CreateFolder)
    if ($CreateFolder) { [void][IO.Directory]::CreateDirectory($Store.Parent) }
    if (-not (Test-Path -LiteralPath $Store.Parent)) { return $false }
    $parent = Get-Item -Force -LiteralPath $Store.Parent
    if (-not $parent.PSIsContainer -or ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'unsafe_location'
    }
    if (-not (Test-Path -LiteralPath $Store.Folder)) {
        if (-not $CreateFolder) { return $false }
        # Supply the protected ACL at creation, before writing even a temporary credential.
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetOwner($Store.User)
        $acl.SetAccessRuleProtection($true, $false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $Store.User, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
        [IO.DirectoryInfo]::new($Store.Folder).Create($acl)
    }
    Assert-BcsPrivateItem $Store $Store.Folder -Directory
    if (-not (Test-Path -LiteralPath $Store.File)) { return $false }
    Assert-BcsPrivateItem $Store $Store.File
    return $true
}

function Sync-BcsTradePath {
    param($Store, [switch]$Add, [byte[]]$Candidate)
    $path = $Store.File.Replace('\', '/')
    if ($env:BCS_TRADE_TOKEN_FILE -and $env:BCS_TRADE_TOKEN_FILE.Replace('\','/') -ne $path) {
        throw 'path_conflict'
    }
    if ([IO.File]::GetAttributes($Store.EnvFile) -band [IO.FileAttributes]::ReparsePoint) { throw 'path_conflict' }
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    $access = if ($Add) { 'ReadWrite' } else { 'Read' }
    $stream = [IO.File]::Open($Store.EnvFile, 'Open', $access, 'None')
    try {
        $reader = [IO.StreamReader]::new($stream, $utf8, $false, 1024, $true)
        try {
            $found = $false
            while ($null -ne ($line = $reader.ReadLine())) {
                $line = $line.TrimStart([char]0xfeff)
                if ($Candidate -and $line -match '^\s*(export\s+)?BCS_READ_ONLY_REFRESH_TOKEN\s*=') {
                    $readOnly = $line.Substring($line.IndexOf('=') + 1).Split('#')[0].Trim().Trim([char]34, [char]39)
                    if ($readOnly -ceq [Text.Encoding]::ASCII.GetString($Candidate)) { throw 'same_token' }
                }
                if ($line -notmatch '^\s*(export\s+)?BCS_TRADE_TOKEN_FILE\b') { continue }
                if ($found -or $line -cne "BCS_TRADE_TOKEN_FILE='$path'") { throw 'path_conflict' }
                $found = $true
            }
        } finally { $reader.Dispose() }
        if ($found -or -not $Add) { return $found }
        # Append only a non-secret setting. Do not copy, log or re-encode existing secrets.
        $addition = $utf8.GetBytes("`r`nBCS_TRADE_TOKEN_FILE='$path'`r`n")
        $length = $stream.Length
        try {
            $stream.Position = $length
            $stream.Write($addition, 0, $addition.Length)
            $stream.Flush($true)
        } catch {
            $stream.SetLength($length)
            throw 'path_write_failed'
        }
        return $true
    } finally { $stream.Dispose() }
}

function Save-BcsTradeFile {
    param($Store, [byte[]]$Data, [bool]$Replace)
    if ((Test-BcsTradeFile $Store -CreateFolder) -ne $Replace) { throw 'storage_changed' }
    $temporary = Join-Path $Store.Folder ([IO.Path]::GetRandomFileName())
    # Protect the file separately so future changes to its parent cannot grant access.
    $acl = [Security.AccessControl.FileSecurity]::new()
    $acl.SetOwner($Store.User)
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($Store.User, 'FullControl', 'Allow'))
    $handle = [IO.FileStream]::new($temporary, 'CreateNew', [Security.AccessControl.FileSystemRights]::Write,
        [IO.FileShare]::None, 4096, [IO.FileOptions]::None, $acl)
    try {
        try {
            Assert-BcsPrivateItem $Store $temporary
            $handle.Write($Data, 0, $Data.Length)
            $handle.Flush($true)
        } finally { $handle.Dispose() }
        [void](Sync-BcsTradePath $Store -Add)
        if ((Test-BcsTradeFile $Store) -ne $Replace) { throw 'storage_changed' }
        if ($Replace) {
            [IO.File]::Replace($temporary, $Store.File, [System.Management.Automation.Language.NullString]::Value)
        } else {
            [IO.File]::Move($temporary, $Store.File)
        }
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
}

function Invoke-BcsTradeAction {
    param($Store, [ValidateSet('Save','Replace','Recheck','Remove')][string]$Action, [byte[]]$Data)
    try {
        $present = Test-BcsTradeFile $Store
        if ($present -ne ($Action -ne 'Save')) { return 'storage_changed' }
        if (-not (Test-BcsWorkerAbsent)) { return 'worker_present' }
        if ($Action -eq 'Remove') {
            # No access to the broker or contents of the private file is needed to remove it.
            $guard = Invoke-IsolatedBcsCheck -CanRemove
            if ($guard -ne 'removal_allowed') { return $guard }
            if (-not (Test-BcsWorkerAbsent) -or -not (Test-BcsTradeFile $Store)) { return 'storage_changed' }
            [IO.File]::Delete($Store.File)
            return 'removed'
        }
        if ($Action -eq 'Recheck') {
            if ((Get-Item -Force -LiteralPath $Store.File).Length -gt 16384) { return 'invalid_input' }
            $Data = [IO.File]::ReadAllBytes($Store.File)
        }
        if (-not $Data -or [Text.Encoding]::ASCII.GetString($Data) -cnotmatch '\A[A-Za-z0-9._~+/:=-]{1,16384}\z') {
            return 'invalid_input'
        }
        [void](Sync-BcsTradePath $Store -Candidate $Data)
        $code = Invoke-IsolatedBcsCheck -Data $Data
        if ($code -ne 'match_read_only_check') { return $code }
        if (-not (Test-BcsWorkerAbsent)) { return 'worker_present' }
        if ($Action -eq 'Recheck') {
            [void](Sync-BcsTradePath $Store -Add)
            return $code
        }
        Save-BcsTradeFile $Store $Data $present
        return 'saved'
    } catch {
        if ($_.Exception.Message -eq 'path_conflict') { return 'path_conflict' }
        if ($_.Exception.Message -eq 'same_token') { return 'same_token' }
        return 'storage_error'
    } finally {
        if ($null -ne $Data) { [Array]::Clear($Data, 0, $Data.Length) }
    }
}
