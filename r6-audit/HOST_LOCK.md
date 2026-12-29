# 第四組 EC2 維護鎖接入與驗收

本頁補充 [P1](P1.md)。12/29 已配置主機角色讀取狀態的最小權限，主機部署結果以 PR #32 的最新驗收回報為準。安裝、實機讀取、持鎖演練是三個不同的驗收點。

## 為什麼 SSM 顯示 AccessDenied

台北時間 12/29 16:20、16:22 及其後一次唯讀盤點，CloudTrail 有 SendCommand 受理紀錄。Managed node 層的 GetCommandInvocation 回傳 AccessDenied、-1、無開始時間。代理程式在線。同一天 15:08 與 15:09，另一個 CLI 工作階段在同一角色、文件及節點上執行成功。差異集中在呼叫途徑與工作階段，無法僅憑這些紀錄證明特定拒絕條款。

IAM 模擬帶雪梨區時允許，沒有提供區域條件時顯示組織拒絕。模擬不能取代實際工作階段。無法列出組織政策，請組織管理者比對請求區域、呼叫鏈、ViaAWSService 和工作階段限制。不需為此擴大 SSM 權限、開放 SSH 或停用稽核。另查到 EC2 角色原本無法讀鎖，該項錯誤只會影響程式執行後的讀取。

- [AWS Run Command 狀態](https://docs.aws.amazon.com/systems-manager/latest/userguide/monitor-commands.html)
- [AWS SendCommand 條件與服務轉送](https://docs.aws.amazon.com/systems-manager/latest/userguide/run-command-setting-up.html)

## 主機行為與權限

- 指定 EC2 角色新增 G4HostMaintenanceStageRead。單表 GetItem 限 G4-world 的 Resource、Stage。讀取其他鍵、Epoch、未指定欄位及寫刪的模擬皆拒絕。機器不取得持有者金鑰，鎖異動仍由分權操作員執行。不要把舊 host_writer.py 的條件寫入權授予這個角色。
- 單一 Python 3.9+ 檔案使用既有 AWS CLI，以一致性讀取做 systemd ExecCondition。安裝不改 g4guard 程式、原始 unit 或還原腳本，不重啟任何服務。僅在後續由 systemd 啟動服務時檢查。無鎖放行，維護中略過備份與 TNT。R2 守護程式另允許 SHORT 與明確恢復階段。讀取異常回傳 255 並將該次服務啟動標成失敗，請注意備份中斷風險。
- **啟動前檢查不會停止已在執行的 g4guard，也不會攔截直接執行的腳本、Docker 自動啟動或手動操作。** 讀取與啟動間存在時間差。R1 持鎖後必須按下列方式排清在途工作並人工核對，不能只看 DynamoDB 就切換世界。
- 原 maintenance.py 的 hold、resume 等入口需要 boto3 與寫鎖權，不能直接用唯讀 EC2 身分執行。此版只提供主機端啟動檢查與靜止狀態覆核，不自動推進共享鎖階段。R4 的 restore.sh v2 可能自行恢復計時器與守護程式，正式演練前須先對齊恢復順序。

## 安裝與回退

經 R2 指定的 Session Manager 在目標機核對服務。從本 PR 取得 g4_host_gate.py 並比對 SHA-256。用 AWS 主控台顯示的正式主機 ID 作為 INSTANCE，勿帶入其他機器。先做唯讀預檢，任何步驟失敗均暫停。

```bash
echo '963e1a1c762f6c74992e320acf83e364db9b2d0ee041575ed79647191705f934  g4_host_gate.py' | sha256sum -c -
sudo /usr/bin/python3 -I -B ./g4_host_gate.py preflight --instance "$INSTANCE"
```

確認主機、角色、服務型態、計時器、狀態與時窗，再安裝。工具遇到同名不同內容時拒絕覆寫，安裝驗證失敗會移除本次新增檔。

```bash
sudo /usr/bin/python3 -I -B ./g4_host_gate.py install --instance "$INSTANCE"
sudo /usr/bin/python3 -I -B ./g4_host_gate.py verify --instance "$INSTANCE"
```

確認原本運行中的守護程序 PID 未變、下個排程正常、備份繼續產生並完成複寫。不要為了驗證而停止遊戲或啟動還原。

回退只刪除本工具建立且內容仍相符的檔案。使用相同版號，在沒有進行維護時執行。

```bash
sudo /usr/bin/python3 -I -B ./g4_host_gate.py remove --instance "$INSTANCE"
```

## 核准時窗內的驗收

1. R1 用原身分取得鎖並核對票號。R3 暫停網路回補，依 P1 執行 drain。R4 暫停備份、TNT 計時器，等待在途作業結束。R2 核對 Docker 與主機狀態後依原流程人工停守護程式。
2. 執行下方唯讀檢查。待服務與計時器都 inactive、無排隊作業，R1 複核原票號及 Epoch，R3 確認仍暫停。在隔離環境先確認還原腳本與維護交接一致。
3. R5、R6 驗收後，R2、R3、R4 按原狀恢復，在允許的恢復階段核對守護程式。R1 觀察及釋放後，複查所有服務、計時器、下一份副本和外部握手。未確認前不自動清鎖。

```bash
sudo /usr/bin/python3 -I -B ./g4_host_gate.py quiescent --instance "$INSTANCE"
```

本機測試 212 項通過，包含新增 14 項與 systemd 範例語法另行檢查。這些測試未啟動正式世界，沒有驗收實際停服還原。
