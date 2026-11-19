"""读取原始图片字节，候选是否为印章由客服确认。"""

from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
import warnings

from docx import Document
from docx.image.image import Image as DocxImage
from docx.oxml.ns import qn
from PIL import Image
from .regions import collection_label


@dataclass(frozen=True)
class SealCandidate:
    data: bytes
    width: int
    height: int
    context: str
    selectable: bool = True
    position: tuple[int, int, int] = (0, 0, 0)
    source_data: bytes | None = None
    pdf_page: int | None = None


def candidate_from_bytes(data: bytes, context: str) -> SealCandidate:
    # 只验证编码和尺寸，插入 Word 时沿用原始字节。
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(data)) as image:
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("不支持多帧图片")
            image.load()
            width, height = image.size
    DocxImage.from_blob(data)
    return SealCandidate(data, width, height, context)


def read_seal_images(path: Path):
    """沿用独立图片直用、DOCX 原图待框选的来源规则。"""
    if path.suffix.lower() == ".docx":
        return extract_docx_images(path)
    if path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
        original = candidate_from_bytes(path.read_bytes(), "图片原图，可直接使用或框选裁剪")
        return [original], "已读取原始图片，可直接使用或框选裁剪"
    raise ValueError("不支持的印章来源")


def pdf_candidates(source, existing):
    for page in source.matches:
        if page not in existing and page in source.thumbnails:
            candidate = candidate_from_bytes(source.thumbnails[page], f"PDF 第 {page} 页 · 待框选")
            yield replace(candidate, selectable=False, position=(page, 0, 0), pdf_page=page)


class UnsupportedCropMode(ValueError):
    pass


def crop_candidate(source, original, original_data, bounds):
    """按原图像素保存 PNG，同时保留原图和页码以便重裁。"""
    if (not isinstance(bounds, (tuple, list)) or len(bounds) != 4
            or any(type(value) is not int for value in bounds)):
        raise ValueError("请提供整数像素坐标")
    left, top, right, bottom = bounds
    if not (0 <= left < right <= original.width and 0 <= top < bottom <= original.height):
        raise ValueError("选区超出原图范围")
    cropped = original.crop(bounds)
    if cropped.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
        raise UnsupportedCropMode("该颜色模式无法无损保存为 PNG")
    output = BytesIO()
    cropped.save(output, format="PNG")
    context = (f"PDF 第 {source.pdf_page} 页人工裁剪" if source.pdf_page is not None
               else "人工框选的实际裁剪图片")
    candidate = candidate_from_bytes(output.getvalue(), context)
    return replace(candidate, position=(source.position[0], top, left),
                   source_data=original_data, pdf_page=source.pdf_page)


def extract_docx_images(path: Path) -> tuple[list[SealCandidate], str]:
    document = Document(path)
    candidates = []
    unsupported = 0
    source_order = 0
    # 延续验证工具的表格标签关联方式，同时展示区域外图片供人工核对。
    for node in document.element.iter():
        if node.tag in {qn("w:drawing"), qn("w:pict")}:
            has_image = any(child.tag in {qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata"}
                            for child in node.iter())
            if not has_image:
                unsupported += 1
        if node.tag not in {qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata"}:
            if node.tag in {qn("w:object"), "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}wsp"}:
                unsupported += 1
            continue
        relationship = node.get(qn("r:embed")) or node.get(qn("r:id"))
        part = document.part.related_parts.get(relationship)
        if part is None:
            unsupported += 1
            continue
        source_order += 1
        in_collection = False
        parent = next(node.iterancestors(qn("w:tr")), None)
        if parent is not None:
            # 仅关联最近的表格行或该表格标题，避免外层整表标签污染其他区域。
            header = parent.getparent().find(qn("w:tr"))
            row_text = "".join(item.text or "" for item in parent.iter(qn("w:t")))
            header_text = "".join(item.text or "" for item in header.iter(qn("w:t"))) if header is not None else ""
            in_collection = collection_label(row_text) or collection_label(header_text)
        try:
            candidate = candidate_from_bytes(part.blob, "原始图片")
            context = "DOCX 采集区原图 · 待框选" if in_collection else "DOCX 其他原图 · 待框选，请排除 Logo 等"
            candidates.append(SealCandidate(candidate.data, candidate.width, candidate.height,
                                            context, False, (source_order, 0, 0)))
        except Exception:
            unsupported += 1
    notice = f"找到 {len(candidates)} 张待框选原图，请框选并保存所需印章后确认填充。"
    if unsupported:
        notice += f"有 {unsupported} 处特殊对象、链接图片或不支持的编码未能提取，请核对原文件。"
    if not candidates:
        notice += "未找到可读取的内嵌图片；可将特殊对象人工另存为 PNG/JPG。"
    return candidates, notice
