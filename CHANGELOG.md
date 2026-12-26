# Changelog

All notable changes to **KanTu（看图器）** are documented in this file.

---

## [1.2.1] - 2026-12-26

### Fixed & Improved (AB Split-View Comparison)
* **Solid Center Black Divider Bar (`CompareSplitter`)**: Upgraded AB Split-View Compare (`B` key / `AB对比` button) with an unmistakable `8px` solid pure-black center bar separating Left `[A]` and Right `[B]` into two strictly clipped independent viewports, preventing zoomed photos from ever visually stitching together.
* **Clean Dual-Page → AB Compare Transition**: Fixed a bug where switching directly from Dual-Page Manga Mode (`D`) into AB Compare (`B`) left the primary canvas displaying a stitched spread until the next image change.
* **Bidirectional Zoom/Rotation/Loupe Sync & Smart RAW+JPG Stepping**: Zooming from Right Viewport B now updates the title bar and control bar zoom percentage live; rotation/flip (`Ctrl+←/→`, `H`, `V`) mirrors to both panes; holding `Z` activates the Magnifier Loupe on whichever pane the cursor hovers over; and pressing `←`/`→` in AB Compare automatically steps by 2 when adjacent files share the same stem (e.g., `P1011756.JPG` + `P1011756.RW2`).

---

## [1.2.0] - 2026-12-26

### Added
* **RAW + JPG Same-Stem Pair Mode (`Alt+G` / `G`)**:
  * Fold same-directory, same-stem camera RAW (e.g. `.RW2`/`.ARW`/`.CR3`/`.NEF`/`.DNG`) + `.JPG` pairs into a single logical shot with `[JPG+RAW]` / `[RAW+JPG]` badges in the Playlist, Thumbnail Strip, Title Bar, and Tab OSD.
  * Press `G` to swap `JPG ↔ RAW` in-place while preserving exact zoom magnification, pan position, and rotation with zero flicker.
  * Linked file management: Recycle Bin deletion (`Delete`), stem-preserving Rename (`F2`, with transactional rollback on conflict), Copy/Move, Quick-Sort slots (`Alt+1`–`Alt+9`), and Star Ratings automatically apply to both paired files together.
* **Synchronized Split-View AB Detail Comparison (`B` / `Shift+B`)**:
  * Dual independent side-by-side `ImageView` viewports where zooming (mouse wheel, `+`/`-`, `1`, `0`) and panning on either side instantaneously synchronizes the opposite viewport's normalized `(X, Y)` center and equivalent framing magnification—even across different resolutions.
  * Automatically compares `JPG vs RAW` on folded pairs, or press `Shift+B` to pin Reference Image A while cycling burst candidates B with `←`/`→`.
* **Non-Destructive Star Rating (1–5 ★) & Pick Basket + Optional XMP Sidecar**:
  * Rate photos (`M` to toggle 5★ Pick, `Ctrl+Shift+1`–`5` for 1–5★, `Alt+0` to clear) without ever modifying original image binaries; persisted atomically in `%APPDATA%\KanTu\ratings.json`.
  * Optional standard Adobe `.xmp` sidecar sync (`<xmp:Rating>`, preserving existing Lightroom/CameraRaw tags) for seamless Lightroom Classic / Bridge interoperability.
  * Gold star badges on Thumbnail Strip & Playlist rows, star filter dropdown (`≥1★`–`5★`), `Sort by Star Rating`, and asynchronous batch Copy/Move export of rated photos (including paired RAW companions).
* **ICC Wide-Gamut Color Management (`Alt+I`)**:
  * Background worker-thread ICC profile detection and conversion (`Display P3`, `Adobe RGB`, `ProPhoto RGB`, `CMYK ICC` → `sRGB`) via Qt `QColorSpace` and Pillow `ImageCms` (LittleCMS2), with cache-key isolation and live ICC profile reporting in the Info Panel & Tab OSD.
* **Expanded Zero-Temp-File Manga Archive Streaming (`.7z` / `.cb7` / `.rar` / `.cbr`)**:
  * Extended `kantu/core/archive.py` beyond `.zip`/`.cbz` with a 4-tier in-memory streaming backend (ZIP magic-byte detection for misnamed `.cbr`/`.cb7`, 7-Zip CLI `-sccUTF-8 -so`, optional `py7zr`/`rarfile`, and Windows built-in `bsdtar`/`libarchive`), complete with `CREATE_NO_WINDOW` silence, a 24 MB member-bytes micro-cache, and `HKCU`/installer `.cb7` & `.cbr` file associations.

---

## [1.1.0] - 2026-12-22

### Fixed & Improved (RAW Decoding)
* **True LibRaw Sensor Decoding by Default**: Changed the default camera RAW pipeline (`RW2`, `CR2`, `CR3`, `NEF`, `ARW`, `DNG`, `ORF`, `RAF`, etc.) from displaying camera-styled embedded JPEG previews to real `LibRaw` (`rawpy.postprocess`) sensor demosaicing (`ColorSpace.sRGB`, 8-bit, `DemosaicAlgorithm.AHD`, camera white balance, and optional auto-brightness), closely matching the natural sensor rendition of Windows Photos.
* **3-Stage Flicker-Free Progressive RAW Pipeline**:
  1. Instant (<15 ms) embedded preview placeholder with `RAW 解码中…` status badge;
  2. Background `half_size=True` real LibRaw decode with seamless in-place buffer replacement (preserving active zoom, pan, and rotation);
  3. On-demand full-resolution 1:1 AHD decode triggered strictly when zooming to `>= 100%` or activating the Magnifier Loupe (`Z` / Middle-Click / `Shift+Z`).
* **Orientation Double-Rotation Fix**: Delegated RAW sensor orientation directly to LibRaw without redundant post-rotation, and added pre-rotated aspect ratio guards for embedded previews across vertical RAW shots.
* **Versioned Cache Invalidation**: Added decoder protocol version (`raw_v2`) and RAW display/white-balance/brightness signatures to both the 512 MB RAM LRU cache and sharded disk thumbnail SHA-256 keys, automatically invalidating stale v1.0.0 previews.
* **Accurate Histogram & Pixel Picker on RAW**: Ensured the 256-bin RGB/Luminance histogram and `(X, Y)` / `#HEX` pixel color picker sample strictly from the real LibRaw-decoded image rather than temporary placeholders.

### Added
* **RAW Display Mode Quick Switch**: Added **真实 RAW 解码 / 相机内嵌预览**, **Camera / Auto White Balance**, **Auto Brightness**, and **Use True Decode for RAW Thumbnails** options in both `Settings -> Display / Thumbnail` and the right-click `📷 RAW 显示方式` submenu.
* **Source Attribution in Info Panel & Tab OSD**: Clearly displays `RAW · LibRaw 解码（半尺寸）`, `RAW · LibRaw 解码（全尺寸）`, or `RAW · 相机内嵌预览`.
* **Windows Installer & Release Automation**: Added bilingual (Simplified Chinese & English) non-admin Inno Setup 6 installer script (`installer/kantu.iss` + `installer/ChineseSimplified.isl`), frozen bundle 6-format self-verification (`--verify-bundle`), and PowerShell 5.1 one-click build script (`scripts/build_release.ps1`) producing `KanTu-Setup-1.1.0-x64.exe`, `KanTu-1.1.0-portable-x64.zip`, and `SHA256SUMS.txt`.
* **PyInstaller Size Optimization**: Trimmed unused Qt/QML/PDF/software-GL modules, reducing portable archive size to ~53 MB.

---

## [1.0.0] - 2026-12-20

### Added
* **PotPlayer-Style Dark/Light Minimalist UI**: Four resizable & collapsible panels (lazy-loaded Folder Tree with Bookmarks, main hardware-accelerated `QGraphicsView` canvas with floating auto-hide Control Bar & mouse-transparent OSD, virtualized Playlist / EXIF+Histogram dual-tab side panel, and auto-centering virtualized Thumbnail Strip) with full layout persistence.
* **High-Performance Async Engine**: Dual-track cold start (<1 s), directional neighbor preloading, 512 MB byte-bounded LRU memory cache, two-tier L1 RAM + L2 256-bucket sharded disk thumbnail cache, generation-based task cancellation, and on-demand high-res ROI tile loading for huge (`20000×20000`+) images.
* **Rich Format & Media Support**: `JPG`, `PNG`, `BMP`, animated `GIF`/`WebP`/`APNG` (play/pause, frame-by-frame stepping, `0.25x`–`4x` speed), multi-page `TIFF`, `SVG`, `ICO`, `TGA`, `PSD`, plus optional `HEIC`/`AVIF` (`pillow-heif`) and camera `RAW` (`rawpy`).
* **Zero-Extraction Manga Mode**: Direct `.zip` / `.cbz` archive streaming in memory, Dual-Page spread mode (LTR & Japanese RTL), automatic single-page display for wide spreads, and `Shift+←/→` single-page alignment stepping.
* **Inspection Tools**: Hold-`Z` / Middle-Click Magnifier Loupe (`2x`–`16x`) with crosshair, live pixel `(X, Y)` & `RGB`/`#HEX` HUD (`C` / `Alt+C`), asynchronous EXIF + decimal GPS inspector, and interactive 256-bin RGB/Luminance histogram.
* **Lightweight File Operations & System Integration**: Recycle Bin deletion (`send2trash`), stem-preselected safe rename (`F2`), collision-safe Copy/Move with 9 customizable Quick-Sort slots (`Alt+1`–`Alt+9`), non-destructive Save Rotated View As (`Ctrl+S`), Set Desktop Wallpaper, single-instance Named Pipe IPC, visual shortcut recorder with conflict resolution, and admin-free `HKCU` file associations.
