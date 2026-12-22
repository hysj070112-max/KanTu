# Contributing to KanTu（贡献指南）

感谢你关注并参与 **KanTu（看图器）** 的改进！

## 产品边界原则

* **核心聚焦于“看”**：保持秒开、切图顺滑、低内存可控与全键盘/右键高效操作。
* **不做图像编辑功能**：不引入裁剪、调色、滤镜、画笔等重型编辑模块，所有操作默认不得修改或覆盖用户原图。
* **零 UI 线程阻塞**：所有磁盘 I/O、目录扫描、缩略图生成、图像解码、EXIF 与直方图计算必须在后台线程执行。

## 本地开发环境配置（Windows PowerShell 5.1+）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# 运行全套单元测试（提交 PR 前请确保全部通过）
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest -v
```

## 代码规范

1. **Python 3.11+ 类型注解**：新函数与类方法请提供完整的类型注解，避免使用全局可变变量传递状态。
2. **注释与模块化**：关键业务逻辑附上清晰的中文注释，按 `kantu/app`、`kantu/core`、`kantu/ui` 分层解耦。
3. **测试覆盖**：新增核心算法、缓存或解码分支时，请在 `tests/` 下补充使用内存合成数据或 Mock 的 `pytest` 用例（请勿提交任何私人照片或大体积样张）。
4. **提交规范**：Commit Message 推荐使用英文 [Conventional Commits](https://www.conventionalcommits.org/) 格式（如 `feat(ui): ...`、`fix(raw): ...`、`perf(cache): ...`、`docs: ...`）。
