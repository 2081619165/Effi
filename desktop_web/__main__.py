"""Effi 2.0 桌面验证入口。"""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys



RUNTIME_KEY = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def runtime_available():
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, RUNTIME_KEY, 0, winreg.KEY_READ | view) as key:
                    value, _ = winreg.QueryValueEx(key, "pv")
                if isinstance(value, str) and any(int(part) for part in value.split(".")):
                    return True
            except (OSError, ValueError):
                continue
    return False


def window_size():
    # 获取扣除任务栏的主屏工作区，交给宿主处理窗口边框与缩放。
    area = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):
        return min(960, area.right - area.left - 24), min(680, area.bottom - area.top - 24)
    return 960, 680


def main():
    if sys.platform != "win32":
        print("Effi 2.0 桌面验证需要 Windows 和 WebView2 Runtime。", file=sys.stderr)
        return 1

    def fail(message):
        print(message, file=sys.stderr)
        ctypes.windll.user32.MessageBoxW(None, message, "Effi 2.0 · 启动失败", 0x10)
        return 1

    if not runtime_available():
        return fail("未检测到 Microsoft Edge WebView2 Evergreen Runtime。请安装后重新启动 Effi 2.0。")

    try:
        import webview
        from webview.guilib import initialize
    except ImportError:
        return fail("桌面验证依赖不可用。请按 README 安装 desktop_web/requirements.txt。")

    try:
        # 固定版本的后端仍可能因环境不满足而选择 MSHTML，创建窗口前拦截。
        if initialize("edgechromium").renderer != "edgechromium":
            return fail("WebView2 后端不可用。请检查 WebView2 Runtime 和 .NET Framework。")
        width, height = window_size()
        from .bridge import ApplicationBridge

        bridge = ApplicationBridge(webview.FileDialog.OPEN, webview.FileDialog.SAVE)
        index = Path(__file__).resolve().with_name("assets") / "index.html"
        bridge._window = webview.create_window(
            "Effi 2.0 · 申请资料核对", index.as_uri(), js_api=bridge,
            width=width, height=height, min_size=(min(800, width), min(560, height)),
            frameless=False, resizable=True, text_select=True,
        )
        bridge._window.events.closed += bridge._close
        webview.start(gui="edgechromium", http_server=False, private_mode=True)
    except Exception as exc:
        return fail(f"WebView2 窗口启动失败（{type(exc).__name__}）。请检查桌面依赖和系统运行时。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
