# 循跡的開發與重建

Windows x64，CPython 3.11，UI 使用 PySide6 Essentials。主程式不依賴 OpenAI SDK。生產模式的模型工作一律走已用 ChatGPT 登入的 Codex CLI。應用程式沒有內建任何帳號、金鑰或模型服務。讀取 Git 版本需要 Git for Windows。

在原始碼資料夾使用 PowerShell。以下步驟使用獨立 Python 環境。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe app.py
```

## 測試與打包

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
Remove-Item Env:QT_QPA_PLATFORM
.\.venv\Scripts\python.exe build.py
```

測試集以暫存目錄、獨立 Git 儲存庫和可控的模型回應執行，不使用訂閱。build.py 預設輸出 dist\TraceDesk.exe。只會在建置子程序縮小 PATH 搜尋範圍，避免其他軟體的 ICU DLL 被誤包。若要指定建置暫存及成品位置，可使用 --work 與 --dist。

驗證打包後的原生視窗、範例、記憶、登入及 Git。限驗證用資料夾，測試不會呼叫模型。執行前先確保這個 PowerShell 工作階段沒有其他 TRACEDESK_HOME 設定。

```powershell
$env:TRACEDESK_HOME = Join-Path $env:TEMP ("TraceDesk-check-" + [guid]::NewGuid().ToString("N"))
$process = Start-Process -FilePath .\dist\TraceDesk.exe -ArgumentList "--self-test" -WindowStyle Hidden -Wait -PassThru
$process.ExitCode
Get-Content "$env:TRACEDESK_HOME\self-test*.txt" -Encoding UTF8
Remove-Item Env:TRACEDESK_HOME
```

## 模組分工

- app.py 負責啟動、單一執行個體和自我檢查。
- tracedesk/files.py 從 Git 物件或工作目錄取出正規化的 UTF-8 快照，不 checkout、不暫存變更。
- tracedesk/store.py 保存 SQLite 快照、去重內容、任務、引用、批次進度及修訂歷史。
- tracedesk/knowledge.py 處理規範優先順序、內容選取、差異分批、引文驗證、提示詞與結構化輸出格式。
- tracedesk/bridge.py 清理環境、檢查登入、串流 CLI 事件、處理中止與逾時。
- tracedesk/engine.py 控制執行順序、快取重試、獨立審查、鎖定原文和驗收。
- tracedesk/changes.py 只在記憶體產生候選修改，實際套用前重新比對工作目錄並備份。自訂測試執行於文字副本。
- tracedesk/window.py、dialogs.py、panels.py 和 ui_kit.py 負責視窗、小窗、設定、檔案預覽與報告操作。
- tracedesk/reports.py、sample.py 負責純文字報告與本機範例。

## 隨附元件

Python 3.11 的授權見 LICENSES/Python.txt。安裝的 PySide6 Essentials、Shiboken6 及 Qt 動態函式庫來自 Qt Project 與 Qt Company 的原始套件，版本列在 requirements.txt。LGPL v3 及其參照的 GPL v3 條文見 LICENSES。可從 https://download.qt.io/official_releases/qt/ 與 https://download.qt.io/official_releases/QtForPython/ 查閱對應原始碼。可自行替換相容動態函式庫，使用本資料夾完整原始碼重新建置。PyInstaller 授權與引導程式例外見 LICENSES/PyInstaller.txt。Git、Codex CLI 及自訂測試環境均由本機提供，沒有打包入程式。

