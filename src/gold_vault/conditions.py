from __future__ import annotations

"""三层画面条件字典（步 / 场 / 局）与按画面质量划分的 11 箱切箱定义。

核心亮点：在完全相同的 [40B, 180B) 倍率区间内，显式拆分为：
  - N08 / A08：Vault 长线连吸（≥10 步重转 或 局内收集升档）
  - N09 / A09：Vault 短促爆发（<10 步且未升档）
同样的倍数可以对应两种不同的画面节奏，方便分别调整体验。
"""

from dataclasses import dataclass
from typing import Dict, List, Tuple

from .rules import BetMode

# --- 步层（一次重转步 / 单次落币） ---
STEP_COIN_DROP = 1 << 0
STEP_NEW_COLLECT = 1 << 1
STEP_JACKPOT_COIN = 1 << 2

# --- 场层（一次基础旋转落停） ---
SPIN_R3_TEASE = 1 << 3
SPIN_COIN_NO_COLLECT = 1 << 4
SPIN_MULTI_COLLECT = 1 << 5
SPIN_BASE_COLLECT = 1 << 6

# --- 局层（一整局下注到结束，含 Hold & Win） ---
ROUND_VAULT_NATURAL = 1 << 7
ROUND_VAULT_BLITZ = 1 << 8
ROUND_VAULT_UPGRADE = 1 << 9
ROUND_VAULT_LONG_RUN = 1 << 10   # 重转步数 >= 10 步
ROUND_VAULT_JACKPOT = 1 << 11
ROUND_MAX_CAP = 1 << 12


@dataclass(frozen=True)
class ConditionMeta:
    bit: int
    layer: str     # 步 / 场 / 局
    code: str
    name: str
    role: str      # 预告 / 获得
    desc: str


CONDITION_DICT: Tuple[ConditionMeta, ...] = (
    ConditionMeta(STEP_COIN_DROP, "步", "STEP_COIN_DROP", "重转落币", "获得", "单步 Vault 重转左右列至少掉落 1 枚金币并重置次数"),
    ConditionMeta(STEP_NEW_COLLECT, "步", "STEP_NEW_COLLECT", "新增收集锁定", "获得", "单步 Vault 重转中列出现新收集并永久锁定（乘倍+1）"),
    ConditionMeta(STEP_JACKPOT_COIN, "步", "STEP_JACKPOT_COIN", "掉落奖池币", "获得", "盘面出现 MINI/MINOR/MAJOR/GRAND 奖池币"),
    ConditionMeta(SPIN_R3_TEASE, "场", "SPIN_R3_TEASE", "R3 听牌预告", "预告", "左列有币且中列有收集，右列慢转听牌但未落币"),
    ConditionMeta(SPIN_COIN_NO_COLLECT, "场", "SPIN_COIN_NO_COLLECT", "落币未收集", "预告", "左右列出现金币但中列无收集（自然落停结果，不做输局替换）"),
    ConditionMeta(SPIN_MULTI_COLLECT, "场", "SPIN_MULTI_COLLECT", "多收集同屏", "获得", "中列同时停出 2~3 个收集符号（2×/3× 乘倍）"),
    ConditionMeta(SPIN_BASE_COLLECT, "场", "SPIN_BASE_COLLECT", "基础局收集得分", "获得", "单侧列金币被中列收集直接派奖"),
    ConditionMeta(ROUND_VAULT_NATURAL, "局", "ROUND_VAULT_NATURAL", "Vault 自然触发", "获得", "基础局左中右三列同时齐备进入免费重转"),
    ConditionMeta(ROUND_VAULT_BLITZ, "局", "ROUND_VAULT_BLITZ", "Blitz 救场触发", "获得", "未自然齐备但触发随机补齐机制直进 Vault"),
    ConditionMeta(ROUND_VAULT_UPGRADE, "局", "ROUND_VAULT_UPGRADE", "局内收集升档", "获得", "Vault 局内新增过收集符号（最终 k > 初始 k）"),
    ConditionMeta(ROUND_VAULT_LONG_RUN, "局", "ROUND_VAULT_LONG_RUN", "长线高潮重转", "获得", "Vault 持续 ≥10 步，形成完整情绪爬坡"),
    ConditionMeta(ROUND_VAULT_JACKPOT, "局", "ROUND_VAULT_JACKPOT", "局内斩获奖池", "获得", "本局成功收集到至少 1 枚固定奖池币"),
    ConditionMeta(ROUND_MAX_CAP, "局", "ROUND_MAX_CAP", "触顶封顶", "获得", "本局累计赢分达到 Max Win 硬上限"),
)


def decode_conditions(mask: int) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for c in CONDITION_DICT:
        if mask & c.bit:
            out.append({"layer": c.layer, "code": c.code, "name": c.name, "role": c.role})
    return out


@dataclass(frozen=True)
class BinSpec:
    bin_idx: int
    code: str
    name: str
    concept: str          # 空局 / 预告 / 获得
    mult_range: str
    screen_rule: str
    quota: int            # 偏置分层采池目标样本数


_BASE_BINS_TEMPLATE: Tuple[Tuple[str, str, str, str, int], ...] = (
    ("纯空转", "空局", "0×", "三列均无金币与收集符号", 1200),
    ("落币未收集", "预告", "0×", "仅左右列落币，中列无收集", 1200),
    ("空收集听牌", "预告", "0×", "仅中列出现收集符号，左右列无币", 1000),
    ("单收集小赢", "获得", "(0, 4B]", "单收集(k=1)吸取低倍币，承接高频小奖", 1500),
    ("单收集吸中币", "获得", "(4B, 15B]", "单收集(k=1)吸取中高面值金币", 1200),
    ("多收集/奖池", "获得", "Base 多收集或>15B", "中列 2~3 个收集同屏倍增，或命中奖池币", 1000),
    ("Vault 稳健局", "获得", "Vault <40B", "进入 Hold & Win，节奏平稳的保底回报", 1000),
    ("Vault 长线连吸", "获得", "Vault [40B,180B)", "同倍优质画面：≥10 步重转或收集升档(k增加)", 1000),
    ("Vault 短促爆发", "获得", "Vault [40B,180B)", "同倍短促画面：<10 步且未升档", 800),
    ("Vault 高潮大爆", "获得", "Vault [180B,500B)", "高收集乘倍叠加高面值金币/小奖池", 700),
    ("Vault 传奇封顶", "获得", "Vault ≥500B", "多只收集叠加大奖池至 5,000B 硬封顶", 800),
)

BIN_CATALOG: Dict[BetMode, Tuple[BinSpec, ...]] = {
    BetMode.NORMAL: tuple(
        BinSpec(i, f"N{i+1:02d}", n, c, mr, sr, q)
        for i, (n, c, mr, sr, q) in enumerate(_BASE_BINS_TEMPLATE)
    ),
    BetMode.ANTE: tuple(
        BinSpec(i, f"A{i+1:02d}", n, c, mr, sr, q)
        for i, (n, c, mr, sr, q) in enumerate(_BASE_BINS_TEMPLATE)
    ),
    BetMode.BUY_VAULT: (
        BinSpec(0, "B01", "亏本小回血", "获得", "<30B (<0.4×成本)", "标准 Vault 偏早结束", 1000),
        BinSpec(1, "B02", "半仓波动局", "获得", "[30B, 75B)", "接近回本线，有重转拉锯感", 1000),
        BinSpec(2, "B03", "小赚回本局", "获得", "[75B, 150B)", "越过 75B 成本线（1×~2×）", 1000),
        BinSpec(3, "B04", "中爆盈利局", "获得", "[150B, 375B)", "2×~5× 购买成本回报", 800),
        BinSpec(4, "B05", "大爆高光局", "获得", "[375B, 1500B)", "5×~20× 成本，常伴大奖池或三收集", 600),
        BinSpec(5, "B06", "超级封顶局", "获得", "≥1500B", "≥20× 成本至 5,000B 封顶（含真实封顶局）", 800),
    ),
    BetMode.SUPER_BUY: (
        BinSpec(0, "S01", "超级亏本局", "获得", "<75B (<0.5×成本)", "保底双收集但后续步数较短", 1000),
        BinSpec(1, "S02", "超级半仓局", "获得", "[75B, 150B)", "未达 150B 成本线", 1000),
        BinSpec(2, "S03", "超级回本局", "获得", "[150B, 300B)", "1×~2× 超级成本", 1000),
        BinSpec(3, "S04", "超级中爆局", "获得", "[300B, 750B)", "2×~5× 超级成本", 800),
        BinSpec(4, "S05", "超级大爆局", "获得", "[750B, 2000B)", "5×~13.3× 成本，多收集爆发", 500),
        BinSpec(5, "S06", "超级封顶局", "获得", "≥2000B", "≥13.3× 超级成本至 5,000B 封顶（含真实封顶局）", 600),
    ),
}


def classify_bin(
    mode: BetMode,
    win_b: int,
    is_vault: bool,
    init_k: int,
    final_k: int,
    vault_steps: int,
    has_coin: bool,
    has_collect: bool,
) -> int:
    if mode in (BetMode.NORMAL, BetMode.ANTE):
        if not is_vault:
            if win_b == 0:
                if has_coin and not has_collect:
                    return 1
                if has_collect and not has_coin:
                    return 2
                return 0
            if init_k == 1 and win_b <= 4:
                return 3
            if init_k == 1 and win_b <= 15:
                return 4
            return 5
        if win_b < 40:
            return 6
        if win_b < 180:
            # 同倍区间按画面质量拆分：长线连吸（>=10步或升档） vs 短促爆发
            if vault_steps >= 10 or final_k > init_k:
                return 7
            return 8
        if win_b < 500:
            return 9
        return 10

    if mode == BetMode.BUY_VAULT:
        if win_b < 30:
            return 0
        if win_b < 75:
            return 1
        if win_b < 150:
            return 2
        if win_b < 375:
            return 3
        if win_b < 1500:
            return 4
        return 5

    # SUPER_BUY
    if win_b < 75:
        return 0
    if win_b < 150:
        return 1
    if win_b < 300:
        return 2
    if win_b < 750:
        return 3
    if win_b < 2000:
        return 4
    return 5
