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

驗證打包後的原生視窗、本機差異、記憶、登入及 Git。限驗證用資料夾，測試不會呼叫模型。執行前先確保這個 PowerShell 工作階段沒有其他 TRACEDESK_HOME 設定。

```powershell
$env:TRACEDESK_HOME = Join-Path $env:TEMP ("TraceDesk-check-" + [guid]::NewGuid().ToString("N"))
$process = Start-Process -FilePath .\dist\TraceDesk.exe -ArgumentList "--self-test" -WindowStyle Hidden -Wait -PassThru
$process.ExitCode
Get-Content "$env:TRACEDESK_HOME\self-test*.txt" -Encoding UTF8
Remove-Item Env:TRACEDESK_HOME
```

## 正式版與更新

建置環境需有 64 位元 Windows、.NET Framework 4.x 的 csc.exe、Python 3.11 和 requirements-dev.txt。build.py 將 native/ 的兩個小程式編譯並嵌入單一 TraceDesk.exe。開發模式不自動檢查。安裝版透過公開的 GitHub Releases 下載，無須 GitHub 登入。

首次建立全新發行管道才用 python release.py --init-key。既有管道不可重新建鑰。發行金鑰平時以 Windows DPAPI CurrentUser 保護於 %LOCALAPPDATA%\TraceDesk-Signing\ed25519.dpapi，與應用程式資料分開。不要提交或公開金鑰。必須使用原帳號與可解密的 Windows 設定檔進行簽署。遺失私鑰時既有版本無法自動信任新金鑰，需另行提供手動換版。

1. 更新 tracedesk/__init__.py 的 VERSION 及正式版說明。執行 ruff check .、ruff format --check .、python -m pytest -q 與 python build.py。隔離測試成品與 MCP。
2. 執行 python release.py --notes 版本說明.md。自訂輸出目錄可加 --dist。簽署的 latest.json 包含版本、說明、檔案大小與 SHA-256。它的簽章供循跡內部驗證，不代表 Windows Authenticode 憑證。
3. 確認提交、標籤 vX.Y.Z 與成品版本一致，在 ml0427/TraceDesk 建立草稿 Release，只附 TraceDesk.exe 與 latest.json。下載草稿並核對簽章及實際成品後再發布為 latest。推送 main 不會自動發版。
4. 不登入 GitHub 讀取 /releases/latest/download/latest.json 並用 tracedesk.updates.parse_manifest 驗證。下載 /releases/download/vX.Y.Z/TraceDesk.exe，核對大小及 SHA-256。測試從舊版升級時使用隔離的 TRACEDESK_HOME、CODEX_HOME 與可寫的暫存目錄，確認重開與資料保留。

## MCP 與隔離測試

正式連接請用「設定 → MCP 交接」。TraceDesk-MCP.exe --mcp 持有連線，每收到一行請求就執行一次 TraceDesk.exe --mcp，回覆後結束子程序並釋放主程式檔案。打包後的 TraceDesk.exe --mcp 以標準輸入輸出提供單一 tracedesk_handoff 工具，唯一參數是已加入的 workspace 絕對路徑。對話識別碼從 Codex 放在 params._meta.threadId 的值取得。不要將對話或程式碼塞入工具參數。

開發版也可用 .venv\Scripts\python.exe app.py --mcp。需要測試 Codex 登記和移除時，請在測試子程序中設定獨立的 CODEX_HOME 與 TRACEDESK_HOME，並在 MCP 測試服務明確傳入兩個環境變數。不要把開發版的連接蓋過使用者已安裝的執行檔。MCP 本身不呼叫模型，呼叫工具後由桌面程式處理佇列。

原對話只提供需求，審查與結案結果留在循跡。即使舊設定或舊版佇列記錄含有回報選項，也不得寫入或喚醒來源對話。

驗證交接時可使用一次性的本機工作區與全新的桌面資料目錄。先在工作區沒有差異時呼叫工具，收到編號後立即結束來源程序，確認接收端能獨立完成並接收第二筆。測試有差異的情況時，使用 pytest 內可控制的 Codex.messages、Codex.ask 回應，或確認可使用訂閱後再手動驗證。

用 Git 測試分支時，應核對 HEAD、索引與原始檔案。遠端測試可用本機裸儲存庫，不需要存取網路。app.py --self-test 只在隔離資料夾內建立測試檔案，不會啟動 AI 審查。

## 模組分工

- app.py 負責 GUI、單一執行個體、收件與 MCP 標準輸入輸出入口。
- tracedesk/files.py 與 baseline.py 讀取 Git 物件和工作區文字，追蹤分支、共同祖先及 origin 狀態。
- tracedesk/store.py 管理 SQLite 快照、分支進度、審查歷史、判定及收件佇列。projects.current 指向基準，branches.anchor 是待核對範圍的起點。工作區結案不改變基準。
- tracedesk/handoff.py 負責一次性交接、重複收件檢查和 Codex MCP 登記。執行檔會由 Windows 桌面另行啟動，讓來源對話可以直接結束。
- tracedesk/bridge.py 處理 Codex CLI 登入、模型清單、app-server、獨立審查和中止。threads.py 只讀取使用者文字與來源。
- tracedesk/knowledge.py 處理規範、資料擷取、差異分批、引文驗證與審查格式。
- tracedesk/engine.py 管理階段、快取、重試、鎖定原文與結案。disputes.py 處理單項反證、裁決及相關檔案指紋。
- tracedesk/brief.py 產生白話報告，結論、測試與爭議處理依任務紀錄判定。reports.py 保留技術詳情。舊報告可依需求及審查內容的指紋在 cache 儲存白話說明，不修改原始紀錄。
- tracedesk/changes.py 核對快照與執行使用者允許的測試。測試使用暫存文字副本。
- tracedesk/window.py、dialogs.py、panels.py、ui_kit.py 與 reports.py 管理桌面視窗、進度、對話與報告。sample.py 只供測試使用。

## 隨附元件

Python 3.11 的授權見 LICENSES/Python.txt。安裝的 PySide6 Essentials、Shiboken6 及 Qt 動態函式庫來自 Qt Project 與 Qt Company 的原始套件，版本列在 requirements.txt。LGPL v3 及其參照的 GPL v3 條文見 LICENSES。可從 https://download.qt.io/official_releases/qt/ 與 https://download.qt.io/official_releases/QtForPython/ 查閱對應原始碼。可自行替換相容動態函式庫，使用本資料夾完整原始碼重新建置。PyInstaller 授權與引導程式例外見 LICENSES/PyInstaller.txt。Git、Codex CLI 及自訂測試環境均由本機提供，沒有打包入程式。

