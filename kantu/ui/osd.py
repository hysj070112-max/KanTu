"""类 PotPlayer 屏幕叠加提示（OSD, On-Screen Display）组件。

支持双层独立叠加且完全鼠标穿透（`WA_TransparentForMouseEvents`）：
1. 瞬态操作提示（Action Toast）：缩放、旋转、翻转、幻灯片、倍速、复制等操作触发时左上角浮现，1.5s 后自动渐隐。
2. 简要信息面板（Tab Info HUD）：按 `Tab` 键开关常驻叠加，实时显示文件名、序号、分辨率、大小、缩放旋转状态、动图/多页进度及精简 EXIF 拍摄参数。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget


class OsdOverlay(QWidget):
    """覆盖在画布左上角的鼠标穿透式 OSD 渲染浮层。"""

    def __init__(
        self,
        info_visible: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("OsdOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._toast_text: str = ""
        self._status_badge_text: str = ""
        self._info_visible: bool = info_visible
        self._info_title: str = ""
        self._info_lines: list[str] = []

        self._toast_font = QFont("Microsoft YaHei UI", 11)
        self._toast_font.setBold(True)
        self._info_title_font = QFont("Microsoft YaHei UI", 10)
        self._info_title_font.setBold(True)
        self._info_body_font = QFont("Microsoft YaHei UI", 9)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        self._refresh_visibility()

    @property
    def is_info_visible(self) -> bool:
        """当前常驻简要信息（Tab OSD）是否开启。"""
        return self._info_visible

    @property
    def current_toast_text(self) -> str:
        """当前正在展示的瞬态提示文本（便于测试断言）。"""
        return self._toast_text

    @property
    def status_badge_text(self) -> str:
        """当前后台渐进解码状态提示文本（如 `RAW 解码中…`，完成后立即清除）。"""
        return self._status_badge_text

    def set_status_badge(self, text: str) -> None:
        """设置或清空后台状态角标（独立于瞬态操作 Toast，解码完成瞬间即刻消失不残留）。"""
        clean = text.strip()
        if self._status_badge_text == clean:
            return
        self._status_badge_text = clean
        self._refresh_visibility()
        self.update()

    def show_toast(self, message: str, duration_ms: int = 1500) -> None:
        """在画面左上角显示短时操作反馈 OSD。"""
        clean = message.strip()
        if not clean:
            return
        self._toast_text = clean
        self._toast_timer.start(max(300, duration_ms))
        self._refresh_visibility()
        self.update()

    def set_info_visible(self, visible: bool) -> None:
        """开关 `Tab` 键常驻简要信息叠加层。"""
        self._info_visible = visible
        self._refresh_visibility()
        self.update()

    def toggle_info_visible(self) -> bool:
        """切换常驻简要信息开关并返回最新状态。"""
        self.set_info_visible(not self._info_visible)
        return self._info_visible

    def update_info_content(
        self,
        title_line: str,
        detail_lines: list[str],
    ) -> None:
        """刷新常驻简要信息文本行。"""
        self._info_title = title_line.strip()
        self._info_lines = [line.strip() for line in detail_lines if line.strip()]
        if self._info_visible:
            self._refresh_visibility()
            self.update()

    def clear_info_content(self) -> None:
        """清空图像信息（无图片载入时）。"""
        self._info_title = ""
        self._info_lines.clear()
        self._refresh_visibility()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        curr_y = 14
        left_x = 16
        max_avail_w = max(220, self.width() - 32)

        # 0. 绘制后台解码状态胶囊（例如 "⏳ RAW 解码中…"）
        if self._status_badge_text:
            painter.setFont(self._info_title_font)
            fm_st = QFontMetrics(self._info_title_font)
            elided_st = fm_st.elidedText(
                self._status_badge_text,
                Qt.TextElideMode.ElideRight,
                max_avail_w - 24,
            )
            sw = fm_st.horizontalAdvance(elided_st) + 22
            sh = fm_st.height() + 10
            st_rect = QRect(left_x, curr_y, sw, sh)

            painter.setBrush(QColor(28, 25, 18, 224))
            painter.setPen(QPen(QColor(251, 191, 36, 155), 1))
            painter.drawRoundedRect(st_rect, 6, 6)

            painter.setPen(QColor("#fcd34d"))
            painter.drawText(
                st_rect,
                Qt.AlignmentFlag.AlignCenter,
                elided_st,
            )
            curr_y += sh + 6

        # 1. 绘制瞬态操作提示胶囊（PotPlayer 亮青蓝色调）
        if self._toast_text:
            painter.setFont(self._toast_font)
            fm = QFontMetrics(self._toast_font)
            elided_toast = fm.elidedText(
                self._toast_text,
                Qt.TextElideMode.ElideRight,
                max_avail_w - 24,
            )
            tw = fm.horizontalAdvance(elided_toast) + 24
            th = fm.height() + 14
            toast_rect = QRect(left_x, curr_y, tw, th)

            painter.setBrush(QColor(18, 20, 26, 218))
            painter.setPen(QPen(QColor(96, 165, 250, 130), 1))
            painter.drawRoundedRect(toast_rect, 6, 6)

            painter.setPen(QColor("#7dd3fc"))
            painter.drawText(
                toast_rect,
                Qt.AlignmentFlag.AlignCenter,
                elided_toast,
            )
            curr_y += th + 8

        # 2. 绘制 Tab 常驻简要信息卡片
        if self._info_visible and (self._info_title or self._info_lines):
            fm_title = QFontMetrics(self._info_title_font)
            fm_body = QFontMetrics(self._info_body_font)

            pad_x = 14
            pad_y = 10
            line_gap = 4

            content_w = 0
            if self._info_title:
                content_w = max(content_w, fm_title.horizontalAdvance(self._info_title))
            for line in self._info_lines:
                content_w = max(content_w, fm_body.horizontalAdvance(line))

            box_w = min(max_avail_w, content_w + pad_x * 2)
            inner_w = max(60, box_w - pad_x * 2)

            total_h = pad_y * 2
            if self._info_title:
                total_h += fm_title.height()
                if self._info_lines:
                    total_h += line_gap + 2
            if self._info_lines:
                total_h += len(self._info_lines) * fm_body.height() + max(
                    0, len(self._info_lines) - 1
                ) * line_gap

            card_rect = QRect(left_x, curr_y, box_w, total_h)
            painter.setBrush(QColor(18, 18, 23, 212))
            painter.setPen(QPen(QColor(75, 85, 99, 135), 1))
            painter.drawRoundedRect(card_rect, 7, 7)

            text_y = curr_y + pad_y
            if self._info_title:
                painter.setFont(self._info_title_font)
                painter.setPen(QColor("#f8fafc"))
                elided_t = fm_title.elidedText(
                    self._info_title,
                    Qt.TextElideMode.ElideMiddle,
                    inner_w,
                )
                painter.drawText(
                    QRect(left_x + pad_x, text_y, inner_w, fm_title.height()),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    elided_t,
                )
                text_y += fm_title.height() + line_gap + 2

            painter.setFont(self._info_body_font)
            for idx, line in enumerate(self._info_lines):
                # 第一行规格参数用亮灰白，媒体/EXIF 补充行用柔和蓝/青灰
                if idx == 0:
                    painter.setPen(QColor("#d4d4d8"))
                elif line.startswith("🎞"):
                    painter.setPen(QColor("#7dd3fc"))
                elif line.startswith("🎨"):
                    painter.setPen(QColor("#c4b5fd"))
                elif line.startswith("🔗") or line.startswith("⭐"):
                    painter.setPen(QColor("#fcd34d"))
                elif line.startswith("🎬") or line.startswith("📑"):
                    painter.setPen(QColor("#93c5fd"))
                else:
                    painter.setPen(QColor("#a1a1aa"))

                elided_l = fm_body.elidedText(
                    line,
                    Qt.TextElideMode.ElideRight,
                    inner_w,
                )
                painter.drawText(
                    QRect(left_x + pad_x, text_y, inner_w, fm_body.height()),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    elided_l,
                )
                text_y += fm_body.height() + line_gap

        painter.end()

    def _clear_toast(self) -> None:
        self._toast_text = ""
        self._refresh_visibility()
        self.update()

    def _refresh_visibility(self) -> None:
        has_any = (
            bool(self._status_badge_text)
            or bool(self._toast_text)
            or (self._info_visible and bool(self._info_title or self._info_lines))
        )
        self.setVisible(has_any)
        if has_any:
            self.raise_()
