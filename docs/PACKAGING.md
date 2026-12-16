# Windows onedir 打包与交付

## 当前依据

本地 `.venv/pyvenv.cfg` 记录 Python 3.10.11，基础环境位于 Windows Python 3.10。生产和构建版本分别以 `requirements.txt`、`requirements-build.txt` 为准，PyInstaller 固定为 6.22.3。新机器使用匹配架构的 Windows Python，目标机兼容性须实测。

正式配置为 `Effi-onedir.spec`，入口为 `application_extractor.py`。`effi_spec_common.py` 收集两份 Word 模板、两套 PaddleOCR 模型、动态依赖与发行元数据。正式配置另收集 CustomTkinter assets，并运行 `effi_release_runtime_hook.py`。

## 打包前

1. 检查 Git 状态、拟发布源码提交、模型和模板。使用受控本地资源，排除客户资料及导出文件。
2. 确认两份模板为批准的空白模板。
3. 确认 `.paddlex/official_models/` 下 `PP-OCRv5_mobile_det`、`PP-OCRv5_mobile_rec` 各有 `inference.json`、`inference.pdiparams`、`inference.yml`。spec 会检查文件存在性。
4. 使用已有验证过的 Python 环境。文档命令不会在正常客户处理流程中自动执行。

```powershell
Set-Location D:\code\Effi
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m PyInstaller Effi-onedir.spec
```

本轮交接未执行这些命令。不要将文档中的命令视为以后任务的自动打包授权。

## 输出与资源路径

- 默认工作产物在 `build/Effi-onedir/`。
- spec 的 `EXE` 和 `COLLECT` 名称均为 `Effi`，默认交付目录为 `dist/Effi/`。
- 主程序为 `dist/Effi/Effi.exe`，依赖、模型、模板等在 `_internal/`。
- 源码运行从模块目录寻找资源，冻结运行使用 PyInstaller 的 `_MEIPASS`。
- 本地已有 `dist/Effi-v1`、`Effi-v2`、`Effi-v3` 和 ZIP 归档。`Effi-v3` 中确认存在 EXE 和 `_internal`，名称后缀是归档方式，无法仅凭目录时间证明与某个提交完全一致。

## 交付和验收

交付整个目录或保持其结构的 ZIP。建议归档时记录源码 SHA、依赖版本、构建日期、Windows 环境和验收结果，客户文件与构建目录分开。

在无开发环境的目标 Windows 机离线检查启动、模型加载、资料识别、人工编辑、全部字段可见、来源切换、PDF 手动页码、框选与排序、两种 Word 的 0～3 张印章、日期、长字段和打印排版。记录失败条件和脱敏日志。

## 其他配置

`Effi.spec` 是单文件配置，`Effi-debug.spec` 是带控制台的单文件调试配置。二者保留既有用途，正式 onedir 构建使用本页指定配置，不随意混用。

## 常见问题

| 现象 | 排查方向 |
| --- | --- |
| 模型缺失或无法离线识别 | 检查两个模型目录及三个必要文件，确认归档包含 `_internal` 完整资源 |
| 客服机仅拿到 EXE 后无法启动 | 核对整个 onedir 目录是否完整解压，依赖是否被移动或拦截 |
| 界面字体或图标异常 | 核对 CustomTkinter assets、目标机 DPI 和字体环境 |
| 动态模块缺失 | 根据调试信息核对共用收集规则，避免未经验证裁剪 Paddle 依赖 |
| 启动或识别慢 | 区分冷模型初始化、客户识别、按需印章整页 OCR、锁等待和最终墙钟 |
| Word 找不到模板或结构校验失败 | 检查正式模板文件名、资源位置和实际结构，不用客户填写后的文件覆盖模板 |

保留现有性能日志。正式无控制台模式将库输出重定向到安全输出流，排错可由维护者在源码或受控调试版本中复现；日志不得包含客户原文。


## 2026-11-12 稳定版本归档核对

当前继续使用 `Effi-onedir.spec`，默认输出 `dist/Effi/`，交付完整目录及 `_internal` 资源；不改变已有依赖、模型加载、运行时钩子或构建命令。LibreOffice 实验已取消，不属于 Effi 正式运行或打包必需组件，也不随包分发。本轮只做静态配置和文档核对，没有重新构建 EXE；稳定业务基准为 `17c6192`，现有发行包与该基准的对应关系仍以实际构建记录和人工验收为准。未来固定底图 PNG 方案尚未实现，若引入新的资源或交付要求，届时另行更新本页。


## 2026-11-17 目标机诊断日志

源码已增加标准库诊断包，静态导入由既有 PyInstaller 分析收集，不修改 spec、依赖或交付结构。本轮未构建；现有 EXE 不会自动获得该能力，需要维护者重新构建并验收。

复现后在资源管理器地址栏输入 `%LOCALAPPDATA%\Effi\logs`，收集对应时间的 `effi-进程号.log` 及其 `.1`、`.2` 备份；首选位置不可写时查看 `%TEMP%\Effi\logs`。每文件约 2 MiB，启动清理较旧会话日志。日志只供本地排查，分享前仍应人工检查脱敏情况。两处均不可写时无法落盘，不影响程序运行。

日志包括系统/CPU 型号（不等于实际验证 AVX）、依赖元数据版本、模型文件存在性/大小、提取阶段及耗时、脱敏异常链/调用位置和错误码。模型大小不代替哈希校验；Python 日志不能保证捕获引导程序加载失败、原生崩溃或安全软件直接终止。必要时结合 Windows 事件及安全保护历史，不要求关闭防护或安装 Python。

## 2026-11-18 Web 桌面验证环境

`desktop_web/requirements.txt` 仅用于 Web 入口的源码验证。验证机需具备 WebView2 Evergreen Runtime。应用使用本地静态资源，安装验证依赖与应用运行是两个阶段。Effi 1.0 正式交付仍以原 onedir 配置为准，Web 入口尚未进入正式打包范围。

## 2026-11-19 Effi 2.0 Web onedir 打包

Web 版使用独立的 `Effi-Web-onedir.spec`。构建入口 `desktop_web/frozen_entry.py` 以包方式调用现有 Web 入口。配置复用 `effi_spec_common.py` 和 `effi_release_runtime_hook.py`，保留两套本地 OCR 模型、两份 Word 模板和现有诊断日志。Web 桥接已直接引用 `application_processing`，Web spec 移除显式的 CustomTkinter 资源收集，仍交由 PyInstaller 分析第三方库的间接依赖。旧 Tk spec 和开发依赖清单继续用于回退。

在 Windows 开发机使用现有虚拟环境。从仓库根目录执行，已安装这两份清单中的依赖时可跳过安装命令。

```powershell
Set-Location D:\code\Effi
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt -r desktop_web/requirements.txt
.\.venv\Scripts\python.exe -m PyInstaller Effi-Web-onedir.spec
```

- 默认构建中间目录为 `build/Effi-Web-onedir/`，交付目录为 `dist/Effi-Web/`，入口为 `dist/Effi-Web/Effi-Web.exe`。交付整个目录或保持目录结构的 ZIP。
- `_internal/` 下包含 `desktop_web/assets/`、模型、模板及运行依赖。HTML、CSS、JavaScript 从本地读取。EXE 使用无控制台模式。
- 目标机需要 Microsoft Edge WebView2 Evergreen Runtime 和可用的 Windows .NET Framework。WebView2 Runtime 由目标机提供，可在隔离环境中先通过受信任的离线安装包部署。缺失时程序沿用现有提示并退出。首次启动前请完整解压，双击 `Effi-Web.exe`，应用运行无需 Python、Word 或 LibreOffice。
- 出包后在无开发环境的 Windows 机断网验收启动、界面与文件对话框、PDF 和图片 OCR、印章框选排序、两份 Word 模板导出及 `%LOCALAPPDATA%\Effi\logs`。另在缺少 WebView2 的环境检查启动提示。构建和实机验收结果待记录。
