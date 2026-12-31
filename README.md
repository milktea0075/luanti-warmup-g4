# luanti-warmup-g4

考前暖身賽：第四組在 AWS 上經營一台 Luanti 遊戲伺服器，練習維運（開服、監控、備份、事故應變）。

- 任務表：老師的「暖身課 Luanti 維運賽 分組任務表」（T01～T25、E1～E6）
- 任務看板：本 repo 的 GitHub Project
- 對外規則：文件裡只寫角色代號（R1～R7），不寫姓名、信箱、密碼或金鑰

## 伺服器資訊

| 項目 | 值 |
| --- | --- |
| 連線位址 | `13.237.195.202`，port `30000`（UDP） |
| 遊戲 | Luanti 5.18.1（`ghcr.io/luanti-org/luanti:latest`）＋ minetest_game |
| AWS 專案 | `luanti-g4`，區域雪梨 `ap-southeast-2` |
| EC2 | `luanti-g4-server`，t3.small，Amazon Linux 2023 |
| 硬碟 | 20 GiB gp3，已加密 |
| 防火牆 | 安全群組 `luanti-g4-sg`，只開 UDP 30000，不開 SSH |
| 管理方式 | Systems Manager → Session Manager（主機角色 `luanti-ec2-role`） |
| 標籤 | `Name`、`Project=luanti-warmup` |

## 分工

| 代號 | 角色 | 任務 |
| --- | --- | --- |
| R1 | 值班指揮（組長）＋ R7 攻擊手 | T01、T22～T25 |
| R2 | 主機工程師 | T02～T05 → [r2-host/](r2-host/) |
| R3 | 網路工程師 | T06、T20、T21 |
| R4 | 儲存與備份工程師 | T07～T11 |
| R5 | 監控工程師 | T12～T15 → [r5-monitoring/](r5-monitoring/) |
| R6 | 紀錄稽核工程師 | T16～T19 |

## 文件

- [事故應變手冊 E1～E6](docs/runbook.md)：每種事故怎麼發現、誰處理、怎麼修、怎麼驗證
- [R2 主機說明](r2-host/README.md)：EC2、Elastic IP、User Data、加密硬碟、標籤
- [R5 監控說明](r5-monitoring/README.md)：CloudWatch Agent、在線人數腳本、5 格儀表板、停擺與高記憶體告警、查詢方式

## 監控查詢方式（R5）

- **儀表板**：AWS 主控台（雪梨 `ap-southeast-2`）→ `CloudWatch → Dashboards → luanti-g4-overview`（CPU、記憶體、硬碟、在線人數、玩家加入／離開紀錄）
- **告警列表**：`CloudWatch → Alarms → All alarms`（`luanti-g4-ec2-status-check-failed`、`luanti-g4-mem-high`）
- **遊戲日誌**：`CloudWatch → Logs → Log groups → /luanti-g4/server-debug`（保留 7 天，Logs Insights 可篩選 `List of players:`）
- **詳細設定檔、腳本與 CLI 查詢指令**：見 [r5-monitoring/README.md](r5-monitoring/README.md)

## 檔案資料夾慣例

每個角色一個資料夾（`r2-host/`、`r3-network/`、`r4-backup/`…），放自己的腳本、設定與驗收截圖說明。改東西走 branch → PR，讓組長看過再合併。
