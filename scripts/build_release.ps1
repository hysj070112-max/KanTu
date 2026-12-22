<#
.SYNOPSIS
    KanTu（看图器）Windows 发布版一键构建脚本（兼容 Windows PowerShell 5.1）。

.DESCRIPTION
    按顺序自动完成：
    1. 从 kantu/__init__.py 读取唯一版本号（单一版本源）
    2. 清理历史构建目录（build/、dist/、installer/Output/）
    3. 运行全套 pytest 单元测试（离屏模式 QT_QPA_PLATFORM=offscreen）
    4. 运行 PyInstaller 生成单目录产物 dist\KanTu\KanTu.exe，并在隔离无 Python 环境变量下执行六格式自检
    5. 自动查找 Inno Setup 6 编译器 ISCC.exe 生成 KanTu-Setup-<version>-x64.exe（未安装时给出明确下载与安装指引）
    6. 打包便携版压缩包 dist\KanTu-<version>-portable-x64.zip
    7. 计算并输出所有发布产物的 SHA256 校验值（同时写入 dist\SHA256SUMS.txt）
#>

[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$RequireInnoSetup,
    [string]$PytestBaseTemp = "",
    [string]$PyInstallerConfigDir = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$ProjectRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path
Set-Location $ProjectRoot

function Write-StepHeader {
    param([string]$Title)
    Write-Host ""
    Write-Host ("=" * 72) -ForegroundColor Cyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host ("=" * 72) -ForegroundColor Cyan
}

# 定位虚拟环境或当前系统中的 Python 与 PyInstaller
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$VenvPyInstaller = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"

if (Test-Path $VenvPython) {
    $PythonExe = $VenvPython
} else {
    $PyCmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if (-not $PyCmd) {
        throw "未找到 Python 可执行程序，请先创建虚拟环境 .venv 并安装依赖。"
    }
    $PythonExe = $PyCmd.Source
}

if (Test-Path $VenvPyInstaller) {
    $PyInstallerExe = $VenvPyInstaller
} else {
    $PyiCmd = Get-Command pyinstaller.exe -ErrorAction SilentlyContinue
    if (-not $PyiCmd) {
        throw "未找到 pyinstaller.exe，请执行: $PythonExe -m pip install pyinstaller"
    }
    $PyInstallerExe = $PyiCmd.Source
}

# 1. 从单一版本源 kantu/__init__.py 读取版本号
$Version = (& $PythonExe -c "import kantu; print(kantu.__version__)").Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($Version)) {
    throw "无法从 kantu/__init__.py 读取 __version__。"
}

Write-Host "KanTu 发布构建启动 — 目标版本: v$Version" -ForegroundColor Green
Write-Host "项目根目录: $ProjectRoot"

$DistRoot = Join-Path $ProjectRoot "dist"
$BuildRoot = Join-Path $ProjectRoot "build"
$OnedirOut = Join-Path $DistRoot "KanTu"
$InstallerDir = Join-Path $ProjectRoot "installer"
$InstallerOutDir = Join-Path $InstallerDir "Output"
$SetupExeName = "KanTu-Setup-$Version-x64.exe"
$SetupExePath = Join-Path $InstallerOutDir $SetupExeName
$PortableZipName = "KanTu-$Version-portable-x64.zip"
$PortableZipPath = Join-Path $DistRoot $PortableZipName
$Sha256FilePath = Join-Path $DistRoot "SHA256SUMS.txt"

# 2. 清理旧产物
Write-StepHeader "[1/6] 清理历史构建目录与旧产物"
foreach ($Target in @($BuildRoot, $OnedirOut, $PortableZipPath, $SetupExePath, $Sha256FilePath)) {
    if (Test-Path $Target) {
        Write-Host "清理: $Target"
        Remove-Item -Path $Target -Recurse -Force
    }
}
if (-not (Test-Path $DistRoot)) {
    New-Item -ItemType Directory -Path $DistRoot -Force | Out-Null
}

# 3. 运行全套 Pytest 单元测试
if (-not $SkipTests) {
    Write-StepHeader "[2/6] 运行 Pytest 全量自动化测试"
    $PrevQpa = $env:QT_QPA_PLATFORM
    try {
        $env:QT_QPA_PLATFORM = "offscreen"
        $PytestArgs = @("-m", "pytest", "-v")
        if (-not [string]::IsNullOrWhiteSpace($PytestBaseTemp)) {
            $PytestArgs += "--basetemp=$PytestBaseTemp"
        }
        & $PythonExe @PytestArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Pytest 单元测试未通过（退出码: $LASTEXITCODE），已中止打包。"
        }
    } finally {
        if ($null -eq $PrevQpa) {
            Remove-Item Env:\QT_QPA_PLATFORM -ErrorAction SilentlyContinue
        } else {
            $env:QT_QPA_PLATFORM = $PrevQpa
        }
    }
} else {
    Write-StepHeader "[2/6] 已跳过 Pytest 测试 (-SkipTests)"
}

# 4. 执行 PyInstaller 单目录打包并自检
Write-StepHeader "[3/6] 执行 PyInstaller 单目录打包 (build.spec)"
$PrevPyiDir = $env:PYINSTALLER_CONFIG_DIR
try {
    if (-not [string]::IsNullOrWhiteSpace($PyInstallerConfigDir)) {
        $env:PYINSTALLER_CONFIG_DIR = $PyInstallerConfigDir
    }
    $SpecFile = Join-Path $ProjectRoot "build.spec"
    & $PyInstallerExe --noconfirm --clean $SpecFile
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 打包失败（退出码: $LASTEXITCODE）。"
    }
} finally {
    if ($null -eq $PrevPyiDir) {
        Remove-Item Env:\PYINSTALLER_CONFIG_DIR -ErrorAction SilentlyContinue
    } else {
        $env:PYINSTALLER_CONFIG_DIR = $PrevPyiDir
    }
}

$BuiltExe = Join-Path $OnedirOut "KanTu.exe"
if (-not (Test-Path $BuiltExe)) {
    throw "未找到打包输出的可执行文件: $BuiltExe"
}

# 将说明文档及开源许可证（如已存在）随附进发布目录
foreach ($DocName in @("README.md", "LICENSE", "THIRD_PARTY_LICENSES.md")) {
    $DocSrc = Join-Path $ProjectRoot $DocName
    if (Test-Path $DocSrc) {
        Copy-Item -Path $DocSrc -Destination (Join-Path $OnedirOut $DocName) -Force
    }
}

Write-Host "正在隔离无 Python 环境变量模拟纯净机器自检 KanTu.exe（JPG/PNG/GIF/WebP/HEIC/RW2）..." -ForegroundColor Yellow
$VerifyJson = Join-Path $BuildRoot "bundle_verify_report.json"
if (Test-Path $VerifyJson) {
    Remove-Item $VerifyJson -Force
}

$PrevPath = $env:PATH
$PrevPyHome = $env:PYTHONHOME
$PrevPyPath = $env:PYTHONPATH
$PrevQpa2 = $env:QT_QPA_PLATFORM
try {
    # 临时移除 PATH 中所有含 python 或 .venv 的目录，确保完全依赖 _internal 内部打包的 DLL 与插件
    $CleanSegments = $PrevPath.Split(";") | Where-Object {
        ($_ -notmatch "(?i)python") -and ($_ -notmatch "(?i)\.venv")
    }
    $env:PATH = ($CleanSegments -join ";")
    Remove-Item Env:\PYTHONHOME -ErrorAction SilentlyContinue
    Remove-Item Env:\PYTHONPATH -ErrorAction SilentlyContinue
    $env:QT_QPA_PLATFORM = "offscreen"

    $VerifyProc = Start-Process -FilePath $BuiltExe -ArgumentList @("--verify-bundle", $VerifyJson) -Wait -PassThru
    if ($VerifyProc.ExitCode -ne 0 -or (-not (Test-Path $VerifyJson))) {
        $ErrDetail = ""
        if (Test-Path $VerifyJson) {
            $ErrDetail = Get-Content $VerifyJson -Raw -Encoding UTF8
        }
        throw "KanTu.exe 独立格式自检失败（退出码: $($VerifyProc.ExitCode)）`n$ErrDetail"
    }
    $ReportObj = Get-Content $VerifyJson -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $ReportObj.ok) {
        throw "KanTu.exe 自检报告存在失败项: $($ReportObj.errors -join '; ')"
    }
    Write-Host "自检通过！KanTu.exe (v$($ReportObj.version), frozen=$($ReportObj.frozen)) 成功验证 JPG/PNG/GIF/WebP/HEIC/RW2 与全部 Qt 插件。" -ForegroundColor Green
} finally {
    $env:PATH = $PrevPath
    if ($null -ne $PrevPyHome) { $env:PYTHONHOME = $PrevPyHome }
    if ($null -ne $PrevPyPath) { $env:PYTHONPATH = $PrevPyPath }
    if ($null -eq $PrevQpa2) {
        Remove-Item Env:\QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    } else {
        $env:QT_QPA_PLATFORM = $PrevQpa2
    }
}

# 5. 查找 Inno Setup 6 (ISCC.exe) 并构建安装包
Write-StepHeader "[4/6] 查找 Inno Setup 6 (ISCC.exe) 并编译安装包"

function Find-IsccExecutable {
    $SearchList = New-Object System.Collections.Generic.List[string]
    if (-not [string]::IsNullOrWhiteSpace($env:ISCC_PATH)) {
        $SearchList.Add($env:ISCC_PATH)
    }
    $CmdHit = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($CmdHit) {
        $SearchList.Add($CmdHit.Source)
    }
    if (-not [string]::IsNullOrWhiteSpace(${env:ProgramFiles(x86)})) {
        $SearchList.Add((Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"))
    }
    if (-not [string]::IsNullOrWhiteSpace($env:ProgramFiles)) {
        $SearchList.Add((Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"))
    }
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $SearchList.Add((Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"))
    }

    $UninstallRoots = @(
        "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
    )
    foreach ($RootKey in $UninstallRoots) {
        if (Test-Path $RootKey) {
            Get-ChildItem $RootKey -ErrorAction SilentlyContinue | ForEach-Object {
                $Prop = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
                if ($Prop -and ($Prop.PSObject.Properties.Name -contains "DisplayName") -and ($Prop.DisplayName -match "Inno Setup 6")) {
                    if (($Prop.PSObject.Properties.Name -contains "InstallLocation") -and (-not [string]::IsNullOrWhiteSpace($Prop.InstallLocation))) {
                        $SearchList.Add((Join-Path $Prop.InstallLocation "ISCC.exe"))
                    }
                }
            }
        }
    }

    foreach ($Candidate in $SearchList) {
        if ((-not [string]::IsNullOrWhiteSpace($Candidate)) -and (Test-Path $Candidate)) {
            return (Resolve-Path $Candidate).Path
        }
    }
    return $null
}

$IsccExe = Find-IsccExecutable
$ReleaseFiles = New-Object System.Collections.Generic.List[string]

if ($null -ne $IsccExe) {
    Write-Host "已找到 Inno Setup 编译器: $IsccExe" -ForegroundColor Green
    $IssScript = Join-Path $InstallerDir "kantu.iss"
    & $IsccExe "/DMyAppVersion=$Version" $IssScript
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup 编译失败（退出码: $LASTEXITCODE）。"
    }
    if (-not (Test-Path $SetupExePath)) {
        throw "Inno Setup 编译完成但未找到输出文件: $SetupExePath"
    }
    Write-Host "安装包生成成功: $SetupExePath" -ForegroundColor Green
    $ReleaseFiles.Add($SetupExePath)
} else {
    $InstallTip = @(
        "未在当前系统中检测到 Inno Setup 6 (ISCC.exe)，本次构建暂跳过生成 $SetupExeName。",
        "请按以下任一方式安装 Inno Setup 6 后重新运行本脚本即可生成安装包：",
        "  方式一（推荐 · Winget 一键安装）：winget install --id JRSoftware.InnoSetup -e",
        "  方式二（官方下载页面）：https://jrsoftware.org/isdl.php （下载 innosetup-6.x.x.exe 默认安装即可，无需配置 PATH）"
    ) -join "`n"

    if ($RequireInnoSetup) {
        throw $InstallTip
    }
    Write-Warning $InstallTip
}

# 6. 压缩便携版 ZIP (KanTu-<version>-portable-x64.zip)
Write-StepHeader "[5/6] 打包免安装便携版压缩包 ($PortableZipName)"
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
    $OnedirOut,
    $PortableZipPath,
    [System.IO.Compression.CompressionLevel]::Optimal,
    $true
)
if (-not (Test-Path $PortableZipPath)) {
    throw "便携版 ZIP 创建失败: $PortableZipPath"
}
Write-Host "便携版生成成功: $PortableZipPath" -ForegroundColor Green
$ReleaseFiles.Add($PortableZipPath)

# 7. 输出并保存 SHA256 校验值
Write-StepHeader "[6/6] 计算并输出发布产物 SHA256 校验值"
$ShaLines = New-Object System.Collections.Generic.List[string]
foreach ($Artifact in $ReleaseFiles) {
    $HashObj = Get-FileHash -Path $Artifact -Algorithm SHA256
    $LowerHash = $HashObj.Hash.ToLowerInvariant()
    $FileName = Split-Path -Leaf $Artifact
    $SizeMB = [math]::Round(((Get-Item $Artifact).Length / 1MB), 2)
    $Line = "$LowerHash  $FileName"
    $ShaLines.Add($Line)
    Write-Host ("  {0,-36} ({1,6} MB)  SHA256: {2}" -f $FileName, $SizeMB, $LowerHash) -ForegroundColor White
}

[System.IO.File]::WriteAllLines($Sha256FilePath, $ShaLines, (New-Object System.Text.UTF8Encoding($false)))
Write-Host ""
Write-Host "SHA256 校验文件已写入: $Sha256FilePath" -ForegroundColor Green
Write-Host "发布构建流程完成！" -ForegroundColor Green
