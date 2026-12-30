# 第四組｜跨角色維護鎖、S3 複寫告警與還原演練

12/29 台北時間，接續 #30。以下指令在 r6-audit 執行，沿用 [原本設定](README.md) 的私有 course.json、短期身分與雪梨區域。正式環境有 DynamoDB 表及複寫失敗告警。**正式主機尚未接入維護鎖，沒有停用任何防護或切換世界。** 雙機場次照 #28，維持原版 watch。

## 本輪證據

| 驗證 | 結果 | 尚待確認 |
| --- | --- | --- |
| DynamoDB 條件寫入 | 獨立測試鍵，四個角色標記同時申請只有一個成功。測試錯誤持有人、舊識別碼及重複取得均拒絕。狀態走完 HELD → READY → RESTORED → CHECKED → RESUMED，最後清除測試鍵 | 測試使用同一 AWS 身分及模擬角色工作，沒有停正式主機。各值班角色權限和實機接入仍待驗收 |
| 複寫告警 | 既有規則 G4-world-only 啟用 Metrics，保留原目的桶與停用刪除標記複寫的設定。16:01:36 存檔複寫完成，確認同規則及來源、目的三個指標維度。告警動作啟用，讀回 OK | 失敗指標沒有樣本時視為未超標。未故意破壞複寫，未發測試信，未驗證實收 |
| 隔離還原 | 15:50:56 受保護的 REPLICA，10,465,328 bytes。Luanti 5.18.1 成功啟動。啟動計時後 0.653、30.657 秒分別取得有效本機 UDP 握手，正常關閉後再次通過檢查。總計 31.494 秒，不含下載 | 未登入玩家、未驗證地標、TNT 受損點或進度。此時間只描述本次本機測試，不能當正式復原時間 |
| SQLite | 地圖 64,618 個區塊。四個資料庫的 integrity_check 在引擎啟動前及關閉後均通過。地圖、玩家、帳號、模組四個主表的筆數均未改變 | 筆數相同無法證明遊戲內容符合預期 |
| 測試 | security-fix 64 項，r6-audit 109 項，含新增 21 項，合計 173 項通過 | 單元測試使用替身，雲端驗證及遊戲測試另外列計 |

## 維護交接

共用 DynamoDB 表 luanti-g4-world-maintenance 使用隨需計費，字串分割鍵 Resource，正式項目 G4-world。無自動到期或強制解鎖。先確認 R1 核准維護時窗、現場人員和還原版號。保留現況，完成隔離演練後再由 R1 決定是否進正式流程。

使用 Python 3.10+、boto3。DynamoDB 僅需該表的 GetItem、PutItem、UpdateItem、DeleteItem，依角色縮小。R2、R4 須能讀 R3 的 SSM 參數。R2 須有主機上的 systemd 管理權。不要在主機留下人員憑證。角色參數代表流程分工，並非 IAM 身分驗證。R1 取得和釋放須使用相同 STS UserId。請依現有權限管理限制操作者，勿共用同一管理工作階段。

1. R1 執行下列唯讀指令，確認 FREE 後再申請。兩人競爭時以條件寫入為準。把本次票號與回傳的 Epoch 分別帶入各自終端的 TICKET 與 EPOCH 變數，僅限值班人員。

```bash
python maintenance.py status
python maintenance.py acquire --role R1 --ticket "$TICKET" --approved
```

2. R3 依原有 guard.py 流程確認 SSM 回補為 paused，核對在途動作。R4 記下原狀並暫停 TNT 計時器、備份寫入及其他還原作業。R2 核對雲端自動開機及容器重啟策略，避免維護中重啟主機。R5 維持監控。若決定取消，只有尚在 HELD 時可由原 R1 使用 cancel，先恢復暫停的項目。
3. 下列各行分屬不同人員與時點。只在批准的維護時段分段執行，勿整段貼上。R2 在目標 EC2 核對主機、R3 暫停狀態、TNT 計時器及服務，再停止 g4guard 並回讀。先確認實機單元名稱與 DMI 主機識別。若不符，停止並覆核。

```bash
python maintenance.py hold --role R2 --ticket "$TICKET" --epoch "$EPOCH" --approved --stop-guard
```

4. R4 在目標主機執行經核准的同步還原程序。下方兩個程序路徑由各自負責人指定。只用審核過的絕對路徑，結束碼 0 代表工作已經完成。不可交給背景程序後直接返回成功。R4 程序負責保留現況、停服、切換已核准副本、啟動並核對掛載。此 PR 沒有提供直接覆寫正式世界的捷徑。

```bash
python maintenance.py restore --role R4 --ticket "$TICKET" --epoch "$EPOCH" --approved --command "$APPROVED_RESTORE"
```

5. R6 先照 [Level 5](LEVEL5.md) 取得最後異動後兩筆有效握手、原玩家回線、地標與進度、雙路監控和回讀證據。verify 必須是只有通過才回傳 0 的覆核程序。單純印出 REVIEW 的查詢不能拿來代替。

```bash
python maintenance.py verify --role R6 --ticket "$TICKET" --epoch "$EPOCH" --approved --command "$APPROVED_VERIFY"
```

6. R2 於目標主機恢復 g4guard。R3、R4 分別按核准前狀態恢復回補及備份計時器。R6 核對監控，再持續觀察至少 60 秒。原 R1 再釋放。任何新異動重新驗證。

```bash
python maintenance.py resume --role R2 --ticket "$TICKET" --epoch "$EPOCH" --approved
```

```bash
python maintenance.py release --role R1 --ticket "$TICKET" --epoch "$EPOCH" --approved
```

### 防止重入與失敗處理

短操作由 R2、R3、R4 在原呼叫點接入 `normal --role R4 --ticket "$TICKET" --approved --command "$APPROVED_JOB"`，使用同一把鎖到程序完成。既有 Lambda、systemd、排程與手動指令不會自動遵守這把鎖。接入前必須人工停止未受管的寫入者並確認沒有在途作業。狀態查詢無法取代條件寫入。

看到 RUNNING、REVIEW、SHORT 殘留、網路中斷或程序失敗時，不自動重試、解鎖或啟用防護。由 R1 核對 DDB 一致性讀取、主機狀態和實際副作用，R2 到 R6 共同確認安全狀態。失敗後如需人工修正，須保留紀錄並依原 Epoch、Ticket、Stage 作條件更新。不要直接刪表或憑時間搶鎖。

## 複寫失敗告警

```bash
python replication_alarm.py
```

預設唯讀。僅於需要重建時用 --apply。若發現其他規則、不同告警或目的變更會中止。AWS/S3 的 OperationsFailedReplication，60 秒 Sum ≥ 1，送到原組內 SNS。缺值不視為失敗。告警不涵蓋「完全沒有新備份」，仍需保留原備份時效監看。告警時核對日期、版本、複寫角色與目的桶，另行補複寫失敗版本，避免覆寫來源。若要回退，先確認沒有其他監控相依，再由負責人停用本次告警並只還原該規則新增的 Metrics。不要移除複寫、版本控制或 Object Lock。

## 重跑隔離演練

在私有 Linux 測試工作區使用 Bubblewrap、Python 3.10+、已核對來源的官方 Luanti 5.18.1 amd64 映像解開後的根目錄，以及 minetest_game。映像 manifest 為 `sha256:5ef07ba2a2d7dec887d1b8bc23952d4df365425b8472f0296e02b6255041605b`。本輪遊戲原始碼封存檔 SHA-256 為 `70928a9aa21f2da978ea6f5ace01e1ffff2606cc9a094b20f609cb78c5766ba6`。請選獨立的測試目錄，禁止掛載正式主機的世界路徑。

由 R4 讀取指定受保護副本，另核對 SHA-256。存檔、版本識別、實際玩家資料與設定都留在私有目錄。只接受本次支援的檔案清單，遇到不認識的檔案、WAL、連結或模組會拒絕。先準備唯讀掛載點，再執行下列指令。

```bash
mkdir -p "$ROOT/usr/local/share/luanti/games/minetest_game" "$ROOT/etc/minetest"
test -e "$ROOT/etc/minetest/minetest.conf" || touch "$ROOT/etc/minetest/minetest.conf"
python boot_local.py "$ARCHIVE" "$ROOT" "$GAME" --sha256 "$SHA256"
```

程式用新暫存目錄，清空環境、唯讀掛載引擎與遊戲，忽略備份中的原設定，只綁定 IPv4 迴圈位址並檢查 UDP 埠。與工作區共用網路命名空間，並非完全離線。退出時清理暫存世界。原始副本請留在核准的受限儲存空間。正式驗收另由原玩家進入隔離環境核對地標與存檔進度，不能僅以握手結案。
