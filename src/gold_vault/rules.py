from __future__ import annotations

"""游戏规则配置、有理数押注成本与 O/X 功能隔离开关。"""

from dataclasses import dataclass, replace
from enum import Enum
import hashlib
import itertools
import json
from typing import Any, Dict, List, Optional, Tuple

SYMBOL_EMPTY = 0
SYMBOL_COIN = 1
SYMBOL_COLLECT = 2


class BetMode(str, Enum):
    NORMAL = "NORMAL"
    ANTE = "ANTE"
    BUY_VAULT = "BUY_VAULT"
    SUPER_BUY = "SUPER_BUY"


class Jurisdiction(str, Enum):
    UKGC = "UKGC"
    MGA_REGULATED = "MGA_REGULATED"
    B2B_UNRESTRICTED = "B2B_UNRESTRICTED"


@dataclass(frozen=True)
class JurisdictionPolicy:
    """辖区策略：发牌前的硬性开关。

    released_only=True 时，只放行已登记且指纹一致的静态档位（登记表在 pool_manifest.json）。
    投注上限与最短局间隔由平台端和客户端执行，这里只携带数值供接入方读取。
    """

    jurisdiction: Jurisdiction
    allow_bonus_buy: bool
    allow_ante: bool
    allow_runtime_interpolation: bool
    released_only: bool
    label: str
    notes: str
    max_stake_adult: Optional[str] = None
    max_stake_18_24: Optional[str] = None
    min_cycle_seconds: Optional[float] = None


JURISDICTION_POLICIES: Dict[Jurisdiction, JurisdictionPolicy] = {
    Jurisdiction.UKGC: JurisdictionPolicy(
        jurisdiction=Jurisdiction.UKGC,
        allow_bonus_buy=False,
        allow_ante=True,
        allow_runtime_interpolation=False,
        released_only=True,
        label="英国 UKGC 规则集",
        notes="禁购买模式与运行时插值，仅放行已登记静态档位；加强注按 1.5× 计入单局总注额，能否上线需送审方确认",
        max_stake_adult="£5",
        max_stake_18_24="£2",
        min_cycle_seconds=2.5,
    ),
    Jurisdiction.MGA_REGULATED: JurisdictionPolicy(
        jurisdiction=Jurisdiction.MGA_REGULATED,
        allow_bonus_buy=True,
        allow_ante=True,
        allow_runtime_interpolation=False,
        released_only=True,
        label="马耳他 MGA 规则集",
        notes="允许购买模式，禁运行时插值，仅放行已登记静态档位",
    ),
    Jurisdiction.B2B_UNRESTRICTED: JurisdictionPolicy(
        jurisdiction=Jurisdiction.B2B_UNRESTRICTED,
        allow_bonus_buy=True,
        allow_ante=True,
        allow_runtime_interpolation=True,
        released_only=False,
        label="非受限 B2B / 社交渠道",
        notes="开放全模式、自定义档位与双锚点插值（如 95.5%）",
    ),
}


MODE_ORDER: Tuple[BetMode, ...] = (
    BetMode.NORMAL,
    BetMode.ANTE,
    BetMode.BUY_VAULT,
    BetMode.SUPER_BUY,
)

MODE_ID: Dict[BetMode, int] = {m: i for i, m in enumerate(MODE_ORDER)}
ID_TO_MODE: Dict[int, BetMode] = {i: m for i, m in enumerate(MODE_ORDER)}

MODE_LABELS: Dict[BetMode, str] = {
    BetMode.NORMAL: "一般押注 (1×)",
    BetMode.ANTE: "加强注 (1.5×)",
    BetMode.BUY_VAULT: "购买免费 (75×)",
    BetMode.SUPER_BUY: "超级购买 (150×)",
}

# 精确有理数投注成本（cost_num / cost_den，以基础下注 B 计）
MODE_COSTS_RATIONAL: Dict[BetMode, Tuple[int, int]] = {
    BetMode.NORMAL: (1, 1),
    BetMode.ANTE: (3, 2),
    BetMode.BUY_VAULT: (75, 1),
    BetMode.SUPER_BUY: (150, 1),
}


@dataclass(frozen=True)
class FeatureSwitches:
    """O/X 功能隔离测试开关（仅用于测试矩阵逐项关闭/启用机制，线上全部为 True）。"""

    enable_base_collect: bool = True
    enable_natural_vault: bool = True
    enable_blitz: bool = True
    enable_multi_collect: bool = True
    enable_cap: bool = True
    enable_super_floor: bool = True  # 关闭时 Super Vault 允许使用普通 Vault 币表（含 1× 币）


@dataclass(frozen=True)
class GameRules:
    """黄金金库 3×3 唯一规则真源（用于生成结果池、校验 Hash 与逐笔重播）。"""

    game_id: str
    version: str
    max_win_cap: int
    reel1_norm: Tuple[int, ...]
    reel2_norm: Tuple[int, ...]
    reel3_norm: Tuple[int, ...]
    reel3_ante: Tuple[int, ...]
    coin_values: Tuple[int, ...]
    jackpot_values: Dict[str, int]
    base_coin_weights: Tuple[int, ...]
    vault_coin_weights: Tuple[int, ...]
    super_coin_weights: Tuple[int, ...]
    p_blitz_norm: Tuple[int, int]  # (num, den)
    p_blitz_ante: Tuple[int, int]
    p_coin_vault: Tuple[int, int]
    p_col_vault: Tuple[int, int]
    p_coin_super: Tuple[int, int]
    p_col_super: Tuple[int, int]
    buy_entry_rows: Tuple[Tuple[int, int, int, int], ...]  # (n1, n2, n3, weight)
    super_k_weights: Tuple[Tuple[int, int], ...]  # ((k, weight), ...)

    def cost_rational(self, mode: BetMode) -> Tuple[int, int]:
        return MODE_COSTS_RATIONAL[mode]

    def cost_float(self, mode: BetMode) -> float:
        num, den = MODE_COSTS_RATIONAL[mode]
        return num / den

    def get_strips(self, mode: BetMode) -> Tuple[Tuple[int, ...], Tuple[int, ...], Tuple[int, ...]]:
        if mode == BetMode.NORMAL:
            return self.reel1_norm, self.reel2_norm, self.reel3_norm
        if mode == BetMode.ANTE:
            return self.reel1_norm, self.reel2_norm, self.reel3_ante
        raise ValueError(f"{mode.value} 模式不使用基础轮带")

    def base_cum_weights(self) -> Tuple[Tuple[int, ...], int]:
        cum = tuple(itertools.accumulate(self.base_coin_weights))
        return cum, cum[-1]

    def vault_cum_weights(self) -> Tuple[Tuple[int, ...], int]:
        cum = tuple(itertools.accumulate(self.vault_coin_weights))
        return cum, cum[-1]

    def super_cum_weights(self) -> Tuple[Tuple[int, ...], int]:
        cum = tuple(itertools.accumulate(self.super_coin_weights))
        return cum, cum[-1]

    def jackpot_set(self) -> set[int]:
        return set(self.jackpot_values.values())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "game_id": self.game_id,
            "version": self.version,
            "max_win_cap": int(self.max_win_cap),
            "bet_costs": {m.value: list(MODE_COSTS_RATIONAL[m]) for m in MODE_ORDER},
            "strips": {
                "reel1_norm": list(self.reel1_norm),
                "reel2_norm": list(self.reel2_norm),
                "reel3_norm": list(self.reel3_norm),
                "reel3_ante": list(self.reel3_ante),
            },
            "coin_values": list(self.coin_values),
            "jackpot_values": {k: int(v) for k, v in self.jackpot_values.items()},
            "weights": {
                "base": list(self.base_coin_weights),
                "vault": list(self.vault_coin_weights),
                "super": list(self.super_coin_weights),
            },
            "probabilities": {
                "p_blitz_norm": list(self.p_blitz_norm),
                "p_blitz_ante": list(self.p_blitz_ante),
                "p_coin_vault": list(self.p_coin_vault),
                "p_col_vault": list(self.p_col_vault),
                "p_coin_super": list(self.p_coin_super),
                "p_col_super": list(self.p_col_super),
            },
            "buy_entry_rows": [list(r) for r in self.buy_entry_rows],
            "super_k_weights": [list(kv) for kv in self.super_k_weights],
        }

    def rules_hash(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> GameRules:
        s = d["strips"]
        w = d["weights"]
        p = d["probabilities"]
        return cls(
            game_id=str(d["game_id"]),
            version=str(d["version"]),
            max_win_cap=int(d["max_win_cap"]),
            reel1_norm=tuple(int(x) for x in s["reel1_norm"]),
            reel2_norm=tuple(int(x) for x in s["reel2_norm"]),
            reel3_norm=tuple(int(x) for x in s["reel3_norm"]),
            reel3_ante=tuple(int(x) for x in s["reel3_ante"]),
            coin_values=tuple(int(x) for x in d["coin_values"]),
            jackpot_values={str(k): int(v) for k, v in d["jackpot_values"].items()},
            base_coin_weights=tuple(int(x) for x in w["base"]),
            vault_coin_weights=tuple(int(x) for x in w["vault"]),
            super_coin_weights=tuple(int(x) for x in w["super"]),
            p_blitz_norm=(int(p["p_blitz_norm"][0]), int(p["p_blitz_norm"][1])),
            p_blitz_ante=(int(p["p_blitz_ante"][0]), int(p["p_blitz_ante"][1])),
            p_coin_vault=(int(p["p_coin_vault"][0]), int(p["p_coin_vault"][1])),
            p_col_vault=(int(p["p_col_vault"][0]), int(p["p_col_vault"][1])),
            p_coin_super=(int(p["p_coin_super"][0]), int(p["p_coin_super"][1])),
            p_col_super=(int(p["p_col_super"][0]), int(p["p_col_super"][1])),
            buy_entry_rows=tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in d["buy_entry_rows"]),
            super_k_weights=tuple((int(kv[0]), int(kv[1])) for kv in d["super_k_weights"]),
        )


def _make_strip(length: int, symbol: int, positions: Tuple[int, ...]) -> Tuple[int, ...]:
    arr = [SYMBOL_EMPTY] * length
    for pos in positions:
        arr[pos] = symbol
    return tuple(arr)


def default_rules() -> GameRules:
    """黄金金库 3×3 默认底层规则（64 格非对称轮带，4 模式自然理论 RTP 为 94.97%~96.49%）。"""
    # R1 高频落币（11 币 -> 33/64 窗口出币），R2 含一组三连聚堆与 4 枚分散收集（18/64 窗口出收集），
    # R3 常规 1 币（3/64）控门，加强注 2 币（6/64）自然触发翻倍。
    return GameRules(
        game_id="gold_vault_3x3",
        version="2.1.0",
        max_win_cap=5000,
        reel1_norm=_make_strip(64, SYMBOL_COIN, (0, 6, 12, 18, 24, 30, 36, 42, 48, 54, 59)),
        reel2_norm=_make_strip(64, SYMBOL_COLLECT, (0, 1, 2, 14, 27, 40, 53)),
        reel3_norm=_make_strip(64, SYMBOL_COIN, (10,)),
        reel3_ante=_make_strip(64, SYMBOL_COIN, (10, 42)),
        coin_values=(1, 2, 3, 5, 7, 10, 15, 25, 50, 150, 1000),
        jackpot_values={"MINI": 25, "MINOR": 50, "MAJOR": 150, "GRAND": 1000},
        base_coin_weights=(5480, 2600, 1000, 460, 225, 125, 60, 30, 14, 5, 1),
        vault_coin_weights=(3283, 2350, 1550, 1050, 665, 435, 268, 185, 108, 67, 39),
        super_coin_weights=(0, 3810, 2430, 1545, 915, 580, 330, 192, 115, 56, 27),
        p_blitz_norm=(2550, 1_000_000),
        p_blitz_ante=(2900, 1_000_000),
        p_coin_vault=(81, 1000),
        p_col_vault=(23, 1000),
        p_coin_super=(72, 1000),
        p_col_super=(21, 1000),
        buy_entry_rows=(
            (1, 1, 1, 14),
            (1, 2, 1, 2),
            (1, 3, 1, 1),
        ),
        super_k_weights=((2, 85), (3, 15)),
    )


def apply_rule_overrides(
    rules: GameRules,
    *,
    mini: int | None = None,
    minor: int | None = None,
    major: int | None = None,
    grand: int | None = None,
    max_win_cap: int | None = None,
) -> GameRules:
    """按客户倍率需求生成新版规则（底层规则变更后需重采结果池）。"""
    jp = dict(rules.jackpot_values)
    vals = list(rules.coin_values)
    mapping = [("MINI", mini), ("MINOR", minor), ("MAJOR", major), ("GRAND", grand)]
    for idx_offset, (name, new_v) in enumerate(mapping):
        if new_v is not None:
            jp[name] = int(new_v)
            vals[7 + idx_offset] = int(new_v)
    return replace(
        rules,
        coin_values=tuple(vals),
        jackpot_values=jp,
        max_win_cap=int(max_win_cap) if max_win_cap is not None else rules.max_win_cap,
    )
