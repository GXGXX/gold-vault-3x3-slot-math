from __future__ import annotations

"""B2B 业务闭环命令行工具：
- build          建池、逐笔验池、配平 4 档整数权重、跑全套验收、产出两本 Excel 与 preview 数据
- sync-excel     读取《1_调性设计与分布表.xlsx》改过的绿底整数权重，校验通过后写回 2_权重配置/（不重采池）
- rebalance      同池内按任意目标 (RTP, 命中率) 一键求解干净整数新权重档
- tune-rules     小幅修改奖池/封顶倍率：先查自然 RTP 是否仍可配平，再重采池、重配权重并出新报告
- verify         仅重跑验收并重新生成《4_验收与RNG送审报告.xlsx》
- export-preview 按赢分分位分层抽样导出 preview/preview_data.js（消除小样本均值漂移）
"""

import argparse
import json
from math import sqrt
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import openpyxl
from scipy.stats import chisquare

from .dealer import (
    AnchorProfile,
    ResultSetDealer,
    build_standard_profiles,
    compute_mode_metrics_from_probs,
    expected_weight_total,
    profile_fingerprint,
    solve_mode_anchor_weights,
)
from .excel_sheets import (
    DIST_SHEET_NAMES,
    PROFILE_ORDER,
    write_tonality_workbook,
    write_verification_workbook,
)
from .logic import replay
from .analytic import compute_natural_par
from .pool_tlv import HAS_NUMBA, _strip_window_counts, collect_and_verify_pool, read_gvpool
from .rng import OSCryptoRNG
from .rules import (
    BetMode,
    FeatureSwitches,
    GameRules,
    JURISDICTION_POLICIES,
    Jurisdiction,
    MODE_ID,
    MODE_ORDER,
    SYMBOL_COIN,
    SYMBOL_COLLECT,
    apply_rule_overrides,
    default_rules,
)

if HAS_NUMBA:
    from numba import njit  # type: ignore[import-untyped]

    from .pool_tlv import _nb_vault

    @njit(cache=True)
    def _nb_rotl64(x: np.uint64, k: np.uint64) -> np.uint64:
        return (x << k) | (x >> (np.uint64(64) - k))

    @njit(cache=True)
    def _nb_sm64(state: np.uint64):
        state = state + np.uint64(0x9E3779B97F4A7C15)
        z = state
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        return state, (z ^ (z >> np.uint64(31)))

    @njit(cache=True)
    def _nb_next_u64(state):
        s0, s1, s2, s3 = state[0], state[1], state[2], state[3]
        res = _nb_rotl64(s1 * np.uint64(5), np.uint64(7)) * np.uint64(9)
        t = s1 << np.uint64(17)
        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = _nb_rotl64(s3, np.uint64(45))
        state[0], state[1], state[2], state[3] = s0, s1, s2, s3
        return res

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
    def _nb_weighted_idx(state, cum_w: np.ndarray, total_w: np.uint64) -> np.int64:
        r = np.int64(_nb_rand_below(state, total_w))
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
    def _nb_real_pool_draw(
        draws: np.int64,
        seed: np.uint64,
        cum_a: np.ndarray,
        tot_a: np.uint64,
        cum_b: np.ndarray,
        tot_b: np.uint64,
        prob_a_ppm: np.uint64,  # 1_000_000 表示单锚点；250_000 表示 25% 选 A / 75% 选 B
        bin_offsets: np.ndarray,
        bin_lengths: np.ndarray,
        rec_win_b: np.ndarray,
        rec_ratio: np.ndarray,
        rec_steps: np.ndarray,
        rec_is_vault: np.ndarray,
    ):
        state = np.empty(4, dtype=np.uint64)
        sm = seed
        sm, state[0] = _nb_sm64(sm)
        sm, state[1] = _nb_sm64(sm)
        sm, state[2] = _nb_sm64(sm)
        sm, state[3] = _nb_sm64(sm)

        n_bins = bin_lengths.shape[0]
        bin_counts = np.zeros(n_bins, dtype=np.int64)
        sum_r = 0.0
        sum_r2 = 0.0
        sum_r3 = 0.0
        sum_base_r = 0.0
        sum_vault_r = 0.0
        hits = 0
        vaults = 0
        sum_steps = 0
        max_win_b = 0

        for _ in range(draws):
            if prob_a_ppm >= np.uint64(1_000_000):
                b = _nb_weighted_idx(state, cum_a, tot_a)
            elif _nb_rand_below(state, np.uint64(1_000_000)) < prob_a_ppm:
                b = _nb_weighted_idx(state, cum_a, tot_a)
            else:
                b = _nb_weighted_idx(state, cum_b, tot_b)

            bin_counts[b] += 1
            pos = bin_offsets[b] + np.int64(_nb_rand_below(state, np.uint64(bin_lengths[b])))
            r = rec_ratio[pos]
            wb = rec_win_b[pos]
            is_v = rec_is_vault[pos]

            sum_r += r
            r2 = r * r
            sum_r2 += r2
            sum_r3 += r2 * r
            if wb > 0:
                hits += 1
            if wb > max_win_b:
                max_win_b = wb
            if is_v == 1:
                vaults += 1
                sum_vault_r += r
                sum_steps += rec_steps[pos]
            else:
                sum_base_r += r

        return sum_r, sum_r2, sum_r3, sum_base_r, sum_vault_r, hits, vaults, sum_steps, max_win_b, bin_counts

    @njit(cache=True)
    def _nb_raw_natural_mc(
        mode_id: np.int64,
        draws: np.int64,
        seed: np.uint64,
        cost_f: float,
        cap: np.int64,
        c1: np.ndarray,
        c2: np.ndarray,
        c3: np.ndarray,
        coin_vals: np.ndarray,
        b_cum: np.ndarray,
        b_tot: np.int64,
        v_cum: np.ndarray,
        v_tot: np.int64,
        s_cum: np.ndarray,
        s_tot: np.int64,
        pb_n: np.uint64,
        pb_d: np.uint64,
        pv_cn: np.uint64,
        pv_cd: np.uint64,
        pv_kn: np.uint64,
        pv_kd: np.uint64,
        ps_cn: np.uint64,
        ps_cd: np.uint64,
        ps_kn: np.uint64,
        ps_kd: np.uint64,
        buy_n1: np.ndarray,
        buy_n2: np.ndarray,
        buy_n3: np.ndarray,
        buy_cum: np.ndarray,
        buy_tot: np.int64,
        sup_k: np.ndarray,
        sup_k_cum: np.ndarray,
        sup_k_tot: np.int64,
    ):
        state = np.empty(4, dtype=np.uint64)
        sm = seed
        sm, state[0] = _nb_sm64(sm)
        sm, state[1] = _nb_sm64(sm)
        sm, state[2] = _nb_sm64(sm)
        sm, state[3] = _nb_sm64(sm)

        l1 = np.uint64(c1.shape[0])
        l2 = np.uint64(c2.shape[0])
        l3 = np.uint64(c3.shape[0])
        sum_r = 0.0
        sum_r2 = 0.0
        hits = 0
        vaults = 0
        ldws = 0
        caps = 0

        for _ in range(draws):
            win_b = 0
            is_v = 0
            if mode_id == 0 or mode_id == 1:
                n1 = c1[_nb_rand_below(state, l1)]
                n2 = c2[_nb_rand_below(state, l2)]
                n3 = c3[_nb_rand_below(state, l3)]
                cs = 0
                for _ in range(n1 + n3):
                    cs += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                if n1 >= 1 and n2 >= 1 and n3 >= 1:
                    is_v = 1
                    win_b, _, _ = _nb_vault(state, n2, n2 * cs, cap, coin_vals, v_cum, v_tot, pv_cn, pv_cd, pv_kn, pv_kd)
                elif (n1 + n2 + n3) >= 1 and pb_n > np.uint64(0) and _nb_rand_below(state, pb_d) < pb_n:
                    is_v = 1
                    if n1 == 0:
                        cs += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                    if n3 == 0:
                        cs += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                    k0 = n2 if n2 >= 1 else 1
                    win_b, _, _ = _nb_vault(state, k0, k0 * cs, cap, coin_vals, v_cum, v_tot, pv_cn, pv_cd, pv_kn, pv_kd)
                elif n2 >= 1 and cs > 0:
                    rw = n2 * cs
                    win_b = cap if rw >= cap else rw
            elif mode_id == 2:
                idx = _nb_weighted_idx(state, buy_cum, buy_tot)
                n1, n2, n3 = buy_n1[idx], buy_n2[idx], buy_n3[idx]
                cs = 0
                for _ in range(n1 + n3):
                    cs += coin_vals[_nb_weighted_idx(state, b_cum, b_tot)]
                is_v = 1
                win_b, _, _ = _nb_vault(state, n2, n2 * cs, cap, coin_vals, v_cum, v_tot, pv_cn, pv_cd, pv_kn, pv_kd)
            else:
                n2 = sup_k[_nb_weighted_idx(state, sup_k_cum, sup_k_tot)]
                cs = 0
                for _ in range(4):
                    cs += coin_vals[_nb_weighted_idx(state, s_cum, s_tot)]
                is_v = 1
                win_b, _, _ = _nb_vault(state, n2, n2 * cs, cap, coin_vals, s_cum, s_tot, ps_cn, ps_cd, ps_kn, ps_kd)

            r = float(win_b) / cost_f
            sum_r += r
            sum_r2 += r * r
            if win_b > 0:
                hits += 1
                if r < 1.0:
                    ldws += 1
            if is_v == 1:
                vaults += 1
            if win_b == cap:
                caps += 1

        return sum_r, sum_r2, hits, vaults, ldws, caps

    @njit(cache=True)
    def _nb_tod_stress(
        n_players: np.int64,
        max_spins: np.int64,
        start_bal: float,
        cost_f: float,
        seed: np.uint64,
        cum_w: np.ndarray,
        tot_w: np.uint64,
        bin_offsets: np.ndarray,
        bin_lengths: np.ndarray,
        rec_win_b: np.ndarray,
        rec_is_vault: np.ndarray,
    ):
        state = np.empty(4, dtype=np.uint64)
        sm = seed
        sm, state[0] = _nb_sm64(sm)
        sm, state[1] = _nb_sm64(sm)
        sm, state[2] = _nb_sm64(sm)
        sm, state[3] = _nb_sm64(sm)

        busts = 0
        saw_v = 0
        zero_v = 0
        bust_spins = np.full(n_players, -1, dtype=np.int64)
        max_drys = np.zeros(n_players, dtype=np.int64)

        for p in range(n_players):
            bal = start_bal
            cur_dry = 0
            m_dry = 0
            v_cnt = 0
            for s in range(1, max_spins + 1):
                if bal < cost_f:
                    busts += 1
                    bust_spins[p] = s - 1
                    break
                b = _nb_weighted_idx(state, cum_w, tot_w)
                pos = bin_offsets[b] + np.int64(_nb_rand_below(state, np.uint64(bin_lengths[b])))
                wb = rec_win_b[pos]
                bal = bal - cost_f + float(wb)
                if wb > 0:
                    cur_dry = 0
                else:
                    cur_dry += 1
                    if cur_dry > m_dry:
                        m_dry = cur_dry
                if rec_is_vault[pos] == 1:
                    v_cnt += 1
                if bal < cost_f:
                    busts += 1
                    bust_spins[p] = s
                    break
            if v_cnt > 0:
                saw_v += 1
            else:
                zero_v += 1
            max_drys[p] = m_dry

        return busts, saw_v, zero_v, bust_spins, max_drys

    @njit(cache=True)
    def _nb_daily_ggr(
        n_days: np.int64,
        spins_per_day: np.int64,
        seed: np.uint64,
        cum_w: np.ndarray,
        tot_w: np.uint64,
        bin_offsets: np.ndarray,
        bin_lengths: np.ndarray,
        rec_ratio: np.ndarray,
    ):
        state = np.empty(4, dtype=np.uint64)
        sm = seed
        sm, state[0] = _nb_sm64(sm)
        sm, state[1] = _nb_sm64(sm)
        sm, state[2] = _nb_sm64(sm)
        sm, state[3] = _nb_sm64(sm)

        ggrs = np.empty(n_days, dtype=np.float64)
        for d in range(n_days):
            sr = 0.0
            for _ in range(spins_per_day):
                b = _nb_weighted_idx(state, cum_w, tot_w)
                pos = bin_offsets[b] + np.int64(_nb_rand_below(state, np.uint64(bin_lengths[b])))
                sr += rec_ratio[pos]
            ggrs[d] = 1.0 - (sr / float(spins_per_day))
        return ggrs


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _paths(root: Path) -> Dict[str, Path]:
    dlv = root / "deliverables"
    return {
        "tonality_xlsx": dlv / "1_调性设计与分布表.xlsx",
        "weights_dir": dlv / "2_权重配置",
        "pool_dir": dlv / "3_结果池",
        "gvpool": dlv / "3_结果池" / "gold_vault_pool.gvpool",
        "manifest": dlv / "3_结果池" / "pool_manifest.json",
        "verify_xlsx": dlv / "4_验收与RNG送审报告.xlsx",
        "preview_js": root / "preview" / "preview_data.js",
    }


def _load_pool_arrays(gvpool_path: Path, manifest: Dict[str, Any]) -> Dict[str, Dict[str, np.ndarray]]:
    _h8, records = read_gvpool(gvpool_path)
    out: Dict[str, Dict[str, np.ndarray]] = {}
    for m_idx, mode in enumerate(MODE_ORDER):
        m_info = manifest["modes"][mode.value]
        cost = m_info["cost_num"] / m_info["cost_den"]
        n_bins = len(m_info["bins"])
        buckets: List[List[Tuple[int, float, int, int]]] = [[] for _ in range(n_bins)]
        for rec in records:
            if rec.mode_id != m_idx:
                continue
            r_val = rec.payout_num / rec.payout_den
            wb = int(round(r_val * cost))
            is_v = 1 if (m_idx in (2, 3) or rec.bin_idx >= 6) else 0
            buckets[rec.bin_idx].append((wb, r_val, int(rec.vault_steps), is_v))

        offsets = np.zeros(n_bins, dtype=np.int64)
        lengths = np.zeros(n_bins, dtype=np.int64)
        flat_wb: List[int] = []
        flat_r: List[float] = []
        flat_st: List[int] = []
        flat_v: List[int] = []
        cur = 0
        for b in range(n_bins):
            offsets[b] = cur
            lengths[b] = len(buckets[b])
            for wb, rv, st, is_v in buckets[b]:
                flat_wb.append(wb)
                flat_r.append(rv)
                flat_st.append(st)
                flat_v.append(is_v)
            cur += len(buckets[b])

        out[mode.value] = {
            "offsets": offsets,
            "lengths": lengths,
            "win_b": np.array(flat_wb, dtype=np.int64),
            "ratio": np.array(flat_r, dtype=np.float64),
            "steps": np.array(flat_st, dtype=np.int64),
            "is_vault": np.array(flat_v, dtype=np.int64),
        }
    return out


def _export_preview_data(
    manifest: Dict[str, Any],
    profiles: Dict[str, AnchorProfile],
    out_path: Path,
    gvpool_path: Optional[Path] = None,
    max_samples_per_bin: int = 120,
) -> None:
    """按赢分升序做分位分层抽样（120 条/箱），避免小样本随机抽样带来的均值漂移。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bucket_samples: Dict[Tuple[int, int], List[List[Any]]] = {}
    max_drift = 0.0
    if gvpool_path is not None and gvpool_path.exists():
        _h8, records = read_gvpool(gvpool_path)
        grouped: Dict[Tuple[int, int], List[Any]] = {}
        for rec in records:
            grouped.setdefault((rec.mode_id, rec.bin_idx), []).append(rec)
        for key, recs in grouped.items():
            m_info = manifest["modes"][MODE_ORDER[key[0]].value]
            c_num, c_den = m_info["cost_num"], m_info["cost_den"]
            # 先按真实赢分升序切成连续分桶，每桶取最接近该桶均值的真实记录（桶均值守恒，极值不丢）
            recs_sorted = sorted(recs, key=lambda r: (r.payout_num / r.payout_den, r.seed))
            if len(recs_sorted) <= max_samples_per_bin:
                chosen = recs_sorted
            else:
                chosen = []
                n_tot = len(recs_sorted)
                for i in range(max_samples_per_bin):
                    lo = (i * n_tot) // max_samples_per_bin
                    hi = ((i + 1) * n_tot) // max_samples_per_bin
                    chunk = recs_sorted[lo:hi]
                    c_mean = sum(r.payout_num / r.payout_den for r in chunk) / len(chunk)
                    best = min(chunk, key=lambda r: abs((r.payout_num / r.payout_den) - c_mean))
                    chosen.append(best)
            samples: List[List[Any]] = []
            for rec in chosen:
                win_b = int(round((rec.payout_num / rec.payout_den) * (c_num / c_den)))
                is_vault = 1 if (key[0] in (2, 3) or key[1] >= 6) else 0
                samples.append([str(rec.seed), win_b, int(rec.vault_steps), is_vault])
            bucket_samples[key] = samples

            full_mean = m_info["bins"][key[1]]["mean_win_b"]
            if mean_win_b_chk := full_mean:
                s_mean = sum(x[1] for x in samples) / len(samples)
                has_cap_in_full = any(rec.payout_num / rec.payout_den * (c_num / c_den) >= manifest["rules"]["max_win_cap"] for rec in recs_sorted)
                has_cap_in_sample = any(x[1] >= manifest["rules"]["max_win_cap"] for x in samples)
                # 若离散极端值导致漂移 > 1.5%，或漏掉了真实封顶样本，则自动保留全量真样本（零漂移不丢尾）
                if abs(s_mean / mean_win_b_chk - 1.0) > 0.015 or (has_cap_in_full and not has_cap_in_sample):
                    samples = [
                        [str(rec.seed), int(round((rec.payout_num / rec.payout_den) * (c_num / c_den))), int(rec.vault_steps), 1 if (key[0] in (2, 3) or key[1] >= 6) else 0]
                        for rec in recs_sorted
                    ]
                    bucket_samples[key] = samples
                    s_mean = sum(x[1] for x in samples) / len(samples)
                drift = abs(s_mean / mean_win_b_chk - 1.0)
                if drift > max_drift:
                    max_drift = drift

    payload = {
        "rules": manifest["rules"],
        "rules_hash": manifest["rules_hash"],
        "pool_record_count": manifest["record_count"],
        "max_sample_mean_drift": round(max_drift, 5),
        "modes_bins": {
            m_val: [
                {
                    "bin_idx": b["bin_idx"],
                    "code": b["code"],
                    "name": b["name"],
                    "concept": b["concept"],
                    "mult_range": b["mult_range"],
                    "mean_ratio": b["mean_ratio"],
                    "var_ratio": b["var_ratio"],
                    "is_vault_rate": b["is_vault_rate"],
                    "sample_seeds": b["sample_seeds"],
                    "samples": bucket_samples.get((MODE_ID[BetMode(m_val)], b["bin_idx"]), [[s, 0, 0, 0] for s in b["sample_seeds"]]),
                }
                for b in m_data["bins"]
            ]
            for m_val, m_data in manifest["modes"].items()
        },
        "profiles": {
            pid: {
                "profile_id": p.profile_id,
                "name": p.name,
                "target_rtp": p.target_rtp,
                "style": p.style,
                "modes": {
                    m_val: {
                        "weights": m_data.get("weights", []),
                        "total_weight": m_data.get("total_weight", 0),
                        "probs": m_data["probs"],
                        "expected_rtp": round(m_data["expected_rtp"], 6),
                        "hit_rate": round(m_data["hit_rate"], 6),
                    }
                    for m_val, m_data in p.modes.items()
                },
            }
            for pid, p in profiles.items()
        },
    }
    out_path.write_text(
        "// 由 gold_vault.workflow 自动导出（分位分层抽样 120 条/箱），供 preview/index.html 使用\n"
        f"window.GOLD_VAULT_PREVIEW = {json.dumps(payload, separators=(',', ':'), ensure_ascii=False)};\n",
        encoding="utf-8",
    )


def _real_pool_verify_mode(
    mode: BetMode,
    weights_a: List[int],
    pool_arr: Dict[str, np.ndarray],
    mode_bins: List[Dict[str, Any]],
    draws: int,
    seed: int,
    *,
    weights_b: Optional[List[int]] = None,
    prob_a_ppm: int = 1_000_000,
) -> Dict[str, Any]:
    """按「选箱 → 箱内均匀抽一条」逐笔实抽，核对发牌器是否忠实执行权重表。

    注意：理论值与实测值来自同一个池，所以这项只检验发牌器，不检验底层数学；
    底层数学由 run_raw_natural_mc_suite（不经过池的直跑）与解析 PAR 互相印证。
    """
    cum_a = np.cumsum(np.array(weights_a, dtype=np.int64))
    tot_a = int(cum_a[-1])
    if weights_b is not None and prob_a_ppm < 1_000_000:
        cum_b = np.cumsum(np.array(weights_b, dtype=np.int64))
        tot_b = int(cum_b[-1])
        pa = np.array(weights_a, dtype=np.float64) / tot_a
        pb = np.array(weights_b, dtype=np.float64) / tot_b
        p_mix = (prob_a_ppm / 1_000_000) * pa + (1.0 - prob_a_ppm / 1_000_000) * pb
    else:
        cum_b = cum_a
        tot_b = tot_a
        p_mix = np.array(weights_a, dtype=np.float64) / tot_a

    if HAS_NUMBA:
        sum_r, sum_r2, sum_r3, sum_base_r, sum_vault_r, hits, vaults, sum_steps, max_wb, b_counts = _nb_real_pool_draw(
            np.int64(draws),
            np.uint64(seed),
            cum_a, np.uint64(tot_a),
            cum_b, np.uint64(tot_b),
            np.uint64(prob_a_ppm),
            pool_arr["offsets"], pool_arr["lengths"],
            pool_arr["win_b"], pool_arr["ratio"], pool_arr["steps"], pool_arr["is_vault"],
        )
        emp_probs = b_counts / draws
    else:
        rng = np.random.default_rng(seed)
        b_counts = rng.multinomial(draws, p_mix)
        emp_probs = b_counts / draws
        sum_r = sum_r2 = sum_r3 = sum_base_r = sum_vault_r = 0.0
        hits = vaults = sum_steps = max_wb = 0
        for b in range(len(mode_bins)):
            c = int(b_counts[b])
            if c == 0:
                continue
            off = int(pool_arr["offsets"][b])
            ln = int(pool_arr["lengths"][b])
            picks = off + rng.integers(0, ln, size=c)
            rr = pool_arr["ratio"][picks]
            wb = pool_arr["win_b"][picks]
            st = pool_arr["steps"][picks]
            iv = pool_arr["is_vault"][picks]
            sum_r += float(rr.sum())
            sum_r2 += float(np.dot(rr, rr))
            sum_r3 += float(np.sum(rr * rr * rr))
            hits += int(np.count_nonzero(wb))
            max_wb = max(max_wb, int(wb.max()))
            vmask = iv == 1
            vaults += int(vmask.sum())
            sum_vault_r += float(rr[vmask].sum())
            sum_base_r += float(rr[~vmask].sum())
            sum_steps += int(st[vmask].sum())

    emp_rtp = sum_r / draws
    emp_base_rtp = sum_base_r / draws
    emp_vault_rtp = sum_vault_r / draws
    emp_ex2 = sum_r2 / draws
    emp_ex3 = sum_r3 / draws
    emp_sd = float(sqrt(max(emp_ex2 - emp_rtp * emp_rtp, 0.0)))
    emp_mu3 = emp_ex3 - 3.0 * emp_rtp * emp_ex2 + 2.0 * (emp_rtp ** 3)
    emp_skew = float(emp_mu3 / (emp_sd ** 3)) if emp_sd > 1e-9 else 0.0
    emp_hit = hits / draws
    emp_vault_rate = vaults / draws
    emp_avg_steps = (sum_steps / vaults) if vaults > 0 else 0.0
    emp_vault_mean = (emp_vault_rtp / emp_vault_rate) if emp_vault_rate > 0 else 0.0

    th_m = compute_mode_metrics_from_probs(p_mix.tolist(), mode_bins)
    th_vault_mean = float(th_m["vault_rtp"] / th_m["vault_rate"]) if th_m["vault_rate"] > 0 else 0.0

    is_buy = mode in (BetMode.BUY_VAULT, BetMode.SUPER_BUY)
    # 清晰固定的人工 QA 门槛
    tol_rtp = 0.0020 if is_buy else 0.0050
    tol_base = 0.0020
    tol_vault = 0.0020 if is_buy else 0.0050
    tol_sd = 0.15 if is_buy else 0.80
    tol_skew = 0.50 if is_buy else 2.50
    tol_hit = 0.0010
    tol_vrate = 0.00020
    tol_steps = 0.10
    tol_vmean = 0.20 if is_buy else 0.80

    return {
        "draws": draws,
        "theory_rtp": th_m["expected_rtp"],
        "emp_rtp": emp_rtp,
        "tolerance": tol_rtp,
        "emp_hit": emp_hit,
        "emp_sd": emp_sd,
        "metrics": [
            {"name": "总 RTP", "theory": th_m["expected_rtp"], "emp": emp_rtp, "tol": tol_rtp, "fmt": "0.00%"},
            {"name": "基础局 RTP", "theory": th_m["base_rtp"], "emp": emp_base_rtp, "tol": tol_base, "fmt": "0.00%"},
            {"name": "Vault RTP", "theory": th_m["vault_rtp"], "emp": emp_vault_rtp, "tol": tol_vault, "fmt": "0.00%"},
            {"name": "赔率标准差 (SD)", "theory": th_m["sd"], "emp": emp_sd, "tol": tol_sd, "fmt": "0.00"},
            {"name": "赔率偏态 (Skewness)", "theory": th_m["skew"], "emp": emp_skew, "tol": tol_skew, "fmt": "0.00"},
            {"name": "实测最高赢分 (B)", "theory": 5000.0, "emp": float(max_wb), "tol": 0.0, "fmt": "#,##0"},
            {"name": "总得分率 (命中率)", "theory": th_m["hit_rate"], "emp": emp_hit, "tol": tol_hit, "fmt": "0.00%"},
            {"name": "Vault 触发率", "theory": th_m["vault_rate"], "emp": emp_vault_rate, "tol": tol_vrate, "fmt": "0.000%"},
            {"name": "Vault 平均重转步数", "theory": th_m["avg_steps"], "emp": emp_avg_steps, "tol": tol_steps, "fmt": "0.00"},
            {"name": "Vault 平均回报倍数", "theory": th_vault_mean, "emp": emp_vault_mean, "tol": tol_vmean, "fmt": "0.00"},
        ],
        "bin_checks": [
            {
                "code": b["code"],
                "name": b["name"],
                "theory": float(p_mix[i]),
                "emp": float(emp_probs[i]),
                "tol": 0.0005 if p_mix[i] >= 0.01 else 0.0001,
            }
            for i, b in enumerate(mode_bins)
        ],
    }


def _first_capped_seed(rules: GameRules, limit: int = 300_000) -> int:
    """找到第一个真实触顶的超级购买种子（概率约 1/14,000），否则封顶测试不会真正触发封顶。"""
    for s in range(1, limit):
        if replay(rules, BetMode.SUPER_BUY, s).capped:
            return s
    raise RuntimeError(f"前 {limit:,} 个种子均未触顶，无法检验封顶逻辑")


def run_ox_isolation_suite(rules: GameRules) -> List[Dict[str, Any]]:
    cases = [
        ("测项1：纯基础收集", FeatureSwitches(enable_base_collect=True, enable_natural_vault=False, enable_blitz=False, enable_multi_collect=False, enable_cap=True, enable_super_floor=True), "无任何 Vault 进入"),
        ("测项2：仅自然 Vault", FeatureSwitches(enable_base_collect=False, enable_natural_vault=True, enable_blitz=False, enable_multi_collect=True, enable_cap=True, enable_super_floor=True), "仅三列齐备触发 Vault"),
        ("测项3：仅 Blitz 救场", FeatureSwitches(enable_base_collect=False, enable_natural_vault=False, enable_blitz=True, enable_multi_collect=True, enable_cap=True, enable_super_floor=True), "出现的所有 Vault 均为 Blitz"),
        ("测项4：关闭多收集乘倍", FeatureSwitches(enable_base_collect=True, enable_natural_vault=True, enable_blitz=True, enable_multi_collect=False, enable_cap=True, enable_super_floor=True), "k>1 仍按 1× 结算"),
        ("测项5：硬封顶生效校验", FeatureSwitches(enable_base_collect=True, enable_natural_vault=True, enable_blitz=True, enable_multi_collect=True, enable_cap=True, enable_super_floor=True), "真实触顶局恰好等于上限；关掉封顶后超过上限"),
        ("测项6：关闭 Super 去1×币", FeatureSwitches(enable_base_collect=True, enable_natural_vault=True, enable_blitz=True, enable_multi_collect=True, enable_cap=True, enable_super_floor=False), "Super 允许掉落 1× 金币"),
        ("整合测试：全部开启", FeatureSwitches(), "四模式各 500 局赢分均在 0 ~ 上限之间"),
    ]
    results: List[Dict[str, Any]] = []
    for idx, (name, sw, expect) in enumerate(cases):
        passed = True
        if idx == 0:
            passed = all(not replay(rules, BetMode.NORMAL, s, switches=sw).is_vault for s in range(1, 500))
        elif idx == 1:
            passed = all(not (o.is_blitz or (not o.is_vault and o.win_b > 0)) for s in range(1, 1500) for o in (replay(rules, BetMode.NORMAL, s, switches=sw),))
        elif idx == 2:
            passed = all(not (o.is_vault and not o.is_blitz) for s in range(1, 1500) for o in (replay(rules, BetMode.NORMAL, s, switches=sw),))
        elif idx == 3:
            passed = all(replay(rules, BetMode.BUY_VAULT, s, switches=sw).win_b <= replay(rules, BetMode.BUY_VAULT, s).win_b for s in range(1, 150))
        elif idx == 4:
            cap_seed = _first_capped_seed(rules)
            on = replay(rules, BetMode.SUPER_BUY, cap_seed, switches=sw)
            off = replay(rules, BetMode.SUPER_BUY, cap_seed, switches=FeatureSwitches(enable_cap=False))
            passed = on.capped and on.win_b == rules.max_win_cap and off.win_b > rules.max_win_cap and not off.capped
        elif idx == 5:
            passed = any((1 in o.coins_r1 or 1 in o.coins_r3) for s in range(1, 120) for o in (replay(rules, BetMode.SUPER_BUY, s, switches=sw),))
        else:
            passed = all(
                0 <= replay(rules, m, 20261228 + s, switches=sw).win_b <= rules.max_win_cap for m in MODE_ORDER for s in range(500)
            )
        results.append(
            {
                "name": name, "base": sw.enable_base_collect, "nat": sw.enable_natural_vault,
                "blitz": sw.enable_blitz, "multi": sw.enable_multi_collect, "cap": sw.enable_cap,
                "sup_floor": sw.enable_super_floor, "expect": expect, "passed": passed,
            }
        )
    return results


def run_rng_chi_square_suite(samples: int = 100_000) -> List[Dict[str, Any]]:
    """对线上熵源 OSCryptoRNG（os.urandom + 拒绝采样）做卡方均匀性自测。正式送审由实验室另行检测。"""
    results: List[Dict[str, Any]] = []
    rng = OSCryptoRNG()
    for n in (3, 17, 37, 64, 100, 1000):
        counts = [0] * n
        for _ in range(samples):
            counts[rng.rand_below(n)] += 1
        stat, pval = chisquare(counts)
        results.append(
            {
                "rng_impl": "OSCryptoRNG (os.urandom)",
                "n": n,
                "samples": samples,
                "stat": float(stat),
                "df": n - 1,
                "p_value": float(pval),
            }
        )
    return results


def run_raw_natural_mc_suite(
    rules: GameRules,
    natural_par: Dict[str, Any],
    *,
    draws_base: int = 200_000_000,
    draws_buy: int = 20_000_000,
) -> List[Dict[str, Any]]:
    """无池直跑模拟（直接执行原始轮带与 Hold & Win 逻辑），与精确解析 PAR 交叉验证。"""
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

    rows: List[Dict[str, Any]] = []
    for m_idx, mode in enumerate(MODE_ORDER):
        par_m = natural_par["modes"][mode.value]
        cost_f = rules.cost_float(mode)
        draws = draws_base if mode in (BetMode.NORMAL, BetMode.ANTE) else draws_buy
        if HAS_NUMBA:
            if mode in (BetMode.NORMAL, BetMode.ANTE):
                r1, r2, r3 = rules.get_strips(mode)
                c1 = _strip_window_counts(r1, SYMBOL_COIN)
                c2 = _strip_window_counts(r2, SYMBOL_COLLECT)
                c3 = _strip_window_counts(r3, SYMBOL_COIN)
                pb = rules.p_blitz_norm if mode == BetMode.NORMAL else rules.p_blitz_ante
            else:
                c1 = c2 = c3 = np.zeros(1, dtype=np.int64)
                pb = rules.p_blitz_norm
            sr, sr2, hits, vaults, ldws, caps = _nb_raw_natural_mc(
                np.int64(m_idx),
                np.int64(draws),
                np.uint64(20265500 + m_idx * 97),
                float(cost_f),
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
        else:
            draws = min(draws, 200_000)
            sr = sr2 = 0.0
            hits = vaults = ldws = caps = 0
            for i in range(draws):
                out = replay(rules, mode, 20265500 + m_idx * 1_000_000 + i)
                r = out.payout_ratio
                sr += r
                sr2 += r * r
                if out.win_b > 0:
                    hits += 1
                    if r < 1.0:
                        ldws += 1
                if out.is_vault:
                    vaults += 1
                if out.capped:
                    caps += 1

        emp_rtp = sr / draws
        emp_sd = float(sqrt(max(sr2 / draws - emp_rtp * emp_rtp, 0.0)))
        se = par_m["sd"] / sqrt(draws)
        tol = 3.5 * se
        rows.append(
            {
                "mode": mode.value,
                "draws": draws,
                "theory_rtp": float(par_m["capped_rtp"]),
                "emp_rtp": emp_rtp,
                "tol_rtp": tol,
                "theory_sd": float(par_m["sd"]),
                "emp_sd": emp_sd,
                "theory_hit": float(par_m["hit_rate"]),
                "emp_hit": hits / draws,
                "theory_ldw": float(par_m["ldw_rate"]),
                "emp_ldw": ldws / draws,
                "emp_caps": int(caps),
                "theory_pcap": float(par_m["p_cap"]),
                "passed": abs(emp_rtp - par_m["capped_rtp"]) <= tol,
            }
        )
    return rows


def run_tod_stress_suite(
    pool_arrays: Dict[str, Dict[str, np.ndarray]],
    profiles: Dict[str, AnchorProfile],
    *,
    n_players: int = 5000,
    max_spins: int = 1000,
) -> List[Dict[str, Any]]:
    """5,000 人玩家体验 TOD 压测：破产率、中位破产转数、输光前见到 Feature 率、连空分位。"""
    arr = pool_arrays["NORMAL"]
    rows: List[Dict[str, Any]] = []
    for pid in ("rtp_960_high_vol", "rtp_960_high_hit"):
        prof = profiles[pid]
        w = np.array(prof.modes["NORMAL"]["weights"], dtype=np.int64)
        cum_w = np.cumsum(w)
        tot_w = int(cum_w[-1])
        for bal in (50, 100, 200):
            if HAS_NUMBA:
                busts, saw_v, zero_v, bust_spins, max_drys = _nb_tod_stress(
                    np.int64(n_players),
                    np.int64(max_spins),
                    float(bal),
                    1.0,
                    np.uint64(20267000 + bal + (1000 if pid.endswith("hit") else 0)),
                    cum_w,
                    np.uint64(tot_w),
                    arr["offsets"],
                    arr["lengths"],
                    arr["win_b"],
                    arr["is_vault"],
                )
            else:
                rng = np.random.default_rng(20267000 + bal)
                p_mix = w / tot_w
                busts = saw_v = zero_v = 0
                bust_spins = np.full(n_players, -1, dtype=np.int64)
                max_drys = np.zeros(n_players, dtype=np.int64)
                for p in range(n_players):
                    cb = float(bal)
                    cd = md = vc = 0
                    for s in range(1, max_spins + 1):
                        b = int(rng.choice(len(w), p=p_mix))
                        pos = int(arr["offsets"][b]) + int(rng.integers(0, int(arr["lengths"][b])))
                        wb = int(arr["win_b"][pos])
                        cb = cb - 1.0 + wb
                        if wb > 0:
                            cd = 0
                        else:
                            cd += 1
                            if cd > md:
                                md = cd
                        if int(arr["is_vault"][pos]) == 1:
                            vc += 1
                        if cb < 1.0:
                            busts += 1
                            bust_spins[p] = s
                            break
                    if vc > 0:
                        saw_v += 1
                    else:
                        zero_v += 1
                    max_drys[p] = md

            valid_bs = bust_spins[bust_spins >= 0]
            med_bust = float(np.median(valid_bs)) if valid_bs.size > 0 else None
            rows.append(
                {
                    "profile": prof.name,
                    "bankroll": bal,
                    "n_players": n_players,
                    "max_spins": max_spins,
                    "bust_rate": busts / n_players,
                    "median_bust_spin": med_bust,
                    "see_vault_rate": saw_v / n_players,
                    "zero_vault_rate": zero_v / n_players,
                    "dry_p50": float(np.percentile(max_drys, 50)),
                    "dry_p90": float(np.percentile(max_drys, 90)),
                    "dry_p99": float(np.percentile(max_drys, 99)),
                }
            )
    return rows


def run_daily_ggr_quantiles(
    pool_arrays: Dict[str, Dict[str, np.ndarray]],
    profiles: Dict[str, AnchorProfile],
    *,
    spins_per_day: int = 100_000,
    n_days: int = 2000,
) -> List[Dict[str, Any]]:
    """模拟 2,000 天 × 10 万转单日 GGR 的实测分位，与同分位的正态近似对比。"""
    arr = pool_arrays["NORMAL"]
    rows: List[Dict[str, Any]] = []
    for p_idx, pid in enumerate(("rtp_960_high_vol", "rtp_960_high_hit")):
        prof = profiles[pid]
        md = prof.modes["NORMAL"]
        w = np.array(md["weights"], dtype=np.int64)
        cum_w = np.cumsum(w)
        tot_w = int(cum_w[-1])
        if HAS_NUMBA:
            ggrs = _nb_daily_ggr(
                np.int64(n_days),
                np.int64(spins_per_day),
                np.uint64(20269000 + p_idx * 509),
                cum_w,
                np.uint64(tot_w),
                arr["offsets"],
                arr["lengths"],
                arr["ratio"],
            )
        else:
            rng = np.random.default_rng(20269000 + p_idx * 509)
            p_mix = w / tot_w
            ggrs = np.empty(n_days, dtype=np.float64)
            for d in range(n_days):
                bc = rng.multinomial(spins_per_day, p_mix)
                sr = 0.0
                for b, c in enumerate(bc):
                    if c == 0:
                        continue
                    picks = int(arr["offsets"][b]) + rng.integers(0, int(arr["lengths"][b]), size=int(c))
                    sr += float(arr["ratio"][picks].sum())
                ggrs[d] = 1.0 - sr / spins_per_day

        th_ggr = 1.0 - md["expected_rtp"]
        se_day = md["sd"] / sqrt(spins_per_day)
        rows.append(
            {
                "profile": prof.name,
                "sd": float(md["sd"]),
                "skew": float(md["skew"]),
                "spins_per_day": spins_per_day,
                "n_days": n_days,
                "theory_ggr": th_ggr,
                # 同分位的正态近似，直接与实测 P1 / P5 对比
                "clt_p1": th_ggr - 2.3263 * se_day,
                "clt_p5": th_ggr - 1.6449 * se_day,
                "p1": float(np.percentile(ggrs, 1)),
                "p5": float(np.percentile(ggrs, 5)),
                "p50": float(np.percentile(ggrs, 50)),
                "p95": float(np.percentile(ggrs, 95)),
                "p99": float(np.percentile(ggrs, 99)),
                "neg_day_rate": float(np.mean(ggrs < 0.0)),
            }
        )
    return rows


def run_jurisdiction_checks(p: Dict[str, Path]) -> List[Dict[str, Any]]:
    dealer = ResultSetDealer(p["gvpool"], p["manifest"], p["weights_dir"])
    # 内存里放一个未登记档位，检验受监管辖区会拒绝它
    dealer.profiles["custom_demo"] = dealer.profiles["rtp_970"]
    rng = OSCryptoRNG()
    checks: List[Dict[str, Any]] = []

    cases = [
        (Jurisdiction.UKGC, BetMode.BUY_VAULT, "rtp_960_high_vol", False, "UKGC 不允许购买模式"),
        (Jurisdiction.UKGC, BetMode.SUPER_BUY, "rtp_960_high_vol", False, "UKGC 不允许超级购买"),
        (Jurisdiction.UKGC, BetMode.NORMAL, 0.955, False, "UKGC 不允许运行时插值"),
        (Jurisdiction.UKGC, BetMode.NORMAL, "custom_demo", False, "UKGC 不放行未登记的自定义档位"),
        (Jurisdiction.UKGC, BetMode.NORMAL, "rtp_960_high_vol", True, "UKGC 放行已登记静态档位"),
        (Jurisdiction.MGA_REGULATED, BetMode.BUY_VAULT, "rtp_960_high_vol", True, "MGA 允许购买模式（已登记档位）"),
        (Jurisdiction.MGA_REGULATED, BetMode.NORMAL, 0.955, False, "MGA 不允许运行时插值"),
        (Jurisdiction.B2B_UNRESTRICTED, BetMode.NORMAL, 0.955, True, "非受限渠道允许双锚点插值"),
    ]
    for jur, mode, tgt, expect_allow, desc in cases:
        pol = JURISDICTION_POLICIES[jur]
        allowed = True
        try:
            dealer.deal(mode, tgt, rng, policy=pol)
        except PermissionError:
            allowed = False
        checks.append(
            {
                "jurisdiction": pol.label,
                "mode": mode.value,
                "target": str(tgt),
                "expected": "放行" if expect_allow else "拦截",
                "actual": "放行" if allowed else "拦截",
                "desc": desc,
                "passed": allowed == expect_allow,
            }
        )
    return checks


def _run_verification_report(
    p: Dict[str, Path],
    manifest: Dict[str, Any],
    profiles: Dict[str, AnchorProfile],
    draws: int,
) -> None:
    rules = GameRules.from_dict(manifest["rules"])
    pool_arrays = _load_pool_arrays(p["gvpool"], manifest)
    sim_matrix: List[Dict[str, Any]] = []
    compare_hv: Dict[str, Dict[str, Any]] = {}
    compare_hh: Dict[str, Dict[str, Any]] = {}

    for p_idx, pid in enumerate(PROFILE_ORDER):
        prof = profiles[pid]
        for m_idx, mode in enumerate(MODE_ORDER):
            mb = manifest["modes"][mode.value]["bins"]
            n_draws = draws if mode in (BetMode.NORMAL, BetMode.ANTE) else max(draws // 10, 5_000_000)
            res = _real_pool_verify_mode(
                mode,
                prof.modes[mode.value]["weights"],
                pool_arrays[mode.value],
                mb,
                n_draws,
                seed=20260000 + p_idx * 97 + m_idx * 13,
            )
            sim_matrix.append({"label": prof.name, "mode": mode.value, **res})
            if pid == "rtp_960_high_vol":
                compare_hv[mode.value] = res
            elif pid == "rtp_960_high_hit":
                compare_hh[mode.value] = res

    # 真·双锚点 95.5% 逐局掷骰插值验证（25% 选 94.0% / 75% 选 96.0%）
    p_a = profiles["rtp_940"]
    p_b = profiles["rtp_960_high_vol"]
    for m_idx, mode in enumerate(MODE_ORDER):
        mb = manifest["modes"][mode.value]["bins"]
        n_draws = draws if mode in (BetMode.NORMAL, BetMode.ANTE) else max(draws // 10, 5_000_000)
        res = _real_pool_verify_mode(
            mode,
            p_a.modes[mode.value]["weights"],
            pool_arrays[mode.value],
            mb,
            n_draws,
            seed=20269550 + m_idx,
            weights_b=p_b.modes[mode.value]["weights"],
            prob_a_ppm=250_000,
        )
        sim_matrix.append({"label": "95.50% 双锚点插值", "mode": mode.value, **res})

    ox = run_ox_isolation_suite(rules)
    rng_res = run_rng_chi_square_suite()
    raw_mc = run_raw_natural_mc_suite(rules, manifest["natural_par"])
    tod_res = run_tod_stress_suite(pool_arrays, profiles)
    ggr_res = run_daily_ggr_quantiles(pool_arrays, profiles)
    jur_res = run_jurisdiction_checks(p)

    write_verification_workbook(
        p["verify_xlsx"],
        manifest,
        profiles,
        sim_matrix,
        compare_hv,
        compare_hh,
        ox,
        rng_res,
        raw_mc_results=raw_mc,
        tod_results=tod_res,
        ggr_results=ggr_res,
        jur_results=jur_res,
    )
    bad = [x for x in sim_matrix if abs(x["emp_rtp"] - x["theory_rtp"]) > x["tolerance"]]
    raw_bad = [x for x in raw_mc if not x["passed"]]
    ox_bad = [x for x in ox if not x["passed"]]
    rng_bad = [x for x in rng_res if x["p_value"] <= 0.01]
    jur_bad = [x for x in jur_res if not x["passed"]]
    print(
        f"[真池验收] 已产出 {p['verify_xlsx'].name} | 快测未过={len(bad)} | 无池直跑未过={len(raw_bad)} "
        f"| O/X未过={len(ox_bad)} | RNG未过={len(rng_bad)} | 辖区未过={len(jur_bad)}"
    )


def _register_profiles(p: Dict[str, Path], manifest: Dict[str, Any], profiles: Dict[str, AnchorProfile]) -> None:
    """把标准档位的权重指纹写进 manifest；受监管辖区的发牌只认这张登记表。"""
    manifest["released_profiles"] = {pid: profile_fingerprint(profiles[pid]) for pid in PROFILE_ORDER}
    p["manifest"].write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def cmd_build(root: Path, rules: Optional[GameRules] = None, draws: int = 200_000_000) -> None:
    p = _paths(root)
    use_rules = rules if rules is not None else default_rules()
    # 配平失败时要能还原，不留下「新池 + 旧权重」的半成品
    before = {k: p[k].read_bytes() for k in ("gvpool", "manifest") if p[k].exists()}
    print("[1/5] 分层采池并逐笔重播校验...")
    manifest = collect_and_verify_pool(use_rules, p["gvpool"], p["manifest"])
    print(f"      已入池 {manifest['record_count']:,} 条记录（{manifest['pool_size_bytes']/1024:.1f} KB，逐笔重播 100% 通过）")

    print("[2/5] 在同一结果池上配平 4 档整数权重...")
    try:
        prof_list = build_standard_profiles(manifest)
    except (AssertionError, ValueError) as exc:
        for k, data in before.items():
            p[k].write_bytes(data)
        raise SystemExit(f"配平失败，已还原原结果池：{exc}") from exc
    profiles: Dict[str, AnchorProfile] = {}
    for prof in prof_list:
        prof.save_json(p["weights_dir"] / f"{prof.profile_id}.json")
        profiles[prof.profile_id] = prof
        nm = prof.modes["NORMAL"]
        vmean = nm["vault_rtp"] / nm["vault_rate"]
        print(
            f"      {prof.profile_id:18s} | RTP={nm['expected_rtp']*100:.3f}% | 命中率={nm['hit_rate']*100:.2f}% "
            f"| Vault={nm['vault_rate']*100:.2f}% (均{vmean:.1f}B) | SD={nm['sd']:.2f} | Skew={nm['skew']:.1f}"
        )

    _register_profiles(p, manifest, profiles)

    print("[3/5] 生成《1_调性设计与分布表.xlsx》...")
    write_tonality_workbook(p["tonality_xlsx"], manifest, profiles)

    print(f"[4/5] 验收：发牌器 {draws:,} 局 + 无池直跑 + O/X 隔离 + RNG 自测 + TOD / GGR...")
    _run_verification_report(p, manifest, profiles, draws)

    print("[5/5] 分位分层抽样导出 preview/preview_data.js...")
    _export_preview_data(manifest, profiles, p["preview_js"], gvpool_path=p["gvpool"])
    print("全部 5 大交付物已就绪。")


def _check_tunable(rules: GameRules) -> None:
    """改规则后先算自然 RTP。偏离太远时，靠搬权重硬凑会扭曲分布，应回到 rules.py 重调币表。"""
    modes = compute_natural_par(rules)["modes"]
    bad = [f"{m} {d['capped_rtp']*100:.2f}%" for m, d in modes.items() if not 0.93 <= d["capped_rtp"] <= 0.98]
    if bad:
        raise SystemExit(
            "未修改任何文件：新规则的自然 RTP 超出可配平范围（93%~98%）：" + "，".join(bad)
            + "。请先在 rules.py 调整币值权重或落币概率，让自然 RTP 回到 96% 附近。"
        )


def _find_header_col(ws, row: int, keyword: str) -> int:
    for c in range(1, ws.max_column + 1):
        val = ws.cell(row, c).value
        if isinstance(val, str) and keyword in val.replace("\n", ""):
            return c
    raise ValueError(f"{ws.title} 第 {row} 行未找到表头包含 '{keyword}' 的列")


def _find_table_headers(ws) -> Tuple[int, int]:
    """按「箱号」标记定位表 1 与表 2 的表头行号，不写死行号。"""
    hdr_rows: List[int] = []
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column + 1, 6)):
            v = ws.cell(r, c).value
            if isinstance(v, str) and v.strip() == "箱号":
                hdr_rows.append(r)
                break
    if len(hdr_rows) < 2:
        raise ValueError(f"{ws.title} 未找到两个包含 '箱号' 的表头行（实际找到 {len(hdr_rows)}）")
    return hdr_rows[0], hdr_rows[1]


def _read_weight_column(ws, r0: int, col: int, n_bins: int, total: int, where: str) -> Tuple[List[int], List[str]]:
    """读取一列权重；不四舍五入、不归一化，任何不合规都作为错误返回。"""
    errs: List[str] = []
    out: List[int] = []
    for i in range(n_bins):
        v = ws.cell(r0 + i, col).value
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or v <= 0:
            errs.append(f"{where} 第 {r0 + i} 行：权重必须是正整数，当前为 {v!r}")
            continue
        out.append(int(v))
    if not errs and sum(out) != total:
        errs.append(f"{where}：权重总和为 {sum(out):,}，应为 {total:,}（差 {sum(out) - total:+,}）")
    return out, errs


def cmd_sync_excel(root: Path, rtp_tol_bp: float = 1.5) -> None:
    """先校验全部 16 列，全部通过才写盘；有任何一处不合规则整体不写。"""
    p = _paths(root)
    manifest = json.loads(p["manifest"].read_text(encoding="utf-8"))
    wb = openpyxl.load_workbook(p["tonality_xlsx"], data_only=False)
    profiles: Dict[str, AnchorProfile] = {
        pid: AnchorProfile.load_json(p["weights_dir"] / f"{pid}.json") for pid in PROFILE_ORDER
    }

    errors: List[str] = []
    logs: List[str] = []
    for mode in MODE_ORDER:
        ws = wb[DIST_SHEET_NAMES[mode]]
        bins = manifest["modes"][mode.value]["bins"]
        n_bins = len(bins)
        t1_hdr, t2_hdr = _find_table_headers(ws)
        t1_start = t1_hdr + 1
        t2_start = t2_hdr + 1
        col_map = {
            "rtp_940": (t2_start, _find_header_col(ws, t2_hdr, "94.0%权重")),
            "rtp_960_high_vol": (t1_start, _find_header_col(ws, t1_hdr, "整数权重")),
            "rtp_960_high_hit": (t2_start, _find_header_col(ws, t2_hdr, "96.0%高命中权重")),
            "rtp_970": (t2_start, _find_header_col(ws, t2_hdr, "97.0%权重")),
        }
        for pid in PROFILE_ORDER:
            r0, c_idx = col_map[pid]
            where = f"{DIST_SHEET_NAMES[mode]} / {profiles[pid].name}"
            w_ints, errs = _read_weight_column(ws, r0, c_idx, n_bins, expected_weight_total(mode), where)
            if errs:
                errors.extend(errs)
                continue
            tot = sum(w_ints)
            new_probs = [x / tot for x in w_ints]
            metrics = compute_mode_metrics_from_probs(new_probs, bins)
            off_bp = (metrics["expected_rtp"] - profiles[pid].target_rtp) * 10_000
            if abs(off_bp) > rtp_tol_bp:
                errors.append(
                    f"{where}：RTP 为 {metrics['expected_rtp']*100:.3f}%，偏离目标 {profiles[pid].target_rtp*100:.2f}% "
                    f"{off_bp:+.1f}bp（允许 ±{rtp_tol_bp:g}bp）"
                )
                continue
            old_rtp = profiles[pid].modes[mode.value]["expected_rtp"]
            profiles[pid].modes[mode.value] = {"weights": w_ints, "total_weight": tot, "probs": new_probs, **metrics}
            logs.append(
                f"  同步 {pid:18s} {mode.value:9s} | 总权重={tot:,} | RTP: {old_rtp*100:.2f}% -> {metrics['expected_rtp']*100:.2f}% "
                f"| 命中率={metrics['hit_rate']*100:.2f}%"
            )

    if errors:
        raise SystemExit(
            "未写入任何文件，请先修正以下问题：\n  - " + "\n  - ".join(errors)
            + "\n提示：rebalance 可自动配平到目标 RTP；确需放宽偏差时用 --rtp-tol-bp。"
        )
    for pid, prof in profiles.items():
        prof.save_json(p["weights_dir"] / f"{pid}.json")
    _register_profiles(p, manifest, profiles)
    _export_preview_data(manifest, profiles, p["preview_js"], gvpool_path=p["gvpool"])
    print("\n".join(logs))
    print("同步完成：权重、登记指纹与 preview 数据已更新，结果池未变。验收报告仍是旧权重的结果，请再跑一次 verify。")


def cmd_rebalance(root: Path, base_id: str, target_rtp: float, target_hit: Optional[float], out_path: Path) -> None:
    p = _paths(root)
    manifest = json.loads(p["manifest"].read_text(encoding="utf-8"))
    base_prof = AnchorProfile.load_json(p["weights_dir"] / f"{base_id}.json")
    modes_new: Dict[str, Dict[str, Any]] = {}
    for mode in MODE_ORDER:
        mb = manifest["modes"][mode.value]["bins"]
        bp = base_prof.modes[mode.value]["probs"]
        hit_req = target_hit if mode == BetMode.NORMAL else None
        tot_w = 100_000 if mode in (BetMode.NORMAL, BetMode.ANTE) else 10_000
        modes_new[mode.value] = solve_mode_anchor_weights(
            mb, target_rtp, base_probs=bp, target_hit_rate=hit_req, total_weight=tot_w
        )
    new_prof = AnchorProfile(
        profile_id=out_path.stem,
        name=f"定制档 {target_rtp*100:.2f}%" + (f" / 命中{target_hit*100:.1f}%" if target_hit else ""),
        target_rtp=target_rtp,
        style="客户定制配平",
        notes=f"基于 {base_id} 在共享池上重配生成，无需重采池。",
        modes=modes_new,
    )
    new_prof.save_json(out_path)
    nm = new_prof.modes["NORMAL"]
    print(
        f"已导出定制权重 {out_path} | NORMAL RTP={nm['expected_rtp']*100:.3f}% "
        f"| 命中率={nm['hit_rate']*100:.2f}% | Vault={nm['vault_rate']*100:.3f}% | SD={nm['sd']:.2f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="黄金金库 3×3 B2B 数值交付工作流")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build", help="建池、配平 4 档权重、跑全套验收并导出 preview")
    pb.add_argument("--draws", type=int, default=200_000_000)

    ps = sub.add_parser("sync-excel", help="校验并回写《1_调性设计与分布表.xlsx》的绿底整数权重")
    ps.add_argument("--rtp-tol-bp", type=float, default=1.5, help="允许偏离目标 RTP 的基点数（默认 1.5）")

    pr = sub.add_parser("rebalance", help="同池重配新 RTP / 命中率（无需重建池）")
    pr.add_argument("--base", default="rtp_960_high_vol")
    pr.add_argument("--target-rtp", type=float, required=True)
    pr.add_argument("--target-hit", type=float, default=None)
    pr.add_argument("--out", required=True)

    pt = sub.add_parser("tune-rules", help="小幅修改奖池倍率或封顶，先检查自然 RTP，再重采池并验收")
    pt.add_argument("--mini", type=int, default=None)
    pt.add_argument("--minor", type=int, default=None)
    pt.add_argument("--major", type=int, default=None)
    pt.add_argument("--grand", type=int, default=None)
    pt.add_argument("--max-win", type=int, default=None)
    pt.add_argument("--draws", type=int, default=200_000_000)

    pv = sub.add_parser("verify", help="仅重新生成《4_验收与RNG送审报告.xlsx》")
    pv.add_argument("--draws", type=int, default=200_000_000)

    sub.add_parser("export-preview", help="分位分层抽样导出 preview/preview_data.js（120 条/箱）")

    args = parser.parse_args()
    root = _repo_root()
    p = _paths(root)

    if args.cmd == "build":
        cmd_build(root, draws=args.draws)
    elif args.cmd == "sync-excel":
        cmd_sync_excel(root, args.rtp_tol_bp)
    elif args.cmd == "rebalance":
        cmd_rebalance(root, args.base, args.target_rtp, args.target_hit, Path(args.out))
    elif args.cmd == "tune-rules":
        new_rules = apply_rule_overrides(
            default_rules(), mini=args.mini, minor=args.minor, major=args.major, grand=args.grand, max_win_cap=args.max_win
        )
        _check_tunable(new_rules)
        cmd_build(root, rules=new_rules, draws=args.draws)
    elif args.cmd == "verify":
        manifest = json.loads(p["manifest"].read_text(encoding="utf-8"))
        profiles = {pid: AnchorProfile.load_json(p["weights_dir"] / f"{pid}.json") for pid in PROFILE_ORDER}
        _run_verification_report(p, manifest, profiles, args.draws)
    elif args.cmd == "export-preview":
        manifest = json.loads(p["manifest"].read_text(encoding="utf-8"))
        profiles = {pid: AnchorProfile.load_json(p["weights_dir"] / f"{pid}.json") for pid in PROFILE_ORDER}
        _export_preview_data(manifest, profiles, p["preview_js"], gvpool_path=p["gvpool"])
        print(f"已导出 {p['preview_js']} ({p['preview_js'].stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
