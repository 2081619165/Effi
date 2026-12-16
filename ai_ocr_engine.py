"""零额外依赖的云端 AI 视觉 OCR 模块（兼容 OpenAI Chat Completions 接口）。"""

from __future__ import annotations

import base64
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

import fitz  # PyMuPDF

CONFIG_FILENAME = "ai_ocr_config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "base_url": "",
    "api_key": "",
    "model": "",
}


def get_config_path() -> Path:
    """打包后保存在 exe 同级目录，源码运行时保存在项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / CONFIG_FILENAME
    return Path(__file__).resolve().parent / CONFIG_FILENAME


def load_ai_config() -> Dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    path = get_config_path()
    if path.is_file():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for key in DEFAULT_CONFIG:
                    if key in saved:
                        val = saved[key]
                        if key == "enabled":
                            config[key] = bool(val)
                        elif isinstance(val, str):
                            config[key] = val.strip()
        except Exception:
            pass
    return config


def save_ai_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    config = load_ai_config()
    for key in DEFAULT_CONFIG:
        if key in updates:
            val = updates[key]
            if key == "enabled":
                config[key] = bool(val)
            elif isinstance(val, str):
                config[key] = val.strip()
    get_config_path().write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return config


def is_ai_configured(config: Dict[str, Any] | None = None) -> bool:
    cfg = config or load_ai_config()
    return bool(cfg.get("base_url") and cfg.get("api_key") and cfg.get("model"))


def _build_endpoint(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url:
        raise ValueError("请先填写 API Base URL")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def _supports_thinking_disable(base_url: str, model: str) -> bool:
    """智谱 GLM-4.5V/4.6V/4.7/5 系列默认开启思考模式，提取任务显式关闭可大幅提速。"""
    u = base_url.lower()
    m = model.lower()
    return ("bigmodel.cn" in u or "z.ai" in u) and any(
        tag in m for tag in ("glm-4.5", "glm-4.6", "glm-4.7", "glm-5")
    )


def _post_chat_completions(
    base_url: str,
    api_key: str,
    payload: Dict[str, Any],
    timeout: float = 90.0,
) -> Dict[str, Any]:
    endpoint = _build_endpoint(base_url)
    api_key = api_key.strip()
    if not api_key:
        raise ValueError("请先填写 API Key")

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            err_json = json.loads(err_body)
            detail = (
                err_json.get("error", {}).get("message")
                or err_json.get("message")
                or err_body[:180]
            )
        except Exception:
            detail = str(exc.reason)
        raise RuntimeError(f"接口返回 HTTP {exc.code}：{detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接接口地址：{exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError("请求超时，请检查网络或模型响应速度") from exc


def test_ai_connection(base_url: str, api_key: str, model: str) -> str:
    model = model.strip()
    if not model:
        raise ValueError("请先填写模型名称")
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "请仅回复 OK"}],
        "max_tokens": 16,
        "temperature": 0,
    }
    if _supports_thinking_disable(base_url, model):
        payload["thinking"] = {"type": "disabled"}

    data = _post_chat_completions(
        base_url=base_url,
        api_key=api_key,
        payload=payload,
        timeout=30.0,
    )
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("接口未返回有效回复内容")
    content = choices[0].get("message", {}).get("content", "")
    return str(content).strip() or "OK"


def _file_to_data_urls(
    path: Path,
    max_pdf_pages: int = 4,
    max_side: int = 2000,
    jpeg_quality: int = 88,
) -> List[str]:
    """统一通过 PyMuPDF 缩放并压缩为 JPEG，兼顾清晰度与上传速度。"""
    urls: List[str] = []
    is_pdf = path.suffix.lower() == ".pdf"
    doc = fitz.open(str(path))
    try:
        limit = max_pdf_pages if is_pdf else 1
        for index, page in enumerate(doc):
            if index >= limit:
                break
            rect = page.rect
            longest = max(rect.width, rect.height, 1.0)
            scale = (max_side / longest) if is_pdf else min(1.0, max_side / longest)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            try:
                raw_jpg = pix.tobytes("jpeg", jpg_quality=jpeg_quality)
            except TypeError:
                raw_jpg = pix.tobytes("jpeg")
            b64 = base64.b64encode(raw_jpg).decode("ascii")
            urls.append(f"data:image/jpeg;base64,{b64}")
    finally:
        doc.close()
    return urls


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise RuntimeError("AI 返回结果不是合法的 JSON 对象")
    return parsed


def extract_fields_with_ai(
    path: Path,
    field_specs: Iterable[Tuple[str, str]],
    config: Dict[str, Any] | None = None,
) -> Dict[str, str]:
    """调用云端视觉模型提取申请表字段，返回 {field_key: value} 字典。"""
    cfg = config or load_ai_config()
    base_url = str(cfg.get("base_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    if not (base_url and api_key and model):
        raise ValueError("尚未完成 API 配置，请先点击「API 配置」填写地址、Key 和模型名称")

    spec_list = list(field_specs)
    schema_lines = [f'  "{key}": "{label}"' for key, label in spec_list]
    prompt = (
        "你是 CA 数字证书申请资料识别助手。请仔细查看图片中的申请表、营业执照或身份证，按表格栏位准确提取对应字段。\n"
        "提取规则：\n"
        "1. 严格区分「法定代表人信息」与「经办人信息」两块区域，逐栏独立读取，严禁将经办人身份证号/手机号填入法定代表人栏，也严禁互抄。\n"
        "2. 严禁将身份证号的前 11 位（如 130 开头）截断当作手机号；手机号必须从标有「手机/电话」的对应栏位读取。\n"
        "3. 邮箱字段必须包含 '@'，若表格中邮箱为空，必须输出 \"\"，严禁把手机号或数字串填入邮箱。\n"
        "4. 统一社会信用代码严格为 18 位大写字母和数字，身份证号严格为 18 位（若中间有空格或分格请去掉空格合并为连续 18 位），手机号为 11 位，逐位核对切勿漏位。\n"
        "5. 忽略表格格子竖线、印章遮挡以及被横线划掉作废的文字；若涂改旁或格线外侧有新写的号码，必须提取新写的有效值。\n"
        "6. 严格只输出纯 JSON 对象，不要附加任何解释或 Markdown 标记；未找到的字段填 \"\"。\n"
        "输出 JSON 字段定义：\n{\n"
        + ",\n".join(schema_lines)
        + "\n}"
    )

    content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for data_url in _file_to_data_urls(path):
        content.append({"type": "image_url", "image_url": {"url": data_url}})

    payload: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.05,
    }
    if _supports_thinking_disable(base_url, model):
        payload["thinking"] = {"type": "disabled"}

    data = _post_chat_completions(
        base_url=base_url,
        api_key=api_key,
        payload=payload,
        timeout=90.0,
    )
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("AI 模型未返回识别结果")
    msg_content = choices[0].get("message", {}).get("content", "")
    if isinstance(msg_content, list):
        msg_content = "".join(
            part.get("text", "") for part in msg_content if isinstance(part, dict)
        )
    parsed = _extract_json_object(str(msg_content))

    result: Dict[str, str] = {}
    for key, _ in spec_list:
        val = parsed.get(key)
        if val is None:
            continue
        text = str(val).strip()
        if not text:
            continue
        if "id_card" in key.lower():
            text = re.sub(r"\s+", "", text).upper()
        result[key] = text
    return result