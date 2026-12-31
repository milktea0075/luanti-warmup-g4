# R5 監控工程師說明（T12～T15）

負責第四組（`luanti-g4`，區域 `ap-southeast-2`）遊戲主機 `luanti-g4-server`（`i-0b9e1b40a80165be0`）的指標收集、儀表板、日誌收錄與告警通知。所有自建資源皆已統一掛載標籤 `Project=luanti-warmup`、`Owner=R5`。

## 檔案清單

| 檔案 | 用途 | EC2 對應路徑 / AWS 資源 |
| --- | --- | --- |
| [amazon-cloudwatch-agent.json](amazon-cloudwatch-agent.json) | CloudWatch Agent 設定（記憶體、硬碟、遊戲日誌） | `/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json` |
| [luanti-online-players.sh](luanti-online-players.sh) | 每分鐘解析 `docker logs` 上報在線人數 | `/usr/local/bin/luanti-online-players.sh` |
| [luanti-online-players.service](luanti-online-players.service) | 在線人數推送 systemd oneshot 服務 | `/etc/systemd/system/luanti-online-players.service` |
| [luanti-online-players.timer](luanti-online-players.timer) | 每 1 分鐘觸發、開機自啟的 systemd timer | `/etc/systemd/system/luanti-online-players.timer` |
| [luanti-g4-overview.dashboard.json](luanti-g4-overview.dashboard.json) | CloudWatch 5 格儀表板定義 | CloudWatch Dashboard `luanti-g4-overview` |
| `screenshots/` | T12～T15 主控台驗收實證截圖（已遮蔽信箱） | 供 issue `#12`～`#15` 驗收參照 |

## T12～T15 實際設定總覽

- **T12（指標收集）**
  - CloudWatch Agent（`1.300075.0`）：每 60 秒上報 `CWAgent` 命名空間之 `mem_used_percent`、`disk_used_percent`（根目錄 `/`），彙總維度 `InstanceId`。
  - 在線人數自訂指標：因 `luantiserver` 映像未編譯 Prometheus 端點，採零入侵腳本解析 `docker logs --since "$STARTED_AT" luanti` 最後一行 `List of players:`，搭配 `systemd timer` 每分鐘透過既有 IAM 角色 `luanti-ec2-role` 上報 `Luanti/GameServer` / `OnlinePlayers`（`Unit=Count`、`Dimension=InstanceId`）。
- **T13（儀表板與日誌）**
  - Log Group：`/luanti-g4/server-debug`（保留期 7 天），由 CloudWatch Agent 同步 `/opt/luanti/data/.minetest/debug.txt`。
  - Dashboard：`luanti-g4-overview` 共 5 格——CPU（`period=300` 配合 EC2 基本監控）、記憶體（含 80% 警戒線）、硬碟、在線人數、Logs Insights 玩家加入／離開紀錄表格。
- **T14（停擺告警）**
  - SNS 主題：`luanti-g4-alarms`（目前 5 位組員已確認可收信，1 位未確認已過期）。
  - 告警：`luanti-g4-ec2-status-check-failed`（`AWS/EC2` `StatusCheckFailed >= 1`，`Maximum`，`Period=60s`，1 分鐘 1 個資料點，`TreatMissingData=breaching`）。
- **T15（記憶體告警）**
  - 告警：`luanti-g4-mem-high`（`CWAgent` `mem_used_percent > 80%`，`Average`，`Period=60s`，連續 5 分鐘）。門檻採用 **80%**（比建議值 85% 提早預警，替 2 GiB RAM 主機爭取 OOM 前的處置緩衝）。

## 查詢方式（AWS 主控台 & CLI）

### AWS 主控台（區域先切至 `ap-southeast-2`）
- **儀表板**：`CloudWatch → Dashboards → luanti-g4-overview`
- **指標曲線**：`CloudWatch → Metrics → All metrics → CWAgent`（記憶體／硬碟）或 `Luanti/GameServer`（在線人數）
- **告警狀態與歷史**：`CloudWatch → Alarms → All alarms`（`luanti-g4-ec2-status-check-failed`、`luanti-g4-mem-high`）
- **玩家進出日誌**：`CloudWatch → Logs → Log groups → /luanti-g4/server-debug` 或 `Logs Insights` 查詢 `filter @message like /List of players:/`
- **SNS 訂閱狀態**：`SNS → Topics → luanti-g4-alarms → Subscriptions`

### AWS CLI 快速查詢
```bash
# 查 R5 告警狀態
aws cloudwatch describe-alarms --alarm-name-prefix luanti-g4 --region ap-southeast-2 --profile luanti-g4

# 查自訂指標是否存在
aws cloudwatch list-metrics --namespace CWAgent --region ap-southeast-2 --profile luanti-g4
aws cloudwatch list-metrics --namespace Luanti/GameServer --region ap-southeast-2 --profile luanti-g4

# 查 SNS 訂閱確認狀態
aws sns list-subscriptions-by-topic --topic-arn arn:aws:sns:ap-southeast-2:<ACCOUNT_ID>:luanti-g4-alarms --region ap-southeast-2 --profile luanti-g4
```

## 已知限制

1. **記憶體告警需持續 5 分鐘 > 80%**：防止瞬時尖峰誤報，但若瞬間灌爆記憶體發生 OOM 可能來不及寄信，現場需輔以儀表板即時目視。
2. **停擺告警為 EC2 層級**：`StatusCheckFailed` 僅偵測主機健康檢查；若單獨停止 Docker 容器而 EC2 仍運行，此告警不會響，需由儀表板在線人數與日誌輔助發現。
3. **SNS 未確認者收不到信**：尚未點擊確認信的訂閱者無法接收告警通知。
