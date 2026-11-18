"""仅使用标准库的本地诊断，不记录客户原文或变量快照。"""

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import traceback
from importlib.metadata import version, PackageNotFoundError


LOGGER = logging.getLogger("effi.diagnostics")
LOGGER.addHandler(logging.NullHandler())
LOGGER.propagate = False
LOG_PATH = None


class _QuietFileHandler(RotatingFileHandler):
    def handleError(self, record):
        # 日志目录失效或磁盘写满不应打断业务，也不回显原始消息。
        pass


def record(message, *args):
    try:
        LOGGER.info(message, *args)
    except Exception:
        pass


def record_unhandled(kind, exc_type, exc, tb):
    # 未知阶段可能携带客户文本，仅保留类型、错误码和完整调用位置。
    lines = [f"{kind}: {exc_type.__module__}.{exc_type.__qualname__}"]
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        lines.append(f"exception={type(current).__name__} winerror={getattr(current, 'winerror', None)} errno={getattr(current, 'errno', None)}")
        for frame in traceback.extract_tb(tb if current is exc else current.__traceback__):
            lines.append(f"  {Path(frame.filename).name}:{frame.lineno} in {frame.name}")
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    record("\n".join(lines))


def initialize():
    global LOG_PATH
    if LOG_PATH is not None:
        return
    # 每个进程独立轮转，避免多个 Effi 实例争抢同一文件。
    roots = []
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]))
    roots.append(Path(tempfile.gettempdir()))
    for base in roots:
        try:
            directory = base / "Effi" / "logs"
            directory.mkdir(parents=True, exist_ok=True)
            for stale in sorted(directory.glob("effi-*.log*"), key=lambda p: p.stat().st_mtime)[:-18]:
                try:
                    stale.unlink()
                except OSError:
                    pass
            path = directory / f"effi-{os.getpid()}.log"
            handler = _QuietFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(threadName)s %(message)s"))
            LOGGER.addHandler(handler)
            LOGGER.setLevel(logging.INFO)
            LOG_PATH = path
            break
        except Exception:
            continue
    record("session start frozen=%s python=%s arch=%s windows=%s", bool(getattr(sys, "frozen", False)), platform.python_version(), platform.machine(), platform.version())
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0]
            record("CPU=%s (型号不等于已验证 AVX 支持)", cpu)
        except OSError:
            record("CPU metadata unavailable")
    for package in ("paddlepaddle", "paddleocr", "paddlex", "PyMuPDF", "pyinstaller"):
        try:
            record("dependency %s=%s", package, version(package))
        except PackageNotFoundError:
            record("dependency %s metadata unavailable", package)
    sys.excepthook = lambda kind, exc, tb: record_unhandled("unhandled main", kind, exc, tb)
    threading.excepthook = lambda args: record_unhandled("unhandled thread", args.exc_type, args.exc_value, args.exc_traceback)


def record_resources(resource_dir):
    try:
        for model in ("PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec"):
            for filename in ("inference.json", "inference.pdiparams", "inference.yml"):
                path = resource_dir / ".paddlex" / "official_models" / model / filename
                record("model %s/%s present=%s bytes=%s", model, filename, path.is_file(), path.stat().st_size if path.is_file() else 0)
        configured = os.environ.get("PADDLE_PDX_CACHE_HOME")
        record("cache environment differs_from_bundled=%s", bool(configured and Path(configured) != resource_dir / ".paddlex"))
    except Exception as exc:
        record_unhandled("resource inspection", type(exc), exc, exc.__traceback__)


try:
    initialize()
except Exception:
    # 包含环境元数据读取异常；诊断失败不能阻止启动。
    pass
