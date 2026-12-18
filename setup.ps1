$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = if ($env:PYTHON) { $env:PYTHON } else { "python" }

# A native program's failure does not stop a PowerShell script by itself:
# check each step's exit code, so a failed install never ends in "Setup complete".
function Invoke-Step {
    param([string]$Program, [Parameter(ValueFromRemainingArguments = $true)] $Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Setup stopped: '$Program $Arguments' failed with exit code $LASTEXITCODE."
    }
}

Invoke-Step $Python -m venv (Join-Path $Root ".venv")
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
Invoke-Step $VenvPython -m pip install --upgrade pip
Invoke-Step $VenvPython -m pip install -r (Join-Path $Root "requirements.txt")
Invoke-Step $VenvPython (Join-Path $Root "scripts\install_plugin.py") @args
Invoke-Step $VenvPython (Join-Path $Root "scripts\doctor.py")
Write-Host ""
Write-Host "Setup complete. Print the configuration for your MCP client with:"
Write-Host "  $VenvPython $Root\scripts\print_client_configs.py --scores <your scores folder>"
Write-Host ""
Write-Host "To edit the score open in MuseScore, also enable the bridge: in MuseScore Studio, Plugins > Manage plugins, enable the MuseScore Scribe MCP Bridge, then run it from the Plugins menu."
