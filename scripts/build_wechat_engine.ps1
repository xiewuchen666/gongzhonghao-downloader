$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$Source = Join-Path $ProjectDir "vendor\wechat_engine\source\mp_article_downloader_src"
$Output = Join-Path $ProjectDir "vendor\wechat_engine\mp_article_batch_downloader.exe"

$GoCmd = Get-Command go -ErrorAction SilentlyContinue
if (-not $GoCmd -and (Test-Path "C:\Program Files\Go\bin\go.exe")) {
    $env:Path = "C:\Program Files\Go\bin;" + $env:Path
    $GoCmd = Get-Command go -ErrorAction SilentlyContinue
}
if (-not $GoCmd) {
    Write-Error "需要 Go 1.21 或更新版本来编译第三方连接引擎。"
    exit 1
}

Push-Location $Source
try {
    & go build -o $Output .
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
} finally {
    Pop-Location
}

Write-Host "连接引擎构建完成: $Output"
