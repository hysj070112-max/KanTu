# Third-Party Licenses & Notices

KanTu is licensed under the **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)** (`Copyright (C) 2026 KanTu contributors`; see [LICENSE](LICENSE)).

KanTu depends on the following open-source libraries. When distributed as a packaged Windows binary (installer or portable archive), their compiled dynamic libraries and Python modules are bundled in accordance with their respective license terms (all compatible with `GPL-3.0-or-later`).

---

## 1. PySide6 / Qt for Python & Shiboken6

* **Project**: [Qt for Python (PySide6)](https://wiki.qt.io/Qt_for_Python)
* **Copyright**: Copyright (C) The Qt Company Ltd. and other contributors.
* **License**: **GNU Lesser General Public License v3.0 (LGPL-3.0-only)** (dynamically linked via `.dll` / `.pyd` files in `_internal/PySide6/`).
* **Source Code & Relinking Notice**: Users may inspect, replace, or relink the dynamically loaded Qt shared libraries (`Qt6*.dll`) under `_internal/PySide6/`. Official Qt source code is available at https://download.qt.io/official_releases/qt/ and https://code.qt.io/.
* **License Text**: https://www.gnu.org/licenses/lgpl-3.0.html

---

## 2. Pillow (PIL Fork)

* **Project**: [Pillow](https://python-pillow.org/)
* **Copyright**: Copyright (c) 1997-2011 by Secret Labs AB; Copyright (c) 1995-2011 by Fredrik Lundh and contributors; Copyright (c) 2010-2026 by Jeffrey A. Clark and contributors.
* **License**: **MIT-CMU License** (Historical Permission Notice and Disclaimer).
* **License Text**: https://github.com/python-pillow/Pillow/blob/main/LICENSE

---

## 3. rawpy & LibRaw

* **Project**: [rawpy](https://github.com/letmaik/rawpy) / [LibRaw](https://www.libraw.org/)
* **rawpy Copyright & License**: Copyright (c) 2014 Maik Riechert — **MIT License** (https://github.com/letmaik/rawpy/blob/main/LICENSE).
* **LibRaw Copyright & License**: Copyright (C) 2008-2025 LibRaw LLC — Dual-licensed under **GNU Lesser General Public License v2.1 (LGPL-2.1)** or **Common Development and Distribution License v1.0 (CDDL-1.0)** (dynamically linked via `_internal/rawpy/raw_r.dll`).
* **LibRaw Source Code**: https://github.com/LibRaw/LibRaw

---

## 4. NumPy & OpenBLAS

* **Project**: [NumPy](https://numpy.org/) / [OpenBLAS](https://www.openblas.net/)
* **Copyright**: Copyright (c) 2005-2026, NumPy Developers.
* **License**: **BSD-3-Clause** (with subcomponents under 0BSD, MIT, Zlib, and CC0-1.0; bundled OpenBLAS under **BSD-3-Clause**).
* **License Text**: https://github.com/numpy/numpy/blob/main/LICENSE.txt

---

## 5. Send2Trash

* **Project**: [Send2Trash](https://github.com/arsenetar/send2trash)
* **Copyright**: Copyright (c) 2017, Virgil Dupras.
* **License**: **BSD-3-Clause License**.
* **License Text**: https://github.com/arsenetar/send2trash/blob/master/LICENSE

---

## 6. pillow-heif & Bundled Native Codec Libraries (Optional HEIC / AVIF Plugin)

* **Project**: [pillow-heif](https://github.com/bigcat88/pillow_heif)
* **pillow-heif Source License**: Copyright (c) 2021-2025, Pillow-Heif contributors — **BSD-3-Clause License** (https://github.com/bigcat88/pillow_heif/blob/master/LICENSE.txt).
* **Prebuilt Binary Wheel Native Libraries** (when `pillow-heif` binary wheel is bundled):
  * **libheif**: **LGPL-3.0** — https://github.com/strukturag/libheif
  * **libde265** (HEVC decoder): **LGPL-3.0** — https://github.com/strukturag/libde265
  * **x265** (`libx265`, bundled in upstream PyPI `pillow-heif` wheels): **GPL-2.0-or-later** — https://bitbucket.org/multicoreware/x265_git / https://github.com/Multicorewareinc/x265
  * **MinGW-w64 Runtime** (`libgcc`, `libstdc++`, `libwinpthread`): **GPL-3.0-with-GCC-exception**, **MIT**, and **BSD** — https://www.mingw-w64.org/

> Note: If `pillow-heif` is omitted from a custom build, KanTu runs cleanly without `libheif` / `libde265` / `libx265` and degrades gracefully while keeping full support for standard formats and camera RAW.
