param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
try {
    $configPath = Join-Path $project 'dev.local.json'
    if (!(Test-Path -LiteralPath $configPath)) {
        throw 'Create dev.local.json using dev.example.json, with Python and OCR model paths.'
    }
    $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $python = [string]$config.python
    $models = [string]$config.models
    $electronDir = Join-Path $project 'desktop_dist\OCRConverterWorkbench'
    if ($config.electronDir) { $electronDir = [string]$config.electronDir }
    foreach ($required in @($python, (Join-Path $models 'PP-OCRv5_server_rec\inference.json'),
        (Join-Path $electronDir 'OCRConverter.exe'), (Join-Path $electronDir 'ffmpeg.dll'))) {
        if (!(Test-Path -LiteralPath $required -PathType Leaf)) { throw "Missing file: $required" }
    }
    $env:OCR_DEV_SOURCE = $project
    $env:OCR_DEV_PYTHON = $python
    $env:OCR_DEV_MODELS = $models
    $env:OCR_DEV_DATA = Join-Path $env:LOCALAPPDATA 'OCRConverterDev'
    $env:OCR_OFFLINE_BUNDLE = '1'
    $env:PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK = 'True'
    $env:HF_HUB_OFFLINE = '1'
    $env:TRANSFORMERS_OFFLINE = '1'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONPATH = $project
    Push-Location $project
    if ($CheckOnly) {
        # Full dependency/model import is slow (~10 s) and noisy; run it only on demand.
        try {
            $env:PYTHONWARNINGS = 'ignore'
            # Windows PowerShell treats native stderr as ErrorRecords, even for
            # successful imports. Decide success from Python's exit code only.
            $previousErrorPreference = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                & $python -c "import paddle, paddleocr, cv2; from rebuild_mvp import model_options; from document_enhance import enhance; model_options(); print('Local runtime and models OK')" 2>$null
                $dependencyExitCode = $LASTEXITCODE
            } finally { $ErrorActionPreference = $previousErrorPreference }
            if ($dependencyExitCode -ne 0) { throw 'Python dependencies or models failed to load.' }
        } finally { Pop-Location }
        Write-Output 'Check passed. No installer or application was launched.'; exit 0
    }
    Pop-Location
    $testExe = Join-Path $electronDir 'OCRConverter.exe'
    $alreadyRunning = Get-CimInstance Win32_Process -Filter "Name='OCRConverter.exe'" |
        Where-Object { $_.ExecutablePath -eq $testExe }
    if ($alreadyRunning) {
        Start-Process -FilePath $testExe -WorkingDirectory $project -WindowStyle Normal | Out-Null
        Write-Output 'The local test app is already running. Its existing window was activated. Restart it after editing source.'
        exit 0
    }
    # Refresh the unpackaged desktop shell from source; customer installations are untouched.
    $target = Join-Path $electronDir 'resources\app'
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    foreach ($name in @('main.js','preload.js','renderer.js','index.html','style.css','package.json','workbench-theme.js','workbench-theme.css')) {
        Copy-Item -LiteralPath (Join-Path $project "desktop_electron\$name") -Destination (Join-Path $target $name) -Force
    }
    $assets = Join-Path $target 'assets'
    New-Item -ItemType Directory -Path $assets -Force | Out-Null
    foreach ($name in @('ocr-icon.png','ocr-icon.ico')) {
        Copy-Item -LiteralPath (Join-Path $project "desktop_electron\assets\$name") -Destination (Join-Path $assets $name) -Force
    }
    Start-Process -FilePath (Join-Path $electronDir 'OCRConverter.exe') -WorkingDirectory $project -WindowStyle Normal | Out-Null
    Write-Output 'Local test app started. Restart using this launcher after editing source.'
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    if (-not $CheckOnly) {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show("OCR 转换器本地启动失败：`n`n$($_.Exception.Message)", 'OCR 转换器', 'OK', 'Error') | Out-Null
    }
    exit 1
}
