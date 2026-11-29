<#
feed2llm 一键安装（Windows PowerShell 5.1 / 7 均可）

    powershell -ExecutionPolicy Bypass -File install.ps1
    powershell -ExecutionPolicy Bypass -File install.ps1 -Proxy http://127.0.0.1:7890
    powershell -ExecutionPolicy Bypass -File install.ps1 -Mirror      # 用清华 PyPI 镜像
    powershell -ExecutionPolicy Bypass -File install.ps1 -Cpu         # 没有 NVIDIA 显卡

可重复运行：已装好的部分会跳过。默认会在桌面创建快捷方式，加 -NoShortcut 跳过。
#>
param(
    [string]$Proxy = "",
    [switch]$Mirror,
    [switch]$Cpu,
    [switch]$Dev,
    [switch]$NoShortcut
)
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "[x] $msg" -ForegroundColor Red; exit 1 }

$venvPy = Join-Path $root ".venv\Scripts\python.exe"

# ---------- 1. 找 Python（>=3.10，优先 3.12/3.11；已有 .venv 就沿用） ----------
Step "检查 Python"
if (Test-Path $venvPy) {
    $ver = & $venvPy -c "import sys; print('%d.%d' % sys.version_info[:2])"
    Write-Host "    沿用已有虚拟环境 .venv（Python $ver）。想换版本可删掉 .venv 后重新运行"
    if ($ver -eq "3.10") { Write-Host "    提示：yt-dlp 即将停止支持 3.10，建议以后换 3.11+" -ForegroundColor Yellow }
} else {
    $candidates = @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.13"), @("py", "-3.10"), @("python"), @("python3"))
    $py = $null
    foreach ($c in $candidates) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $pyArgs = @($c | Select-Object -Skip 1)
        try {
            $ok = & $c[0] @pyArgs -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null
        } catch { continue }
        if ($ok -eq "1") { $py = $c; break }
    }
    if (-not $py) { Fail "没有找到 Python 3.10+，请先从 https://www.python.org/downloads/ 安装（勾选 Add to PATH）" }
    $pyArgs = @($py | Select-Object -Skip 1)
    $ver = & $py[0] @pyArgs -c "import sys; print('%d.%d' % sys.version_info[:2])"
    Write-Host "    使用 Python $ver（$($py -join ' ')）"
}

# ---------- 2. 便携数据目录 + 虚拟环境 ----------
$data = Join-Path $root "data"
New-Item -ItemType Directory -Force (Join-Path $data "tmp") | Out-Null
# pip 的临时文件和缓存放在项目盘，避免 C 盘空间不足
$env:TEMP = Join-Path $data "tmp"
$env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = Join-Path $data "pipcache"

if (-not (Test-Path $venvPy)) {
    Step "创建虚拟环境 .venv"
    & $py[0] @pyArgs -m venv (Join-Path $root ".venv")
    if ($LASTEXITCODE -ne 0) { Fail "创建虚拟环境失败" }
}

# ---------- 3. 安装依赖 ----------
$pipArgs = @("--disable-pip-version-check")
if ($Proxy) { $pipArgs += @("--proxy", $Proxy) }
if ($Mirror) { $pipArgs += @("-i", "https://pypi.tuna.tsinghua.edu.cn/simple") }

$extras = @()
$hasGpu = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
if ($hasGpu -and -not $Cpu) { $extras += "gpu" }
if ($Dev) { $extras += "dev" }
$target = if ($extras) { ".[{0}]" -f ($extras -join ",") } else { "." }

Step "安装依赖（$target）$(if ($hasGpu -and -not $Cpu) { '，检测到 NVIDIA 显卡，包含 CUDA 运行库' } else { '，CPU 模式' })"
& $venvPy -m pip install @pipArgs --upgrade pip
& $venvPy -m pip install @pipArgs -e $target
if ($LASTEXITCODE -ne 0) {
    Fail "依赖安装失败。网络不好可加 -Mirror 或 -Proxy http://127.0.0.1:7890 重试"
}

# ---------- 4. 可选组件提示 ----------
Step "检查可选组件"
if (-not ((Get-Command node -ErrorAction SilentlyContinue) -or (Get-Command deno -ErrorAction SilentlyContinue))) {
    Write-Host "    没有找到 Node.js / Deno：YouTube 部分视频需要 JS 运行时，建议安装 https://nodejs.org/" -ForegroundColor Yellow
} else {
    Write-Host "    JS 运行时：OK"
}
if ($Proxy) {
    $cfgPath = Join-Path $data "config.json"
    if (-not (Test-Path $cfgPath)) {
        # 写成无 BOM 的 UTF-8，Python 端按 utf-8 读取
        [IO.File]::WriteAllText($cfgPath, "{`"proxy`": `"$Proxy`"}", (New-Object Text.UTF8Encoding $false))
        Write-Host "    已把代理写入 $cfgPath"
    }
}

# ---------- 5. 自检 ----------
Step "环境自检（首次处理无字幕视频时会自动下载约 1.5GB 的语音识别模型）"
& $venvPy -m feed2llm doctor

if (-not $NoShortcut) {
    Step "创建桌面快捷方式（不需要可加 -NoShortcut）"
    & (Join-Path $root "shortcuts.ps1")
}

Write-Host "`n安装完成。" -ForegroundColor Green
Write-Host "  双击 feed2llm.bat        处理剪贴板里的链接（或把文件拖到它上面）"
Write-Host "  双击 feed2llm-watch.bat  开启剪贴板监听，复制链接即自动处理"
Write-Host "  终端：.\.venv\Scripts\feed2llm https://b23.tv/xxxx"
