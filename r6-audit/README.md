# 第四組 Luanti｜第二次攻防的 R6 值班手冊

**R6 負責記錄誰在何時動了什麼，並交出可複查的證據。** 開場由 R1 指揮，R2 確認主機，R3 處理網路，R4 驗證存檔，R5 確認服務及通知。沿用 [事故應變手冊](../docs/runbook.md) 和 R5 在 #27 的共用 Agent 設定。操作時間一律記台北時間，原始事件保留 UTC。

**Level 5 從 [七項防護值班卡](LEVEL5.md) 開始。** 新版 watch 讀取原收據，與原版擇一執行。只下載 PR 的分支時，先依值班卡準備 R1 共用模組，再執行下方完整測試。

另見 [12/29 開場前查核與上次回放](evidence.md)。本目錄只交付工具及交接流程。合併 PR 不會部署、開機、啟動回補或發通知。四項現場驗收由另一位組員覆核。

| 順序 | 現場動作 | 通過條件 |
| --- | --- | --- |
| 開場前 30 分 | R1 和 R6 鎖定本輪機器、組別、領用代號、起訖與登入證據。R2、R3 確認主機與網路 | 領用時段不重疊。核准基準與目前主機、網卡和 SG 相符 |
| 前 20 分 | R5、R6 核對 T16～T18，R6 查 T19 設定。R4 於第五階段隔離驗證 | 同一玩家加入兩次、離開一次，指標增加 2。核對通知實收與版本保護 |
| 前 10 分 | R3、R6 複查回補與暫停。R5 從外部驗證連線 | 有隔離測試、收件人回證和回退方式。未過就維持暫停，由 R3 人工處理 |
| 演練中 | 異常先交責任角色復原。R6 同步記錄，延遲抵達的證據後補 | 技術修復、握手、原玩家回線、地圖驗證分欄。未知欄位留白 |
| 收場 | R3、R6 暫停回補並核對實際狀態，R1 收齊證據再安排停機 | 日誌與領用紀錄已存入受限位置。權限交還、通知與規則狀態有覆核人 |

## 1　開場檢查

在儲存庫的 `r6-audit/` 目錄執行。Python 3.10 以上，離線測試只需標準函式庫。Windows PowerShell 用 `py`，CloudShell 或 Linux 改用 `python3`。連線時使用第四組的短期 AWS 工作階段和 boto3，固定雪梨區 `ap-southeast-2`。

```powershell
py -m unittest -v
py r6.py plan
New-Item -ItemType Directory -Path .private -Force | Out-Null
if (!(Test-Path .private/course.json)) { Copy-Item course.example.json .private/course.json }
notepad .private/course.json
```

填入 R1 核准的 12 位帳號、遊戲主機 ID 和 SG ID，均保留字串格式。不要填金鑰。工具以專案既有慣例推導備份桶 `luanti-g4-backup-<帳號>`。若換桶或主機拓樸改變，先讓 R4 或 R3 重核。以下命令只讀取設定或用合成資料測試篩選式。

```powershell
py r6.py check
py guard.py status
```

- `MATCH` 只表示該項設定符合。仍要取得本輪收件和復原證據。
- `REVIEW` 表示設定與這一輪檢查基準不一致。維護時 Guard 預期會出現此狀態。已收緊的網路規則不能為了通過檢查而放寬。
- `UNKNOWN` 表示缺權限、查無資源或讀取異常。保留錯誤類別並找該項負責人。程式不列出原始例外或憑證。非零退出碼不得當作通過。

## 2　逐項驗收

### [T16 遊戲日誌](https://github.com/milktea0075/luanti-warmup-g4/issues/16) · R2、R5 協作

共用 R5 的 CloudWatch Agent。逐項核對 `/opt/luanti/data/.minetest/debug.txt` → Standard 群組 `/luanti-g4/server-debug` → `{instance_id}/debug.txt`。預期保留 7 天。若 R5 已收此檔，不要再建第二個收集器，也不要用單一 logs 片段覆蓋記憶體和磁碟設定。

請測試玩家完成「加入、離開、重連」。R2 比對本機新行，R6 在 Logs Insights 選遊戲群組，縮到同一時段並核對目前主機的串流。若停在本機，查 Agent 狀態、檔案讀權、Logs 寫權及網路。若串流有資料，仍須找出加入與離開各一筆。

```sql
fields @timestamp, @ingestionTime, @logStream
| parse @message /ACTION\[Server\]: .*? (?<action>joins game|leaves game|times out)\. List of players:/
| filter ispresent(action)
| display @timestamp, @ingestionTime, @logStream, action
| sort @timestamp desc
| limit 100
```

### [T17 加入人次](https://github.com/milktea0075/luanti-warmup-g4/issues/17) · R5 協作

`py r6.py plan --pattern T17` 輸出可直接貼到主控台的式子。先比對當輪日誌，再到遊戲群組的 Metric filters 查有沒有既有輸出。缺少時由 R6 在變更時段建立一條 `G4PlayerJoins`，每筆值 1、單位 Count、無維度，寫入 `Luanti/G4 → PlayerJoins`。同一指標若已有其他篩選器，先查明，避免重複計數。

- 以 60 秒 Sum 對照相同收件區間。篩選器不回補舊事件，先建好再重連。測試窗若有其他玩家，要比對全體加入事件。
- 此式沿用上輪伺服器的 IP 欄位格式。若新版本或遮蔽設定改變格式，要先更新正反例。請勿為了計數而開啟個資記錄。
- #27 的玩家清單顯示進出事件，`OnlinePlayers` 是當下在線人數。交給 R5 額外顯示 `PlayerJoins` 的 Sum。嚴禁把玩家姓名或 IP 當成指標維度。

### [T18 安全群組](https://github.com/milktea0075/luanti-warmup-g4/issues/18) · R3、R5 協作

1. 核對 `luanti-g4-audit` 正在記錄管理寫入，投遞到 `/aws/cloudtrail/luanti-g4`。核對 `G4GameSGChanges` 與 `py r6.py plan --pattern T18`，必須是實際 SG。沒有本機設定時輸出的佔位符不可部署。
2. 沿用 `Luanti/G4 → SecurityGroupChange`。警示 `luanti-g4-sg-change` 採 Sum、60 秒、1/1、≥1。先與 R5 核對同帳號同區域的 `luanti-g4-alarms`。若已刪除，由 R1、R5 決定重建或改用核准主題，再確認訂閱、發送權限、告警目標及動作。改名時同步修改工具基準。切勿逕轉到 Slack。
3. 在未掛主機的隔離群組，用替換了群組 ID 的獨立篩選器與測試告警驗證。安排核准的無害規則變更，記錄事件、投遞、告警、實收、解除。不得撤除正式遊戲規則測試。模擬告警只驗後半段。
4. `RevokeSecurityGroupIngress`、`AuthorizeSecurityGroupIngress`、`ModifySecurityGroupRules` 分列。單一告警可能涵蓋多次操作，收到一封信不等於只發生一次。拒絕的請求另列。由 R3 比對規則實況，R5 再做外部測試。

**T18 雙欄位覆核**　同時檢查 `requestParameters.groupId` 和 `requestParameters.ModifySecurityGroupRulesRequest.GroupId`。CloudWatch 稽核包含新增、撤銷及修改。EventBridge 回補觸發僅對撤銷及修改作比對。下方指令唯讀列印參考式。先由 R3 核對隔離副本，並請 R5 驗收通知，不能直接套用到正式 SG。若現場只有單一路徑，`guard.py before-arm` 不通過。它不會代為更新規則。

```powershell
python -c "import guard,json,r6; print(json.dumps(guard.event_pattern(r6.config()['group']),indent=2))"
```

### [T19 備份稽核](https://github.com/milktea0075/luanti-warmup-g4/issues/19) · R4 協作

1. 檢查版本控制及既有 Trail 的進階選取器。`py r6.py plan` 的 T19 是單一條件片段，僅涵蓋本組備份桶的 `DeleteObject`、`DeleteObjects`。如需調整，先保存及合併現有條件，保留管理事件和其他選取器。禁止拿這段覆蓋整份設定。
2. R4 在 `test/` 新建可丟棄檔案，記下版本與校驗值，核准後測一般刪除及移除同一刪除標記。勿動 `world/` 或永久刪除實際版本。R6 從稽核群組查 Data，依事件、請求、角色、物件與版本配對，缺件時保留通知並重查。Event history 查不到 S3 物件層級事件。
3. 刪除標記、移除標記、刪除指定資料版本是不同動作。批次 API 與逐物件事件須對帳。R4 以隔離副本驗證內容與地圖，再記實際採用版本。

**T18 / T19 快查**　在稽核群組選 `Luanti-G4/R6/` 下的已存查詢，現場先核對資源。下列替代查詢須換掉兩個佔位符，只供值班人員查閱。

```sql
fields eventTime, @ingestionTime, eventName, eventID, requestID, userIdentity.principalId,
       requestParameters.key, requestParameters.versionId, errorCode
| filter awsRegion = "ap-southeast-2"
| filter (eventSource = "ec2.amazonaws.com" and (requestParameters.groupId = "<GAME_SG_ID>"
          or requestParameters.ModifySecurityGroupRulesRequest.GroupId = "<GAME_SG_ID>")
          and eventName in ["RevokeSecurityGroupIngress","AuthorizeSecurityGroupIngress","ModifySecurityGroupRules"])
      or (eventSource = "s3.amazonaws.com" and eventCategory = "Data"
          and requestParameters.bucketName = "<BACKUP_BUCKET>" and eventName in ["DeleteObject","DeleteObjects"])
| sort eventTime desc
| limit 200
```

## 3　回補暫停與人工復核

R6 的稽核和通知保持獨立。回補只涉及既有 `resilience-guard`，R2 的機內巡檢、自動開機及 R5 的外部探測分開操作。**本工具無法自動啟用回補。**

- **開場前**　R3 先確認舊程式確實讀取 `luanti-g4-r6-firewall-mode`，驗證故障時停止寫入、核准的網卡、SG、來源和 UDP 30000。R6 核對 `paused`。若未驗證程式行為，維持觸發停用。
- **隔離驗收**　R3 在測試副本驗證暫停時不回補、允許時只補核准規則、重複事件不重複建立、回補失敗轉人工。記錄用哪個版本、誰覆核。不得用原正式群組做破壞性測試。
- **復啟準備**　核准後由 R3 在維持暫停時檢查 Lambda 權限、非零並行數、事件目標、舊佇列與重試風險，再單獨準備 `resilience-revoke` 與 `resilience-tick`。跑 `py guard.py before-arm`。只有 R1、R3 完成獨立覆核，R3 才可在核准時段將 SSM 參數切為 `armed`。另核對實際修復及 R5 握手。禁止一次開啟全部舊規則。
- **維護或收場**　R3 指定一名操作者。取得維護授權後，只有 `py guard.py pause --confirm-pause` 會寫入 AWS，將既有 SSM String 切成 `paused`，並比對回讀版本。不會暫停稽核、不改 SG，也不會自動恢復。預設唯讀身分無需此寫權。若無法核對綁定或讀回，交 R3 到主控台暫停並隔離觸發。
- **暫停後**　SSM 寫入無條件版本鎖，避免多人同時操作。R3 核對在途執行、待重試事件和規則實況，收場時回復原本的停用狀態。若持續異動、結果不明或基準不同，保持暫停，R1 指派人工接手。

## 4　取證、交接與驗收

[領用表](roster.example.csv) 只有示例。複製到 `.private/roster.csv` 後刪掉兩行 demo。每次交接都要新開一行，時間含時區，開始含、結束不含。未歸還者先由 R1 確認本次稽核截止點，後續另存新版本。機器用完整 ID，組別和人只用代號。assignment_ref 指向領用紀錄，login_ref 指向該機當次登入證據。對照原始登入與交接單後，才可由 R1 定案。

```powershell
$start = Read-Host "開始時間 ISO 8601，含 +08:00"
$end = Read-Host "結束時間 ISO 8601，含 +08:00"
py timeline.py --cloud --start $start --end $end --roster .private/roster.csv --out .private/wave-01.csv
```

- 沒有領用表就拿掉 `--roster .private/roster.csv`。離線可用 `--input .private/trail.json` 取代 `--cloud`，格式為含 `Records` 陣列的 CloudTrail JSON。輸出檔必須是新檔。查詢上限每次 8 小時，會多查前 15 分、後 30 分，再依 eventTime 篩選。延遲或漏件時用原始檔補核。
- 除遊戲 SG 與備份以外，時間線追蹤本組主題刪除、告警刪除與動作開關、Trail 停止記錄及遊戲主機終止。告警動作停用時，即使狀態轉為 ALARM 也要另查通知是否實收。
- 以 eventID 去重，保留錯誤。僅納入指定資源、帳號、區域和明列的 API。未直接列出主機的標籤式 SSM、只有規則 ID 的變更、SSH、容器和遊戲內動作需另查。SSM 命令要核對 command ID 與執行結果。批次和單項紀錄不直接相加。
- `UNVERIFIED` 缺證據，`OVERLAP` 領用衝突，`ASSIGNED_ONLY` 只到分派組別，`REVIEW_LOGIN` 有登入索引仍待人工覆核。工作階段尾碼僅為線索。不得把共用角色、來源 IP、攻擊機名稱或同機登入當成個人操作證明。
- 依 [事故表](incident.example.csv) 補上發現、通知、接手、技術修復、握手、原玩家及地圖確認。API 受理不代表已執行成功。重疊中斷用時間區間聯集，每次異動後重新驗證。
- 完整日誌、真實 CSV、映射表和未遮蔽畫面只放受限位置。GitHub 僅附角色代號、遮蔽圖與證據索引。#16～#19 分別附上進出事件、Sum 變化、隔離告警實收、測試版本復原。請另一位組員覆核後再結案。

[CloudWatch 篩選器](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/MonitoringLogData.html) · [CloudTrail 選取器覆蓋行為](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_PutEventSelectors.html) · [S3 資料事件](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/logging-data-events-with-cloudtrail.html) · [EventBridge 重試](https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-rule-retry-policy.html)
