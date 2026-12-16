"""机构申请信息本地提取与人工核对界面。"""

from __future__ import annotations

import math
import os
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

from diagnostics import record, record_resources, record_unhandled

import customtkinter as ctk

from application_processing import (
    EXTRACT_SPECS,
    FIELD_KEYS,
    FIELD_SECTIONS,
    MANUAL_KEYS,
    PROJECT_DIR,
    RESOURCE_DIR,
    SPEC_BY_KEY,
    TEMPLATE_DIR,
    WORD_TEMPLATE_NAMES,
    ExtractionResult,
    FieldDiagnostic,
    StageTimings,
    application_word_name_is_safe,
    application_word_values,
    run_application_extraction,
)
from ocr_runtime import IMAGE_SUFFIXES, models_are_ready
from seals.panel import SealPanel
from word_template_filler import INSTITUTION_TEMPLATE, TemplateStructureError, fill_word_template


class TemplateComboBox(ctk.CTkComboBox):
    """保留原生矩形边框，分离白色按钮背景与外边线颜色。"""

    def _restore_border_color(self) -> None:
        color = self._apply_appearance_mode(self.cget("border_color"))
        # 只调整原生已有边框；不创建额外图元或控件。
        self._canvas.itemconfigure("border_parts", fill=color, outline=color)

    def _draw(self, no_color_updates: bool = False) -> None:
        super()._draw(no_color_updates)
        self._restore_border_color()
        # 原生组件未提供独立箭头颜色，重绘后只调整该图元。
        if self.cget("state") != tk.DISABLED:
            self._canvas.itemconfigure("dropdown_arrow", fill="#526477")

    def _on_leave(self, event=0) -> None:
        super()._on_leave(event)
        # 原生离开事件会将右侧边线重新设为按钮背景色。
        self._restore_border_color()


class ApplicationExtractor:
    def __init__(self, root: ctk.CTk) -> None:
        self.root = root
        self.root.title("机构申请信息提取与核对")
        # CTk 的窗口尺寸使用逻辑像素，避免高 DPI 下窗口超出屏幕。
        dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        window_width = min(1180, max(640, int((self.root.winfo_screenwidth() - 64) / dpi_scale)))
        window_height = min(820, max(360, int((self.root.winfo_screenheight() - 100) / dpi_scale)))
        self.root.geometry(f"{window_width}x{window_height}")
        self.root.minsize(min(960, window_width), min(600, window_height))
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(3, weight=1)
        self.root.option_add("*Font", ("Microsoft YaHei UI", 10))
        self.ui_colors = {
            "window": "#F5F5F5", "surface": "#FFFFFF", "input": "#FAFAFA",
            "border": "#E3E5E8", "text": "#242424", "muted": "#737373",
            "accent": "#426EA8", "accent_hover": "#365D90",
            "subtle": "#EEEEEE", "hover": "#E5E7EB",
            "scroll": "#D3D5D9", "scroll_hover": "#B8BDC5",
            "warning": "#896239", "valid": "#496E60",
            "template_input": "#FFFFFF", "template_border": "#B8CCE4",
            "template_hover": "#E9EEF5", "template_menu": "#FFFFFF",
            "template_text": "#243247",
        }
        self.window_background = self.ui_colors["window"]
        self.panel_background = self.ui_colors["surface"]
        self.root.configure(fg_color=self.window_background)
        self.ui_font = ctk.CTkFont(family="Microsoft YaHei UI", size=13)
        self.heading_font = ctk.CTkFont(family="Microsoft YaHei UI", size=14, weight="bold")

        self.pdf_path: Path | None = None
        self.busy = False
        self.closed = False
        self.request_number = 0
        self.updating_fields = False
        self.extraction_started_at: float | None = None
        self.context_entry: tk.Entry | None = None
        # 当前客户的统一字段数据区；界面和 Word 生成均与这里同步。
        self.field_data: dict[str, str] = {key: "" for key in FIELD_KEYS}
        self.field_vars: dict[str, tk.StringVar] = {}
        self.status_vars: dict[str, tk.StringVar] = {}
        self.format_vars: dict[str, tk.StringVar] = {}
        self.field_widgets: dict[str, tuple[tk.Widget, ...]] = {}

        self.file_var = tk.StringVar(value="尚未选择文件")
        self.template_var = tk.StringVar(value="")
        self.template_status_var = tk.StringVar(value="未选择 Word 模板")
        self.progress_var = tk.StringVar(value="等待选择文件")
        self.top_status_var = tk.StringVar(value="请选择 PDF 或图片文件")
        self.status_expanded = False
        self.status_layout_pending = False
        self.status_canvas_width: int | None = None
        self.status_summary_var = tk.StringVar()
        self.elapsed_var = tk.StringVar(value="耗时：-")
        self.stage_timing_var = tk.StringVar(
            value=(
                "阶段耗时：模型 -；PDF 打开 -；页面定位 -；页面渲染 -；整页 OCR -；"
                "局部 OCR -；字段匹配 -"
            )
        )
        self.review_var = tk.StringVar(value="需人工确认：-")

        self._build_interface()
        for variable in (self.top_status_var, self.elapsed_var):
            variable.trace_add("write", lambda *_args: self._update_status_summary())
        self._update_status_summary()
        self._reset_fields()
        self._update_controls()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after_idle(self._set_minimum_layout_size)

    def _build_interface(self) -> None:
        colors = self.ui_colors
        self.entry_menu = tk.Menu(self.root, tearoff=False)
        for label, action in (
            ("剪切", "<<Cut>>"), ("复制", "<<Copy>>"),
            ("粘贴", "<<Paste>>"), ("全选", "select_all"),
        ):
            self.entry_menu.add_command(
                label=label, command=lambda command=action: self._entry_menu_action(command)
            )
        # 同时覆盖手动选页等现有对话框使用的 Tk 输入框。
        self.root.bind_class("Entry", "<Button-3>", self._show_entry_menu)
        self.root.bind_class("Entry", "<Control-a>", self._select_entry_all)
        self.root.bind_class("Entry", "<Control-A>", self._select_entry_all)

        button_options = {"height": 30, "corner_radius": 7, "font": self.ui_font}
        card_options = {
            "fg_color": self.panel_background, "corner_radius": 10,
            "border_width": 1, "border_color": colors["border"], "height": 1,
        }
        file_frame = ctk.CTkFrame(
            self.root, fg_color=self.window_background, corner_radius=0, height=1
        )
        self.file_frame = file_frame
        file_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        file_frame.columnconfigure(2, weight=1)
        self.select_button = ctk.CTkButton(
            file_frame, text="选择文件", command=self.select_pdf, width=94,
            fg_color=colors["subtle"], hover_color=colors["hover"], text_color=colors["text"],
            **button_options,
        )
        self.select_button.grid(row=0, column=0, sticky="w")
        self.start_button = ctk.CTkButton(
            file_frame, text="开始提取", command=self.start_extraction, width=100,
            fg_color=colors["accent"], hover_color=colors["accent_hover"],
            text_color=colors["surface"], **button_options,
        )
        self.start_button.grid(row=0, column=1, padx=(8, 12), sticky="w")
        ctk.CTkLabel(
            file_frame, textvariable=self.top_status_var, font=self.ui_font,
            text_color=colors["muted"], height=26, anchor="w",
        ).grid(
            row=0, column=2, sticky="w"
        )
        file_label = ctk.CTkLabel(
            file_frame, textvariable=self.file_var, font=self.ui_font,
            text_color=colors["muted"], height=20, anchor="w", justify="left",
        )
        file_label.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(3, 0))
        last_file_width = 0

        def resize_file_label(event: tk.Event) -> None:
            nonlocal last_file_width
            if event.width > 1 and event.width != last_file_width:
                last_file_width = event.width
                file_label.configure(wraplength=max(200, event.width - 24))

        tk.Misc.bind(file_frame,
            "<Configure>",
            resize_file_label,
            add="+",
        )

        # 固定模板只从项目 templates 目录读取，原始文件始终保持不变。
        template_frame = ctk.CTkFrame(self.root, **card_options)
        self.template_frame = template_frame
        template_frame.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        template_frame.columnconfigure(3, weight=1)
        ctk.CTkLabel(
            template_frame, text="Word 模板", font=self.ui_font,
            text_color=colors["text"], height=28,
        ).grid(row=0, column=0, padx=(12, 8), pady=8)
        # 使用原生细边框，不叠加外层控件模拟边线。
        self.template_combo = TemplateComboBox(
            template_frame,
            values=list(WORD_TEMPLATE_NAMES),
            state="readonly", command=self._template_selected,
            width=300, height=30, corner_radius=0, border_width=1,
            border_color=colors["template_border"],
            fg_color=colors["template_input"], text_color=colors["template_text"],
            button_color=colors["template_input"], button_hover_color=colors["template_input"],
            dropdown_fg_color=colors["template_menu"],
            dropdown_hover_color=colors["template_hover"],
            dropdown_text_color=colors["template_text"], font=self.ui_font, dropdown_font=self.ui_font,
        )
        self.template_combo.grid(row=0, column=1, padx=(0, 10), pady=8)
        self.template_combo.bind("<Button-1>", self.template_combo._clicked)
        self.template_combo._canvas.tag_bind(
            "left_parts", "<Button-1>", self.template_combo._clicked
        )
        self.template_combo.set(self.template_var.get() or "请选择 Word 模板")
        self.generate_button = ctk.CTkButton(
            template_frame, text="生成 Word", command=self.generate_word, width=106,
            fg_color=colors["accent"], hover_color=colors["accent_hover"],
            text_color=colors["surface"], **button_options,
        )
        self.generate_button.grid(row=0, column=2, padx=(0, 10), pady=8)
        template_status_label = ctk.CTkLabel(
            template_frame, textvariable=self.template_status_var, font=self.ui_font,
            text_color=colors["muted"], height=20, anchor="w", justify="left",
        )
        template_status_label.grid(row=0, column=3, sticky="ew", padx=(0, 12))
        last_template_width = 0

        def resize_template_status(event: tk.Event) -> None:
            nonlocal last_template_width
            if event.width > 1 and event.width != last_template_width:
                last_template_width = event.width
                template_status_label.configure(
                    wraplength=max(120, event.width - self.template_combo.winfo_width() - 250)
                )

        tk.Misc.bind(
            template_frame, "<Configure>",
            resize_template_status, add="+",
        )

        # 客户信息按内容固定高度，只有下方印章列表随窗口伸缩。
        content = tk.Frame(self.root, background=self.window_background)
        self.fields_content = content
        content.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 4))
        self.root.bind("<MouseWheel>", self._scroll_status_details, add="+")
        content.columnconfigure(0, weight=1)
        content.columnconfigure(1, weight=1)
        content.grid_columnconfigure((0, 1), uniform="customer_columns")
        self.customer_cards = []
        for column in range(2):
            card = ctk.CTkFrame(content, **card_options)
            card.grid(row=0, column=column, sticky="nsew", padx=2, pady=(0, 3))
            card.columnconfigure(0, weight=1)
            self.customer_cards.append(card)

        row = 0
        for section_name, fields in FIELD_SECTIONS:
            section = ctk.CTkFrame(self.customer_cards[0 if row < 2 else 1],
                                   fg_color="transparent", corner_radius=0, border_width=0, height=1)
            section.grid(row=row if row < 2 else 0, column=0, sticky="new", padx=2, pady=(0, 3))
            section.columnconfigure(1, weight=1, minsize=90)
            heading = ctk.CTkLabel(
                section, text=section_name, font=self.heading_font,
                text_color=colors["text"], height=22, anchor="w",
            )
            heading.grid(row=0, column=0, columnspan=4, sticky="ew", padx=6, pady=(3, 1))
            for field_row, (key, label) in enumerate(fields, start=1):
                value_var = tk.StringVar()
                status_var = tk.StringVar()
                format_var = tk.StringVar()
                self.field_vars[key] = value_var
                self.status_vars[key] = status_var
                self.format_vars[key] = format_var
                field_label = ctk.CTkLabel(
                    section, text=label.replace("法定代表人", "").replace("经办人", ""), width=120, height=25, anchor="w",
                    font=self.ui_font, text_color=colors["text"],
                )
                field_label.grid(
                    row=field_row, column=0, sticky="w", padx=(6, 0), pady=1
                )
                entry = ctk.CTkEntry(
                    section, textvariable=value_var, exportselection=False,
                    height=25, corner_radius=6, border_width=1, font=self.ui_font,
                    fg_color=colors["input"], border_color=colors["border"],
                    text_color=colors["text"],
                )
                entry.grid(row=field_row, column=1, sticky="ew", padx=(4, 4), pady=1)
                self._bind_entry_menu(entry)
                status_label = ctk.CTkLabel(
                    section, textvariable=status_var, width=85, height=25,
                    anchor="w", font=ctk.CTkFont(size=11), text_color=colors["muted"],
                )
                status_label.grid(
                    row=field_row, column=2, sticky="w", pady=1
                )
                format_label = ctk.CTkLabel(
                    section, textvariable=format_var, width=75, height=25,
                    anchor="w", font=ctk.CTkFont(size=11), text_color=colors["muted"],
                )
                format_label.grid(
                    row=field_row, column=3, sticky="w", padx=(0, 6), pady=1
                )
                self.field_widgets[key] = (
                    field_label,
                    entry,
                    status_label,
                    format_label,
                )
                value_var.trace_add(
                    "write", lambda *_args, field_key=key: self._field_changed(field_key)
                )
                for variable in (status_var, format_var):
                    variable.trace_add(
                        "write", lambda *_args, field_key=key: self._update_field_colors(field_key)
                    )
            row += 1
            section.grid_rowconfigure(len(fields) + 1, minsize=2)

        self.seal_panel = SealPanel(self.root, current_file=lambda: self.pdf_path, **card_options)
        self.seal_panel.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 4))

        status_frame = ctk.CTkFrame(self.root, **card_options)
        self.status_frame = status_frame
        status_frame.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 6))
        status_frame.columnconfigure(0, weight=1)
        self.status_toggle = ctk.CTkButton(
            status_frame, textvariable=self.status_summary_var,
            command=self._toggle_status_details, anchor="w", height=26,
            corner_radius=6, fg_color=self.panel_background, hover_color=colors["subtle"],
            text_color=colors["muted"], font=self.ui_font,
        )
        self.status_toggle.grid(row=0, column=0, sticky="ew", padx=6, pady=2)
        self.status_details = ctk.CTkFrame(
            status_frame, fg_color=self.panel_background, corner_radius=0, height=1
        )
        self.status_details.columnconfigure(0, weight=1)
        self.status_canvas = tk.Canvas(
            self.status_details, height=1, highlightthickness=0, borderwidth=0,
            background=self.panel_background,
        )
        self.status_canvas.grid(row=0, column=0, sticky="ew")
        status_scrollbar = ctk.CTkScrollbar(
            self.status_details, orientation="vertical", command=self.status_canvas.yview,
            # 滚动条不能用默认 200 像素请求高度，否则会撑大详情区。
            width=12, height=1, fg_color=self.panel_background,
            button_color=colors["scroll"], button_hover_color=colors["scroll_hover"],
        )
        status_scrollbar.grid(row=0, column=1, sticky="ns")
        self.status_canvas.configure(yscrollcommand=status_scrollbar.set)
        self.status_content = tk.Frame(
            self.status_canvas, background=self.panel_background, padx=2, pady=0
        )
        self.status_content_window = self.status_canvas.create_window(
            (0, 0), window=self.status_content, anchor="nw"
        )
        self.status_labels = []
        for variable in (
            self.progress_var, self.elapsed_var, self.stage_timing_var, self.review_var
        ):
            label = ctk.CTkLabel(
                self.status_content, textvariable=variable, wraplength=800,
                font=self.ui_font, text_color=colors["muted"], height=20,
                anchor="w", justify="left",
            )
            label.pack(anchor="w", fill=tk.X, pady=(0, 2))
            self.status_labels.append(label)
        self.status_content.bind("<Configure>", self._status_content_changed)
        self.status_canvas.bind("<Configure>", self._status_canvas_resized)
        content.bind("<Configure>", self._queue_status_layout, add="+")
        self.root.bind("<Configure>", self._queue_status_layout, add="+")

    def _update_field_colors(self, key: str) -> None:
        colors = self.ui_colors
        status = self.status_vars[key].get()
        if "未识别" in status:
            state_color = colors["warning"]
        elif "已识别" in status or "人工修改" in status:
            state_color = colors["accent"]
        else:
            state_color = colors["muted"]
        format_text = self.format_vars[key].get()
        format_color = colors["muted"]
        if "未通过" in format_text:
            format_color = colors["warning"]
        elif "通过" in format_text:
            format_color = colors["valid"]
        self.field_widgets[key][2].configure(text_color=state_color)
        self.field_widgets[key][3].configure(text_color=format_color)

    def _bind_entry_menu(self, entry: ctk.CTkEntry) -> None:
        entry.bind("<Button-3>", self._show_entry_menu)
        entry.bind("<Control-a>", self._select_entry_all)
        entry.bind("<Control-A>", self._select_entry_all)

    def _select_entry_all(self, event: tk.Event) -> str:
        entry = event.widget
        entry.selection_range(0, tk.END)
        entry.icursor(tk.END)
        return "break"

    def _entry_is_editable(self, entry: tk.Entry) -> bool:
        return str(entry.cget("state")) == tk.NORMAL

    def _show_entry_menu(self, event: tk.Event) -> str:
        entry = event.widget
        if not self._entry_is_editable(entry):
            return "break"
        self.context_entry = entry
        entry.configure(exportselection=False)
        entry.focus_set()
        if not entry.selection_present():
            entry.icursor(entry.index(f"@{event.x}"))
        selected = entry.selection_present()
        for index in (0, 1):
            self.entry_menu.entryconfigure(index, state=tk.NORMAL if selected else tk.DISABLED)
        try:
            can_paste = bool(self.root.clipboard_get())
        except tk.TclError:
            can_paste = False
        self.entry_menu.entryconfigure(2, state=tk.NORMAL if can_paste else tk.DISABLED)
        self.entry_menu.entryconfigure(3, state=tk.NORMAL if entry.get() else tk.DISABLED)
        try:
            self.entry_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.entry_menu.grab_release()
        return "break"

    def _entry_menu_action(self, action: str) -> None:
        entry = self.context_entry
        if (
            entry is None or not entry.winfo_exists()
            or not self._entry_is_editable(entry)
        ):
            return
        entry.focus_set()
        if action == "select_all":
            entry.selection_range(0, tk.END)
            entry.icursor(tk.END)
        else:
            # 使用 Tk 原生编辑事件，继续触发 StringVar 的数据同步回调。
            entry.event_generate(action)

    def _update_status_summary(self) -> None:
        status = self.top_status_var.get().split("，用时", 1)[0]
        elapsed = self.elapsed_var.get()
        parts = ["提取状态：" + status]
        if elapsed != "耗时：-":
            parts.append(elapsed.replace("耗时：", "用时 "))
        parts.append("收起详情" if self.status_expanded else "查看详情")
        self.status_summary_var.set(" · ".join(parts))

    def _toggle_status_details(self) -> None:
        self.status_expanded = not self.status_expanded
        if self.status_expanded:
            self.status_details.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 3))
            self._queue_status_layout()
        else:
            # 同时清除 CTk 的布局记录，防止 DPI 刷新重新显示详情。
            self.status_details.grid_forget()
            self.status_canvas.configure(height=1)
            self.status_details.configure(height=1)
            self.status_frame.grid_rowconfigure(1, minsize=0, weight=0)
            self.status_frame.configure(height=1)
        self._update_status_summary()

    def _status_content_changed(self, _event: tk.Event) -> None:
        self.status_canvas.configure(scrollregion=self.status_canvas.bbox("all"))
        self._queue_status_layout()

    def _status_canvas_resized(self, event: tk.Event) -> None:
        # 高度变化也会触发 Configure，但不需要重新计算文字换行。
        if event.width > 1 and event.width != self.status_canvas_width:
            self.status_canvas_width = event.width
            self.status_canvas.itemconfigure(self.status_content_window, width=event.width)
            for label in self.status_labels:
                label.configure(wraplength=max(160, event.width - 12))
        self._queue_status_layout()

    def _queue_status_layout(self, event: tk.Event | None = None) -> None:
        if self.closed or not self.status_expanded:
            return
        if event is not None and event.widget not in (self.root, self.fields_content):
            return
        if not self.status_layout_pending:
            self.status_layout_pending = True
            self.root.after_idle(self._resize_status_details)

    def _resize_status_details(self) -> None:
        self.status_layout_pending = False
        if self.closed or not self.status_expanded:
            return
        # 按内容决定高度；只在超过可用空间或 160 像素上限时滚动。
        overhead = (
            self.file_frame.winfo_reqheight() + self.template_frame.winfo_reqheight()
            + self.status_toggle.winfo_reqheight() + 70
        )
        available = max(1, self.root.winfo_height() - overhead)
        spare = available - self.fields_content.winfo_reqheight()
        height = min(
            160, max(24, spare - 8), max(24, round(available * 0.25)),
            max(1, self.status_content.winfo_reqheight()),
        )
        if int(self.status_canvas.cget("height")) != height:
            self.status_canvas.configure(height=height)
            self.root.after_idle(self._set_minimum_layout_size)

    def _scroll_status_details(self, event: tk.Event) -> None:
        widget_path = str(event.widget)
        if (
            event.delta and self.status_expanded
            and (widget_path == str(self.status_canvas)
                 or widget_path.startswith(str(self.status_content) + ".")
                 or widget_path == str(self.status_content))
        ):
            if self.status_content.winfo_height() > self.status_canvas.winfo_height():
                self.status_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            return "break"

    def _set_minimum_layout_size(self):
        if self.closed:
            return
        scaling = self.root._get_window_scaling()
        # 最小窗口容纳全部客户字段、固定操作栏和一段可用的候选列表。
        fixed = (self.file_frame.winfo_reqheight() + self.template_frame.winfo_reqheight()
                 + self.fields_content.winfo_reqheight() + self.status_frame.winfo_reqheight())
        seal_controls = sum(self.seal_panel.grid_bbox(0, row, 0, row)[3] for row in range(3))
        minimum_height = math.ceil((fixed + seal_controls + 100 + 40) / scaling)
        minimum_width = max(960, math.ceil((self.fields_content.winfo_reqwidth() + 24) / scaling))
        self.root.minsize(minimum_width, minimum_height)

    def _extraction_elapsed(self, fallback: float) -> float:
        if self.extraction_started_at is None:
            return fallback
        return time.perf_counter() - self.extraction_started_at

    def _set_field_value(self, key: str, value: str) -> None:
        """同步更新当前客户数据和对应输入框。"""
        self.field_data[key] = value
        if self.field_vars[key].get() != value:
            self.field_vars[key].set(value)

    def _reset_fields(self) -> None:
        self.updating_fields = True
        try:
            for key in FIELD_KEYS:
                self._set_field_value(key, "")
                self.status_vars[key].set(
                    "人工填写" if key in MANUAL_KEYS else "未识别，需补充"
                )
                self.format_vars[key].set("")
        finally:
            self.updating_fields = False
        self._update_format_status("credit_code")
        self._update_format_status("agent_mobile")
        self._update_format_status("personal_mobile")
        self._update_review_summary()

    def _field_changed(self, key: str) -> None:
        if self.updating_fields:
            return
        # Tkinter 写入回调是同步的，人工修改立即进入统一字段数据区。
        self.field_data[key] = self.field_vars[key].get()
        value = self.field_data[key].strip()
        if key in MANUAL_KEYS:
            self.status_vars[key].set("人工填写")
        elif value:
            self.status_vars[key].set("人工修改，待核对")
        else:
            self.status_vars[key].set("未识别，需补充")
        self._update_format_status(key)
        self._update_review_summary()

    def _update_format_status(self, key: str) -> None:
        if key not in {"credit_code", "agent_mobile", "personal_mobile"}:
            return
        value = self.field_data[key].strip()
        if not value:
            status = "格式：待填写"
        else:
            valid = SPEC_BY_KEY[key].validator(value)
            status = f"格式：{'通过' if valid else '未通过'}"
        self.format_vars[key].set(status)

    def _update_review_summary(self) -> None:
        needs_review = []
        for _, fields in FIELD_SECTIONS:
            for key, label in fields:
                if (
                    key == "company_address"
                    and self.template_var.get().strip() != INSTITUTION_TEMPLATE
                ):
                    continue
                status = self.status_vars[key].get()
                value = self.field_data[key].strip()
                if key in MANUAL_KEYS:
                    if not value:
                        needs_review.append(label)
                elif "待核对" in status or "需补充" in status:
                    needs_review.append(label)
        self.review_var.set(
            "需人工确认：" + ("、".join(needs_review) if needs_review else "无")
        )

    def _update_controls(self) -> None:
        self.select_button.configure(state=tk.DISABLED if self.busy else tk.NORMAL)
        self.template_combo.configure(
            state=tk.DISABLED if self.busy else "readonly"
        )
        template_name = self.template_var.get().strip()
        template_ready = (
            template_name in WORD_TEMPLATE_NAMES
            and (TEMPLATE_DIR / template_name).is_file()
        )
        self.generate_button.configure(
            state=(tk.NORMAL if template_ready and not self.busy else tk.DISABLED)
        )
        self.start_button.configure(
            state=(
                tk.NORMAL
                if self.pdf_path is not None and not self.busy
                else tk.DISABLED
            )
        )

    def _template_selected(self, _choice: str | None = None) -> None:
        """仅检查固定模板是否已放入本地目录。"""
        # 未选择提示仅用于显示，真实模板状态仍保持空值。
        if _choice is not None:
            self.template_var.set(_choice)
        template_name = self.template_var.get().strip()
        self._update_review_summary()
        if not template_name:
            self.template_status_var.set("未选择 Word 模板")
            self._update_controls()
            return
        template_path = TEMPLATE_DIR / template_name
        self.template_status_var.set(
            "模板已就绪"
            if template_path.is_file()
            else "模板文件尚未放入 templates 目录"
        )
        self._update_controls()

    def generate_word(self) -> None:
        """使用界面当前值生成新 Word，不覆盖内置模板。"""
        template_name = self.template_var.get().strip()
        if template_name not in WORD_TEMPLATE_NAMES:
            messagebox.showerror("无法生成", "请先选择 Word 模板。")
            return
        template_path = TEMPLATE_DIR / template_name
        if not template_path.is_file():
            messagebox.showerror("无法生成", "未找到所选 Word 模板。")
            return

        seals = self.seal_panel.prepare_export()
        if seals is None:
            return

        output = filedialog.asksaveasfilename(
            title="保存生成的 Word 文件",
            initialdir=str(self.pdf_path.parent if self.pdf_path else PROJECT_DIR),
            initialfile=f"{template_path.stem}_已填写.docx",
            defaultextension=".docx",
            filetypes=(("Word 文档", "*.docx"),),
        )
        if not output:
            return
        output_path = Path(output)
        if output_path.suffix.lower() != ".docx":
            messagebox.showerror("无法生成", "输出文件必须使用 .docx 扩展名。")
            return

        values = application_word_values(template_name, self.field_data)
        if not application_word_name_is_safe(output_path, values):
            messagebox.showerror(
                "文件名不安全",
                "文件名不得包含证件号码、手机号或统一社会信用代码。",
            )
            return

        try:
            fill_word_template(template_path, output_path, values, seals=seals)
        except TemplateStructureError as exc:
            messagebox.showerror("模板结构不匹配", str(exc))
            return
        except Exception:
            messagebox.showerror("生成失败", "Word 文件生成失败，请检查保存位置。")
            return

        self.template_status_var.set(f"已生成：{output_path.name}")
        messagebox.showinfo("生成成功", f"Word 文件已保存至：\n{output_path}")

    def select_pdf(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择申请表文件",
            filetypes=(
                ("申请表文件", "*.pdf *.jpg *.jpeg *.png"),
                ("PDF 文件", "*.pdf"), ("图片文件", "*.jpg *.jpeg *.png"),
            ),
        )
        if not selected:
            return
        path = Path(selected)
        if path.suffix.lower() not in IMAGE_SUFFIXES | {".pdf"} or not path.is_file():
            messagebox.showerror("选择失败", "请选择有效的本地 PDF、JPG、JPEG 或 PNG 文件。")
            return
        self.pdf_path = path
        self.seal_panel.reset_customer()
        self.file_var.set(path.name)
        self.extraction_started_at = None
        self.top_status_var.set("准备就绪")
        self.progress_var.set("文件已选择，等待开始提取")
        self.elapsed_var.set("耗时：-")
        self.stage_timing_var.set(
            ("阶段耗时：模型 -；图片读取与预处理 -；整页 OCR -；"
             if path.suffix.lower() in IMAGE_SUFFIXES else
             "阶段耗时：模型 -；PDF 打开 -；页面定位 -；页面渲染 -；整页 OCR -；")
            +
            "局部 OCR -；字段匹配 -"
        )
        self.status_canvas.yview_moveto(0)
        self._reset_fields()
        self._update_controls()

    def start_extraction(self) -> None:
        if self.busy or self.pdf_path is None:
            return
        self.extraction_started_at = time.perf_counter()
        self.top_status_var.set("正在提取中，请稍等…")
        self.elapsed_var.set("耗时：-")
        self.stage_timing_var.set(
            ("阶段耗时：模型 -；图片读取与预处理 -；整页 OCR -；"
             if self.pdf_path.suffix.lower() in IMAGE_SUFFIXES else
             "阶段耗时：模型 -；PDF 打开 -；页面定位 -；页面渲染 -；整页 OCR -；")
            +
            "局部 OCR -；字段匹配 -"
        )
        self.status_canvas.yview_moveto(0)
        record_resources(RESOURCE_DIR)
        if not models_are_ready():
            record("extraction blocked: local models incomplete")
            self.top_status_var.set("提取失败，请检查提示")
            self.progress_var.set("本地 OCR 模型不可用")
            self.extraction_started_at = None
            messagebox.showerror(
                "本地模型不可用",
                "未找到已下载的本地 OCR 模型，请先使用 ocr_test.py 准备模型。",
            )
            return
        self.busy = True
        if self.pdf_path.suffix.lower() == ".pdf":
            self.seal_panel.use_current_pdf()
            self.seal_request_token = self.seal_panel.generation
        self.request_number += 1
        request_number = self.request_number
        path = self.pdf_path
        self.progress_var.set("正在初始化本地 OCR……")
        self._reset_fields()
        self._update_controls()
        worker = threading.Thread(
            target=self._extract_worker,
            args=(path, request_number),
            daemon=True,
        )
        worker.start()

    def _extract_worker(
        self, path: Path, request_number: int, forced_page_number: int | None = None,
    ) -> None:
        reader = self.seal_panel.pdf_reader
        panel_token = self.seal_request_token if path.suffix.lower() == ".pdf" else None

        def locate_seals():
            if self.closed or request_number != self.request_number or panel_token != self.seal_panel.generation:
                return
            seal_started = time.perf_counter()
            try:
                seal_source = reader.find(path,
                    lambda text: self.root.after(0, self.seal_panel.pdf_progress, panel_token, text),
                    lambda: self.closed or request_number != self.request_number or panel_token != self.seal_panel.generation,
                    engine=reader.engine, allow_ocr=False)
            except Exception:
                seal_source = None
                if not self.closed:
                    self.root.after(0, self.seal_panel.pdf_progress, panel_token,
                                    "印章页面查找失败，可稍后单独重新查找；客户信息继续提取")
            if seal_source is not None and not self.closed:
                cached = reader.last_cache_hit
                print(f"[印章自动轻量查找] elapsed={time.perf_counter() - seal_started:.3f}s cached={cached} pages={len(seal_source.matches)} "
                      + ("" if cached else " ".join(
                          f"{key}={int(value)}" if key in {"ocr_calls", "reused", "deferred"} else f"{key}={value:.3f}s"
                          for key, value in seal_source.timings.items())))
                self.root.after(0, self.seal_panel.accept_pdf_source, panel_token, seal_source)

        run_application_extraction(
            path, reader, forced_page_number=forced_page_number,
            cancelled=lambda: self.closed or request_number != self.request_number,
            on_result=lambda *args: self.root.after(0, self._finish_extraction, request_number, *args),
            on_page_required=lambda *args: self.root.after(0, self._request_manual_target_page, path, request_number, *args),
            on_target=lambda *args: self.root.after(0, self._update_progress, request_number, *args),
            on_local=lambda name: self.root.after(0, self._update_local_progress, request_number, name),
            after_pdf=locate_seals,
            debug_id=os.environ.get("EFFI_DEBUG_ID", "").strip().lower() in {"1", "true", "yes"},
        )

    def _request_manual_target_page(
        self,
        path: Path,
        request_number: int,
        page_count: int,
        elapsed: float,
        timings: StageTimings,
    ) -> None:
        if self.closed or request_number != self.request_number:
            return
        page_number = simpledialog.askinteger(
            "选择申请表页面",
            "未能可靠定位“机构/个人数字证书业务申请表”。\n"
            f"请输入申请表所在页码（1～{page_count}）：",
            parent=self.root,
            minvalue=1,
            maxvalue=page_count,
        )
        if page_number is None:
            self.busy = False
            elapsed = self._extraction_elapsed(elapsed)
            self.extraction_started_at = None
            self.top_status_var.set("已取消提取")
            self.progress_var.set("未选择目标页面，提取已停止")
            self.elapsed_var.set(f"耗时：{elapsed:.2f} 秒")
            self._show_stage_timings(timings)
            self._update_controls()
            return
        self.progress_var.set(f"正在处理人工选择的第 {page_number} 页……")
        worker = threading.Thread(
            target=self._extract_worker,
            args=(path, request_number, page_number),
            daemon=True,
        )
        worker.start()

    def _update_progress(
        self, request_number: int, page_number: int, page_count: int
    ) -> None:
        if request_number == self.request_number:
            self.progress_var.set(
                "正在识别申请表图片……"
                if self.pdf_path and self.pdf_path.suffix.lower() in IMAGE_SUFFIXES
                else f"正在识别第 {page_number} / {page_count} 页……"
            )

    def _update_local_progress(self, request_number: int, field_name: str) -> None:
        if request_number == self.request_number:
            self.progress_var.set(f"正在补充识别已定位区域：{field_name}……")

    def _show_stage_timings(self, timings: StageTimings) -> None:
        model_note = "（已复用）" if timings.model_reused else ""
        metric_text = lambda metric: f"{metric.calls}次/{metric.elapsed:.3f}秒"
        input_summary = (
            f"图片读取与预处理 {metric_text(timings.image_loading)}；"
            if timings.image_loading.calls else
            f"PDF 打开 {metric_text(timings.pdf_open)}；"
            f"页面定位 {metric_text(timings.page_detection)}；"
            f"页面渲染 {metric_text(timings.page_rendering)}；"
        )
        self.stage_timing_var.set(
            "阶段耗时："
            f"模型 {metric_text(timings.model_initialization)}{model_note}；"
            + input_summary +
            f"申请表格 OCR {metric_text(timings.page_ocr)}；"
            f"印章页查找 {metric_text(timings.seal_lookup)}；"
            f"局部 OCR {metric_text(timings.local_supplement)}；"
            f"字段匹配 {metric_text(timings.field_matching)}"
        )

    def _finish_extraction(
        self,
        request_number: int,
        extracted: dict[str, ExtractionResult],
        elapsed: float,
        timings: StageTimings,
        success: bool,
        failure_reason: str = "",
    ) -> None:
        if self.closed or request_number != self.request_number:
            return
        ui_started = time.perf_counter()
        overall_started = self.extraction_started_at
        elapsed = self._extraction_elapsed(elapsed)
        self.extraction_started_at = None
        self.busy = False
        self.updating_fields = True
        try:
            for spec in EXTRACT_SPECS:
                result = extracted.get(spec.key)
                if result is None:
                    result = ExtractionResult(
                        diagnostic=FieldDiagnostic(
                            reason=failure_reason or "提取过程未完成"
                        )
                    )
                self._set_field_value(
                    spec.key, result.value if result.recognized else ""
                )
                self.status_vars[spec.key].set(
                    "已识别，待核对" if result.recognized else "未识别，需补充"
                )
        finally:
            self.updating_fields = False
        extracted.clear()
        self._update_format_status("credit_code")
        self._update_format_status("agent_mobile")
        self._update_format_status("personal_mobile")
        self._update_review_summary()
        self.elapsed_var.set(f"耗时：{elapsed:.2f} 秒")
        self._show_stage_timings(timings)
        self.progress_var.set(
            "提取完成"
            if success
            else f"{failure_reason or '提取失败'}，请人工填写"
        )
        self.top_status_var.set(
            f"提取完成，用时 {elapsed:.1f} 秒"
            if success else "提取失败，请检查提示"
        )
        self._update_controls()
        ui_elapsed = time.perf_counter() - ui_started
        wall_elapsed = time.perf_counter() - overall_started if overall_started is not None else elapsed + ui_elapsed
        self.elapsed_var.set(f"耗时：{wall_elapsed:.2f} 秒")
        print(f"[性能统计] UI数据更新={ui_elapsed:.3f}s 最终墙钟={wall_elapsed:.3f}s（含锁等待、队列及人工等待）")
        if not success:
            messagebox.showerror(
                "提取失败",
                f"{failure_reason or '提取过程未完成'}。\n"
                "请运行调试版查看详细异常信息。",
            )

    def close(self) -> None:
        self.closed = True
        self.request_number += 1
        self.pdf_path = None
        self.updating_fields = True
        for key in FIELD_KEYS:
            self._set_field_value(key, "")
        self.root.destroy()


def main() -> None:
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    root.report_callback_exception = lambda kind, exc, tb: record_unhandled("Tk callback", kind, exc, tb)
    ApplicationExtractor(root)
    root.mainloop()


if __name__ == "__main__":
    main()
