"""Web 印章会话，复用本地来源读取和 PDF 工作锁。"""

from base64 import b64encode
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from threading import Thread
from uuid import uuid4

from PIL import Image

from diagnostics import record_unhandled
from seals.extraction import SealCandidate, UnsupportedCropMode, crop_candidate, pdf_candidates, read_seal_images
from seals.pdf_pages import PdfPageError


def image_url(data, thumbnail=False):
    with Image.open(BytesIO(data)) as image:
        if thumbnail:
            image.thumbnail((144, 144))
        elif image.format in {"PNG", "JPEG", "GIF", "BMP", "WEBP"} and image.getexif().get(274, 1) == 1:
            kind = image.format.lower()
            return f"data:image/{kind};base64," + b64encode(data).decode("ascii")
        output = BytesIO()
        preview = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
        # 去除预览的自动旋转元数据，使画布与 Pillow 原始像素坐标一致。
        preview.info.pop("exif", None)
        preview.save(output, format="PNG")
    return "data:image/png;base64," + b64encode(output.getvalue()).decode("ascii")


@dataclass
class Entry:
    candidate: SealCandidate
    source: str
    thumbnail: str
    id: str
    version: int = 0
    selected: bool = False

    @classmethod
    def build(cls, candidate, source):
        return cls(candidate, source, image_url(candidate.data, thumbnail=True), uuid4().hex)

    @property
    def export_image(self):
        # Tk 的待框选标志兼作 PDF 缩略图标记。Web 只使用验证过的原图或裁剪字节。
        candidate = self.candidate
        if candidate.pdf_page is not None and not candidate.selectable:
            return candidate.source_data
        return candidate.data

    @property
    def selection_hint(self):
        if not self.export_image:
            return "仅有缩略图，请先打开高清原图" if self.candidate.pdf_page is not None else "没有可用的印章图片"
        if self.candidate.selectable:
            return ""
        if self.candidate.pdf_page is not None:
            return "整页可直接选用，建议先框选印章"
        return "原图可直接选用，包含多章时建议先框选"


class SealSession:
    def _reset_seals(self, preserve=False, other=None):
        self._seal_token = getattr(self, "_seal_token", 0) + 1
        self._other_source = other
        # 活动来源与本客户上次选择的外部文件分开记录。
        if not preserve or other is not None:
            self._last_other_source = other
        self._pdf_source = None
        self._entries = [e for e in self._entries if e.selected and e.export_image] if preserve else []
        if not preserve:
            self._occupied_slots = set()
        self._seal_busy = False
        self._seal_extracted = False
        self._seal_message = "尚未选择印章"
        self._seal_revision = getattr(self, "_seal_revision", 0) + 1

    def _seal_state(self):
        path = self._other_source or self._path
        slots = {entry.id: slot for slot, entry in self._seal_slots().items()}
        return {
            "token": self._seal_token, "revision": self._seal_revision,
            "source": "其他文件" if self._other_source else "当前 PDF",
            "filename": path.name if path and (self._other_source or path.suffix.lower() == ".pdf") else "",
            "saved_other": self._last_other_source.name if self._last_other_source else "",
            "busy": self._seal_busy, "extracted": self._seal_extracted, "message": self._seal_message,
            "pages": self._pdf_source.page_count if self._pdf_source else 0,
            "entries": [
                {"id": e.id, "version": e.version, "source": e.source,
                 "context": e.candidate.context.split(" · 待框选", 1)[0],
                 "page": e.candidate.pdf_page, "thumbnail": e.thumbnail,
                 "can_preview": bool(e.candidate.source_data or (
                     self._pdf_source if e.candidate.pdf_page is not None and not e.candidate.selectable
                     else e.candidate.data)),
                 "selectable": bool(e.export_image), "selected": e.selected,
                 "selection_hint": e.selection_hint,
                 "slot": slots.get(e.id)}
                for e in self._entries
            ],
        }

    def _seal_update(self, message):
        self._seal_message = message
        self._seal_revision += 1
        self._change()

    def use_current_pdf(self):
        with self._lock:
            if self._other_source is not None:
                self._reset_seals(preserve=True)
                self._seal_update("已切换至当前 PDF")
            return self._snapshot()

    def use_saved_seal_file(self):
        with self._lock:
            if self._last_other_source is not None and self._other_source is None:
                self._reset_seals(preserve=True, other=self._last_other_source)
                self._seal_update("已切回上次选择的文件，可开始提取")
            return self._snapshot()

    def choose_seal_file(self):
        with self._lock:
            token = self._seal_token
        try:
            selection = self._window.create_file_dialog(
                self._open_dialog, allow_multiple=False,
                file_types=("印章资料 (*.pdf;*.docx;*.png;*.jpg;*.jpeg)",),
            )
            if not selection:
                return {"status": "cancelled"}
            path = Path(selection[0])
            if path.suffix.lower() not in {".pdf", ".docx", ".png", ".jpg", ".jpeg"} or not path.is_file():
                return {"status": "error", "message": "请选择有效的印章资料文件。"}
        except Exception as exc:
            record_unhandled("Web seal file dialog", type(exc), exc, exc.__traceback__)
            return {"status": "error", "message": "无法打开印章资料选择器。"}
        with self._lock:
            if self._closed or token != self._seal_token:
                return {"status": "cancelled"}
            self._reset_seals(preserve=True, other=path)
            self._seal_update("来源已选定，可开始提取")
            return {"status": "selected", "snapshot": self._snapshot()}

    def extract_seals(self):
        with self._lock:
            path = self._other_source or self._path
            if self._seal_busy or self._closed:
                return self._snapshot()
            if not path or (not self._other_source and path.suffix.lower() != ".pdf"):
                self._seal_update("请导入客户 PDF，或选择其他印章资料")
                return self._snapshot()
            self._reset_seals(preserve=True, other=self._other_source)
            self._seal_busy = True
            self._seal_update("等待印章来源读取")
            Thread(target=self._load_seals, args=(path, self._seal_token, True), daemon=True).start()
            return self._snapshot()

    def _load_seals(self, path, token, allow_ocr):
        def valid():
            return not self._closed and self._seal_token == token

        def cancelled():
            with self._lock:
                return not valid()

        def progress(message):
            with self._lock:
                if valid():
                    self._seal_update(message)

        source = None
        entries = []
        succeeded = False
        try:
            if path.suffix.lower() == ".pdf":
                source = self._reader.find(path, progress, cancelled, allow_ocr=allow_ocr)
                if source is None:
                    return
                candidates, notice = pdf_candidates(source, set()), source.notice
            else:
                candidates, notice = read_seal_images(path)
                if path.suffix.lower() == ".docx":
                    notice = notice.replace(
                        "张待框选原图，请框选并保存所需印章后确认填充。",
                        "张内嵌原图，可直接选用；含多章时建议先框选。")
            entries = [Entry.build(candidate, path.name) for candidate in candidates]
            succeeded = True
        except PdfPageError as exc:
            notice = str(exc)
        except Exception as exc:
            record_unhandled("Web seal source", type(exc), exc, exc.__traceback__)
            notice = "印章资料读取失败，请检查文件后重试"
        with self._lock:
            if valid():
                self._pdf_source = source
                for entry in entries:
                    if entry.candidate.selectable and self._selected_count() < 3:
                        self._select_seal(entry)
                    self._entries.append(entry)
                self._seal_busy = False
                self._seal_extracted = allow_ocr and succeeded
                self._seal_update(notice)

    def _selected_count(self):
        return sum(e.selected for e in self._entries)

    def _seal_slots(self):
        # 格位只记录哪些位置占用，候选列表仍决定已选项的相对顺序。
        return dict(zip(sorted(self._occupied_slots), (e for e in self._entries if e.selected)))

    def _select_seal(self, entry):
        if not entry.selected:
            self._occupied_slots.add(next(index for index in range(3) if index not in self._occupied_slots))
            entry.selected = True

    def toggle_seal(self, token, id, version):
        with self._lock:
            entry = self._valid_entry(token, id, version)
            if entry and entry.export_image:
                if not entry.selected and self._selected_count() >= 3:
                    self._seal_update("最多勾选三张，请先取消一张")
                else:
                    if entry.selected:
                        slot = next(index for index, item in self._seal_slots().items() if item is entry)
                        self._occupied_slots.remove(slot)
                        entry.selected = False
                    else:
                        self._select_seal(entry)
                    self._seal_update(f"已勾选 {self._selected_count()} 张，按列表顺序填入")
            return self._snapshot()

    def move_seal(self, token, id, version, step):
        with self._lock:
            entry = self._valid_entry(token, id, version)
            if entry and type(step) is int and step in (-1, 1):
                index = self._entries.index(entry)
                target = index + step
                if 0 <= target < len(self._entries):
                    self._entries[index], self._entries[target] = self._entries[target], entry
                    self._seal_update("已更新印章填入顺序")
            return self._snapshot()

    def drop_seal(self, token, revision, id, version, kind, target):
        with self._lock:
            entry = self._valid_entry(token, id, version)
            if entry is None or revision != self._seal_revision:
                return {"snapshot": self._snapshot(), "error": "候选已更新，请重新拖动"}

            if kind == "slot":
                if not entry.export_image:
                    return {"snapshot": self._snapshot(), "error": entry.selection_hint}
                if type(target) is not int or not 0 <= target < 3:
                    return {"snapshot": self._snapshot(), "error": "拖放位置无效"}
                slots = self._seal_slots()
                previous = next((index for index, item in slots.items() if item is entry), None)
                if previous == target:
                    return {"snapshot": self._snapshot()}
                replaced = slots.get(target)
                if previous is not None:
                    del slots[previous]
                    if replaced is not None:
                        slots[previous] = replaced
                elif replaced is not None:
                    replaced.selected = False
                slots[target] = entry
                entry.selected = True
                self._occupied_slots = set(slots)
                selected = iter(slots[index] for index in sorted(slots))
                self._entries = [next(selected) if item.selected else item for item in self._entries]
                self._seal_update("已替换采集格印章" if previous is None and replaced is not None
                                  else "已更新采集格")
            elif kind in ("before", "after"):
                anchor = self._entry(target)
                if anchor is None or anchor is entry:
                    return {"snapshot": self._snapshot(), "error": "拖放位置已失效"}
                self._entries.remove(entry)
                self._entries.insert(self._entries.index(anchor) + (kind == "after"), entry)
                self._seal_update("已更新印章顺序")
            else:
                return {"snapshot": self._snapshot(), "error": "拖放位置无效"}
            return {"snapshot": self._snapshot()}

    def _entry(self, id):
        return next((entry for entry in self._entries if entry.id == id), None)

    def _valid_entry(self, token, id, version):
        if not self._closed and token == self._seal_token:
            entry = self._entry(id)
            if entry is not None and entry.version == version:
                return entry
        return None

    def preview_seal(self, token, id, version, original=False, page=None):
        # 桥接线程完成渲染或编码，等待 PDF 锁时不持有会话锁。
        with self._lock:
            if self._closed or token != self._seal_token:
                return {"status": "stale"}
            entry = self._valid_entry(token, id, version) if id else None
            pdf = self._pdf_source
            if id and entry is None:
                return {"status": "stale"}
            if not id:
                if not pdf or type(page) is not int or not 1 <= page <= pdf.page_count:
                    return {"status": "error", "message": "请输入有效的 PDF 页码"}
                entry = next((e for e in self._entries if not e.candidate.selectable
                              and e.candidate.pdf_page == page), None)
                if entry:
                    id, version = entry.id, entry.version
            candidate = entry.candidate if entry else None
        try:
            missing_pdf_pixels = candidate is None or (candidate.pdf_page is not None and not candidate.selectable)
            render = missing_pdf_pixels and (candidate is None or not candidate.source_data)
            rendered = None
            if render:
                rendered = self._reader.render(pdf, page if candidate is None else candidate.pdf_page)
                data = rendered.data
            elif missing_pdf_pixels or (original and candidate.source_data):
                data = candidate.source_data
            else:
                data = candidate.data
            with Image.open(BytesIO(data)) as image:
                width, height = image.size
            url = image_url(data)
            new_entry = None
            if entry is None:
                new_entry = Entry.build(replace(rendered, selectable=False, pdf_page=page,
                                                position=(page, 0, 0), source_data=data), pdf.path.name)
        except PdfPageError as exc:
            return {"status": "error", "message": str(exc)}
        except Exception as exc:
            record_unhandled("Web seal preview", type(exc), exc, exc.__traceback__)
            return {"status": "error", "message": "无法读取原图，请重新提取印章"}
        with self._lock:
            if self._closed or token != self._seal_token or (id and not self._valid_entry(token, id, version)):
                return {"status": "stale"}
            if new_entry:
                # 同页并发预览时只保留一个待框选候选。
                entry = next((e for e in self._entries if not e.candidate.selectable
                              and e.candidate.pdf_page == page), None)
                if entry is None:
                    entry = new_entry
                    self._entries.append(entry)
                    self._seal_update(new_entry.selection_hint)
            elif rendered:
                entry.candidate = replace(candidate, source_data=data)
                self._seal_update(entry.selection_hint)
            return {"status": "ready", "id": entry.id, "version": entry.version,
                    "token": token, "url": url, "width": width, "height": height,
                    "context": entry.selection_hint or entry.candidate.context}

    def save_seal_crop(self, token, id, version, bounds, as_new=False):
        with self._lock:
            entry = self._valid_entry(token, id, version)
            if entry is None:
                return {"status": "stale"}
            candidate = entry.candidate
            data = candidate.source_data or candidate.data
            if candidate.pdf_page is not None and not entry.export_image:
                return {"status": "error", "message": "请先打开 PDF 原图"}
        try:
            with Image.open(BytesIO(data)) as image:
                cropped = crop_candidate(candidate, image, data, bounds)
            result = Entry.build(cropped, entry.source)
        except UnsupportedCropMode as exc:
            return {"status": "error", "message": str(exc)}
        except Exception as exc:
            record_unhandled("Web seal crop", type(exc), exc, exc.__traceback__)
            return {"status": "error", "message": "裁剪失败，请检查原图及选区"}
        with self._lock:
            if not self._valid_entry(token, id, version):
                return {"status": "stale"}
            if (as_new or not entry.selected) and self._selected_count() >= 3:
                return {"status": "error", "message": "已选满三张，请先取消一张再保存裁剪"}
            if as_new:
                self._entries.insert(self._entries.index(entry) + 1, result)
                self._select_seal(result)
            else:
                entry.candidate, entry.thumbnail = result.candidate, result.thumbnail
                entry.version += 1
                self._select_seal(entry)
            self._seal_update("已保存裁剪并勾选")
            return {"status": "saved", "snapshot": self._snapshot()}
