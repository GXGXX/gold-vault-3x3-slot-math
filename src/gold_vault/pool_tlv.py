from __future__ import annotations

"""紧凑二进制 TLV 结果池（GVP1 格式）、偏置分层采池与强制逐笔重播验池。

每条记录布局（固定 56 字节，零浮点存储）：
  [分子 payout_num: u32 (4B)] [分母 payout_den: u32 (4B)]   <-- 固定前 8 字节精确有理数赔率
  [段数 tag_count: u8 (1B)] [型别表 u8 × 6] [长度表 u32 × 6]
  [payload: seed u64, mode_id u8, bin_idx u8, cond_mask u32, vault_steps u16, final_k u8]
"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .analytic import compute_natural_par
from .conditions import BIN_CATALOG, classify_bin
from .logic import exact_payout_rational, replay
from .rng import MASK64
from .rules import (
    BetMode,
    GameRules,
    ID_TO_MODE,
    MODE_ID,
    MODE_ORDER,
    SYMBOL_COIN,
    SYMBOL_COLLECT,
)

try:
    from numba import njit  # type: ignore[import-untyped]

    HAS_NUMBA = True
except Exception:
    HAS_NUMBA = False
    njit = None  # type: ignore[assignment]

MAGIC = b"GVP1"
FORMAT_VERSION = 1
HEADER_FMT = "<4sH8sI"
HEADER_SIZE = struct.calcsize(HEADER_FMT)

TAG_TYPES = bytes((1, 2, 3, 4, 5, 6))
TAG_LENGTHS = (8, 1, 1, 4, 2, 1)
RECORD_PREFIX_FMT = "<II B 6s 6I"
RECORD_PAYLOAD_FMT = "<QBB IHB"
RECORD_FMT = "<II B 6s 6I Q B B I H B"
RECORD_SIZE = struct.calcsize(RECORD_FMT)


@dataclass(frozen=True)
class PoolRecord:
    payout_num: int
    payout_den: int
    seed: int
    mode_id: int
    bin_idx: int
    cond_mask: int
    vault_steps: int
    final_k: int

    def pack(self) -> bytes:
        return struct.pack(
            RECORD_FMT,
            self.payout_num,
            self.payout_den,
            6,
            TAG_TYPES,
            *TAG_LENGTHS,
            self.seed & MASK64,
            self.mode_id,
            self.bin_idx,
            self.cond_mask,
            min(self.vault_steps, 65535),
            min(self.final_k, 255),
        )

    @classmethod
    def unpack(cls, buf: bytes) -> PoolRecord:
        vals = struct.unpack(RECORD_FMT, buf)
        # vals: p_num, p_den, tcnt, ttypes, l1..l6, seed, mode_id, bin_idx, cond_mask, vsteps, fk
        return cls(
            payout_num=vals[0],
            payout_den=vals[1],
            seed=vals[10],
            mode_id=vals[11],
            bin_idx=vals[12],
            cond_mask=vals[13],
            vault_steps=vals[14],
            final_k=vals[15],
        )


def write_gvpool(path: Path, rules_hash_hex: str, records: List[PoolRecord]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    h8 = bytes.fromhex(rules_hash_hex[:16])
    with path.open("wb") as f:
        f.write(struct.pack(HEADER_FMT, MAGIC, FORMAT_VERSION, h8, len(records)))
        for rec in records:
            f.write(rec.pack())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_gvpool(path: Path) -> Tuple[str, List[PoolRecord]]:
    raw = path.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise ValueError("TLV 结果池文件头损坏")
    magic, ver, h8, count = struct.unpack_from(HEADER_FMT, raw, 0)
    if magic != MAGIC or ver != FORMAT_VERSION:
        raise ValueError(f"不支持的池格式: magic={magic!r}, version={ver}")
    expected_len = HEADER_SIZE + count * RECORD_SIZE
    if len(raw) != expected_len:
        raise ValueError(f"池长度不匹配: expected={expected_len}, actual={len(raw)}")
    records: List[PoolRecord] = []
    offset = HEADER_SIZE
    for _ in range(count):
        records.append(PoolRecord.unpack(raw[offset : offset + RECORD_SIZE]))
        offset += RECORD_SIZE
    return h8.hex(), records


# ---------------------------------------------------------------------------
# Numba 高速偏置采池内核（与 logic.py RNG 调用顺序逐位一致）
# ---------------------------------------------------------------------------
def _strip_window_counts(strip: Tuple[int, ...], sym: int) -> np.ndarray:
    n = len(strip)
    out = np.empty(n, dtype=np.int64)
    for s in range(n):
        out[s] = (
            (1 if strip[s] == sym else 0)
            + (1 if strip[(s + 1) % n] == sym else 0)
            + (1 if strip[(s + 2) % n] == sym else 0)
        )
    return out


if HAS_NUMBA:

    @njit(cache=True)
    def _nb_rotl64(x: np.uint64, k: np.uint64) -> np.uint64:
        return (x << k) | (x >> (np.uint64(64) - k))

    @njit(cache=True)
    def _nb_sm64(state: np.uint64):
        state = state + np.uint64(0x9E3779B97F4A7C15)
        z = state
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        out = z ^ (z >> np.uint64(31))
        return state, out

    @njit(cache=True)
    def _nb_next_u64(state):
        s0, s1, s2, s3 = state[0], state[1], state[2], state[3]
        result = _nb_rotl64(s1 * np.uint64(5), np.uint64(7)) * np.uint64(9)
        t = s1 << np.uint64(17)
        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = _nb_rotl64(s3, np.uint64(45))
        state[0], state[1], state[2], state[3] = s0, s1, s2, s3
        return result

    @njit(cache=True)
    def _nb_rand_below(state, n: np.uint64) -> np.uint64:
        if n <= np.uint64(1):
            return np.uint64(0)
        rem = (np.uint64(0) - n) % n
        limit = np.uint64(0) - rem
        while True:
            x = _nb_next_u64(state)
            if rem == np.uint64(0) or x < limit:
                return x % n

    @njit(cache=True)
    def _nb_weighted_idx(state, cum_w: np.ndarray, total_w: np.int64) -> np.int64:
        r = np.int64(_nb_rand_below(state, np.uint64(total_w)))
        lo = 0
        hi = cum_w.shape[0]
        while lo < hi:
            mid = (lo + hi) >> 1
            if cum_w[mid] <= r:
                lo = mid + 1
            else:
                hi = mid
        return lo

    @njit(cache=True)
    def _nb_vault(state, init_k: np.int64, init_win: np.int64, cap: np.int64, vals, cum_w, tot_w, pc_n, pc_d, pk_n, pk_d):
        k = init_k
        total_win = init_win if init_win < cap else cap
        r = 3
        steps = 0
        if total_win >= cap:
            return total_win, steps, k
        while r > 0 and total_win < cap:
            steps += 1
            coin_sum = 0
            for _ in range(6):
                if _nb_rand_below(state, pc_d) < pc_n:
                    coin_sum += vals[_nb_weighted_idx(state, cum_w, tot_w)]
            mp = 0
            for _ in range(3 - k):
                if _nb_rand_below(state, pk_d) < pk_n:
                    mp += 1
            if coin_sum == 0 and mp == 0:
                r -= 1
            else:
                k += mp
                nw = total_win + k * coin_sum
                total_win = cap if nw >= cap else nw
                r = 3
        return total_win, steps, k

    @njit(cache=True)
    def _nb_classify(mode_id: np.int64, win_b: np.int64, is_v: np.int64, init_k: np.int64, final_k: np.int64, v_steps: np.int64, has_c: np.int64, has_k: np.int64) -> np.int64:
        if mode_id == 0 or mode_id == 1:
            if is_v == 0:
                if win_b == 0:
                    if has_c == 1 and has_k == 0:
                        return 1
                    if has_k == 1 and has_c == 0:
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
                if v_steps >= 10 or final_k > init_k:
                    return 7
                return 8
            if win_b < 500:
                return 9
            return 10
        if mode_id == 2:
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

    @njit(cache=True)
    def _nb_collect_mode(
        mode_id: np.int64,
        quotas: np.ndarray,
        base_seed: np.uint64,
        max_attempts: np.int64,
        nat_limit: np.int64,
        cap: np.int64,
        c1: np.ndarray, c2: np.ndarray, c3: np.ndarray,
        coin_vals: np.ndarray,
        b_cum: np.ndarray, b_tot: np.int64,
        v_cum: np.ndarray, v_tot: np.int64,
        s_cum: np.ndarray, s_tot: np.int64,
        pb_n: np.uint64, pb_d: np.uint64,
        pv_cn: np.uint64, pv_cd: np.uint64,
        pv_kn: np.uint64, pv_kd: np.uint64,
        ps_cn: np.uint64, ps_cd: np.uint64,
        ps_kn: np.uint64, ps_kd: np.uint64,
        buy_n1: np.ndarray, buy_n2: np.ndarray, buy_n3: np.ndarray,
        buy_cum: np.ndarray, buy_tot: np.int64,
        sup_k: np.ndarray, sup_k_cum: np.ndarray, sup_k_tot: np.int64,
    ):
        n_bins = quotas.shape[0]
        total_need = int(quotas.sum())
        out_seeds = np.empty(total_need, dtype=np.uint64)
        out_bins = np.empty(total_need, dtype=np.int64)
        counts = np.zeros(n_bins, dtype=np.int64)
        filled = 0

        # 自然扫描计数（用于记录自然分布基准参考）
        nat_counts = np.zeros(n_bins, dtype=np.int64)
        nat_total = 0

        l1 = np.uint64(c1.shape[0])
        l2 = np.uint64(c2.shape[0])
        l3 = np.uint64(c3.shape[0])
        stride = np.uint64(2654435761)
        state = np.empty(4, dtype=np.uint64)

        for i in range(max_attempts):
            seed = base_seed + np.uint64(i) * stride
            sm = seed
            sm, state[0] = _nb_sm64(sm)
            sm, state[1] = _nb_sm64(sm)
            sm, state[2] = _nb_sm64(sm)
            sm, state[3] = _nb_sm64(sm)

            is_v = 0
            win_b = 0
            init_k = 0
            final_k = 0
            v_steps = 0
            has_c = 0
            has_k = 0

            if mode_id == 0 or mode_id == 1:
                n1 = c1[_nb_rand_below(state, l1)]
                n2 = c2[_nb_rand_below(state, l2)]
                n3 = c3[_nb_rand_below(state, l3)]
                has_c = 1 if (n1 + n3) > 0 else 0
                has_k = 1 if n2 > 0 else 0
                init_k = n2
                final_k = n2
                coin_sum = 0
                for _ in range(n1 + n3):
                    coin_sum += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]

                if n1 >= 1 and n2 >= 1 and n3 >= 1:
                    is_v = 1
                    win_b, v_steps, final_k = _nb_vault(state, n2, n2 * coin_sum, cap, coin_vals, v_cum, v_tot, pv_cn, pv_cd, pv_kn, pv_kd)
                elif (n1 + n2 + n3) >= 1 and pb_n > np.uint64(0) and _nb_rand_below(state, pb_d) < pb_n:
                    is_v = 1
                    if n1 == 0:
                        coin_sum += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                    if n3 == 0:
                        coin_sum += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                    k_start = n2 if n2 >= 1 else 1
                    init_k = k_start
                    win_b, v_steps, final_k = _nb_vault(state, k_start, k_start * coin_sum, cap, coin_vals, v_cum, v_tot, pv_cn, pv_cd, pv_kn, pv_kd)
                elif n2 >= 1 and coin_sum > 0:
                    rw = n2 * coin_sum
                    win_b = cap if rw >= cap else rw
            elif mode_id == 2:
                idx = _nb_weighted_idx(state, buy_cum, buy_tot)
                n1 = buy_n1[idx]
                n2 = buy_n2[idx]
                n3 = buy_n3[idx]
                init_k = n2
                has_c = 1
                has_k = 1
                coin_sum = 0
                for _ in range(n1 + n3):
                    coin_sum += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                is_v = 1
                win_b, v_steps, final_k = _nb_vault(state, n2, n2 * coin_sum, cap, coin_vals, v_cum, v_tot, pv_cn, pv_cd, pv_kn, pv_kd)
            else:
                ki = _nb_weighted_idx(state, sup_k_cum, sup_k_tot)
                n2 = sup_k[ki]
                init_k = n2
                has_c = 1
                has_k = 1
                coin_sum = 0
                for _ in range(4):
                    coin_sum += coin_vals[_nb_weighted_idx(state, s_cum, s_tot)]
                is_v = 1
                win_b, v_steps, final_k = _nb_vault(state, n2, n2 * coin_sum, cap, coin_vals, s_cum, s_tot, ps_cn, ps_cd, ps_kn, ps_kd)

            b = _nb_classify(mode_id, win_b, is_v, init_k, final_k, v_steps, has_c, has_k)
            if i < nat_limit:
                nat_counts[b] += 1
                nat_total += 1
            if counts[b] < quotas[b]:
                out_seeds[filled] = seed
                out_bins[filled] = b
                counts[b] += 1
                filled += 1
                if filled == total_need:
                    break

        return out_seeds[:filled], out_bins[:filled], counts, nat_counts, nat_total


# 自然参考概率的独立扫描局数（与采池分开，避免“箱满即停”让样本量过小）
NAT_SCAN_BASE = 100_000_000
NAT_SCAN_BUY = 20_000_000


def _collect_mode_python(mode: BetMode, rules: GameRules, quotas: List[int], base_seed: int, max_attempts: int = 500_000):
    counts = [0] * len(quotas)
    nat_counts = [0] * len(quotas)
    nat_total = 0
    out_seeds: List[int] = []
    out_bins: List[int] = []
    total_need = sum(quotas)
    for i in range(max_attempts):
        s = (base_seed + i * 2654435761) & MASK64
        res = replay(rules, mode, s, trace=False)
        b = res.bin_idx
        if i < 100_000:
            nat_counts[b] += 1
            nat_total += 1
        if counts[b] < quotas[b]:
            out_seeds.append(s)
            out_bins.append(b)
            counts[b] += 1
            if len(out_seeds) == total_need:
                break
    return out_seeds, out_bins, counts, nat_counts, nat_total


def collect_and_verify_pool(
    rules: GameRules,
    gvpool_path: Path,
    manifest_path: Path,
    *,
    base_seed: int = 2026122801,
) -> Dict[str, Any]:
    """偏置分层采集全部 4 模式结果池，每条入池前强制经过 logic.replay() 逐笔校验。"""
    coin_vals = np.array(rules.coin_values, dtype=np.int64)
    b_cum_t, b_tot = rules.base_cum_weights()
    v_cum_t, v_tot = rules.vault_cum_weights()
    s_cum_t, s_tot = rules.super_cum_weights()
    b_cum = np.array(b_cum_t, dtype=np.int64)
    v_cum = np.array(v_cum_t, dtype=np.int64)
    s_cum = np.array(s_cum_t, dtype=np.int64)

    buy_n1 = np.array([r[0] for r in rules.buy_entry_rows], dtype=np.int64)
    buy_n2 = np.array([r[1] for r in rules.buy_entry_rows], dtype=np.int64)
    buy_n3 = np.array([r[2] for r in rules.buy_entry_rows], dtype=np.int64)
    buy_cum = np.cumsum(np.array([r[3] for r in rules.buy_entry_rows], dtype=np.int64))
    buy_tot = int(buy_cum[-1])

    sup_k = np.array([kv[0] for kv in rules.super_k_weights], dtype=np.int64)
    sup_k_cum = np.cumsum(np.array([kv[1] for kv in rules.super_k_weights], dtype=np.int64))
    sup_k_tot = int(sup_k_cum[-1])

    all_records: List[PoolRecord] = []
    modes_manifest: Dict[str, Any] = {}
    verified_count = 0

    for m_idx, mode in enumerate(MODE_ORDER):
        specs = BIN_CATALOG[mode]
        quotas_list = [sp.quota for sp in specs]
        quotas = np.array(quotas_list, dtype=np.int64)
        m_seed = (base_seed + m_idx * 999_999_937) & MASK64

        if HAS_NUMBA:
            if mode in (BetMode.NORMAL, BetMode.ANTE):
                r1, r2, r3 = rules.get_strips(mode)
                c1 = _strip_window_counts(r1, SYMBOL_COIN)
                c2 = _strip_window_counts(r2, SYMBOL_COLLECT)
                c3 = _strip_window_counts(r3, SYMBOL_COIN)
                pb = rules.p_blitz_norm if mode == BetMode.NORMAL else rules.p_blitz_ante
                max_att = 35_000_000
            else:
                c1 = c2 = c3 = np.zeros(1, dtype=np.int64)
                pb = rules.p_blitz_norm
                max_att = 8_000_000

            nat_scan = NAT_SCAN_BASE if mode in (BetMode.NORMAL, BetMode.ANTE) else NAT_SCAN_BUY
            tail_args = (
                np.int64(rules.max_win_cap),
                c1, c2, c3,
                coin_vals,
                b_cum, np.int64(b_tot),
                v_cum, np.int64(v_tot),
                s_cum, np.int64(s_tot),
                np.uint64(pb[0]), np.uint64(pb[1]),
                np.uint64(rules.p_coin_vault[0]), np.uint64(rules.p_coin_vault[1]),
                np.uint64(rules.p_col_vault[0]), np.uint64(rules.p_col_vault[1]),
                np.uint64(rules.p_coin_super[0]), np.uint64(rules.p_coin_super[1]),
                np.uint64(rules.p_col_super[0]), np.uint64(rules.p_col_super[1]),
                buy_n1, buy_n2, buy_n3, buy_cum, np.int64(buy_tot),
                sup_k, sup_k_cum, np.int64(sup_k_tot),
            )
            mode_id = np.int64(MODE_ID[mode])
            seeds_arr, bins_arr, _counts, _nat, _tot = _nb_collect_mode(
                mode_id, quotas, np.uint64(m_seed), np.int64(max_att), np.int64(0), *tail_args
            )
            # 配额全 0 表示只计数不入池，跑满 nat_scan 局
            _s, _b, _c, nat_arr, nat_tot = _nb_collect_mode(
                mode_id, np.zeros_like(quotas), np.uint64(m_seed ^ 0x5A5A5A5A5A5A), np.int64(nat_scan), np.int64(nat_scan), *tail_args
            )
            seeds_iter = [int(x) for x in seeds_arr]
            bins_iter = [int(x) for x in bins_arr]
            nat_probs = [int(x) / max(int(nat_tot), 1) for x in nat_arr]
        else:
            seeds_iter, bins_iter, _cnt, nat_arr, nat_tot = _collect_mode_python(mode, rules, quotas_list, m_seed)
            nat_probs = [int(x) / max(int(nat_tot), 1) for x in nat_arr]

        # 强制逐笔重播验池（单源真值关卡）
        bin_stats: List[Dict[str, Any]] = [
            {
                "bin_idx": sp.bin_idx,
                "code": sp.code,
                "name": sp.name,
                "concept": sp.concept,
                "mult_range": sp.mult_range,
                "screen_rule": sp.screen_rule,
                "count": 0,
                "sum_win_b": 0,
                "sum_win_b2": 0,
                "sum_win_b3": 0,
                "sum_steps": 0,
                "max_win_b": 0,
                "vault_count": 0,
                "cap_count": 0,
                "natural_prob": nat_probs[sp.bin_idx],
                "sample_seeds": [],
            }
            for sp in specs
        ]

        for s, expected_bin in zip(seeds_iter, bins_iter):
            out = replay(rules, mode, s, trace=False)
            assert out.bin_idx == expected_bin, f"重播分箱不一致: mode={mode.value}, seed={s}, {out.bin_idx} != {expected_bin}"
            exp_num, exp_den = exact_payout_rational(out.win_b, mode, rules)
            assert (out.payout_num, out.payout_den) == (exp_num, exp_den)
            rec = PoolRecord(
                payout_num=out.payout_num,
                payout_den=out.payout_den,
                seed=out.seed,
                mode_id=MODE_ID[mode],
                bin_idx=out.bin_idx,
                cond_mask=out.cond_mask,
                vault_steps=out.vault_steps,
                final_k=out.final_k,
            )
            all_records.append(rec)
            st = bin_stats[out.bin_idx]
            st["count"] += 1
            st["sum_win_b"] += out.win_b
            st["sum_win_b2"] += out.win_b * out.win_b
            st["sum_win_b3"] += out.win_b * out.win_b * out.win_b
            st["sum_steps"] += out.vault_steps
            if out.win_b > st["max_win_b"]:
                st["max_win_b"] = out.win_b
            if out.is_vault:
                st["vault_count"] += 1
            if out.capped:
                st["cap_count"] += 1
            if len(st["sample_seeds"]) < 3:
                st["sample_seeds"].append(str(out.seed))
            verified_count += 1

        cost_num, cost_den = rules.cost_rational(mode)
        cost_f = cost_num / cost_den
        formatted_bins: List[Dict[str, Any]] = []
        for st in bin_stats:
            cnt = st["count"]
            if cnt == 0:
                raise RuntimeError(f"分箱 {mode.value}/{st['code']} 未采集到任何样本，请增加扫描次数")
            mean_b = st["sum_win_b"] / cnt
            mean_ratio = mean_b / cost_f
            mean_ratio2 = (st["sum_win_b2"] / cnt) / (cost_f * cost_f)
            mean_ratio3 = (st["sum_win_b3"] / cnt) / (cost_f * cost_f * cost_f)
            var_ratio = max(mean_ratio2 - mean_ratio * mean_ratio, 0.0)
            # 精确记录箱内一/二/三阶矩，供全池真三阶偏态精确核算
            formatted_bins.append(
                {
                    "bin_idx": st["bin_idx"],
                    "code": st["code"],
                    "name": st["name"],
                    "concept": st["concept"],
                    "mult_range": st["mult_range"],
                    "screen_rule": st["screen_rule"],
                    "count": cnt,
                    "mean_win_b": mean_b,
                    "mean_ratio": mean_ratio,
                    "mean_ratio2": mean_ratio2,
                    "mean_ratio3": mean_ratio3,
                    "var_ratio": var_ratio,
                    "avg_steps": st["sum_steps"] / cnt,
                    "max_win_b": st["max_win_b"],
                    "cap_count": st["cap_count"],
                    "is_vault_rate": st["vault_count"] / cnt,
                    "cap_rate": st["cap_count"] / cnt,
                    "natural_prob": st["natural_prob"],
                    "sample_seeds": st["sample_seeds"],
                }
            )
        modes_manifest[mode.value] = {
            "cost_num": cost_num,
            "cost_den": cost_den,
            "natural_scan_spins": int(nat_tot),
            "bins": formatted_bins,
        }

    r_hash = rules.rules_hash()
    pool_sha256 = write_gvpool(gvpool_path, r_hash, all_records)
    natural_par = compute_natural_par(rules)
    manifest = {
        "format": "GVP1",
        "format_version": FORMAT_VERSION,
        "record_size_bytes": RECORD_SIZE,
        "record_count": len(all_records),
        "verified_replay_count": verified_count,
        "rules_hash": r_hash,
        "pool_file": gvpool_path.name,
        "pool_size_bytes": gvpool_path.stat().st_size,
        "pool_sha256": pool_sha256,
        "rules": rules.to_dict(),
        "natural_par": natural_par,
        "modes": modes_manifest,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest
