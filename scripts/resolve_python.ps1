# Shared by the release scripts: find a real Python interpreter.
#
# A bare `python` on Windows can resolve to the Microsoft Store stub in
# %LOCALAPPDATA%\Microsoft\WindowsApps ("Python was not found; run without
# arguments to install from the Microsoft Store..."), which shadows a real
# install that sits later on PATH. Never rely on PATH order: prefer the
# project's virtual environment, then the py launcher, then any python.exe
# on PATH that is not the Store stub.

function Test-RealPython {
    param([string[]]$Command)
    try {
        $exe = $Command[0]
        $rest = @($Command | Select-Object -Skip 1)
        $out = & $exe @rest -c "import sys; print(sys.executable)" 2>$null
        return ($LASTEXITCODE -eq 0 -and $out -and (Test-Path ($out | Select-Object -Last 1)))
    }
    catch {
        return $false
    }
}

function Resolve-ProjectPython {
    param([Parameter(Mandatory = $true)][string]$Root)

    $venv = Join-Path $Root ".venv\Scripts\python.exe"
    if ((Test-Path $venv) -and (Test-RealPython @($venv))) {
        return @($venv)
    }

    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py -and (Test-RealPython @($py.Source, "-3"))) {
        return @($py.Source, "-3")
    }

    $candidates = Get-Command python.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike "*\Microsoft\WindowsApps\*" }
    foreach ($candidate in $candidates) {
        if (Test-RealPython @($candidate.Source)) {
            return @($candidate.Source)
        }
    }

    throw (
        "No usable Python found. Create the project venv (python -m venv .venv; " +
        ".venv\Scripts\pip install -r requirements.txt), or turn off the " +
        "python.exe / python3.exe App execution aliases in Windows Settings."
    )
}

function Invoke-ProjectPython {
    # Usage: Invoke-ProjectPython $Python <args...>; caller checks $LASTEXITCODE.
    # Deliberately a simple function (no param block) so arguments such as
    # "-m" or "--installer" pass straight through to Python untouched.
    $python = @($args[0])
    $rest = @($args | Select-Object -Skip 1)
    $exe = $python[0]
    $prefix = @($python | Select-Object -Skip 1)
    & $exe @prefix @rest
}
