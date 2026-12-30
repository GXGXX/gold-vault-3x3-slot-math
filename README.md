# 黄金金库 3×3 · 老虎机数值设计作品

**简体中文** | [English](README.en.md)　[![CI](https://github.com/GXGXX/gold-vault-3x3-slot-math/actions/workflows/ci.yml/badge.svg)](https://github.com/GXGXX/gold-vault-3x3-slot-math/actions/workflows/ci.yml)

一款 3×3「Coin Collect + Hold & Win」老虎机的完整数值方案：从规则、精确 PAR、手感设计，到可直接发牌的结果池和验收报告。

> **联系我**：QQ 1026848937　·　**求职方向**：Slots 机台数值设计（新加坡 / 港台 / 海外 B2B）
>
> **[▶ 在线试玩](https://gxgxx.github.io/gold-vault-3x3-slot-math/)**（手机和电脑都能打开，无需安装）

![同为 96% RTP 的两种手感，500 人压测对比](preview/screenshot.png)

*同样是 96% RTP，改权重就能得到两种手感。上图即在线试玩页的「500 人压测」。*

---

## 30 秒了解

- **做了什么**：4 种押注模式，自然 RTP 94.97% ~ 96.49%，最高赢 5,000 倍基础注；配好 94% / 96% / 97% 共 4 个档位。
- **设计亮点**：在 96.00% RTP 不变的前提下，把命中率从 14.45% 提到 22.00%，标准差从 24.59 降到 12.73。
- **怎么证明算得对**：精确解析值与最多 2 亿局的直接模拟在误差范围内一致；结果池在 Windows 和 Linux 上分别重建，SHA-256 完全相同。
- **交付到什么程度**：策划能改的 Excel、服务端能用的配置与结果池、QA 能看的验收报告，出自同一套代码。

## 能力与证据

| 能力 | 在本项目中的体现 | 查看 |
| :--- | :--- | :--- |
| 数学建模与 PAR | 基础局穷举 64³ 种落停，Hold & Win 用马尔可夫链求精确分布；给出 RTP、命中率、SD、偏度、封顶概率和奖池归因 | [analytic.py](src/gold_vault/analytic.py) · [调性设计与分布表](deliverables/1_调性设计与分布表.xlsx) |
| 手感与体验 | 同 RTP 两种波动；5,000 人模拟破产率、可玩局数、连空、输光前能否见到 Feature | [在线模拟器](https://gxgxx.github.io/gold-vault-3x3-slot-math/) · [验收报告](deliverables/4_验收与RNG送审报告.xlsx)「TOD」页 |
| 运营风险 | 单日 GGR 的 P1 / P5 分位，与同分位的正态近似对比 | [验收报告](deliverables/4_验收与RNG送审报告.xlsx)「TOD」页 |
| 工程落地 | 整数权重、二进制结果池、发牌与重播接口、跨平台可复现、自动化测试 | [dealer.py](src/gold_vault/dealer.py) · [tests/](tests) |
| 受监管市场意识 | 按辖区限制购买模式、运行时插值和未登记档位，默认拒绝 | [rules.py](src/gold_vault/rules.py) |

## 玩法

3×3 盘面，没有赔付线。左右两列出金币，中列出收集符号。

1. **基础局**：中列出现收集符号时，派彩 = 金币总和 × 收集符号个数。
2. **Vault（Hold & Win）**：三列同时有符号时触发，从 3 次重转开始；落下金币或新收集符号就重置为 3 次，收集符号会锁定并提高乘倍。
3. **Blitz**：未凑齐三列时，有小概率随机补齐并直接进入 Vault。
4. **押注模式**：一般押注 1×、加强注 1.5×（约 2 倍触发率）、购买 75×、超级购买 150×。

固定奖池：MINI 25× / MINOR 50× / MAJOR 150× / GRAND 1,000×，可被多个收集符号翻倍，全模式封顶 5,000×。

## 核心数字

### 自然 PAR（只由规则决定，不经过结果池）

| 押注模式 | RTP | 封顶损失 | 命中率 | 派彩低于注额（LDW） | 奖池贡献 RTP | SD | 封顶概率 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 一般押注 1× | **96.28%** | 0.046% | 14.43% | 0.00% | 41.01% | 24.12 | 4.73e-07 |
| 加强注 1.5× | **96.23%** | 0.057% | 15.06% | 6.13% | 47.14% | 21.56 | 8.80e-07 |
| 购买 75× | **96.49%** | 0.080% | 100% | 83.65% | 59.50% | 3.40 | 6.15e-05 |
| 超级购买 150× | **94.97%** | 0.044% | 100% | 82.25% | 50.92% | 2.25 | 7.14e-05 |

奖池贡献按未封顶期望计算，封顶损失单列一项，不摊给任何一档奖池。

### 同为 96% 的两种手感（一般押注）

| 指标 | 高波动版 | 高命中版 |
| :--- | :---: | :---: |
| 命中率 | 14.45% | **22.00%** |
| 标准差 | 24.59 | **12.73** |
| Vault 触发率 / 平均倍数 | 0.81% / 74.1B | 0.80% / 70.9B |
| 100B 本金：1,000 局内破产率 | 91.9% | **80.8%** |
| 100B 本金：输光前见到 Vault | 71.5% | 73.2% |
| 最长连空（90% 的玩家不超过） | 37 局 | **26 局** |
| 单日 GGR 最差 1%（10 万转/日） | −15.60% | **−6.35%** |

B = 基础下注额。做法：增加 1~4B 小奖，把 500B 以上的权重从 19 降到 2，再用 180~500B 的中大奖补回 RTP。代价是超大奖明显变少，适合重视留存的渠道；高波动版更接近规则的自然分布。加强注按同一思路处理：命中率 14.83% → 21.50%，标准差 22.83 → 12.73。

## 怎么验证

检验「数学对不对」和「发牌准不准」是两件事，分开做：

| 检验对象 | 方法 | 结果 |
| :--- | :--- | :--- |
| 数学 | 不经过结果池，直接按规则开奖 2 亿局（购买类 2,000 万局），与解析 PAR 对比 | 4 个模式都在 3.5 倍标准误以内 |
| 发牌器 | 按权重从结果池抽 2 亿局（购买类 2,000 万局），共 20 组 | 全部在容许范围内 |
| 单局可还原 | 32,900 条记录逐条用 Seed 重播；Python 与 JavaScript 交叉比对 | 盘面与赔率一致 |
| 机制隔离 | 逐项开关收集、Vault、Blitz、乘倍、封顶 | 7 项通过，封顶项使用真实触顶的 Seed |
| 防误改 | 篡改结果池、改动权重、放入未登记档位 | 拒绝启动、拒绝写入或拒绝发牌 |

## 几个关键取舍

- **Hold & Win 如何避免状态爆炸**：剩余重转次数会在每次命中后重置，因此可以并入一步转移，主状态只剩收集数 1→2→3。它只增不减，按累计赢分从小到大扫一遍，就能得到带封顶的完整分布。
- **多个 RTP 档位如何避免倒挂**：加强注和购买模式以自然概率为基准，用同一条单调规则倾斜到目标 RTP。因此 RTP 越高，购买亏本率越低（94% 档 83.8%，97% 档 83.5%）；四个档位自然触发的 Vault 均倍都与本档 75× 购买的期望相差不到 6%，避免买与不买价值悬殊。
- **为什么用结果池**：客户不重做轮带就能切换 RTP 和手感，每局都能按 Seed 还原。代价是加权后的分布就是一套新的数学模型，**每个档位都要单独认证**，不能沿用自然轮带的结论。
- **为什么单日 GGR 不能只看正态近似**：玩家赢分严重右偏，运营方的亏损尾部更厚。高波动版的 P1，正态近似是 −14.09%，模拟是 −15.60%；P5 则相差不大（−8.79% 对 −9.11%）。

## 已知局限

- **未经实验室认证**：RNG 只做了卡方均匀性自测，报告用于送审前自查。
- **演示规模的结果池**：每模式约 4,900 ~ 11,400 条。最大奖箱（N11）的池均值比精确值高约 3%，线上应扩充到每模式 50 万条以上。
- **不含美术、音效和客户端成品**：模拟器只用于验证数值与体验。

## 交付物

| 内容 | 给谁用 |
| :--- | :--- |
| [1_调性设计与分布表.xlsx](deliverables/1_调性设计与分布表.xlsx)：PAR 摘要、画面条件、4 模式权重与 RTP 贡献 | 策划 / 数值 |
| [2_权重配置/](deliverables/2_权重配置)：4 个 RTP 档位的整数权重 JSON | 服务端 / 运营 |
| [3_结果池/](deliverables/3_结果池)：32,900 条可重播结果（1,799.2 KB）与指纹清单 | 服务端 |
| [4_验收与RNG送审报告.xlsx](deliverables/4_验收与RNG送审报告.xlsx)：数学、发牌、隔离、RNG 自测、TOD、GGR | QA / 数值 |
| [src/gold_vault/](src/gold_vault)：规则、解析、开奖、发牌的唯一源码 | 工程 |

---

<details>
<summary><b>给工程师：运行、接入与调参</b></summary>

### 运行

```bash
pip install -e ".[dev]"
python -m pytest -v

pip install -e ".[dev,fast]"                              # Numba 加速，完整构建需要
python -m gold_vault.workflow build --draws 200000000     # 重新生成全部交付物
```

### 接入

```python
from pathlib import Path
from gold_vault.dealer import ResultSetDealer
from gold_vault.rng import OSCryptoRNG
from gold_vault.rules import BetMode, JURISDICTION_POLICIES, Jurisdiction

root = Path("deliverables")
dealer = ResultSetDealer(                     # 启动时核对结果池 SHA-256
    root / "3_结果池/gold_vault_pool.gvpool",
    root / "3_结果池/pool_manifest.json",
    root / "2_权重配置",
)
policy = JURISDICTION_POLICIES[Jurisdiction.UKGC]
ticket = dealer.deal(BetMode.NORMAL, "rtp_960_high_vol", OSCryptoRNG(), policy=policy)   # policy 必填
outcome = dealer.replay(ticket.mode, ticket.seed, trace=True)
assert (outcome.payout_num, outcome.payout_den) == (ticket.payout_num, ticket.payout_den)
```

### 调参

| 需求 | 做法 | 重采结果池 |
| :--- | :--- | :---: |
| 切换 RTP | 换 `2_权重配置/` 中的档位；非受限渠道可直接传 `0.955` | 否 |
| 同 RTP 改手感 | 改 Excel 绿色表头的权重，执行 `sync-excel`；总和或 RTP 不对会拒绝写入 | 否 |
| 自动配平 | `rebalance --target-rtp 0.96 --target-hit 0.22 --out custom.json` | 否 |
| 小幅改奖池 | `tune-rules --mini 20`；自然 RTP 超出 93%~98% 会拒绝执行 | 是 |

命令前缀均为 `python -m gold_vault.workflow`。改完权重后执行 `verify` 更新验收报告。

</details>

<details>
<summary><b>辖区规则如何处理</b></summary>

| 规则 | 英国 UKGC | 马耳他 MGA | 非受限渠道 |
| :--- | :---: | :---: | :---: |
| 购买模式 | 拒绝 | 允许 | 允许 |
| 运行时 RTP 插值 | 拒绝 | 拒绝 | 允许 |
| 未登记或被改动的档位 | 拒绝 | 拒绝 | 允许 |

这是本项目的工程设定，不构成法律意见，上线前需由送审方确认。英国另有以下要求，由平台端和客户端执行，策略对象中只携带数值：

- [单局投注上限](https://www.gamblingcommission.gov.uk/licensees-and-businesses/guide/online-slots-stake-limit-guidance)：25 岁及以上 £5，18~24 岁 £2；加强注按 1.5× 计入。
- [RTS 14](https://www.gamblingcommission.gov.uk/standards/remote-gambling-and-software-technical-standards/rts-14-responsible-product-design)：两局间隔至少 2.5 秒；派彩不超过注额时不得庆祝，模拟器已按此显示为「返还」。

所有辖区都不使用基于玩家输赢的动态调整。

</details>
