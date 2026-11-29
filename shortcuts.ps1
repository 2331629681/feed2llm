<#
在桌面创建 feed2llm 快捷方式（可重复运行，已有的会覆盖更新）

    powershell -ExecutionPolicy Bypass -File shortcuts.ps1

  feed2llm 转Markdown  双击：处理剪贴板里的链接/文件，或手动粘贴；把文件拖到图标上直接处理
  feed2llm 剪贴板监听  双击：开着窗口，在任意 App 里复制链接就自动处理
#>
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Add-Type -AssemblyName System.Drawing

# ---------- 图标：圆角方块 + "MD"，多尺寸 PNG 打包成 .ico ----------
function New-IconPng([int]$size, [string]$color, [bool]$badge) {
    $bmp = New-Object System.Drawing.Bitmap $size, $size
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = "AntiAlias"
    $g.TextRenderingHint = "AntiAliasGridFit"
    $g.Clear([System.Drawing.Color]::Transparent)
    $r = [Math]::Max(2, [int]($size * 0.22))
    $d = $r * 2
    $w = $size - 1
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $path.AddArc(0, 0, $d, $d, 180, 90)
    $path.AddArc($w - $d, 0, $d, $d, 270, 90)
    $path.AddArc($w - $d, $w - $d, $d, $d, 0, 90)
    $path.AddArc(0, $w - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    $g.FillPath((New-Object System.Drawing.SolidBrush ([System.Drawing.ColorTranslator]::FromHtml($color))), $path)

    $font = New-Object System.Drawing.Font "Segoe UI", ([float]($size * 0.40)), ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.Alignment = "Center"; $fmt.LineAlignment = "Center"
    $rect = New-Object System.Drawing.RectangleF 0, ([float](-$size * 0.02)), $size, $size
    $g.DrawString("MD", $font, [System.Drawing.Brushes]::White, $rect, $fmt)
    # 下方一条横线，像"文本"
    $pen = New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(200, 255, 255, 255)), ([float][Math]::Max(1, $size * 0.06))
    $g.DrawLine($pen, [float]($size * 0.26), [float]($size * 0.76), [float]($size * 0.74), [float]($size * 0.76))
    if ($badge) {
        # 监听版：右上角一个白圈绿点
        $b = [float]($size * 0.34)
        $g.FillEllipse([System.Drawing.Brushes]::White, [float]($size - $b - 1), 1, $b, $b)
        $in = $b * 0.55
        $g.FillEllipse((New-Object System.Drawing.SolidBrush ([System.Drawing.ColorTranslator]::FromHtml("#22C55E"))),
            [float]($size - 1 - $b / 2 - $in / 2), [float](1 + $b / 2 - $in / 2), $in, $in)
    }
    $g.Dispose()
    $ms = New-Object IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    return , $ms.ToArray()
}

function New-Ico([string]$file, [string]$color, [bool]$badge) {
    $sizes = 16, 24, 32, 48, 64, 256
    $pngs = foreach ($s in $sizes) { , (New-IconPng $s $color $badge) }
    $out = New-Object IO.MemoryStream
    $bw = New-Object IO.BinaryWriter $out
    $bw.Write([UInt16]0); $bw.Write([UInt16]1); $bw.Write([UInt16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    for ($i = 0; $i -lt $sizes.Count; $i++) {
        $s = $sizes[$i]
        $dim = if ($s -ge 256) { 0 } else { $s }   # 256 在 ICO 目录里记作 0
        $bw.Write([byte]$dim); $bw.Write([byte]$dim); $bw.Write([byte]0); $bw.Write([byte]0)
        $bw.Write([UInt16]1); $bw.Write([UInt16]32)
        $bw.Write([UInt32]$pngs[$i].Length); $bw.Write([UInt32]$offset)
        $offset += $pngs[$i].Length
    }
    foreach ($p in $pngs) { $bw.Write($p) }
    $bw.Flush()
    [IO.File]::WriteAllBytes($file, $out.ToArray())
}

$assets = Join-Path $root "assets"
New-Item -ItemType Directory -Force $assets | Out-Null
$icoMain = Join-Path $assets "feed2llm.ico"
$icoWatch = Join-Path $assets "feed2llm-watch.ico"
New-Ico $icoMain "#2563EB" $false
New-Ico $icoWatch "#7C3AED" $true

# ---------- 快捷方式 ----------
$desktop = [Environment]::GetFolderPath("Desktop")
$shell = New-Object -ComObject WScript.Shell
$links = @(
    @{ Name = "feed2llm 转Markdown"; Target = "feed2llm.bat"; Icon = $icoMain;
       Desc = "双击处理剪贴板里的链接或文件；也可把视频、音频、字幕、聊天记录文件拖到这个图标上" },
    @{ Name = "feed2llm 剪贴板监听"; Target = "feed2llm-watch.bat"; Icon = $icoWatch;
       Desc = "开着窗口，在任意 App 里复制分享链接就自动转成 Markdown 并写回剪贴板" }
)
foreach ($l in $links) {
    $lnkPath = Join-Path $desktop ($l.Name + ".lnk")
    $lnk = $shell.CreateShortcut($lnkPath)
    $lnk.TargetPath = Join-Path $root $l.Target
    $lnk.WorkingDirectory = $root
    $lnk.IconLocation = "$($l.Icon),0"
    $lnk.Description = $l.Desc
    $lnk.Save()
    Write-Host "    已创建 $lnkPath"
}
