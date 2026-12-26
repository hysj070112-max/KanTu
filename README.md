# KanTu（看图器）

一款风格和交互参考 **PotPlayer** 的高性能 Windows 本地图片与漫画查看器，基于 **Python 3.11+ & PySide6** 构建。核心聚焦于**“打开快、切图顺、功能全”**的纯粹本地看图体验：冷启动 < 1 秒、零 UI 线程 I/O 阻塞、512MB LRU 内存预解码缓存、万图目录虚拟化秒开、LibRaw 三阶段渐进式真实 RAW 解码、RAW+JPG 同名成对联动、双图同步缩放 AB 细节对比、无损标星选片与 XMP 侧车、ICC 广色域色彩管理、免解压 ZIP/CBZ/7Z/CB7/RAR/CBR 双页漫画浏览、完整分级右键菜单与屏幕 OSD 叠加提示。

---

## English Overview

**KanTu** is a fast, keyboard-driven, PotPlayer-inspired local image, camera RAW, and manga viewer for Windows built with **Python 3.11+ and PySide6**.

* **Pure Viewing Performance**: Sub-second cold start, zero UI-thread I/O, background directional preloading with a byte-bounded 512 MB LRU RAM cache, and virtualized playlist/filmstrip views with two-tier (RAM + sharded disk) thumbnail caching capable of opening 10,000-image folders smoothly.
* **True Camera RAW, ICC Color Management & Photographer Culling**: Progressive 3-stage **LibRaw** sensor decoding (`RW2`, `CR2`, `CR3`, `NEF`, `ARW`, `DNG`, `ORF`, `RAF`), **RAW+JPG Pair Mode** (`Alt+G` / `G` instant swap + linked Delete/Rename/Quick-Sort), **Synchronized Split-View AB Compare** (`B` / `Shift+B` pinned reference), **Non-Destructive 1–5★ Rating & Optional XMP Sidecar**, and **ICC Wide-Gamut Color Management** (`Display P3` / `AdobeRGB` → `sRGB`).
* **Zero-Extraction Manga Mode**: Stream `.zip` / `.cbz` / `.7z` / `.cb7` / `.rar` / `.cbr` archives directly in memory with Dual-Page spread layout (Left-to-Right or Japanese Right-to-Left), wide-spread auto-solo detection, interactive pixel Loupe (`Z` / Middle-Click), RGB/Luminance Histogram, and full PotPlayer-style hierarchical right-click menus.

---

## 界面预览（Screenshots）

### 双页同屏对比（左：直出 JPG vs 右：LibRaw 真实 RAW 解码）· 顶部 OSD · 底部悬浮控制栏

![双页并排对比 JPG 与 LibRaw 真实 RAW 解码](docs/screenshots/dual_page_jpg_vs_raw.jpg)

### 直方图 / EXIF 信息面板与类 PotPlayer 分级右键菜单

| RGB/亮度直方图 · RAW 来源与 EXIF | 分级右键菜单 · 面板与视图控制 | 轻量文件操作与快速分拣菜单 |
| :---: | :---: | :---: |
| ![RAW 直方图与 EXIF 面板](docs/screenshots/raw_histogram_exif.png) | ![分级右键菜单与面板控制](docs/screenshots/context_menu_panels.jpg) | ![轻量文件管理与快速分拣](docs/screenshots/context_menu_file_ops.jpg) |

---

## 核心特性

* **极速浏览与高性能并发架构**
  * **双轨冷启动**：在万张图片目录中打开单图时，第 0 毫秒立即解码当前目标图上屏，同时后台异步扫描全目录并归位预加载，首图呈现无需等待目录枚举。
  * **四线程池隔离 + 512MB LRU 内存缓存**：按浏览方向优先预解码当前图前后各 2 张；快速连按方向键时通过递增 `generation` 自动丢弃过期解码结果，松手即呈现最新画面。
  * **超大图片防爆内存（20000×20000 级）**：首屏快速呈现 4096px 总览图，放大停顿后按需解码当前视口高清局部切片（ROI）无缝叠加。
  * **虚拟化面板 + 两级缩略图缓存**：播放列表与底部缩略图条采用 `QListView` + 自绘 `QStyledItemDelegate`（零逐图 `QWidget`），配合 L1 内存 + L2 分片磁盘缓存（`%LOCALAPPDATA%\KanTu\thumbnails`），滚动时仅加载可见项。
* **全格式覆盖、三阶段真实 RAW 解码与免解压漫画模式**
  * **常规与专业格式**：`JPG/JPEG`、`PNG`、`BMP`、`GIF`（多帧播放/暂停/双向逐帧/0.25x~4x 变速）、`WebP`（含动图）、`TIFF`（含多页翻页）、`ICO`、`SVG`（矢量高清渲染）、`TGA`、`PSD`（合成图只读）、`HEIC/HEIF/AVIF`（`pillow-heif`）。
  * **相机 RAW 三阶段渐进解码 + RAW+JPG 成对联动**：兼容松下 `RW2`、佳能 `CR2/CR3`、尼康 `NEF`、索尼 `ARW`、`DNG`、奥林巴斯 `ORF`、富士 `RAF` 等；开启成对模式（`Alt+G`）后自动折叠同目录同名 `RAW+JPG`，按 `G` 原地保持缩放焦点瞬切 `RAW ↔ JPG`，删除/重命名/分拣同步作用于两文件。
  * **ICC 广色域色彩管理（`Alt+I`）**：工作线程自动识别并转换 `Display P3`、`AdobeRGB`、`ProPhoto RGB` 及 `CMYK ICC` 至 `sRGB` 显示，消除发灰或过饱和偏色。
  * **ZIP / CBZ / 7Z / CB7 / RAR / CBR 免解压漫画模式**：零临时文件落盘内存流式解码（内置 `zipfile` + 7-Zip CLI + Windows 原生 `libarchive` 多级自动适配）；支持**双页并排阅读**（从左到右 / 日漫从右到左、宽幅跨页大图自动单页独占、`Shift+←/→` 单页微调对齐）。
* **专业检视辅助与类 PotPlayer 交互**
  * **双视口同步缩放/平移 AB 细节对比（`B` / `Shift+B`）**：左右独立视口放大至 200%+ 拖拽时双向实时同步归一化视野坐标与等效放大倍率；支持自动对比 `RAW vs JPG`，或按 `Shift+B` 锁定基准图 A，连拍挑最清晰一张一步到位。
  * **无损标星选片与 XMP 侧车互通（`M` / `Ctrl+Shift+1~5`）**：绝不修改原图文件，支持按星级筛选/排序、缩略图金色星标、可选同步标准 `.xmp` 侧车（互通 Lightroom / Bridge），以及一键批量复制/移动全部已标星图片（含配对 RAW）到目标目录。
  * **完整分级右键菜单**：所有核心功能与当前快捷键均可从右键菜单一键触达。
  * **局部高清放大镜与像素取色器**：按住 `Z` 键或鼠标中键即时浮现像素级放大镜与中心十字准星（`Shift+Z` 锁定常驻），实时显示原图 `(X, Y)` 坐标、`RGB` 与 `#HEX` 色值（`C` 键常驻拾色胶囊，`Alt+C` 复制 `#HEX`）。
  * **256 阶 RGB/亮度直方图与 EXIF 面板**：异步展示相机、镜头、光圈、快门、ISO、等效焦距、拍摄时间、GPS 及 RAW 显示来源（双击任意行即可复制）；按 `Tab` 在画面左上角开关简要信息 OSD。
  * **四区自由拖拽/收起与布局记忆**：左侧懒加载目录树（`F5`）、右侧播放列表/信息双标签面板（`F6`）、底部自动居中缩略图条（`F7`）与悬浮自动隐藏控制栏；支持全屏、无边框迷你模式（`Alt+Enter`）、窗口置顶（`Ctrl+T`）及深/浅双主题。
* **纯粹看图与轻量文件分拣**
  * 不做有损图像编辑，仅保留高频看图管理：删除到回收站（`Delete`）、预选主文件名的安全重命名（`F2`）、复制到/移动到（记住常用目录 + `Alt+1~9` 九槽位快速挑图分拣）、严格防覆盖原图的“旋转后视图另存为”（`Ctrl+S`）、设为桌面壁纸、资源管理器定位。
  * 免管理员权限的当前用户注册表（`HKCU`）一键文件关联，以及基于命名管道的单实例运行。

---

## RAW 两种显示模式说明

相机拍摄的 RAW 文件中同时包含两部分数据：① **原始传感器 Bayer/X-Trans 数据**；② **机身按照片风格（锐化、对比度、色彩预设）渲染生成的内嵌 JPEG 预览图**。KanTu 同时提供两种模式，可通过 **`右键菜单 -> 📷 RAW 显示方式`** 或 **`设置 -> 显示`** 随时原地无损切换对比：

| 对比维度 | 真实 RAW 解码（LibRaw · 默认模式） | 相机内嵌预览（最快 · 机内风格） |
|---|---|---|
| **解码数据源** | 调用 `LibRaw` (`rawpy.postprocess`) 直接去马赛克解码原始传感器数据 | 读取 RAW 文件头部内嵌的机身渲染 JPEG 预览图 |
| **画面观感** | 纯净还原传感器动态范围，不套用机身锐化与色彩风格，观感接近 Windows“照片”应用 | 与相机直出 JPG 几乎完全一致，保留机内色彩预设、锐度与对比度 |
| **加载与切图体验** | **三阶段渐进显示**：① 10ms 内嵌图先行占位（提示 `RAW 解码中…`）→ ② 后台半尺寸真实解码无闪烁替换 → ③ **仅当缩放到 ≥100% 或使用放大镜时**后台执行全尺寸 AHD 1:1 精解 | 毫秒级一步直接呈现（极低 CPU 占用，适合超高速初筛废片） |
| **可调参数** | 支持切换 **相机白平衡 / 自动白平衡**、**自动亮度（开 / 关）** | 固定为拍摄时机身烘焙效果 |
| **信息与 OSD 标注** | `RAW · LibRaw 解码（半尺寸）` / `RAW · LibRaw 解码（全尺寸）` | `RAW · 相机内嵌预览` |

> **提示**：底部缩略图条默认使用内嵌预览以保证百张 RAW 目录毫秒级滑出缩略图；如需缩略图也统一按真实解码渲染，可在 `设置 -> 缩略图` 或右键菜单中勾选 **“缩略图也使用真实解码”**。

---

## 下载与安装

前往本仓库的 [**Releases**](../../releases) 页面下载最新版本：

1. **Windows 安装版（推荐）**：`KanTu-Setup-1.2.1-x64.exe`
   * 支持简体中文与英文安装界面。
   * 默认按**当前用户免管理员权限安装**（`%LOCALAPPDATA%\Programs\KanTu`），也可在启动弹窗中选择“为所有用户安装”。
   * 安装过程中可按需勾选创建桌面快捷方式与关联常见图片/RAW/CBZ/CB7/CBR 格式（写入 `HKCU`）。
2. **Windows 绿色便携版**：`KanTu-1.2.1-portable-x64.zip`
   * 解压至任意目录，双击 `KanTu\KanTu.exe` 即可运行，无需安装 Python。

---

## 默认快捷键速查表（全部支持在设置中可视化录制修改）

| 操作功能 | 默认按键 |
|---|---|
| 打开图片或漫画包 (ZIP/CBZ/7Z/CB7/RAR/CBR) / 打开文件夹 | `Ctrl+O` / `Ctrl+Shift+O` |
| 上一张 / 下一张 | `←` / `→`，`PageUp` / `PageDown`，鼠标滚轮 |
| 第一张 / 最后一张 | `Home` / `End` |
| 上一个 / 下一个文件夹（或相邻漫画卷） | `Ctrl+PageUp` / `Ctrl+PageDown` |
| 全屏切换 / 退出全屏或关闭 | `Enter`、`F11`、左键双击 / `Esc` |
| 无边框迷你模式 / 窗口置顶 | `Alt+Enter` / `Ctrl+T` |
| 放大 / 缩小 / 100% 原始大小 / 适应窗口 | `+`(`=`) / `-` / `1` / `0`（`Ctrl+滚轮` 鼠标中心缩放） |
| 向左旋转 90° / 向右旋转 90° / 水平翻转 / 垂直翻转 | `Ctrl+←` / `Ctrl+→` / `H` / `V` |
| 幻灯片开始或暂停 | `Space` |
| 动图暂停或播放 / 逐帧后退或 TIFF 上一页 / 逐帧前进或下一页 | `P` / `[` / `]` |
| 双页并排漫画模式 / 切换左→右与右→左方向 / 单页微调对齐 | `D` / `Shift+D` / `Shift+←`、`Shift+→` |
| 双图同步缩放 AB 细节对比 / 锁定或解锁基准图 A | `B` / `Shift+B` |
| RAW+JPG 同名成对联动开关 / 原地切换 RAW ↔ JPG | `Alt+G` / `G` |
| 快速标记或取消精选星标 ★ / 评为 1~5 星 / 清除星级 | `M` / `Ctrl+Shift+1` ~ `5` / `Alt+0` |
| 开关 ICC 广色域色彩管理（Display P3 / AdobeRGB → sRGB） | `Alt+I` |
| 局部放大镜（按住临时显示 / 锁定常驻） | 按住 `Z` 或按住鼠标中键 / `Shift+Z` |
| 光标像素坐标与拾色胶囊 / 复制光标处 `#HEX` 色值 | `C` / `Alt+C` |
| 画面简要信息 OSD / 右侧 EXIF+直方图标签页 | `Tab` / `I` |
| 显示或隐藏：文件目录树 / 右侧面板 / 底部缩略图条 | `F5` / `F6` / `F7` |
| 删除到回收站 / 重命名 / 复制到 / 移动到 / 旋转视图另存为 | `Delete` / `F2` / `Ctrl+Shift+V` / `Ctrl+M` / `Ctrl+S` |
| 快速分拣槽位 1 ~ 9 | `Alt+1` ~ `Alt+9` |
| 复制当前图片到剪贴板 / 复制文件路径 | `Ctrl+C` / `Ctrl+Shift+C` |
| 打开设置对话框 | `Ctrl+,` / `F10` |

---

## 从源码运行（Windows PowerShell 5.1+）

```powershell
# 1. 克隆仓库并进入项目目录
git clone https://github.com/hysj070112-max/KanTu.git
cd KanTu

# 2. 创建 Python 3.11+ 虚拟环境并安装运行时依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. 启动程序（可直接传入图片、文件夹或 .zip/.cbz 漫画包路径）
.\.venv\Scripts\python.exe -m kantu.main
.\.venv\Scripts\python.exe -m kantu.main "path\to\photo.RW2"
.\.venv\Scripts\python.exe -m kantu.main "path\to\manga_vol01.cbz"
```

如需运行自动化测试套件：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -v
```

---

## 构建 Windows 安装包与便携版

1. 安装开发与打包依赖：`.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`
2. 安装 **Inno Setup 6**：运行 `winget install --id JRSoftware.InnoSetup -e` 或前往 https://jrsoftware.org/isdl.php 下载安装。
3. 在项目根目录执行一键发布构建脚本（兼容 Windows PowerShell 5.1）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_release.ps1
```

脚本将依次自动完成：清理旧目录 → 运行全套 `pytest` 测试 → `PyInstaller` 打包并执行无 Python 环境六格式自检 → 调用 `ISCC.exe` 编译 `installer\Output\KanTu-Setup-1.2.1-x64.exe` → 压缩生成 `dist\KanTu-1.2.1-portable-x64.zip` → 输出 `dist\SHA256SUMS.txt` 校验文件。

---

## 常见问题（FAQ）

### 1. 运行安装包或 `KanTu.exe` 时，Windows SmartScreen 弹出“Windows 已保护你的电脑 / 未知发布者”怎么办？
* **原因**：KanTu 是个人与开源社区免费发布的开源软件，未购买每年数千元的商业 EV 代码签名证书，因此新发布的 `.exe` 在累积足够下载信誉前会触发 Windows Defender SmartScreen 的常规未签名提示。
* **解决方法**：
  1. 可先核对下载文件的 `SHA256` 是否与 GitHub Release 页中的 `SHA256SUMS.txt` 完全一致；
  2. 在弹窗中点击 **“更多信息（More info）”** → 点击 **“仍要运行（Run anyway）”** 即可正常安装或启动；你也可以直接从本仓库源码自行运行或打包。

### 2. 为什么打开同一张 RAW 照片，跟相机屏幕或某些快看软件里的色彩/对比度不一样？
* 这是正常现象。KanTu 默认开启 **LibRaw 真实 RAW 解码**，展示的是未叠加相机机内“照片风格/胶片模拟/机内锐化”的原始传感器线性洗印画面（与 Windows 自带“照片”应用一致）。如果你希望直接查看机内直出风格，只需在画面上 **右键 -> `📷 RAW 显示方式` -> `相机内嵌预览`** 即可一键切换。

### 3. 配置文件和缩略图缓存在哪里？重装系统如何备份自定义快捷键？
* 配置文件（含自定义快捷键、收藏夹书签、快速分拣槽位、面板布局）：`%APPDATA%\KanTu\config.json`
* 缩略图磁盘缓存：`%LOCALAPPDATA%\KanTu\thumbnails`（可随时在 `设置 -> 缩略图` 中更改路径或一键清空）。
* 只需备份 `config.json` 即可完整迁移所有个人设置。

---

## 开源许可证（License）

* 本项目基于 **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)** 开源发布，版权归 `KanTu contributors` 所有，详见 [LICENSE](LICENSE)。
* 打包附带的第三方开源依赖组件许可证声明详见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
