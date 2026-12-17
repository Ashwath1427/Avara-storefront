$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'The project Python environment was not found at .venv\Scripts\python.exe.'
}

Set-Location -LiteralPath $root
$env:AVARA_STORE_DB = Join-Path $env:TEMP 'avara-asp-preview.sqlite3'
$env:AVARA_STORE_DATABASE_URL = ''
$env:AVARA_STORE_ADMIN_KEY = 'LocalPreviewOwnerOnly-2026-12'
$env:AVARA_STORE_SECURE_COOKIE = '0'
$env:AVARA_AI_ENABLED = '0'
$env:AVARA_CALLS_ENABLED = '0'
$env:AVARA_UPDATE_EMAILS = 'off'
foreach ($name in @(
    'RENDER', 'SUPABASE_URL', 'SUPABASE_SERVICE_ROLE_KEY', 'BREVO_API_KEY', 'RESEND_API_KEY',
    'AVARA_STORE_SMTP_USER', 'AVARA_STORE_SMTP_PASSWORD', 'AVARA_GROQ_KEY', 'AVARA_GEMINI_KEY',
    'AVARA_CALLS_GROQ_KEY', 'AVARA_VAPID_PRIVATE_KEY', 'AVARA_FCM_SERVICE_ACCOUNT'
)) {
    Remove-Item "Env:$name" -ErrorAction SilentlyContinue
}

$secret = Read-Host 'Enter the AVARA ASP password' -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try {
    $env:AVARA_ASP_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
}

try {
    & $python -m uvicorn storefront.server:app --host 127.0.0.1 --port 5183
} finally {
    Remove-Item Env:AVARA_ASP_PASSWORD -ErrorAction SilentlyContinue
}
