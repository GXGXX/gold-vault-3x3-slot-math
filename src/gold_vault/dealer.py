from __future__ import annotations

"""服务端极简双接口发牌器（Deal & Replay）与干净整数权重配平器。

设计原则：
- 权重一律为正整数（一般押注/加强注总和 = 100,000；购买/超级购买总和 = 10,000），策划可直接读、直接改。
- 服务端只需接入两个方法：deal(mode, target, rng, policy=...) 与 replay(mode, seed, trace=False)。
- 默认拒绝：policy 必填；启动时核对结果池 SHA-256；受监管辖区只放行已登记且指纹一致的档位。
"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from scipy.optimize import brentq, minimize

from .logic import RoundOutcome, replay as logic_replay
from .pool_tlv import PoolRecord, read_gvpool
from .rng import RNGProtocol
from .rules import BetMode, GameRules, JurisdictionPolicy, MODE_ID, MODE_ORDER

BASE_WEIGHT_TOTAL = 100_000
BUY_WEIGHT_TOTAL = 10_000

# 双锚点插值只用这三档，自定义档位不会混入插值梯
INTERP_LADDER_IDS: Tuple[str, ...] = ("rtp_940", "rtp_960_high_vol", "rtp_970")


def expected_weight_total(mode: BetMode) -> int:
    return BASE_WEIGHT_TOTAL if mode in (BetMode.NORMAL, BetMode.ANTE) else BUY_WEIGHT_TOTAL


def profile_fingerprint(profile: "AnchorProfile") -> str:
    """只对决定开奖分布的字段（各模式整数权重）取 SHA-256，与换行符、展示字段无关。"""
    payload = {m: [int(w) for w in d["weights"]] for m, d in profile.modes.items()}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AnchorProfile:
    profile_id: str
    name: str
    target_rtp: float
    style: str
    notes: str
    modes: Dict[str, Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "name": self.name,
            "target_rtp": round(self.target_rtp, 6),
            "style": self.style,
            "notes": self.notes,
            "modes": self.modes,
        }

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> AnchorProfile:
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            profile_id=str(d["profile_id"]),
            name=str(d["name"]),
            target_rtp=float(d["target_rtp"]),
            style=str(d.get("style", "")),
            notes=str(d.get("notes", "")),
            modes=dict(d["modes"]),
        )


def compute_mode_metrics_from_probs(probs: Sequence[float], mode_bins: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    p = np.array(probs, dtype=np.float64)
    mu = np.array([b["mean_ratio"] for b in mode_bins], dtype=np.float64)
    ex2_in = np.array([b.get("mean_ratio2", b["var_ratio"] + b["mean_ratio"] ** 2) for b in mode_bins], dtype=np.float64)
    ex3_in = np.array([b.get("mean_ratio3", b["mean_ratio"] ** 3) for b in mode_bins], dtype=np.float64)
    is_hit = np.array([1.0 if b["mean_ratio"] > 0 else 0.0 for b in mode_bins], dtype=np.float64)
    is_vault = np.array([b["is_vault_rate"] for b in mode_bins], dtype=np.float64)
    steps = np.array([b["avg_steps"] for b in mode_bins], dtype=np.float64)

    rtp = float(np.dot(p, mu))
    ex2 = float(np.dot(p, ex2_in))
    ex3 = float(np.dot(p, ex3_in))
    var = max(ex2 - rtp * rtp, 0.0)
    sd = float(np.sqrt(var))
    # 真三阶中心矩偏态：mu3 = E[X^3] - 3*mu*E[X^2] + 2*mu^3
    mu3 = ex3 - 3.0 * rtp * ex2 + 2.0 * (rtp ** 3)
    skew = float(mu3 / (sd ** 3)) if sd > 1e-9 else 0.0
    hit_rate = float(np.dot(p, is_hit))
    vault_rate = float(np.dot(p, is_vault))
    base_rtp = float(np.sum(p * mu * (1.0 - is_vault)))
    vault_rtp = float(np.sum(p * mu * is_vault))
    avg_steps = float(np.dot(p * is_vault, steps) / vault_rate) if vault_rate > 0 else 0.0
    tease_rate = float(sum(p[i] for i, b in enumerate(mode_bins) if b["concept"] == "预告"))
    return {
        "expected_rtp": rtp,
        "base_rtp": base_rtp,
        "vault_rtp": vault_rtp,
        "sd": sd,
        "skew": skew,
        "hit_rate": hit_rate,
        "vault_rate": vault_rate,
        "tease_rate": tease_rate,
        "avg_steps": avg_steps,
    }


def _weights_to_mode_dict(weights: Sequence[int], mode_bins: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    w_ints = [int(x) for x in weights]
    tot = sum(w_ints)
    if tot <= 0 or any(x < 0 for x in w_ints):
        raise ValueError(f"权重必须为非负整数且总和 > 0，当前总和={tot}")
    probs = [x / tot for x in w_ints]
    metrics = compute_mode_metrics_from_probs(probs, mode_bins)
    return {"weights": w_ints, "total_weight": tot, "probs": probs, **metrics}


def _probs_to_clean_ints(probs: Sequence[float], total: int) -> List[int]:
    raw = [max(0.0, float(x)) for x in probs]
    s = sum(raw)
    if s <= 0:
        raise ValueError("权重总和必须大于 0")
    scaled = [x * total / s for x in raw]
    floors = [int(x) for x in scaled]
    rem = total - sum(floors)
    order = sorted(range(len(raw)), key=lambda i: scaled[i] - floors[i], reverse=True)
    for i in order[:rem]:
        floors[i] += 1
    return floors


def _balance_pair_int(
    weights: List[int],
    mu: Sequence[float],
    target_rtp: float,
    low_idx: int,
    high_idx: int,
    min_low: int = 50,
    min_high: int = 50,
) -> List[int]:
    """在相邻两箱 (low_idx, high_idx) 间等额搬运整数权重 Δ，精准对齐目标 RTP（不改总权重与命中率）。"""
    w = list(weights)
    tot = sum(w)
    cur_sum = sum(w[i] * mu[i] for i in range(len(w)))
    target_sum = target_rtp * tot
    diff_mu = mu[high_idx] - mu[low_idx]
    if abs(diff_mu) < 1e-9:
        return w
    delta = int(round((target_sum - cur_sum) / diff_mu))
    # 限幅避免把任一箱扣空
    max_pos = w[low_idx] - min_low
    max_neg = -(w[high_idx] - min_high)
    delta = max(max_neg, min(max_pos, delta))
    w[low_idx] -= delta
    w[high_idx] += delta
    return w


def _balance_human_template(
    template: Sequence[int],
    mode_bins: Sequence[Dict[str, Any]],
    target_rtp: float,
    pairs: Sequence[Tuple[int, int, int, int]],
) -> Dict[str, Any]:
    """按优先级在指定中段箱对间搬运整数权重对齐目标 RTP，保持干净整权重与平滑长尾。"""
    w = [int(x) for x in template]
    mu = [float(b["mean_ratio"]) for b in mode_bins]
    tot = sum(w)
    for lo_i, hi_i, min_lo, min_hi in pairs:
        w = _balance_pair_int(w, mu, target_rtp, lo_i, hi_i, min_low=min_lo, min_high=min_hi)
        cur_rtp = sum(w[i] * mu[i] for i in range(len(w))) / tot
        if abs(cur_rtp - target_rtp) <= 0.00025:
            break
    return _weights_to_mode_dict(w, mode_bins)


def _tilt_from_natural(mode_bins: Sequence[Dict[str, Any]], target_rtp: float, total: int) -> Dict[str, Any]:
    """以自然概率为基准做最小幅度倾斜：p_i ∝ 自然概率_i × exp(λ × min(均倍_i, 8))，解出 λ 使 RTP 命中目标。

    所有箱按同一条单调规则移动，因此目标 RTP 越高，低倍箱占比越低、高倍箱占比越高，各档之间不会互相倒挂。
    均倍在 8 处截断，避免倾斜几乎全部落在最大奖箱。

    取整从均倍最高的箱开始逐箱进行，每定下一箱就对剩余箱重解 λ。大奖箱权重小、取整误差大，
    这样误差会摊到所有剩余箱，而不是全压在某一个小奖箱上。
    """
    nat = np.array([b["natural_prob"] for b in mode_bins], dtype=np.float64)
    mu = np.array([b["mean_ratio"] for b in mode_bins], dtype=np.float64)
    x = np.minimum(mu, 8.0)
    out = np.zeros(len(mu), dtype=np.int64)
    rest = list(np.argsort(-mu, kind="stable"))  # 均倍从高到低
    left_w, left_sum = float(total), target_rtp * total

    while rest and mu[rest[0]] > 0 and len(rest) > 1:
        idx = np.array(rest)

        def split(lam: float) -> np.ndarray:
            q = nat[idx] * np.exp(lam * (x[idx] - x[idx].max()))
            return left_w * q / q.sum()

        lam = brentq(lambda v: float(np.dot(split(v), mu[idx])) - left_sum, -20.0, 20.0, xtol=1e-12)
        head = rest.pop(0)
        out[head] = int(round(float(split(lam)[0])))
        left_w -= out[head]
        left_sum -= out[head] * mu[head]

    # 剩下的箱（派彩均为 0，或只剩最低一箱）按自然比例分配
    for i, w in zip(rest, _probs_to_clean_ints(nat[rest], int(left_w))):
        out[i] = w
    return _weights_to_mode_dict([int(w) for w in out], mode_bins)


def solve_mode_anchor_weights(
    mode_bins: Sequence[Dict[str, Any]],
    target_rtp: float,
    *,
    base_probs: Optional[Sequence[float]] = None,
    target_hit_rate: Optional[float] = None,
    target_vault_rate: Optional[float] = None,
    total_weight: int = BASE_WEIGHT_TOTAL,
) -> Dict[str, Any]:
    """供客户定制 rebalance CLI 调用：返回干净整数权重（总权重默认 100,000 / 10,000）。"""
    n = len(mode_bins)
    mu = np.array([b["mean_ratio"] for b in mode_bins], dtype=np.float64)
    is_hit = np.array([1.0 if b["mean_ratio"] > 0 else 0.0 for b in mode_bins], dtype=np.float64)
    is_vault = np.array([b["is_vault_rate"] for b in mode_bins], dtype=np.float64)

    if base_probs is not None:
        p0 = np.array(base_probs, dtype=np.float64)
    else:
        p0 = np.array([b["natural_prob"] for b in mode_bins], dtype=np.float64)
    p0 = np.maximum(p0, 1e-4)
    p0 /= float(p0.sum())

    # 软边界保持与原模板接近，避免长尾坍塌
    bounds = [(max(1e-4, 0.35 * p0[i]), min(0.85, max(0.02, 2.5 * p0[i]))) for i in range(n)]

    def obj(p: np.ndarray) -> float:
        d = p - p0
        return float(np.sum((d * d) / (p0 + 1e-4)))

    def grad(p: np.ndarray) -> np.ndarray:
        return 2.0 * (p - p0) / (p0 + 1e-4)

    cons: List[Dict[str, Any]] = [
        {"type": "eq", "fun": lambda p: float(np.sum(p) - 1.0), "jac": lambda p: np.ones(n)},
        {"type": "eq", "fun": lambda p: float(np.dot(p, mu) - target_rtp), "jac": lambda p: mu},
    ]
    if target_hit_rate is not None:
        cons.append({"type": "eq", "fun": lambda p: float(np.dot(p, is_hit) - target_hit_rate), "jac": lambda p: is_hit})
    if target_vault_rate is not None:
        cons.append({"type": "eq", "fun": lambda p: float(np.dot(p, is_vault) - target_vault_rate), "jac": lambda p: is_vault})

    res = minimize(obj, x0=p0.copy(), jac=grad, method="SLSQP", bounds=bounds, constraints=cons, options={"ftol": 1e-12, "maxiter": 500})
    if not res.success:
        relaxed = [(max(1e-4, 0.2 * p0[i]), min(0.90, max(0.05, 4.0 * p0[i]))) for i in range(n)]
        res = minimize(obj, x0=p0.copy(), jac=grad, method="SLSQP", bounds=relaxed, constraints=cons, options={"ftol": 1e-12, "maxiter": 800})
        if not res.success:
            raise RuntimeError(f"定制权重求解失败: {res.message}")

    w_ints = _probs_to_clean_ints(res.x, total_weight)
    if n >= 6:
        lo_i, hi_i = (3, 5) if n == 11 else ((3, 4) if n == 10 else (1, 2))
        w_ints = _balance_pair_int(w_ints, list(mu), target_rtp, lo_i, hi_i, min_low=50, min_high=50)
    return _weights_to_mode_dict(w_ints, mode_bins)


def build_standard_profiles(manifest: Dict[str, Any]) -> List[AnchorProfile]:
    """构建 4 套干净整数权重锚点（11 箱真画面切箱，严格 100,000 / 10,000 整数权重）。

    - 加强注与两种购买模式：由 _tilt_from_natural 从自然概率倾斜得到，各档之间单调；两档 96% 的购买权重相同。
    - 一般押注：手工模板。rtp_960_high_vol 紧贴自然分布；rtp_960_high_hit 把空局换成小奖（命中 22.00%），
      并把 500B 以上的权重移到 180~500B，SD 从 24.6 降至 12.7，Vault 均倍仍接近 75× 购买期望。
    - rtp_960_high_hit 的加强注沿用同一思路，单独给模板。
    """
    specs = [
        (
            "rtp_940",
            "94.00% 标准档",
            0.940,
            "均衡高波动",
            "常规渠道档位；以自然分布为基准微调，与其余档位共用同一结果池。",
            {
                #         N01    N02    N03    N04   N05   N06  N07  N08 N09 N10 N11
                "NORMAL":    [34000, 39400, 12200, 10250,  960, 2400,  560, 160, 25,  28, 17],
            },
        ),
        (
            "rtp_960_high_vol",
            "96.00% 高波动版",
            0.960,
            "高波动（14.5%命中）",
            "主推高波动体验；一般押注紧贴自然分布，Vault 均倍 ~74B，接近 75× 购买期望。",
            {
                "NORMAL":    [34000, 39350, 12200, 10250,  970, 2420,  570, 165, 25,  31, 19],
            },
        ),
        (
            "rtp_960_high_hit",
            "96.00% 高命中顺滑版",
            0.960,
            "顺滑高频（22%命中）",
            "同为 96.00% RTP；一般押注命中升至 22%、SD 降 48%，加强注命中升至 21.5%、SD 降 43%；Vault 均倍 ~71B，接近 75× 购买期望。",
            {
                "NORMAL":    [29500, 36500, 12000, 20000,  550,  650,  443, 220, 35, 100,  2],
                "ANTE":      [29800, 38000, 10700, 18694,  628,  700,  818, 406, 65, 185,  4],
            },
        ),
        (
            "rtp_970",
            "97.00% 高回馈档",
            0.970,
            "VIP/活动高回馈",
            "高返还档位，无需重建结果池，仅切换整数权重即可上线。",
            {
                "NORMAL":    [33200, 38600, 11800, 12000, 1050, 2520,  585, 170, 25,  31, 19],
            },
        ),
    ]

    pairs = ((3, 5, 4000, 400), (3, 4, 4000, 350))

    profiles: List[AnchorProfile] = []
    for pid, name, target_rtp, style, notes, tmpls in specs:
        modes_dict: Dict[str, Dict[str, Any]] = {}
        for mode in MODE_ORDER:
            expected_tot = expected_weight_total(mode)
            mb = manifest["modes"][mode.value]["bins"]
            raw_t = tmpls.get(mode.value)
            if raw_t is None:
                md = _tilt_from_natural(mb, target_rtp, expected_tot)
            else:
                assert sum(raw_t) == expected_tot, f"{pid}/{mode.value} 初始模板权重和={sum(raw_t)} != {expected_tot}"
                md = _balance_human_template(raw_t, mb, target_rtp, pairs)
            assert md["total_weight"] == expected_tot, f"{pid}/{mode.value} 配平后总权重={md['total_weight']} != {expected_tot}"
            assert abs(md["expected_rtp"] - target_rtp) <= 0.00015, f"{pid}/{mode.value} RTP偏差超限: {md['expected_rtp']}"
            modes_dict[mode.value] = md
        profiles.append(
            AnchorProfile(
                profile_id=pid,
                name=name,
                target_rtp=target_rtp,
                style=style,
                notes=notes,
                modes=modes_dict,
            )
        )
    return profiles


@dataclass(frozen=True)
class DealTicket:
    seed: int
    mode: BetMode
    bin_idx: int
    anchor_used: str
    payout_num: int
    payout_den: int


class ResultSetDealer:
    """服务端唯一接入点：deal() 发牌 + replay() 重播。"""

    def __init__(self, gvpool_path: Path, manifest_path: Path, weights_dir: Path) -> None:
        self.manifest: Dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.rules: GameRules = GameRules.from_dict(self.manifest["rules"])
        actual_sha = hashlib.sha256(gvpool_path.read_bytes()).hexdigest()
        if actual_sha != self.manifest["pool_sha256"]:
            raise ValueError("结果池 SHA-256 与 pool_manifest.json 不一致，拒绝启动")
        h8, records = read_gvpool(gvpool_path)
        if self.rules.rules_hash() != self.manifest["rules_hash"] or not self.manifest["rules_hash"].startswith(h8):
            raise ValueError("结果池与规则哈希不匹配，拒绝启动")

        self.bins: Dict[Tuple[int, int], List[PoolRecord]] = {}
        for rec in records:
            self.bins.setdefault((rec.mode_id, rec.bin_idx), []).append(rec)

        self.profiles: Dict[str, AnchorProfile] = {}
        self._cum_tables: Dict[Tuple[str, str], Tuple[List[int], int]] = {}
        for jp in sorted(weights_dir.glob("*.json")):
            prof = AnchorProfile.load_json(jp)
            self.profiles[prof.profile_id] = prof
            for m_val, m_data in prof.modes.items():
                if "weights" in m_data:
                    w_ints = [int(x) for x in m_data["weights"]]
                else:
                    w_ints = _probs_to_clean_ints(m_data["probs"], BASE_WEIGHT_TOTAL)
                cum: List[int] = []
                acc = 0
                for w in w_ints:
                    acc += w
                    cum.append(acc)
                self._cum_tables[(prof.profile_id, m_val)] = (cum, acc)

        released = self.manifest.get("released_profiles", {})
        self.released_ids = {
            pid for pid, prof in self.profiles.items() if released.get(pid) == profile_fingerprint(prof)
        }
        self.interp_ladder: List[AnchorProfile] = sorted(
            [self.profiles[pid] for pid in INTERP_LADDER_IDS if pid in self.profiles],
            key=lambda p: p.target_rtp,
        )

    def _select_anchor(self, target_rtp: float, rng: RNGProtocol) -> AnchorProfile:
        ladder = self.interp_ladder
        if target_rtp <= ladder[0].target_rtp + 1e-9:
            return ladder[0]
        if target_rtp >= ladder[-1].target_rtp - 1e-9:
            return ladder[-1]
        for i in range(len(ladder) - 1):
            a, b = ladder[i], ladder[i + 1]
            if a.target_rtp <= target_rtp <= b.target_rtp:
                span = b.target_rtp - a.target_rtp
                p_a = (b.target_rtp - target_rtp) / span if span > 0 else 1.0
                return a if rng.bernoulli(int(round(p_a * 1_000_000)), 1_000_000) else b
        return ladder[-1]

    def deal(
        self,
        mode: BetMode,
        target: Union[str, float],
        rng: RNGProtocol,
        *,
        policy: JurisdictionPolicy,
    ) -> DealTicket:
        if not policy.allow_bonus_buy and mode in (BetMode.BUY_VAULT, BetMode.SUPER_BUY):
            raise PermissionError(f"{policy.label} 禁止购买模式: {mode.value}")
        if not policy.allow_ante and mode == BetMode.ANTE:
            raise PermissionError(f"{policy.label} 禁止加强注模式: {mode.value}")
        if not policy.allow_runtime_interpolation and not isinstance(target, str):
            raise PermissionError(f"{policy.label} 禁止运行时插值，只能传已登记的静态档位名")
        if policy.released_only and target not in self.released_ids:
            raise PermissionError(f"{policy.label} 只放行已登记且指纹一致的档位，当前为: {target}")
        prof = self.profiles[target] if isinstance(target, str) else self._select_anchor(float(target), rng)
        cum, tot = self._cum_tables[(prof.profile_id, mode.value)]
        bin_idx = rng.weighted_index(cum, tot)
        bucket = self.bins[(MODE_ID[mode], bin_idx)]
        rec = bucket[rng.rand_below(len(bucket))]
        return DealTicket(
            seed=rec.seed,
            mode=mode,
            bin_idx=rec.bin_idx,
            anchor_used=prof.profile_id,
            payout_num=rec.payout_num,
            payout_den=rec.payout_den,
        )

    def replay(self, mode: BetMode, seed: int, *, trace: bool = False) -> RoundOutcome:
        return logic_replay(self.rules, mode, seed, trace=trace)
