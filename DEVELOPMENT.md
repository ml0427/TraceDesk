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

測試集以暫存目錄、獨立 Git 儲存庫和可控的模型回應執行，不使用訂閱。build.py 預設輸出本機開發版 dist\TraceDesk.exe。只會在建置子程序縮小 PATH 搜尋範圍，避免其他軟體的 ICU DLL 被誤包。若要指定建置暫存及成品位置，可使用 --work 與 --dist。

執行檔內嵌建置模式、版本號和來源指紋。建置完成後，build.py 會核對內嵌資料，將成品大小與 SHA-256 一起寫入同目錄的 TraceDesk.build.json。這份建置紀錄只供發版時使用，使用者只需安裝 TraceDesk.exe。

TraceDesk.exe、TraceDesk-MCP.exe 和 TraceDesk-Updater.exe 的 Windows 檔案版本與產品版本都取自 tracedesk/__init__.py 的 VERSION（X.Y.Z）。在檔案內容的「詳細資料」頁可核對產品名稱 TraceDesk、各檔案的用途及版本。公司名稱欄位沿用 GitHub 專案帳號 ml0427，這項資訊無法取代 Windows Authenticode 簽章。檢查新成品時請核對本次建置的檔案，既有安裝目錄中的 MCP 可能仍是上次連接 Codex 時的版本。

驗證打包後的原生視窗、本機差異、記憶、登入及 Git。限驗證用資料夾，測試不會呼叫模型。執行前先確保這個 PowerShell 工作階段沒有其他 TRACEDESK_HOME 設定。

```powershell
$env:TRACEDESK_HOME = Join-Path $env:TEMP ("TraceDesk-check-" + [guid]::NewGuid().ToString("N"))
$process = Start-Process -FilePath .\dist\TraceDesk.exe -ArgumentList "--self-test" -WindowStyle Hidden -Wait -PassThru
$process.ExitCode
Get-Content "$env:TRACEDESK_HOME\self-test*.txt" -Encoding UTF8
Remove-Item Env:TRACEDESK_HOME
```

## GitHub Actions 發布

兩台開發電腦都能從同一個 GitHub 儲存庫發版。日常推送 main 不會發布。[TraceDesk Windows release](https://github.com/ml0427/TraceDesk/actions/workflows/release.yml) 的「Run workflow」只在 Windows 執行格式檢查、分組測試、正式模式打包、成品驗證與 MCP 啟動檢查，不會上傳安裝檔、讀取發行私鑰或建立 Release。

### 首次設定既有金鑰

使用原本成功簽署更新的 Windows 帳號和電腦。確認已安裝開發依賴、登入 gh，且 GitHub 的 release 環境只允許標籤 v*.*.*。在已核對的 main 執行一次下列指令。

```powershell
git pull --ff-only origin main
.\.venv\Scripts\python.exe release.py --configure-github
gh secret list --repo ml0427/TraceDesk --env release
```

工具會從目前使用者的 DPAPI 檔案解密，核對與既有公鑰相符後，透過標準輸入交給 gh，寫入 ml0427/TraceDesk 的 release 環境機密 TRACEDESK_SIGNING_KEY_B64。不要把金鑰貼到聊天、命令列或檔案。該指令只供已有私鑰的電腦執行，找不到金鑰就停止。請勿重新初始化既有管道。

### 發布新版本

1. 修改 tracedesk/__init__.py 的 VERSION 及 RELEASE.md。首行須為「### 循跡 vX.Y.Z」，版本須高於已發布版本。核對變更並推送到 main。
2. 核對目前提交是遠端 main 的最新提交。取得本次發版授權後，建立對應的 vX.Y.Z 標籤並推送該標籤。只有這一步會觸發正式發布。僅讓可信任的維護者推送版本標籤與修改發行流程。
3. Actions 先測試、建置並核對執行檔。發版工作在新的 Windows 執行環境中重新核對來源、成品與版本，僅簽署步驟會收到金鑰。發布前會重新下載草稿中的 TraceDesk.exe 及 latest.json 核對簽章及雜湊。發布後再以匿名下載確認自動更新。
4. 在寫入草稿前失敗可重跑相同標籤的工作流程。若已有同版草稿或正式版，流程會停止，請先檢查 GitHub 上的資產及失敗步驟，避免覆寫既有版本。公開下載驗證失敗時先核對已發布的資產，不要重新建立版本。

## 本機正式版與更新

建置環境需有 64 位元 Windows、.NET Framework 4.x 的 csc.exe、Python 3.11 和 requirements-dev.txt。build.py 將 native/ 的兩個小程式編譯並嵌入單一 TraceDesk.exe。從原始碼啟動時不自動檢查更新。打包後的本機開發版與正式版都能檢查公開的 GitHub Releases，無須 GitHub 登入。遇到版本號更高的正式版時，本機開發版會先說明覆蓋風險，使用者確認切換後才下載。這不影響原始碼或專案資料。

首次建立全新發行管道才用 python release.py --init-key。既有管道不可重新建鑰。發行金鑰平時以 Windows DPAPI CurrentUser 保護於 %LOCALAPPDATA%\TraceDesk-Signing\ed25519.dpapi，與應用程式資料分開。不要提交或公開金鑰。必須使用原帳號與可解密的 Windows 設定檔進行簽署。遺失私鑰時既有版本無法自動信任新金鑰，需另行提供手動換版。

1. 更新 tracedesk/__init__.py 的 VERSION 及正式版說明。執行 ruff check .、ruff format --check .、python -m pytest -q 與 python build.py --release。隔離測試成品與 MCP。
2. 保留建置紀錄，執行 python release.py --notes 版本說明.md。自訂輸出目錄可加 --dist。簽署前先核對正式版標記、版本、來源指紋與成品大小、SHA-256。若是本機開發版、缺少建置紀錄或來源與成品已變動，請重新以 --release 建置並驗證。簽署的 latest.json 包含版本、說明、檔案大小與 SHA-256。它的簽章供循跡內部驗證，不代表 Windows Authenticode 憑證。
3. 確認提交、標籤 vX.Y.Z 與成品版本一致，在 ml0427/TraceDesk 建立草稿 Release，只附 TraceDesk.exe 與 latest.json。下載草稿並核對簽章及實際成品後再發布為 latest。推送 main 不會自動發版。
4. 不登入 GitHub 讀取 /releases/latest/download/latest.json 並用 tracedesk.updates.parse_manifest 驗證。下載 /releases/download/vX.Y.Z/TraceDesk.exe，核對大小及 SHA-256。測試從舊版升級時使用隔離的 TRACEDESK_HOME、CODEX_HOME 與可寫的暫存目錄，確認重開與資料保留。

未取得既有金鑰的簽章時，不產生 latest.json，也不將未簽署的版本設為 Latest。

## 貼上連結自動整理摘要

RequestEdit 僅在實際貼入完整連結時觸發。Main.import_link 也支援主動讀取剪貼簿及重試。不要在 textChanged 中呼叫模型。透過本機 app-server 逐頁讀取 full 回合，避免漏掉回合中的補充。上限 48 頁、每頁 12 回合、1,200 則使用者訊息及 200 萬字。只取使用者文字與對應的前一則 AI 最終回覆，排除工具輸出和附件。過濾疑似敏感內容，AI 前文含可分離的單行賦值時整行遮蔽。

conversation_summary 依時間順序將可用內容交給獨立的 Codex 請求。長文分批整理後合併，省略已取消、無法定位及未定的內容。compose_summary 的連結路徑只將最多三項、合計 180 字的修改方向寫成一段，原始引文節錄另存於任務來源資訊，不會把 AI 前文寫入任務。停止或失敗不應建立任務或覆寫草稿。測試使用合成對話和模擬模型。

## 實作補查

reference_check 在初審區分待查引用、待查實作與業務問題。implementation_context 只在允許的 Java 快照內尋找巢狀型別、參數驗證與兩層呼叫。單項複核先用原快照決定相關路徑，再以同一組檔案核對版本。已確認的錯誤、鎖定原文或業務選擇不可由查證限制自動解除。

## MCP 與隔離測試

正式連接請用「設定 → MCP 交接」。TraceDesk-MCP.exe --mcp 持有連線，每收到一行請求就執行一次 TraceDesk.exe --mcp，回覆後結束子程序並釋放主程式檔案。打包後的 TraceDesk.exe --mcp 以標準輸入輸出提供單一 tracedesk_handoff 工具，參數為已加入的 workspace 絕對路徑及 summary 陣列。對話識別碼只從 Codex 的 params._meta.threadId 取得。summary 每項須有 section、text、quote。分類支援原始需求、最終方案、限制、排除範圍、已取消、待確認。僅待確認可用空引文。最多 16 項，每項說明 300 字、引文 240 字，合計 3,200 字。不要傳入完整對話、檔案內容、密鑰或測試輸出。舊客戶端若完全沒帶 summary，才使用近期訊息的相容流程。

收件保存開發 AI 的摘要，審查前由本機 app-server 獨立尋找交接時間前的使用者引文。短答只接受整則相符。找不到來源時不可把開發 AI 自述當成使用者授權。已成功核對的需求會與任務一起保存，重試時不再讀取後續對話。

開發版也可用 .venv\Scripts\python.exe app.py --mcp。需要測試 Codex 登記和移除時，請在測試子程序中設定獨立的 CODEX_HOME 與 TRACEDESK_HOME，並在 MCP 測試服務明確傳入兩個環境變數。不要把開發版的連接蓋過使用者已安裝的執行檔。MCP 本身不呼叫模型，呼叫工具後由桌面程式處理佇列。

原對話只提供需求，審查與結案結果留在循跡。即使舊設定或舊版佇列記錄含有回報選項，也不得寫入或喚醒來源對話。

驗證交接時可使用一次性的本機工作區與全新的桌面資料目錄。先在工作區沒有差異時呼叫工具，收到編號後立即結束來源程序，確認接收端能獨立完成並接收第二筆。測試有差異的情況時，使用 pytest 內可控制的 Codex.messages、Codex.ask 回應，或確認可使用訂閱後再手動驗證。

用 Git 測試分支時，應核對 HEAD、索引與原始檔案。遠端測試可用本機裸儲存庫，不需要存取網路。app.py --self-test 只在隔離資料夾內建立測試檔案，不會啟動 AI 審查。

## 模組分工

- tracedesk/activity.py 記錄當下已知的目標與查證結果。Pipeline 將事件送到工作台，並隨任務結果存入 activity。重跑初審時以 attempt 區分重用的意見編號，補查引用及實作以 goal 串接，裁決依原意見 key 對應。activity_view.py 負責工作台與小窗，activity_history.py 從保存的事件、審查及裁決產生結束畫面，兩者共用 activity_format.py。顯示執行紀錄不另呼叫模型。
- app.py 負責 GUI、單一執行個體、收件與 MCP 標準輸入輸出入口。
- tracedesk/files.py 與 baseline.py 讀取 Git 物件和工作區文字，追蹤分支、共同祖先及 origin 狀態。
- tracedesk/store.py 管理 SQLite 快照、分支進度、審查歷史、判定及收件佇列。projects.current 指向基準，branches.anchor 是待核對範圍的起點。工作區結案不改變基準。
- tracedesk/handoff.py 負責一次性交接、重複收件檢查和 Codex MCP 登記。執行檔會由 Windows 桌面另行啟動，讓來源對話可以直接結束。
- tracedesk/bridge.py 處理 Codex CLI 登入、模型清單、app-server、獨立審查和中止。threads.py 只讀取使用者文字與來源，requirements.py 驗證及編排交接摘要與原文。
- tracedesk/knowledge.py 處理規範、資料擷取、差異分批、引文驗證與審查格式。
- tracedesk/rule_editor.py 與 rule_draft.py 負責產生、檢查、編輯和確認七欄草稿。套用範圍由使用者指定，模型無法寫入。rule_library.py 提供版本瀏覽、專案勾選與封存。
- tracedesk/rule_templates.py 讀取資料目錄下 rule-templates/*.json 或使用者選取的 UTF-8 JSON 檔。根節點為 1 至 100 個物件的陣列，每筆只有 category、title、condition、rule、suggestion、severity、source 七個字串。severity 可填「阻擋」、「待確認」或「建議」。範本只供預覽及批次確認，不指定專案、不執行命令，個人範本不隨程式發行。
- tracedesk/rule_store.py 管理共用規範、版本與專案關聯。更新核對版本，批次確認採單一交易。store.py 在建立審查及 MCP 收件時保存已確認的版本，MCP 去重包括共用規範。rule_context.py 只從本次允許的快照擷取相關建置線索。每個專案的規範序列化後上限為 18,000 字，超限取消整筆寫入。
- tracedesk/declarations.py 保留原文位置，辨識方法宣告與內文。references.py 比對兩版宣告，僅搜尋傳入的有效快照，統計不受節錄數量影響。初審的兩個角色共用本機統計，補查只搜尋尚未統計的識別字。
- tracedesk/reference_check.py 在保存初審結果前處理「待查引用」。透過 Pipeline.ask 逐項核對引文，保留其他意見，重試沿用已完成的快取。review_evidence.py 為兩種複核提供相同的引用查證與必要原文，區分原審查快照與最新選取檔案。
- tracedesk/engine.py 管理階段、快取、重試、鎖定原文與結案。disputes.py 區分待確認與阻擋，處理單項反證、裁決及相關檔案指紋。single_review.py 依序複核勾選的問題，每項完成後存檔。
- tracedesk/brief.py 產生白話報告，結論與爭議處理依任務紀錄判定。reports.py 保留技術詳情。舊報告可依需求及審查內容的指紋在 cache 儲存白話說明，不修改原始紀錄。
- tracedesk/changes.py 核對專案路徑與快照。scope_report.py 依保存的快照與原始審查批次列出範圍，dispute_ui.py 顯示單項與多項複核介面。審查流程不執行專案測試。
- tracedesk/window.py、dialogs.py、panels.py、ui_kit.py 與 reports.py 管理桌面視窗、進度、對話與報告。sample.py 只供測試使用。

## 隨附元件

Python 3.11 的授權見 LICENSES/Python.txt。安裝的 PySide6 Essentials、Shiboken6 及 Qt 動態函式庫來自 Qt Project 與 Qt Company 的原始套件，版本列在 requirements.txt。LGPL v3 及其參照的 GPL v3 條文見 LICENSES。可從 https://download.qt.io/official_releases/qt/ 與 https://download.qt.io/official_releases/QtForPython/ 查閱對應原始碼。可自行替換相容動態函式庫，使用本資料夾完整原始碼重新建置。PyInstaller 授權與引導程式例外見 LICENSES/PyInstaller.txt。Git 及 Codex CLI均由本機提供，沒有打包入程式。

