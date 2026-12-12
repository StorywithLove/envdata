# envdata · 环境数据采集与月度归档

自动采集 [CNEMC](https://air.cnemc.cn:18007/) 全国城市空气质量、[ZJEMC](https://aqi.zjemc.org.cn/#/) 浙江省控站点空气质量，以及杭州分布式光伏出力数据。GitHub Actions 定时更新，历史数据按自然月打包为 GitHub Release。

## 数据内容

| 数据源 | 内容 | 频率 | 仓库路径 |
|---|---|---|---|
| CNEMC | 全国城市 AQI 及 PM2.5、PM10、O3、NO2、SO2、CO 等分项 | 小时 | `Archive/CNEMC/YYYY-MM-DD/YYYY-MM-DDTHH.csv` |
| ZJEMC | 浙江省控站点 AQI 及分项污染物 | 小时 | `Archive/ZJEMC/YYYY-MM-DD/YYYY-MM-DDTHH.csv` |
| PVPower | 杭州两座分布式光伏站点出力 | 日 | `Archive/PVPower/YYYY-MM/HZ_YYYY-MM-DD.csv` |

CNEMC / ZJEMC 每个小时一个 CSV，文件名即数据时刻；PVPower 每天一个 CSV，文件内为两座站点 15 分钟粒度的出力。

存档只记录服务端返回的数据：CNEMC / ZJEMC 直接落原始响应；PVPower 的导出接口只提供白昼时段（约 06:00–18:30）的采样点，夜间没有服务端数据，对应时刻在文件中为空值，**存档阶段不补零、不插值到夜间**，补零与填充交由下游处理。

## 快速使用

读取仓库内的当前数据：

```python
import pandas as pd

# 把日期替换为 Archive/CNEMC 下实际存在的目录
url = "https://raw.githubusercontent.com/StorywithLove/envdata/main/Archive/CNEMC/YYYY-MM-DD/YYYY-MM-DDTHH.csv"
df = pd.read_csv(url)
```

下载某个月的历史归档：

```bash
gh release download data-2026-11 --repo StorywithLove/envdata --pattern "CNEMC-2026-11.tar.gz"
tar -xzf CNEMC-2026-11.tar.gz   # 解压后为 Archive/CNEMC/...
```

## 历史归档

按自然月发布，tag 为 `data-YYYY-MM`。每月资产：

- `<SOURCE>-YYYY-MM.tar.gz`：该数据源当月的全部文件，包内路径保持 `Archive/<source>/...`，解压到仓库根目录即可与实时目录合并；
- `manifest-YYYY-MM.json`：文件数、原始字节数与 tarball 的 SHA-256。

| 数据源 | 已归档范围 | 说明 |
|---|---|---|
| CNEMC | 2022-01 起 | 每月约 700 个文件 |
| ZJEMC | 2026-04 起 | 2026-04-28 开始采集 |
| PVPower | 2022-01 起 | 每月约 30 个日文件 |

校验下载的包：

```bash
sha256sum CNEMC-2026-11.tar.gz   # 与 manifest-2026-11.json 中的 sha256 对比
```

CNEMC 的历史接口只保留最近 24 小时，所以 `CNEMC_Realtime_Update` 每次运行会在实时抓取之后自动回补最近 24 小时的缺口；更早的缺口用 `Backfill CNEMC history` 工作流按小时补（`start` / `end` / `hours`，`dry_run` 默认开启），或参考 [HeQinWill/CNEMC](https://github.com/HeQinWill/CNEMC) 的镜像。PVPower 可通过工作流的 `start_date` / `end_date` 参数回补，耗时较长。

**已知缺口**：CNEMC `2026-10-10` ~ `2026-10-28` 共 19 天（官方接口已过保留期，第三方镜像同样缺失）、`2026-11-01` 全天，无法回补。`2026-10-06`、`2026-10-09`、`2026-11-02`、`2026-11-03` 及 11 月若干单小时缺口已从镜像补齐。每次月度发布后，`Archive/` 保留最近**十二个月**（含当月，滚动窗口，不按自然年重置），更早的数据以 Release 为准。

## 运行方式

`.github/workflows/` 中的工作流：

| 工作流 | 作用 |
|---|---|
| `CNEMC_Realtime_Update` | 抓取 CNEMC 小时数据并提交 |
| `ZJEMC_Playwright_Update` | 抓取 ZJEMC 小时数据（Playwright，失败时 Selenium 兜底） |
| `HZ_PVPower_Playwright_Update` | 抓取杭州光伏日数据，支持 `start_date` / `end_date` 补跑 |
| `Audit PVPower daylight gaps` | 扫描最近 30 天，整日缺失、白昼内部断档 ≥30 分钟或起止异常的日子用历史接口重取；`dry_run` 默认开启 |
| `Reorganize PVPower Archive` | 把 PVPower 日文件整理到月份目录 |
| `Publish monthly releases` | 按月打包并发布 Release；`dry_run` 默认开启，可选发布后清理保留窗口外的旧月份 |

不在仓库内使用 GitHub 原生 `cron`：它存在延迟和漏触发，改由外部定时器（OCI / 云函数）调用 `workflow_dispatch`。PVPower 每小时 :35 触发，但北京时间 00:00–07:00 平台处于夜间维护窗口，外部定时器不派发任务；白昼数据在傍晚最后一次运行后即定稿，另有周度审计兜底。所需 Secrets：

| Secret | 用途 |
|---|---|
| `GTOKEN` | 提交数据、触发 workflow |
| `GLC_WEB_URL` / `GLC_USR` / `GLC_PWD` | PVPower 平台登录 |
| `SITE_NAME_1` / `SITE_NAME_2` | PVPower 两座站点的列名 |

## 仓库结构

```
.github/workflows/   采集、PVPower 整理、月度归档
src/EMC/             CNEMC、ZJEMC 采集脚本
src/Energy/          PVPower 采集与电价脚本
scripts/             月度打包、覆盖盘点、包校验
Archive/             近期原始数据（完整历史见 Releases）
```

## 项目来源

- 原始数据结构与实现思路参考自：
  👉 [https://github.com/HeQinWill/CNEMC](https://github.com/HeQinWill/CNEMC)

在此基础上增强了调度稳定性（外部触发）、多源采集与按月归档。

## 许可

Apache-2.0，见 [LICENSE](LICENSE)。
