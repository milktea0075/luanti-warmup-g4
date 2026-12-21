# R2 主機工程師：做了什麼、怎麼驗收

## 建好的資源

| 任務 | 做法 | 驗收 |
| --- | --- | --- |
| T01 開服 | EC2 上用 Docker 跑官方映像 `ghcr.io/luanti-org/luanti`，遊戲 minetest_game | 客戶端連 `13.237.195.202:30000` 進得去 |
| T02 固定 IP | 配置 Elastic IP `13.237.195.202`，關聯到 `luanti-g4-server` | 停機再開機後 IP 不變 |
| T03 硬碟與機型 | 根磁碟 20 GiB **gp3、已加密**（預設 aws/ebs 金鑰）；機型 t3.small | 主控台 → 磁碟區 看得到 gp3、已加密 |
| T04 開機自動上線 | [user-data.sh](user-data.sh)：裝 Docker、`systemctl enable docker`、容器 `--restart unless-stopped` | 停機再開機，不登入就自動恢復 |
| T05 標籤 | EC2、EBS、EIP 掛 `Project=luanti-warmup`（S3 由 R4 建桶時掛同一個） | 主控台用標籤篩得出來 |

另外為了「不開 SSH」：主機掛 IAM 角色 `luanti-ec2-role`（`AmazonSSMManagedInstanceCore` + `CloudWatchAgentServerPolicy`），管理一律走 Session Manager。R4 之後在同一個角色加上「只能寫備份桶」的權限，R5 的 CloudWatch agent 也直接用它。

## 為什麼開機會自動上線（T04 原理）

1. User Data 只在**第一次開機**跑：安裝 Docker、下載遊戲、啟動容器。
2. `systemctl enable docker` 讓 Docker 每次開機自己啟動。
3. 容器設 `--restart unless-stopped`：Docker 一起來就把它拉起來。
4. 存檔放在 EBS 上的 `/opt/luanti/data`，停機不會不見（停機≠終止）。

## 常用指令（Session Manager 進主機後）

```bash
sudo docker ps                      # 容器有沒有在跑
sudo docker logs --tail 50 luanti   # 伺服器 log（玩家進出也在這）
sudo docker restart luanti          # 重啟遊戲（玩家會斷線幾秒）
free -m                             # 記憶體（E2 用）
top -o %MEM                         # 誰在吃記憶體（E2 用）
ls /opt/luanti/data/.minetest/worlds/world   # 世界存檔
```
