# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files


project_dir = Path(SPECPATH)
sys.path.insert(0, str(project_dir))
from effi_spec_common import collect_build_inputs


datas, binaries, hiddenimports, excludes = collect_build_inputs(project_dir)
datas.append((str(project_dir / "desktop_web" / "assets"), "desktop_web/assets"))

# Web 桥接目前仍导入旧模块中的共用业务，保留其间接依赖。
datas += collect_data_files("customtkinter", includes=["assets/**/*"])

# pywebview 和 pythonnet 的 PyInstaller 钩子收集桥接脚本及原生库。
hiddenimports += ["webview.platforms.winforms", "webview.platforms.edgechromium"]

for model_name in ("PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec"):
    for filename in ("inference.json", "inference.pdiparams", "inference.yml"):
        model_file = project_dir / ".paddlex" / "official_models" / model_name / filename
        if not model_file.is_file():
            raise SystemExit(f"本地 OCR 模型缺少 {model_name}/{filename}，无法构建离线发布版本")

a = Analysis(
    [str(project_dir / "desktop_web" / "frozen_entry.py")],
    pathex=[str(project_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    runtime_hooks=[str(project_dir / "effi_release_runtime_hook.py")],
    excludes=excludes,
)
pyz = PYZ(a.pure)

app_name = "Effi-Web"
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    debug=False,
    strip=False,
    upx=False,
    console=False,
    contents_directory="_internal",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=app_name,
)
