from __future__ import annotations

"""精确解析 PAR 引擎：64³ 基础盘枚举 + 3 状态 (k=1,2,3) DAG 吸收马尔可夫链 DP。

输出全 4 模式的唯一理论真源：
- 精确未封顶 / 封顶后 RTP、Max Win 封顶截断损失与触发概率 P(cap)
- 基于期望线性性的 4 档 Jackpot (MINI/MINOR/MAJOR/GRAND) 精确 RTP 归因
- 标准 8 档赢分分布（含 LDW 以赢掩输、Big / Mega / Epic Win）
- 单次 spin SD、VI(90%/95%)、Skewness 与多样本量收敛标准误差表
"""

from math import comb, sqrt
from typing import Any, Callable, Dict, List, Sequence, Tuple

import numpy as np

from .rules import BetMode, GameRules, MODE_ORDER, SYMBOL_COIN, SYMBOL_COLLECT

WIN_TIERS: Tuple[Tuple[str, float, float], ...] = (
    ("0× (空转)", 0.0, 0.0),
    ("(0, 1×) LDW 以赢掩输", 0.0, 1.0),
    ("[1×, 5×) 小赢", 1.0, 5.0),
    ("[5×, 20×) 中赢", 5.0, 20.0),
    ("[20×, 50×) Big Win", 20.0, 50.0),
    ("[50×, 100×) Mega Win", 50.0, 100.0),
    ("[100×, 500×) Epic Win", 100.0, 500.0),
    ("≥500× 传奇/封顶", 500.0, float("inf")),
)

CI_SAMPLE_SIZES: Tuple[int, ...] = (10_000, 100_000, 1_000_000, 10_000_000, 200_000_000)


def _strip_window_dist(strip: Tuple[int, ...], sym: int) -> np.ndarray:
    n = len(strip)
    dist = np.zeros(4, dtype=np.float64)
    for stop in range(n):
        cnt = (
            (1 if strip[stop] == sym else 0)
            + (1 if strip[(stop + 1) % n] == sym else 0)
            + (1 if strip[(stop + 2) % n] == sym else 0)
        )
        dist[cnt] += 1.0 / n
    return dist


def _coin_sum_pmfs(
    coin_values: Sequence[int],
    probs: np.ndarray,
    max_coins: int,
    cap: int,
) -> np.ndarray:
    """精确卷积 0..max_coins 枚金币面值之和的截断分布（索引 cap 代表 >= cap）。"""
    pmf = np.zeros((max_coins + 1, cap + 1), dtype=np.float64)
    pmf[0, 0] = 1.0
    pmf1 = np.zeros(cap + 1, dtype=np.float64)
    for v, p in zip(coin_values, probs):
        pmf1[min(int(v), cap)] += float(p)
    nz1 = np.nonzero(pmf1)[0]
    for c in range(1, max_coins + 1):
        prev = pmf[c - 1]
        cur = np.zeros(cap + 1, dtype=np.float64)
        for v in nz1:
            pv = pmf1[v]
            if v == 0:
                cur += prev * pv
            else:
                cur[v:cap] += prev[: cap - v] * pv
                cur[cap] += prev[cap - v :].sum() * pv
        pmf[c] = cur
    return pmf


def solve_vault_markov(
    coin_values: Sequence[int],
    weights: Sequence[int],
    p_coin: Tuple[int, int],
    p_col: Tuple[int, int],
    cap: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, Callable[[np.ndarray], np.ndarray]]:
    """求解 Vault Hold & Win 的 3 状态 (k=1,2,3) DAG 吸收马尔可夫链。

    返回:
      - uncapped_ev[k]: 从初始收集数 k 出发、不含初始触发局金币的未封顶 Vault 期望赢分 (B)
      - exp_steps[k]: 从初始收集数 k 出发的 Vault 期望重转步数
      - exp_eff_coins[k]: 经收集乘倍加权的期望有效抽币次数 E[Σ k_t * C_t]（供 4 档 JP 精确线性归因）
      - run_capped_pmf(init_dist): 输入 (4, cap+1) 初始分布，返回严格无环前向扫描的精确封顶 PMF
    """
    vals = np.array(coin_values, dtype=np.int64)
    w = np.array(weights, dtype=np.float64)
    probs = w / w.sum()
    e_coin = float(np.dot(vals, probs))
    pc = p_coin[0] / p_coin[1]
    pk = p_col[0] / p_col[1]

    s_pmf = _coin_sum_pmfs(coin_values, probs, 6, cap)
    p_c = np.array([comb(6, c) * (pc ** c) * ((1.0 - pc) ** (6 - c)) for c in range(7)], dtype=np.float64)

    uncapped_ev = np.zeros(4, dtype=np.float64)
    exp_steps = np.zeros(4, dtype=np.float64)
    exp_eff_coins = np.zeros(4, dtype=np.float64)

    for k in (3, 2, 1):
        rem = 3 - k
        p_m = [comb(rem, m) * (pk ** m) * ((1.0 - pk) ** (rem - m)) for m in range(rem + 1)]
        q0 = p_c[0] * p_m[0]
        p_res = 1.0 - (q0 ** 3)
        e_tries = 1.0 + q0 + q0 * q0
        p_self = ((1.0 - p_c[0]) * p_m[0] / (1.0 - q0)) * p_res

        imm_eff = 0.0
        next_steps = 0.0
        next_eff = 0.0
        for m in range(rem + 1):
            for c in range(7):
                if m == 0 and c == 0:
                    continue
                tr = (p_m[m] * p_c[c] / (1.0 - q0)) * p_res
                imm_eff += tr * (k + m) * c
                if m > 0:
                    next_steps += tr * exp_steps[k + m]
                    next_eff += tr * exp_eff_coins[k + m]

        exp_steps[k] = (e_tries + next_steps) / (1.0 - p_self)
        exp_eff_coins[k] = (imm_eff + next_eff) / (1.0 - p_self)
        uncapped_ev[k] = exp_eff_coins[k] * e_coin

    def run_capped_pmf(init_dist: np.ndarray) -> np.ndarray:
        dist = init_dist.copy()
        absorbed = np.zeros(cap + 1, dtype=np.float64)
        absorbed[cap] += dist[1:, cap].sum()
        dist[1:, cap] = 0.0

        for k in (1, 2, 3):
            rem = 3 - k
            p_m = [comb(rem, m) * (pk ** m) * ((1.0 - pk) ** (rem - m)) for m in range(rem + 1)]
            q0 = p_c[0] * p_m[0]
            p_abs = q0 ** 3
            p_res = 1.0 - p_abs
            scale = p_res / (1.0 - q0)

            gain_m0 = np.zeros(cap + 1, dtype=np.float64)
            for c in range(1, 7):
                wt = scale * p_m[0] * p_c[c]
                for s_val in np.nonzero(s_pmf[c])[0]:
                    gain_m0[min(cap, int(k * s_val))] += wt * s_pmf[c, s_val]
            nz_m0 = np.nonzero(gain_m0)[0]
            vals_m0 = gain_m0[nz_m0]

            up_kernels: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
            for m in range(1, rem + 1):
                kp = k + m
                gk = np.zeros(cap + 1, dtype=np.float64)
                for c in range(7):
                    wt = scale * p_m[m] * p_c[c]
                    for s_val in np.nonzero(s_pmf[c])[0]:
                        gk[min(cap, int(kp * s_val))] += wt * s_pmf[c, s_val]
                nz_u = np.nonzero(gk)[0]
                up_kernels[kp] = (nz_u, gk[nz_u])

            dk = dist[k]
            for w_idx in range(cap):
                mass = dk[w_idx]
                if mass < 1e-18:
                    continue
                absorbed[w_idx] += mass * p_abs
                t_self = w_idx + nz_m0
                in_b = t_self < cap
                dk[t_self[in_b]] += mass * vals_m0[in_b]
                if not np.all(in_b):
                    absorbed[cap] += mass * vals_m0[~in_b].sum()
                for kp, (nz_u, vu) in up_kernels.items():
                    t_up = w_idx + nz_u
                    in_bu = t_up < cap
                    dist[kp, t_up[in_bu]] += mass * vu[in_bu]
                    if not np.all(in_bu):
                        absorbed[cap] += mass * vu[~in_bu].sum()

        return absorbed

    return uncapped_ev, exp_steps, exp_eff_coins, run_capped_pmf


def _build_jp_breakdown(
    rules: GameRules,
    base_eff_coins: float,
    vault_eff_coins: float,
    vault_probs: np.ndarray,
    cost: float,
    cap_rtp_loss: float,
    use_super_base_table: bool = False,
) -> Dict[str, float]:
    """用期望线性性精确拆分普通币与 4 档 Jackpot 的未封顶 RTP 贡献，满足守恒式。"""
    vals = np.array(rules.coin_values, dtype=np.float64)
    bw = np.array(rules.super_coin_weights if use_super_base_table else rules.base_coin_weights, dtype=np.float64)
    bp = bw / bw.sum()
    vp = vault_probs / vault_probs.sum()

    jp_val_to_name = {int(v): k for k, v in rules.jackpot_values.items()}
    contrib: Dict[str, float] = {
        "regular_coins": 0.0,
        "MINI": 0.0,
        "MINOR": 0.0,
        "MAJOR": 0.0,
        "GRAND": 0.0,
    }
    for idx, val in enumerate(vals):
        ev_b = base_eff_coins * bp[idx] * val + vault_eff_coins * vp[idx] * val
        key = jp_val_to_name.get(int(val), "regular_coins")
        contrib[key] += float(ev_b / cost)

    jp_tot = contrib["MINI"] + contrib["MINOR"] + contrib["MAJOR"] + contrib["GRAND"]
    contrib["jp_total_rtp"] = jp_tot
    contrib["cap_rtp_loss"] = cap_rtp_loss
    return contrib


def _build_win_tiers(pmf: np.ndarray, cost: float) -> List[Dict[str, Any]]:
    ws = np.arange(pmf.shape[0], dtype=np.float64)
    ratios = ws / cost
    out: List[Dict[str, Any]] = []
    for label, lo, hi in WIN_TIERS:
        if lo == 0.0 and hi == 0.0:
            mask = ws == 0
        elif lo == 0.0 and hi == 1.0:
            mask = (ws > 0) & (ratios < 1.0)
        elif hi == float("inf"):
            mask = ratios >= lo
        else:
            mask = (ratios >= lo) & (ratios < hi)
        prob = float(pmf[mask].sum())
        rtp_c = float(np.dot(pmf[mask], ratios[mask]))
        out.append({"label": label, "prob": prob, "rtp": rtp_c})
    return out


def _build_ci_table(sd: float) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for n in CI_SAMPLE_SIZES:
        se = sd / sqrt(n)
        rows.append({"n": n, "se": se, "half_width_95": 1.96 * se})
    return rows


def compute_natural_par(rules: GameRules) -> Dict[str, Any]:
    """计算 4 模式的完整精确自然 PAR Sheet（零蒙特卡洛误差）。"""
    cap = rules.max_win_cap
    vals = np.array(rules.coin_values, dtype=np.float64)

    bw = np.array(rules.base_coin_weights, dtype=np.float64)
    bp = bw / bw.sum()
    e_base = float(np.dot(vals, bp))

    vw = np.array(rules.vault_coin_weights, dtype=np.float64)
    sw = np.array(rules.super_coin_weights, dtype=np.float64)
    sp = sw / sw.sum()
    e_super = float(np.dot(vals, sp))

    s_base = _coin_sum_pmfs(rules.coin_values, bp, 6, cap)
    s_super = _coin_sum_pmfs(rules.coin_values, sp, 4, cap)

    uv_ev, v_steps, v_eff, run_v = solve_vault_markov(
        rules.coin_values, rules.vault_coin_weights, rules.p_coin_vault, rules.p_col_vault, cap
    )
    us_ev, s_steps, s_eff, run_s = solve_vault_markov(
        rules.coin_values, rules.super_coin_weights, rules.p_coin_super, rules.p_col_super, cap
    )

    p1 = _strip_window_dist(rules.reel1_norm, SYMBOL_COIN)
    p2 = _strip_window_dist(rules.reel2_norm, SYMBOL_COLLECT)
    p3n = _strip_window_dist(rules.reel3_norm, SYMBOL_COIN)
    p3a = _strip_window_dist(rules.reel3_ante, SYMBOL_COIN)

    ws = np.arange(cap + 1, dtype=np.float64)
    modes_out: Dict[str, Any] = {}

    def _finalize(
        pmf: np.ndarray,
        base_pmf: np.ndarray,
        vault_pmf: np.ndarray,
        uncapped_rtp: float,
        hit_rate: float,
        vault_rate: float,
        avg_steps: float,
        cost: float,
        jp_breakdown: Dict[str, float],
    ) -> Dict[str, Any]:
        ratios = ws / cost
        capped_rtp = float(np.dot(pmf, ratios))
        base_rtp = float(np.dot(base_pmf, ratios))
        vault_rtp = float(np.dot(vault_pmf, ratios))
        ex2 = float(np.dot(pmf, ratios * ratios))
        ex3 = float(np.dot(pmf, ratios * ratios * ratios))
        sd = float(sqrt(max(ex2 - capped_rtp * capped_rtp, 0.0)))
        mu3 = ex3 - 3.0 * capped_rtp * ex2 + 2.0 * (capped_rtp ** 3)
        skew = float(mu3 / (sd ** 3)) if sd > 1e-12 else 0.0
        p_cap = float(pmf[cap])
        ldw_rate = float(pmf[(ws > 0) & (ratios < 1.0)].sum())
        return {
            "cost": cost,
            "capped_rtp": capped_rtp,
            "uncapped_rtp": uncapped_rtp,
            "cap_rtp_loss": uncapped_rtp - capped_rtp,
            "base_rtp": base_rtp,
            "vault_rtp": vault_rtp,
            "hit_rate": hit_rate,
            "vault_rate": vault_rate,
            "vault_mean_b": (vault_rtp * cost / vault_rate) if vault_rate > 0 else 0.0,
            "avg_steps": avg_steps,
            "sd": sd,
            "vi_90": 1.645 * sd,
            "vi_95": 1.96 * sd,
            "skew": skew,
            "p_cap": p_cap,
            "cap_freq_spins": (1.0 / p_cap) if p_cap > 0 else None,
            "ldw_rate": ldw_rate,
            "ldw_share_of_hits": (ldw_rate / hit_rate) if hit_rate > 0 else 0.0,
            "jp_breakdown": jp_breakdown,
            "win_tiers": _build_win_tiers(pmf, cost),
            "ci_table": _build_ci_table(sd),
        }

    for mode, p3, pb_pair in (
        (BetMode.NORMAL, p3n, rules.p_blitz_norm),
        (BetMode.ANTE, p3a, rules.p_blitz_ante),
    ):
        cost = rules.cost_float(mode)
        pb = pb_pair[0] / pb_pair[1]
        init_v = np.zeros((4, cap + 1), dtype=np.float64)
        base_pmf = np.zeros(cap + 1, dtype=np.float64)
        base_eff_c = 0.0
        vault_eff_c = 0.0
        weighted_steps = 0.0
        hit_p = 0.0
        vault_p = 0.0

        for n1 in range(4):
            if p1[n1] == 0.0:
                continue
            for n2 in range(4):
                if p2[n2] == 0.0:
                    continue
                for n3 in range(4):
                    if p3[n3] == 0.0:
                        continue
                    pr = float(p1[n1] * p2[n2] * p3[n3])
                    if n1 >= 1 and n2 >= 1 and n3 >= 1:
                        vault_p += pr
                        hit_p += pr
                        m = n1 + n3
                        base_eff_c += pr * n2 * m
                        vault_eff_c += pr * v_eff[n2]
                        weighted_steps += pr * v_steps[n2]
                        for s_val in np.nonzero(s_base[m])[0]:
                            init_v[n2, min(cap, int(n2 * s_val))] += pr * s_base[m, s_val]
                    else:
                        if (n1 + n2 + n3) >= 1 and pb > 0.0:
                            p_bl = pr * pb
                            vault_p += p_bl
                            hit_p += p_bl
                            k0 = max(n2, 1)
                            m = max(n1, 1) + max(n3, 1)
                            base_eff_c += p_bl * k0 * m
                            vault_eff_c += p_bl * v_eff[k0]
                            weighted_steps += p_bl * v_steps[k0]
                            for s_val in np.nonzero(s_base[m])[0]:
                                init_v[k0, min(cap, int(k0 * s_val))] += p_bl * s_base[m, s_val]
                            rem_p = pr * (1.0 - pb)
                        else:
                            rem_p = pr
                        if n2 >= 1 and (n1 + n3) >= 1:
                            hit_p += rem_p
                            m = n1 + n3
                            base_eff_c += rem_p * n2 * m
                            for s_val in np.nonzero(s_base[m])[0]:
                                base_pmf[min(cap, int(n2 * s_val))] += rem_p * s_base[m, s_val]
                        else:
                            base_pmf[0] += rem_p

        vault_pmf = run_v(init_v)
        tot_pmf = base_pmf + vault_pmf
        uncapped_rtp = (base_eff_c * e_base + vault_eff_c * float(np.dot(vals, vw / vw.sum()))) / cost
        capped_rtp = float(np.dot(tot_pmf, ws / cost))
        cap_loss = uncapped_rtp - capped_rtp
        jp_bd = _build_jp_breakdown(rules, base_eff_c, vault_eff_c, vw, cost, cap_loss, False)
        modes_out[mode.value] = _finalize(
            tot_pmf, base_pmf, vault_pmf, uncapped_rtp, hit_p, vault_p,
            (weighted_steps / vault_p) if vault_p > 0 else 0.0, cost, jp_bd,
        )

    # BUY_VAULT
    cost_b = rules.cost_float(BetMode.BUY_VAULT)
    init_b = np.zeros((4, cap + 1), dtype=np.float64)
    tw_b = sum(r[3] for r in rules.buy_entry_rows)
    base_eff_b = 0.0
    vault_eff_b = 0.0
    w_steps_b = 0.0
    for n1, n2, n3, rw in rules.buy_entry_rows:
        pr = rw / tw_b
        m = n1 + n3
        base_eff_b += pr * n2 * m
        vault_eff_b += pr * v_eff[n2]
        w_steps_b += pr * v_steps[n2]
        for s_val in np.nonzero(s_base[m])[0]:
            init_b[n2, min(cap, int(n2 * s_val))] += pr * s_base[m, s_val]
    pmf_b = run_v(init_b)
    unc_b = (base_eff_b * e_base + vault_eff_b * float(np.dot(vals, vw / vw.sum()))) / cost_b
    cap_b = float(np.dot(pmf_b, ws / cost_b))
    jp_b = _build_jp_breakdown(rules, base_eff_b, vault_eff_b, vw, cost_b, unc_b - cap_b, False)
    modes_out[BetMode.BUY_VAULT.value] = _finalize(
        pmf_b, np.zeros(cap + 1, dtype=np.float64), pmf_b, unc_b, 1.0, 1.0, w_steps_b, cost_b, jp_b
    )

    # SUPER_BUY
    cost_s = rules.cost_float(BetMode.SUPER_BUY)
    init_s = np.zeros((4, cap + 1), dtype=np.float64)
    tw_s = sum(kv[1] for kv in rules.super_k_weights)
    base_eff_s = 0.0
    vault_eff_s = 0.0
    w_steps_s = 0.0
    for k0, kw in rules.super_k_weights:
        pr = kw / tw_s
        base_eff_s += pr * k0 * 4
        vault_eff_s += pr * s_eff[k0]
        w_steps_s += pr * s_steps[k0]
        for s_val in np.nonzero(s_super[4])[0]:
            init_s[k0, min(cap, int(k0 * s_val))] += pr * s_super[4, s_val]
    pmf_s = run_s(init_s)
    unc_s = (base_eff_s * e_super + vault_eff_s * e_super) / cost_s
    cap_s = float(np.dot(pmf_s, ws / cost_s))
    jp_s = _build_jp_breakdown(rules, base_eff_s, vault_eff_s, sw, cost_s, unc_s - cap_s, True)
    modes_out[BetMode.SUPER_BUY.value] = _finalize(
        pmf_s, np.zeros(cap + 1, dtype=np.float64), pmf_s, unc_s, 1.0, 1.0, w_steps_s, cost_s, jp_s
    )

    return {
        "method": "64³ 基础盘精确枚举 + 3 状态 (k=1,2,3) DAG 吸收马尔可夫链 DP",
        "rules_hash": rules.rules_hash(),
        "modes": modes_out,
    }
