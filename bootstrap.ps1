param(
    [switch]$Demo,
    [switch]$NoAutoStart,
    [switch]$Test
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Find-Python {
    $probe = 'import sys, tkinter, sqlite3, ssl; assert sys.version_info >= (3,11); assert sys.maxsize > 2**32; print(sys.executable)'
    $choices = New-Object System.Collections.Generic.List[object]
    $own = Join-Path $env:LOCALAPPDATA 'SmallCapResearchRuntime\Python313\python.exe'
    if (Test-Path -LiteralPath $own) { $choices.Add(@{Exe=$own; Prefix=@()}) }
    $launcher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($ver in @('-3','-3.13','-3.12','-3.11')) {
            $choices.Add(@{Exe=$launcher.Source; Prefix=@($ver)})
        }
    }
    foreach ($name in @('python.exe','python3.exe')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notmatch '\\WindowsApps\\') {
            $choices.Add(@{Exe=$cmd.Source; Prefix=@()})
        }
    }
    foreach ($choice in $choices) {
        try {
            $params = @($choice.Prefix) + @('-c', $probe)
            $prev = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            $output = & $choice.Exe @params 2>$null
            $code = $LASTEXITCODE
            $ErrorActionPreference = $prev
            if ($code -eq 0 -and $output) {
                $path = [string](@($output)[-1])
                if (Test-Path -LiteralPath $path) { return $path }
            }
        } catch { $ErrorActionPreference = 'Stop' }
    }
    return $null
}

try {
    Write-Host 'SmallCap Research - preparing the desktop app...' -ForegroundColor Cyan
    $python = Find-Python
    if (-not $python) {
        Write-Host 'No compatible 64-bit Python with Tk found. Installing a private per-user runtime.'
        Write-Host 'No administrator permission, PATH change, or third-party Python package is required.'
        $runtime = Join-Path $env:LOCALAPPDATA 'SmallCapResearchRuntime\Python313'
        $installer = Join-Path $env:TEMP 'smallcap-python-3.13.15-amd64.exe'
        $url = 'https://www.python.org/ftp/python/3.13.15/python-3.13.15-amd64.exe'
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
        $signature = Get-AuthenticodeSignature -LiteralPath $installer
        if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or $signature.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
            Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
            throw 'The Python installer did not pass the Python Software Foundation signature check. It was not executed.'
        }
        $arguments = '/quiet InstallAllUsers=0 Include_launcher=0 Include_test=0 Include_pip=0 Include_tcltk=1 Include_doc=0 Include_dev=0 AssociateFiles=0 Shortcuts=0 PrependPath=0 TargetDir="' + $runtime + '"'
        $installed = Start-Process -FilePath $installer -ArgumentList $arguments -Wait -PassThru
        if ($installed.ExitCode -notin @(0,3010)) { throw ('Python installation failed. Exit code: ' + $installed.ExitCode) }
        Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
        $python = Find-Python
        if (-not $python) { throw 'The installed runtime did not pass the Python/Tk/SQLite check.' }
    }
    Set-Location -LiteralPath $PSScriptRoot
    if ($Test) {
        & $python '-s' '-m' 'unittest' 'discover' '-s' 'tests' '-v'
        exit $LASTEXITCODE
    }
    $entry = Join-Path $PSScriptRoot 'app.py'
    $params = @('-s', $entry)
    if ($Demo) { $params += '--demo' }
    elseif (-not $NoAutoStart) { $params += '--autostart' }
    $pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
    if (Test-Path -LiteralPath $pythonw) {
        $logdir = Join-Path $env:LOCALAPPDATA 'SmallCapResearch'
        New-Item -ItemType Directory -Path $logdir -Force | Out-Null
        $quoted = ($params | ForEach-Object { '"' + ($_ -replace '"','\"') + '"' }) -join ' '
        $proc = Start-Process -FilePath $pythonw -ArgumentList $quoted -WorkingDirectory $PSScriptRoot -PassThru `
            -RedirectStandardOutput (Join-Path $logdir 'launcher-output.log') `
            -RedirectStandardError (Join-Path $logdir 'launcher-error.log')
        Start-Sleep -Milliseconds 1200
        if ($proc.HasExited -and $proc.ExitCode -notin @(0,2)) {
            throw ('The desktop app exited during startup. See ' + (Join-Path $logdir 'launcher-error.log'))
        }
        Write-Host 'The desktop app has been launched.' -ForegroundColor Green
    } else {
        & $python @params
        exit $LASTEXITCODE
    }
} catch {
    Write-Host ''
    Write-Host ('Startup stopped: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'No paid model or alternate data account was used.'
    exit 1
}
