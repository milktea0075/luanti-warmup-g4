# 第二次攻防｜R6 收據監看與證據交接

對應 [#28 演練流程](https://github.com/milktea0075/luanti-warmup-g4/issues/28) 與 [#29 的測試版本](https://github.com/milktea0075/luanti-warmup-g4/tree/aaad4b866de845c826b90895a980c99dffcf96a3/security-fix)。這份紀錄只涵蓋 R6，現場稽核另見 [T16～T19 手冊](README.md)。

## 12/29 離線結果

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

## Windows 雙機值班卡

使用 #29 指定版本的 security-fix 目錄。R6 只執行 watch。以下命令留給現場，切勿在 r6-audit 內直接執行。Windows 如有 py 啟動器也可用 py 取代 python。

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
