# R6 Level 5｜第二次攻防值班卡

R2 維持 EC2 與 Docker，R3 管網路，R4 管世界備份，R5 照原流程執行 `probe`。R6 在另一台電腦讀取收據，維護一份本機事故紀錄。**R6 只提交覆核，結案由 R1 決定。** 不會改動主機、網路、備份、原排程或 R5 的收據格式。

[演練流程](https://github.com/milktea0075/luanti-warmup-g4/issues/28) · [T16～T19 手冊](README.md) · [R1 程式版本](https://github.com/milktea0075/luanti-warmup-g4/tree/aaad4b866de845c826b90895a980c99dffcf96a3/security-fix)

## 七項防護與分工

| 功能 | 直接沿用 | R6 補上的判斷 |
| --- | --- | --- |
| 1 監看 R5 | R1 的 latest、watch_state、Continuity 及驗簽 | 5 秒輪詢。75 秒無收據報 P2，分開處理探針中斷、時鐘異常、簽章錯誤、缺號與回退。重開監看保留最高序號 |
| 2 獨立通報 | 電話回讀 | 每種持續 P2 只開一筆，保留未回讀清單。滿 30 秒未回讀加發一次 R1 提示。可另外選用獨立 TLS 郵件 |
| 3 設定偏移 | R1 的 proof.drift 九欄 | 再比對 VPC、彈性 IP、子網 ACL、完整入站規則及回補模式。只列出差異欄名 |
| 4 跨角色判讀 | R5 每 30 秒一筆的簽章結果 | 首次失聯 P3，連續兩次 P2 交 R2、R3 並查。主機、容器、網路、原玩家和進度可同時報錯 |
| 5 備份時間 | 原 S3 版本桶及原世界檔 | 只讀目前版本的中繼資料。距今不超過 360 秒正常，超過 360 秒 P3，超過 600 秒 P2。權限不足、無有效版本、空檔或未來時間列未知 |
| 6 維護與熔斷 | [guard.py](guard.py) 現有暫停及回讀 | 每場一個主事故、每種資源一次操作登記。維護鎖定期間繼續監看。失敗或不明鎖定，重啟不清空 |
| 7 復原完整性 | R1 的 proof.recovery、seal、verify | 最後異動後兩次新鮮成功，原玩家、地圖、進度、還原驗證與兩條監控都確認後再觀察至少 60 秒 |

## 開始前

在 `r6-audit` 目錄使用 Python 3.10 以上。只下載這張 PR 的分支時，另從上方 R1 版本的儲存庫首頁下載 ZIP，**不解壓、不放入 Git**。若工作樹已有同層 `../security-fix`，跳過第一行。程式核對 aaad4b8 的三支 Python 檔案，只接受相同內容，允許 Windows 換行。不同版本先回報。

```powershell
python l5_core.py "C:\G4\R1-source.zip"
python l5_core.py
python -m unittest -v
```

`l5_core.py` 只取出三個核對過的模組到 `.private/security-fix`，不會取出金鑰或改寫其他角色的目錄。原 64 項測試仍在 R1 的 `security-fix` 目錄獨立執行。此 PR 的 `python -m unittest -v` 包含 R6 原有 28 項、事件稽核補強 8 項及七項防護測試 52 項，測試使用臨時資料與假 AWS、假 SMTP。

## 雙機測試與完整演練

先由 R1 核准場次與時窗，R2、R3 核對名冊，R5 與 R6 另行交接金鑰、校時與口頭核對指紋。只同步編號收據，R5 寫入、R6 唯讀。本機資料及金鑰須在同步根目錄外。**同一場次只啟動一個 R6 監看器。** 若團隊要求逐字執行原版 watch，按文末原版步驟驗收，整合版另用新場次。

```powershell
$session = Read-Host 'R1 核准的新場次代號'
$incident = Read-Host '不含個資的主事故或演練代號'
$root = Read-Host 'R6 唯讀收據根目錄'
$key = Read-Host '已核對指紋的本機 receipt.key 完整路徑'
python level5.py start --session $session --incident $incident
python level5.py watch --session $session --root $root --key $key --minutes 10
```

第三階段只驗收據。10 分鐘預期約 20 筆，另開新場次由 R5 中途停止探針。R6 保持運作，核對 75 秒提醒及備援回讀。`REVIEW` 在收據模式為預期，無權結案。結束時退出碼 0 只代表末次有收據且無當前異常、缺號或待回讀，仍需對照 R5 原件及人工驗收。禁止把同一份收據的複本算成兩個獨立觀察點。

### 第五階段才做完整復原驗收

前四階段通過並由 R1 另行核准。重新用 `start` 建立全新場次。下方 `$dir` 是本機工作目錄，不放在收據同步位置。準備兩個獨立視窗，分開執行唯讀收集與監看。

```powershell
$dir = Join-Path '.private\sessions' $session
python level5.py collect --session $session
```

- **AWS 唯讀收集**。沿用 [開場設定](README.md) 的 `.private/course.json`、短期身分和 boto3。先查帳號，固定雪梨。讀取指定主機、網卡、安全群組、彈性 IP、子網 ACL、回補參數、桶版本狀態和 `world/world.tar.gz` 的 HeadObject。只取中繼資料，不下載世界檔。失敗一律待查。原版收據監看不需要 AWS 身分。
- **基準**。`start` 只建立空白 `baseline.json` 和 `team.json`。R1 核准後把名冊和已核對的設定填入 `baseline.json` 的 `config`，填 `approval_ref`。`cloud.json` 由收集器產生，只供逐項比對。請核實來源、規則優先順序、兩向 ACL 及維護安排，避免將錯誤現況直接當基準。
- **角色回報**。`team.json` 的 `config` 只填世界掛載、世界 ID、映像摘要和監控路徑名稱清單。用 JSON 布林值回報 Docker、監聽、網路、原玩家、世界、進度、隔離還原、主監控與獨立監控。`true` 須有可查證據，`false` 代表失敗，`null` 代表未知。`evidence_ref` 指向受限的交接紀錄。`last_change` 為最後一次影響服務的異動或核准測試起點，`at` 為本輪確認時間，均用含時區的 ISO 8601。由 R6 在本機彙整，資料未更新時不得只改時間。
- **時效**。雲端快照上限 150 秒。角色回報上限 300 秒且兩者都須晚於最後異動。重新開啟監看、資料失效、前後輪間隔超過 15 秒、證據索引或基準改變都會重算觀察時間。觀察中維持相同事故索引。較長的 SMTP 等待或檔案同步延遲可能延後偵測。

```powershell
# 視窗一。每輪讀完約 60 秒後再取樣
python level5.py collect --session $session --minutes 120
# 視窗二。先設定同一 $session、$root、$key
python level5.py watch --session $session --root $root --key $key --minutes 120 --full
```

`HANDOFF_TO_R1` 只代表達到送審條件。R6 還要依文末流程封存，R1 另存核對值、檢查原始資料及兩條監控獨立性。條件不足、未回讀、維護中或有待處理的操作都維持 `REVIEW`。實驗期間的成功取樣無法排除樣本之間的短暫中斷。

## 通知與復原操作

預設在本機終端和 SQLite 留下告警。見 `PHONE READ-BACK` 時，R6 用電話聯絡指定角色，必要時直接找 R1，取得實際回讀後才填 `ack`。P2 即使消失仍要回讀，同一事件持續時不重複寄信。狀態解除再發生則另開一筆。

```powershell
python level5.py status --session $session
python level5.py ack --session $session --event 1 --by R5 --ref CALL-01
```

如 R1 核准使用獨立郵件，才在 `watch` 增加 `--send-mail`。於本機受保護的程序環境提供 `R6_MAIL_HOST`、`R6_MAIL_FROM`、`R6_MAIL_TO`、`R6_MAIL_USER`、`R6_MAIL_PASSWORD`，使用專用短期憑證和獨立信箱，不共用原 SNS 轉送端。SMTP 使用 TLS 465，信件只帶事件流水號、固定分類和角色。`relay_accepted` 只代表轉送端接受，寄送失敗或逾時立即電話回讀。本工具不會自動打電話或傳 Slack。

以下是分開使用的操作範例，僅記錄現場決策，**不會操作 AWS**。先確認同一事故只有一位登記人。`--ref` 一律使用不含個資的證據代號。

```powershell
# 維護開始，阻擋新的操作登記
python level5.py hold --session $session --ref JOB-01
# R1 實際覆核後，轉回人工處理
python level5.py manual --session $session --by R1 --ref REVIEW-01
# R1 另行核准後登記一次。由該角色自行操作並回報
python level5.py claim --session $session --resource network --by R3 --ref AUTH-01
python level5.py result --session $session --resource network --by R3 --outcome unknown --ref LOG-01
```

資源分別為 `host/R2`、`network/R3`、`world/R4`。結果限 `ok`、`failed` 或 `unknown`。失敗或不明會鎖定，R1 轉人工也不會清除已用名額或失敗紀錄。這是單台電腦、一份資料庫的協作限制，代號無法證明身分，不能約束其他電腦或雲端控制器。維護時 R2 仍須另查自動開機，R3 與 R6 另依 [既有暫停程序](README.md) 確認實際控制和在途操作。保留 `.private/sessions`，不要透過重建場次撤銷鎖定。資料庫關閉後才封存受限副本。


## 本次整合測試

2026/12/29，Linux x86_64、Python 3.12.16。使用 R6 分支 aed24d9 作為起點，與 main 625e17f 內的 security-fix 比對。全程使用合成資料及隔離暫存目錄。

| 項目 | 結果 |
| --- | --- |
| R1 共用測試 | 64/64 通過 |
| R6 原有測試 | 28/28 通過 |
| T18 與時間線補強 | 8/8 通過。兩種 SG 變更格式、事件觸發覆核及監控資源範圍 |
| 七項防護 | 52/52 通過。共 152 項，未重複計入相同案例 |
| 兩種使用方式 | 同層共用模組、只下載 PR 後以 R1 原始碼 ZIP 安裝，R6 均為 88/88 |
| 10 分鐘模擬 | 收到 20 筆簽章收據，無缺號 |
| 120 分鐘模擬 | 1,440 輪檢查，240 筆收據，無缺號。中途一次回補模式偏移，產生一筆事件及一次逾時升級，重新驗收後才可送審 |
| 兩分鐘實際計時 | 最後合成收據後 75.127 秒出現 P2，另過 30.085 秒提示 R1。未向任何人寄信 |

另以兩項 AWS 測試 API 驗證候選式，結果見[開場前查核](evidence.md)。合成事件不計入上表的 152 項。

這些結果不涵蓋實際 Windows 雙機、跨網路同步、雲端讀取權限、獨立郵件實收、真實回補、原玩家回線或隔離還原。原始碼不會主動啟用任何控制器。請由其他組員依原流程覆核。

## 前次 R1 原版離線紀錄

**Linux x86_64、Python 3.12.16、提交 aaad4b8，64/64 通過。** 從 GitHub 取出原始碼，驗後逐一比對六支 Python 檔與該版本相同。第一階段未執行 probe、未連 AWS 或遊戲主機，未建立正式場次或共用金鑰。另份開場前 AWS 唯讀查核不列入本階段。

| 執行項目 | 實際輸出 | R6 要核對的內容 |
| --- | --- | --- |
| test_l5.py | Ran 24 tests in 0.034s · OK | 取樣、缺值、外部結果與監看 |
| test_proof.py | Ran 14 tests in 0.019s · OK | 證據清單、序號和復原條件 |
| test_security.py | Ran 26 tests in 0.026s · OK | 異常收據、監看持續運作、獨立核對值 |

### 額外單機演練

- **真實計時**。在隔離暫存目錄放入一筆合成收據，使用記憶體內的暫時測試金鑰。沿用原版 watch 迴圈，僅替換輸出以量測時間，沒有改系統時鐘。收到 P2 後結束測試。

```text
offline single-host +0.001s INFO receipt_up
offline single-host +75.073s P2 heartbeat_missing
```

- **模擬 10 分鐘**。模擬時鐘與外部結果，產生 20 筆連號測試收據，缺號 0。recovery 得到 OBSERVED_60S_ONLY，玩家與地圖仍為 MANUAL_REVIEW_REQUIRED。未做雙機同步或實際遊戲連線。
- **封存與比對**。把三份測試輸出複本交給 seal，得到 MANIFEST_CREATED。使用本機保留的測試核對值執行 verify，得到 MATCH_MANIFEST_ONLY，新增、缺少、變動均為 0。尚未由 R1 獨立保管，亦未進行 R7 協作驗收。

## 原版 Windows 雙機值班卡（供原流程複驗）

使用 #29 指定版本的 security-fix 目錄。依原流程的收據觀察階段，R6 只執行 watch。以下命令留給現場，切勿在 r6-audit 內直接執行。Windows 如有 py 啟動器也可用 py 取代 python。

1. **先複驗本機**。三行都應顯示 OK。如有失敗，保留去識別化結果，退回 R1 確認。

```powershell
python test_l5.py
python test_proof.py
python test_security.py
```

2. **核對交接**。R1 核准時窗與場次。R5 離線交付金鑰，雙方口頭核對指紋。只同步編號收據，R5 可寫、R6 唯讀。勿同步金鑰、主機名冊與核准檔。R6 不需要 AWS 憑證來執行 watch。
3. **同時開始**。記下場次、起始時間、第一筆時間、最後序號和 R5 原檔筆數。由 R5 另開新場次測試中途停止，R6 保持監看至少 80 秒，記下最後收據時間與第一個 P2 的差值。若離結束已不足 80 秒，另排場次。

```powershell
$session = Read-Host 'R1 核准且與 R5 相同的新場次代號'
$root = Read-Host 'R6 唯讀收據根目錄，例如 C:\G4\Receipts'
python r6_l5.py watch --session $session --minutes 10 --root $root
```

| 監看訊號 | R6 處理方式 |
| --- | --- |
| heartbeat_missing | 聯絡 R5 核對探針與同步。不能據此認定遊戲斷線 |
| bad_signature、receipt_rollback、sequence_gap | 保存原始收據，停止採信異常範圍。請 R1 與 R5 核對版本、交接、序號和原檔 |
| receipt_down、receipt_unknown | 分別核對外部握手與取樣路徑，另查應用、網路與主機。未確認前不宣稱復原 |
| receipt_up | 對照 R5 及另一條監控，另請原玩家回線並檢查地圖 |

4. **隔離證據測試**。先將測試副本停止寫入。清單必須放在證據目錄外。R1 在獨立位置另存 seal 顯示的 manifest_sha256，R6 從 R1 取得該值再執行 verify。確認一致時為 MATCH_MANIFEST_ONLY，R7 在隔離副本完成指定變更後，用原核對值應得 REVIEW。不得動正式收據。

```powershell
$proofDir = Read-Host '靜止的測試證據副本目錄'
$manifest = Read-Host '副本目錄外的新清單檔案完整路徑'
python proof.py seal $proofDir $manifest
# R1 另存並回讀後再進行下列步驟
$expected = Read-Host '由 R1 提供的獨立核對值'
python proof.py verify $proofDir $manifest --expect-sha256 $expected
```

5. **完整演練待排**。前四階段經覆核並取得 R1 另行核准後才使用 120 分鐘新場次。由 R6 保全證據、R1 覆核，完整驗收另需原玩家的地圖與進度確認。

**目前未結案**。Windows R6 複驗、雙機權限和金鑰交接、R5 中止測試、R1 獨立核對與 R7 隔離測試均待現場執行。GitHub 僅保留遮蔽結果，不上傳正式收據或金鑰。
