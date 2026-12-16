"""Web 会话持有真实文件、字段、模板和提取任务。"""

from dataclasses import asdict
from pathlib import Path
from threading import Lock, Thread
from time import perf_counter

from ai_ocr_engine import (
    extract_fields_with_ai,
    is_ai_configured,
    load_ai_config,
    save_ai_config,
    test_ai_connection,
)
from application_processing import (
    EXTRACT_SPECS, FIELD_KEYS, FIELD_SECTIONS, MANUAL_KEYS, RESOURCE_DIR,
    PROJECT_DIR, TEMPLATE_DIR, SPEC_BY_KEY, application_word_name_is_safe,
    application_word_values, run_application_extraction,
)
from diagnostics import record_resources, record_unhandled
from ocr_runtime import IMAGE_SUFFIXES, models_are_ready
from seals.pdf_pages import PdfPages
from word_template_filler import (
    BUSINESS_TYPES, INSTITUTION_TEMPLATE, PERSONAL_TEMPLATE, TemplateStructureError, fill_word_template,
)
from .seal_session import SealSession


TEMPLATES = {"org": INSTITUTION_TEMPLATE, "person": PERSONAL_TEMPLATE}
FORMAT_KEYS = {"credit_code", "agent_mobile", "personal_mobile"}


class ApplicationBridge(SealSession):
    def __init__(self, open_dialog, save_dialog=None):
        self._open_dialog = open_dialog
        self._save_dialog = save_dialog
        self._window = None
        self._lock = Lock()
        self._reader = PdfPages()
        self._path = None
        self._file = None
        self._generation = 0
        self._revision = 0
        self._closed = False
        self._template = "org"
        self._business_type = BUSINESS_TYPES[0]
        # 仅当前程序运行期间保留，切换模板不会重置。
        self._fill_signature_names = False
        self._ai_config = load_ai_config()
        self._started = None
        self._state = "idle"
        self._message = "等待选择文件"
        self._page_count = None
        self._timings = None
        self._elapsed = None
        self._exporting = False
        self._export_name = None
        self._reset_fields()
        self._reset_seals()

    def _reset_fields(self):
        self._fields = {key: "" for key in FIELD_KEYS}
        self._status = {key: "人工填写" if key in MANUAL_KEYS else "未识别，需补充" for key in FIELD_KEYS}

    def _change(self):
        self._revision += 1

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def _snapshot(self):
        sections = []
        for title, fields in FIELD_SECTIONS:
            items = []
            for key, label in fields:
                value = self._fields[key]
                format_status = ""
                if key in FORMAT_KEYS:
                    if not value.strip():
                        format_status = "格式：待填写"
                    else:
                        valid = SPEC_BY_KEY[key].validator(value.strip())
                        format_status = "格式：通过" if valid else "格式：未通过"
                items.append({"key": key, "label": label, "value": value,
                              "status": self._status[key], "format": format_status})
            sections.append({"title": title, "fields": items})
        elapsed = self._elapsed
        if self._started is not None:
            elapsed = perf_counter() - self._started
        return {
            "generation": self._generation, "revision": self._revision,
            "file": self._file, "sections": sections,
            "template": self._template, "templates": TEMPLATES,
            "business_type": self._business_type, "business_types": BUSINESS_TYPES,
            "fill_signature_names": self._fill_signature_names,
            "export_name": self._export_name,
            "ai_ocr": {
                "enabled": bool(self._ai_config.get("enabled", False)),
                "configured": is_ai_configured(self._ai_config),
                "model": str(self._ai_config.get("model") or ""),
            },
            "seals": self._seal_state(),
            "task": {"state": self._state, "message": self._message,
                     "elapsed": elapsed, "page_count": self._page_count,
                     "timings": self._timings},
        }

    def get_ai_config(self):
        with self._lock:
            self._ai_config = load_ai_config()
            return {
                "base_url": str(self._ai_config.get("base_url") or ""),
                "api_key": str(self._ai_config.get("api_key") or ""),
                "model": str(self._ai_config.get("model") or ""),
                "enabled": bool(self._ai_config.get("enabled", False)),
            }

    def save_ai_config(self, base_url, api_key, model):
        with self._lock:
            self._ai_config = save_ai_config({
                "base_url": str(base_url or ""),
                "api_key": str(api_key or ""),
                "model": str(model or ""),
            })
            self._change()
            return {"status": "saved", "snapshot": self._snapshot()}

    def set_ai_ocr_enabled(self, enabled):
        with self._lock:
            if isinstance(enabled, bool) and enabled != bool(self._ai_config.get("enabled", False)):
                self._ai_config = save_ai_config({"enabled": enabled})
                self._change()
            return self._snapshot()

    def test_ai_config(self, base_url, api_key, model):
        try:
            reply = test_ai_connection(str(base_url or ""), str(api_key or ""), str(model or ""))
            return {"ok": True, "message": f"连接成功（模型回复：{reply}）"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def choose_file(self):
        try:
            selection = self._window.create_file_dialog(
                self._open_dialog, allow_multiple=False,
                file_types=("申请资料 (*.pdf;*.png;*.jpg;*.jpeg)",),
            )
            if not selection:
                return {"status": "cancelled"}
            path = Path(selection[0])
            suffix = path.suffix.lower()
            if suffix not in IMAGE_SUFFIXES | {".pdf"} or not path.is_file():
                return {"status": "error", "message": "请选择可读取的 PDF、PNG、JPG 或 JPEG 文件。"}
            info = {"name": path.name, "type": suffix[1:].upper(), "bytes": path.stat().st_size}
        except (OSError, ValueError):
            return {"status": "error", "message": "无法读取文件信息。"}
        except Exception as exc:
            record_unhandled("Web file dialog", type(exc), exc, exc.__traceback__)
            return {"status": "error", "message": "无法打开文件选择器。"}
        with self._lock:
            self._generation += 1
            self._path, self._file = path, info
            self._state, self._message = "ready", "文件已选择，等待开始提取"
            self._started = self._elapsed = self._page_count = self._timings = None
            self._reset_fields()
            self._reset_seals()
            self._export_name = None
            self._change()
            return {"status": "selected", "snapshot": self._snapshot()}

    def edit_field(self, generation, key, value):
        with self._lock:
            if (generation == self._generation and self._state not in {"running", "choose_page"}
                    and isinstance(key, str) and key in self._fields and isinstance(value, str)):
                self._fields[key] = value
                self._status[key] = ("人工填写" if key in MANUAL_KEYS else
                                     "人工修改，待核对" if value.strip() else "未识别，需补充")
                self._change()
            return self._snapshot()

    def set_template(self, mode):
        with self._lock:
            if isinstance(mode, str) and mode in TEMPLATES:
                self._template = mode
                self._change()
            return self._snapshot()

    def set_business_type(self, business_type):
        with self._lock:
            if business_type in BUSINESS_TYPES and business_type != self._business_type:
                self._business_type = business_type
                self._change()
            return self._snapshot()

    def set_fill_signature_names(self, enabled):
        with self._lock:
            if isinstance(enabled, bool) and enabled != self._fill_signature_names:
                self._fill_signature_names = enabled
                self._change()
            return self._snapshot()

    def export_word(self, generation):
        # 快照与列表顺序一次取齐；打开原生对话框和写入文件时释放锁。
        with self._lock:
            if (generation != self._generation or self._closed or self._exporting
                    or self._state in {"running", "choose_page"}):
                return {"status": "cancelled"}
            name = TEMPLATES[self._template]
            template = TEMPLATE_DIR / name
            if not template.is_file():
                return {"status": "error", "message": "未找到所选 Word 模板"}
            values = application_word_values(name, self._fields)
            business_type = self._business_type
            fill_signature_names = self._fill_signature_names
            chosen = [entry for entry in self._entries if entry.selected]
            if len(chosen) > 3 or any(not entry.export_image for entry in chosen):
                return {"status": "error", "message": "勾选的印章无效，请核对候选"}
            slots = self._seal_slots()
            seals = tuple(slots[index].export_image if index in slots else None for index in range(3))
            directory = self._path.parent if self._path else PROJECT_DIR
            self._exporting = True
        try:
            selection = self._window.create_file_dialog(
                self._save_dialog, directory=str(directory),
                save_filename=f"{template.stem}_已填写.docx", file_types=("Word 文档 (*.docx)",),
            )
            if not selection:
                return {"status": "cancelled"}
            output = Path(selection[0])
            if output.suffix.lower() != ".docx":
                return {"status": "error", "message": "输出文件必须使用 .docx 扩展名"}
            if not application_word_name_is_safe(output, values):
                return {"status": "error", "message": "文件名不得包含证件号码、手机号或统一社会信用代码"}
            with self._lock:
                if self._closed or generation != self._generation:
                    return {"status": "cancelled"}
            fill_word_template(
                template, output, values, seals=seals, business_type=business_type,
                fill_signature_names=fill_signature_names,
            )
            with self._lock:
                if not self._closed and generation == self._generation:
                    self._export_name = output.name
                    self._change()
                    return {"status": "saved", "snapshot": self._snapshot()}
            return {"status": "saved"}
        except TemplateStructureError as exc:
            return {"status": "error", "message": str(exc)}
        except Exception as exc:
            record_unhandled("Web Word export", type(exc), exc, exc.__traceback__)
            return {"status": "error", "message": "Word 文件生成失败，请检查保存位置"}
        finally:
            with self._lock:
                self._exporting = False

    def start_extraction(self, generation):
        with self._lock:
            if (generation != self._generation or self._path is None or self._closed
                    or self._state in {"running", "choose_page"}):
                return self._snapshot()
            use_ai = bool(self._ai_config.get("enabled", False))
            if use_ai:
                if not is_ai_configured(self._ai_config):
                    self._state = "failed"
                    self._message = "请先点击「API 配置」填写接口地址、API Key 和模型名称。"
                    self._change()
                    return self._snapshot()
            else:
                record_resources(RESOURCE_DIR)
                if not models_are_ready():
                    self._state, self._message = "failed", "本地 OCR 模型不可用，请检查两套模型文件。"
                    self._change()
                    return self._snapshot()
            self._generation += 1
            self._started = perf_counter()
            self._elapsed = self._timings = None
            self._reset_fields()
            if self._path.suffix.lower() == ".pdf":
                self._reset_seals(preserve=True)
            if use_ai:
                self._launch_ai()
            else:
                self._launch()
            return self._snapshot()

    def submit_page(self, generation, page):
        with self._lock:
            if generation == self._generation and self._state == "choose_page":
                if type(page) is int and 1 <= page <= self._page_count:
                    self._launch(page)
                else:
                    self._message = f"请输入 1 至 {self._page_count} 之间的整数页码"
                    self._change()
            return self._snapshot()

    def cancel_page(self, generation):
        with self._lock:
            if generation == self._generation and self._state == "choose_page":
                self._complete("cancelled", "未选择目标页，提取已取消")
            return self._snapshot()

    def _launch(self, page=None):
        self._state, self._message = "running", "等待 OCR 工作锁"
        self._page_count = None
        self._change()
        Thread(target=self._run, args=(self._path, self._generation, page, self._seal_token), daemon=True).start()

    def _launch_ai(self):
        model = self._ai_config.get("model") or "云端模型"
        self._state, self._message = "running", f"正在调用 AI 识图（{model}）…"
        self._page_count = None
        self._change()
        cfg_copy = dict(self._ai_config)
        Thread(
            target=self._run_ai,
            args=(self._path, self._generation, self._seal_token, cfg_copy),
            daemon=True,
        ).start()

    def _complete(self, state, message):
        self._state, self._message = state, message
        self._elapsed = perf_counter() - self._started
        self._started = self._page_count = None
        self._change()

    def _run_ai(self, path, generation, seal_token, ai_config):
        auto_seals_queued = False

        def current():
            return not self._closed and generation == self._generation

        def queue_auto_seals():
            nonlocal auto_seals_queued
            if (path.suffix.lower() == ".pdf" and self._seal_token == seal_token
                    and not self._other_source and not self._seal_busy and self._pdf_source is None):
                auto_seals_queued = True
                self._seal_busy = True
                self._seal_update("正在按文字层和缓存查找印章页")

        try:
            field_specs = [(key, label) for _, fields in FIELD_SECTIONS for key, label in fields]
            extracted = extract_fields_with_ai(path, field_specs, ai_config)
            with self._lock:
                if not current():
                    return
                queue_auto_seals()
                matched = 0
                for key in FIELD_KEYS:
                    value = extracted.get(key, "").strip()
                    if value:
                        self._fields[key] = value
                        self._status[key] = "AI 识别，待核对"
                        matched += 1
                self._complete(
                    "finished",
                    f"AI 提取完成（识别 {matched} 项），请核对字段",
                )
            if auto_seals_queued:
                self._load_seals(path, seal_token, False)
        except Exception as exc:
            record_unhandled("Web AI OCR worker", type(exc), exc, exc.__traceback__)
            with self._lock:
                if current() and self._state == "running":
                    self._complete("failed", f"AI 识图失败：{exc}")

    def _run(self, path, generation, page, seal_token):
        # 所有回写都验证任务代次，换文件后旧任务只释放已有资源。
        auto_seals_queued = False

        def current():
            return not self._closed and generation == self._generation

        def cancelled():
            with self._lock:
                return not current()

        def stage(message):
            with self._lock:
                if current():
                    self._message = message
                    self._change()

        def require_page(count, elapsed, timings):
            with self._lock:
                if current():
                    queue_auto_seals()
                    self._state = "choose_page"
                    self._message = "未能可靠定位申请表，请选择目标页"
                    self._page_count = count
                    self._timings = asdict(timings)
                    self._change()

        def finish(extracted, elapsed, timings, success, error):
            with self._lock:
                if not current():
                    return
                self._timings = asdict(timings)
                if success:
                    queue_auto_seals()
                    for spec in EXTRACT_SPECS:
                        result = extracted.get(spec.key)
                        if result is not None and result.recognized:
                            self._fields[spec.key] = result.value
                            self._status[spec.key] = "已识别，待核对"
                self._complete("finished" if success else "failed",
                               "提取完成，请核对字段" if success else error + "，可重试或手动填写")

        def queue_auto_seals():
            # 与 OCR 结果同一次发布，防止 Web 在自动查找开始前停止轮询。
            nonlocal auto_seals_queued
            if (path.suffix.lower() == ".pdf" and self._seal_token == seal_token
                    and not self._other_source and not self._seal_busy and self._pdf_source is None):
                auto_seals_queued = True
                self._seal_busy = True
                self._seal_update("正在按文字层和缓存查找印章页")

        def locate_seals():
            if auto_seals_queued:
                self._load_seals(path, seal_token, False)

        try:
            run_application_extraction(
                path, self._reader, forced_page_number=page, cancelled=cancelled,
                on_stage=stage, on_page_required=require_page, on_result=finish,
                on_target=lambda target, count: stage(f"已定位第 {target} / {count} 页"),
                after_pdf=locate_seals,
            )
        except Exception as exc:
            record_unhandled("Web OCR worker", type(exc), exc, exc.__traceback__)
            with self._lock:
                if current() and self._state == "running":
                    self._complete("failed", "提取任务异常，请重试并查看本地诊断日志")

    def _close(self, *_):
        with self._lock:
            self._closed = True
            self._generation += 1