param([string]$Python = "", [ValidateSet("camoufox", "chromium", "chrome")][string]$Browser = "camoufox", [switch]$UseWindowsCertificates)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
if (-not $Python) {
    $bundled = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
    if (Test-Path -LiteralPath $bundled) { $Python = $bundled }
    elseif (Get-Command python -ErrorAction SilentlyContinue) { $Python = (Get-Command python).Source }
    else { throw 'Python 3.11+ non trovato. Installa Python oppure passa -Python C:\percorso\python.exe' }
}
& $Python -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Serve Python 3.11 o superiore. Usa -Python con un interprete compatibile.' }
if (-not (Test-Path .venv\Scripts\python.exe)) {
    & $Python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Creazione ambiente virtuale fallita' }
}
& .\.venv\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Il virtualenv esistente usa Python precedente a 3.11. Spostalo e ripeti setup.' }
if ($UseWindowsCertificates) {
    & .\.venv\Scripts\python.exe -c "import ssl,pathlib; ctx=ssl.create_default_context(); pathlib.Path('.venv/windows-ca.pem').write_text(''.join(ssl.DER_cert_to_PEM_cert(c) for c in ctx.get_ca_certs(binary_form=True)))"
    if ($LASTEXITCODE -ne 0) { throw 'Esportazione certificati CA di sistema fallita' }
    $env:PIP_CERT = Join-Path $PSScriptRoot '.venv\windows-ca.pem'
    $env:PIP_USE_DEPRECATED = 'legacy-certs'
    $env:REQUESTS_CA_BUNDLE = $env:PIP_CERT
    $env:NODE_EXTRA_CA_CERTS = $env:PIP_CERT
}
if ($Browser -eq 'camoufox') {
    & .\.venv\Scripts\python.exe -m pip install --timeout 30 --retries 1 -e '.[camoufox]'
} else {
    & .\.venv\Scripts\python.exe -m pip install --timeout 30 --retries 1 -e .
}
if ($LASTEXITCODE -ne 0) { throw 'Installazione dipendenze fallita' }
if ($Browser -eq 'camoufox') { & .\.venv\Scripts\python.exe -m camoufox fetch }
elseif ($Browser -eq 'chromium') { & .\.venv\Scripts\python.exe -m playwright install chromium }
if ($LASTEXITCODE -ne 0) { throw 'Installazione browser fallita' }
Write-Host "Pronto: .\.venv\Scripts\ig-comments.exe --browser $Browser login"
