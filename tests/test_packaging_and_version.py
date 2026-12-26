"""版本号单一真实数据源（1.1.0）、打包脚本一致性与独立运行包自检单元测试。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import kantu
from kantu.app.file_assoc import ALL_ASSOCIABLE_EXTENSIONS, PROG_ID
from kantu.main import run_app


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_single_source_version_and_no_hardcoded_duplicates() -> None:
    """验证版本号在 kantu/__init__.py 中定义为 1.2.1，且 build.spec / kantu.iss / build_release.ps1 均动态读取它。"""
    project_root = Path(__file__).resolve().parent.parent
    assert kantu.__version__ == "1.2.1"

    spec_text = (project_root / "build.spec").read_text(encoding="utf-8")
    assert '_read_init_const("__version__")' in spec_text
    assert '"1.2.1"' not in spec_text

    iss_path = project_root / "installer" / "kantu.iss"
    iss_raw = iss_path.read_bytes()
    assert iss_raw.startswith(b"\xef\xbb\xbf"), "Inno Setup 脚本应使用 UTF-8 BOM 以确保中文在任意系统语言下无乱码"
    iss_text = iss_raw.decode("utf-8-sig")
    assert "kantu\\__init__.py" in iss_text
    assert '#define MyAppVersion "1.2.1"' not in iss_text
    assert '#define MyAppVersion "1.2.0"' not in iss_text
    assert '#define MyAppVersion "1.1.0"' not in iss_text
    assert '#define MyAppVersion "1.0.0"' not in iss_text

    isl_path = project_root / "installer" / "ChineseSimplified.isl"
    isl_raw = isl_path.read_bytes()
    assert isl_raw.startswith(b"\xef\xbb\xbf"), "ChineseSimplified.isl 应使用 UTF-8 BOM"

    readme_text = (project_root / "README.md").read_text(encoding="utf-8")
    assert kantu.__version__ in readme_text


def test_inno_setup_file_associations_match_runtime_progid_and_extensions() -> None:
    """验证 installer/kantu.iss 中的 HKCU 文件关联与程序内 FileAssociationManager 使用完全相同的 ProgID 与扩展名集合。"""
    project_root = Path(__file__).resolve().parent.parent
    iss_text = (project_root / "installer" / "kantu.iss").read_text(encoding="utf-8-sig")

    assert f'#define MyProgId "{PROG_ID}"' in iss_text
    assert "PrivilegesRequired=lowest" in iss_text
    assert "PrivilegesRequiredOverridesAllowed=dialog" in iss_text
    assert "OutputBaseFilename=KanTu-Setup-{#MyAppVersion}-x64" in iss_text

    iss_exts = set(
        re.findall(
            r'Subkey:\s*"Software\\Classes\\(\.[a-z0-9]+)\\OpenWithProgids"',
            iss_text,
        )
    )
    assert iss_exts == set(ALL_ASSOCIABLE_EXTENSIONS)


def test_build_release_ps1_compatible_with_windows_powershell_5_1() -> None:
    """验证 scripts/build_release.ps1 具备 UTF-8 BOM 且未使用 PowerShell 5.1 不支持的 && / || 链式操作符。"""
    project_root = Path(__file__).resolve().parent.parent
    ps1_path = project_root / "scripts" / "build_release.ps1"
    raw = ps1_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "PowerShell 5.1 含中文脚本应携带 UTF-8 BOM"
    text = raw.decode("utf-8-sig")
    assert "&&" not in text
    assert "||" not in text
    assert "KanTu-$Version-portable-x64.zip" in text
    assert "KanTu-Setup-$Version-x64.exe" in text
    assert "SHA256" in text


def test_bundle_self_verification_flag_checks_all_six_formats(tmp_path: Path) -> None:
    """验证 --verify-bundle 自检模式成功检测 JPG/PNG/GIF/WebP/HEIC/RW2 及静态主题图标资源。"""
    _ensure_qapp()
    report_file = tmp_path / "verify.json"
    code = run_app(["--verify-bundle", str(report_file)])
    assert code == 0
    assert report_file.is_file()

    payload = json.loads(report_file.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["version"] == kantu.__version__
    checks = payload["checks"]
    for required_key in (
        "theme:dark.qss",
        "theme:light.qss",
        "resource:kantu.ico",
        "resource:i18n",
        "decode:jpg",
        "decode:png",
        "decode:gif",
        "decode:webp",
        "decode:heic",
        "decode:rw2_libraw",
    ):
        assert checks.get(required_key) is True, f"自检项未通过: {required_key}"


def test_open_source_requirements_ascii_and_credits() -> None:
    """验证 requirements 文件为纯 ASCII 编码、开源文档齐全且包含联合开发标识。"""
    project_root = Path(__file__).resolve().parent.parent
    assert "HYSJ" in kantu.__credits__ and "Gemini" in kantu.__credits__ and "Claude" in kantu.__credits__

    for req_name in ("requirements.txt", "requirements-dev.txt"):
        raw = (project_root / req_name).read_bytes()
        assert raw.isascii(), f"{req_name} 应仅包含纯英文/ASCII 字符以兼容任意系统语言环境下的 pip"

    for doc_rel in (
        ".gitignore",
        ".gitattributes",
        "LICENSE",
        "README.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "THIRD_PARTY_LICENSES.md",
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
        ".github/ISSUE_TEMPLATE/bug_report.md",
        ".github/ISSUE_TEMPLATE/feature_request.md",
    ):
        p = project_root / doc_rel
        assert p.is_file(), f"缺少开源仓库文件: {doc_rel}"
        _ = p.read_text(encoding="utf-8-sig")
