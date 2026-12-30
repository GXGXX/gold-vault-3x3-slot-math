from __future__ import annotations

"""唯一开奖真源（Single Source of Truth）：支持离线建池、线上重播、O/X 隔离测试。

返回精确有理数赔率 (payout_num / payout_den，相对当前模式实际下注额)，避免浮点误差进入对账。
"""

from dataclasses import dataclass, field
import itertools
from math import gcd
from typing import List, Optional, Tuple

from .conditions import (
    ROUND_MAX_CAP,
    ROUND_VAULT_BLITZ,
    ROUND_VAULT_JACKPOT,
    ROUND_VAULT_LONG_RUN,
    ROUND_VAULT_NATURAL,
    ROUND_VAULT_UPGRADE,
    SPIN_BASE_COLLECT,
    SPIN_COIN_NO_COLLECT,
    SPIN_MULTI_COLLECT,
    SPIN_R3_TEASE,
    STEP_COIN_DROP,
    STEP_JACKPOT_COIN,
    STEP_NEW_COLLECT,
    classify_bin,
)
from .rng import DeterministicRNG, MASK64, RNGProtocol
from .rules import (
    BetMode,
    FeatureSwitches,
    GameRules,
    SYMBOL_COIN,
    SYMBOL_COLLECT,
)


@dataclass(frozen=True)
class VaultStep:
    step: int
    r_before: int
    r_after: int
    k_before: int
    k_after: int
    new_collectors: int
    coins: Tuple[Tuple[int, int], ...]  # (cell_idx 0..5, coin_val)
    coin_sum: int
    step_win_b: int
    total_win_b: int
    reset: bool
    capped: bool


@dataclass(frozen=True)
class RoundOutcome:
    mode: BetMode
    seed: int
    win_b: int
    payout_num: int     # 精确有理数分子：win_b * cost_den / g
    payout_den: int     # 精确有理数分母：cost_num / g
    bin_idx: int
    cond_mask: int
    is_vault: bool
    is_blitz: bool
    capped: bool
    vault_steps: int
    initial_k: int
    final_k: int
    stops: Tuple[int, int, int] = (-1, -1, -1)
    coins_r1: Tuple[int, ...] = ()
    coins_r3: Tuple[int, ...] = ()
    vault_trace: List[VaultStep] = field(default_factory=list)

    @property
    def payout_ratio(self) -> float:
        return self.payout_num / self.payout_den


def exact_payout_rational(win_b: int, mode: BetMode, rules: GameRules) -> Tuple[int, int]:
    cost_num, cost_den = rules.cost_rational(mode)
    num = win_b * cost_den
    den = cost_num
    g = gcd(num, den)
    return num // g, den // g


def _window_count(strip: Tuple[int, ...], stop: int, sym: int) -> int:
    n = len(strip)
    return (
        (1 if strip[stop] == sym else 0)
        + (1 if strip[(stop + 1) % n] == sym else 0)
        + (1 if strip[(stop + 2) % n] == sym else 0)
    )


def _draw_coin(values: Tuple[int, ...], cum_w: Tuple[int, ...], tot_w: int, rng: RNGProtocol) -> int:
    return values[rng.weighted_index(cum_w, tot_w)]


def _run_vault(
    *,
    init_k: int,
    init_win: int,
    cap: int,
    enable_cap: bool,
    enable_multi: bool,
    coin_values: Tuple[int, ...],
    cum_w: Tuple[int, ...],
    tot_w: int,
    jp_set: set[int],
    p_coin: Tuple[int, int],
    p_col: Tuple[int, int],
    rng: RNGProtocol,
    trace: bool,
) -> Tuple[int, int, int, bool, int, List[VaultStep]]:
    k = init_k
    total_win = min(cap, init_win) if enable_cap else init_win
    capped = enable_cap and init_win >= cap
    r = 3
    steps = 0
    step_mask = 0
    traces: List[VaultStep] = []

    if capped:
        return total_win, steps, k, True, step_mask, traces

    pc_n, pc_d = p_coin
    pk_n, pk_d = p_col

    while r > 0 and (not enable_cap or total_win < cap):
        steps += 1
        r_before = r
        k_before = k
        coin_sum = 0
        coins_here: List[Tuple[int, int]] = []
        has_coin = False

        for cell_idx in range(6):
            if rng.bernoulli(pc_n, pc_d):
                val = _draw_coin(coin_values, cum_w, tot_w, rng)
                coin_sum += val
                has_coin = True
                step_mask |= STEP_COIN_DROP
                if val in jp_set:
                    step_mask |= STEP_JACKPOT_COIN
                if trace:
                    coins_here.append((cell_idx, val))

        mp = 0
        for _ in range(3 - k):
            if rng.bernoulli(pk_n, pk_d):
                mp += 1
        if mp > 0:
            step_mask |= STEP_NEW_COLLECT

        if not has_coin and mp == 0:
            r -= 1
            step_win = 0
            reset = False
        else:
            k += mp
            eff_k = k if enable_multi else 1
            step_win = eff_k * coin_sum
            nw = total_win + step_win
            if enable_cap and nw >= cap:
                total_win = cap
                capped = True
            else:
                total_win = nw
            r = 3
            reset = True

        if trace:
            traces.append(
                VaultStep(
                    step=steps,
                    r_before=r_before,
                    r_after=r,
                    k_before=k_before,
                    k_after=k,
                    new_collectors=mp,
                    coins=tuple(coins_here),
                    coin_sum=coin_sum,
                    step_win_b=step_win,
                    total_win_b=total_win,
                    reset=reset,
                    capped=capped,
                )
            )
        if capped:
            break

    return total_win, steps, k, capped, step_mask, traces


def replay(
    rules: GameRules,
    mode: BetMode,
    seed: int,
    *,
    switches: Optional[FeatureSwitches] = None,
    trace: bool = False,
) -> RoundOutcome:
    """给定规则、模式与 64-bit Seed，确定性地重播整局结果与三层画面条件。"""
    sw = switches if switches is not None else FeatureSwitches()
    s64 = int(seed) & MASK64
    rng = DeterministicRNG(s64)
    jp_set = rules.jackpot_set()
    cap = rules.max_win_cap
    coin_vals = rules.coin_values
    base_cum, base_tot = rules.base_cum_weights()
    vault_cum, vault_tot = rules.vault_cum_weights()
    super_cum, super_tot = rules.super_cum_weights()

    cond_mask = 0

    if mode in (BetMode.NORMAL, BetMode.ANTE):
        r1, r2, r3 = rules.get_strips(mode)
        s1 = rng.rand_below(len(r1))
        s2 = rng.rand_below(len(r2))
        s3 = rng.rand_below(len(r3))
        n1 = _window_count(r1, s1, SYMBOL_COIN)
        n2 = _window_count(r2, s2, SYMBOL_COLLECT)
        n3 = _window_count(r3, s3, SYMBOL_COIN)

        coins_r1 = [_draw_coin(coin_vals, base_cum, base_tot, rng) for _ in range(n1)]
        coins_r3 = [_draw_coin(coin_vals, base_cum, base_tot, rng) for _ in range(n3)]
        coin_sum = sum(coins_r1) + sum(coins_r3)
        if any(v in jp_set for v in coins_r1) or any(v in jp_set for v in coins_r3):
            cond_mask |= STEP_JACKPOT_COIN

        if n2 >= 2:
            cond_mask |= SPIN_MULTI_COLLECT

        if n1 >= 1 and n2 >= 1 and n3 >= 1:
            if not sw.enable_natural_vault:
                eff_k = n2 if sw.enable_multi_collect else 1
                win_b = eff_k * coin_sum if sw.enable_base_collect else 0
                if sw.enable_cap and win_b >= cap:
                    win_b = cap
                    cond_mask |= ROUND_MAX_CAP
                p_num, p_den = exact_payout_rational(win_b, mode, rules)
                b_idx = classify_bin(mode, win_b, False, n2, n2, 0, True, True)
                return RoundOutcome(mode, s64, win_b, p_num, p_den, b_idx, cond_mask, False, False, sw.enable_cap and win_b >= cap, 0, n2, n2, (s1, s2, s3), tuple(coins_r1), tuple(coins_r3))

            eff_k = n2 if sw.enable_multi_collect else 1
            init_win = eff_k * coin_sum
            cond_mask |= ROUND_VAULT_NATURAL
            win_b, v_steps, final_k, capped, step_m, v_trace = _run_vault(
                init_k=n2,
                init_win=init_win,
                cap=cap,
                enable_cap=sw.enable_cap,
                enable_multi=sw.enable_multi_collect,
                coin_values=coin_vals,
                cum_w=vault_cum,
                tot_w=vault_tot,
                jp_set=jp_set,
                p_coin=rules.p_coin_vault,
                p_col=rules.p_col_vault,
                rng=rng,
                trace=trace,
            )
            cond_mask |= step_m
            if final_k > n2:
                cond_mask |= ROUND_VAULT_UPGRADE
            if v_steps >= 10:
                cond_mask |= ROUND_VAULT_LONG_RUN
            if cond_mask & STEP_JACKPOT_COIN:
                cond_mask |= ROUND_VAULT_JACKPOT
            if capped:
                cond_mask |= ROUND_MAX_CAP
            p_num, p_den = exact_payout_rational(win_b, mode, rules)
            b_idx = classify_bin(mode, win_b, True, n2, final_k, v_steps, True, True)
            return RoundOutcome(mode, s64, win_b, p_num, p_den, b_idx, cond_mask, True, False, capped, v_steps, n2, final_k, (s1, s2, s3), tuple(coins_r1), tuple(coins_r3), v_trace)

        if n1 >= 1 and n2 >= 1 and n3 == 0:
            cond_mask |= SPIN_R3_TEASE
        elif n2 == 0 and (n1 >= 1 or n3 >= 1):
            cond_mask |= SPIN_COIN_NO_COLLECT

        if sw.enable_blitz and (n1 + n2 + n3 >= 1):
            pb = rules.p_blitz_norm if mode == BetMode.NORMAL else rules.p_blitz_ante
            if rng.bernoulli(pb[0], pb[1]):
                if n1 == 0:
                    coins_r1.append(_draw_coin(coin_vals, base_cum, base_tot, rng))
                if n3 == 0:
                    coins_r3.append(_draw_coin(coin_vals, base_cum, base_tot, rng))
                if any(v in jp_set for v in coins_r1) or any(v in jp_set for v in coins_r3):
                    cond_mask |= STEP_JACKPOT_COIN
                k_start = max(n2, 1)
                eff_k = k_start if sw.enable_multi_collect else 1
                init_win = eff_k * (sum(coins_r1) + sum(coins_r3))
                cond_mask |= ROUND_VAULT_BLITZ
                win_b, v_steps, final_k, capped, step_m, v_trace = _run_vault(
                    init_k=k_start,
                    init_win=init_win,
                    cap=cap,
                    enable_cap=sw.enable_cap,
                    enable_multi=sw.enable_multi_collect,
                    coin_values=coin_vals,
                    cum_w=vault_cum,
                    tot_w=vault_tot,
                    jp_set=jp_set,
                    p_coin=rules.p_coin_vault,
                    p_col=rules.p_col_vault,
                    rng=rng,
                    trace=trace,
                )
                cond_mask |= step_m
                if final_k > k_start:
                    cond_mask |= ROUND_VAULT_UPGRADE
                if v_steps >= 10:
                    cond_mask |= ROUND_VAULT_LONG_RUN
                if cond_mask & STEP_JACKPOT_COIN:
                    cond_mask |= ROUND_VAULT_JACKPOT
                if capped:
                    cond_mask |= ROUND_MAX_CAP
                p_num, p_den = exact_payout_rational(win_b, mode, rules)
                b_idx = classify_bin(mode, win_b, True, k_start, final_k, v_steps, True, True)
                return RoundOutcome(mode, s64, win_b, p_num, p_den, b_idx, cond_mask, True, True, capped, v_steps, k_start, final_k, (s1, s2, s3), tuple(coins_r1), tuple(coins_r3), v_trace)

        if sw.enable_base_collect and n2 >= 1 and coin_sum > 0:
            eff_k = n2 if sw.enable_multi_collect else 1
            rw = eff_k * coin_sum
            capped = sw.enable_cap and rw >= cap
            win_b = cap if capped else rw
            cond_mask |= SPIN_BASE_COLLECT
            if capped:
                cond_mask |= ROUND_MAX_CAP
            p_num, p_den = exact_payout_rational(win_b, mode, rules)
            b_idx = classify_bin(mode, win_b, False, n2, n2, 0, True, True)
            return RoundOutcome(mode, s64, win_b, p_num, p_den, b_idx, cond_mask, False, False, capped, 0, n2, n2, (s1, s2, s3), tuple(coins_r1), tuple(coins_r3))

        p_num, p_den = 0, 1
        b_idx = classify_bin(mode, 0, False, n2, n2, 0, (n1 + n3) > 0, n2 > 0)
        return RoundOutcome(mode, s64, 0, p_num, p_den, b_idx, cond_mask, False, False, False, 0, n2, n2, (s1, s2, s3), tuple(coins_r1), tuple(coins_r3))

    if mode == BetMode.BUY_VAULT:
        rows = rules.buy_entry_rows
        cum = tuple(itertools.accumulate(r[3] for r in rows))
        n1, n2, n3, _w = rows[rng.weighted_index(cum, cum[-1])]
        coins_r1 = [_draw_coin(coin_vals, base_cum, base_tot, rng) for _ in range(n1)]
        coins_r3 = [_draw_coin(coin_vals, base_cum, base_tot, rng) for _ in range(n3)]
        if any(v in jp_set for v in coins_r1) or any(v in jp_set for v in coins_r3):
            cond_mask |= STEP_JACKPOT_COIN
        if n2 >= 2:
            cond_mask |= SPIN_MULTI_COLLECT
        cond_mask |= ROUND_VAULT_NATURAL
        eff_k = n2 if sw.enable_multi_collect else 1
        init_win = eff_k * (sum(coins_r1) + sum(coins_r3))
        win_b, v_steps, final_k, capped, step_m, v_trace = _run_vault(
            init_k=n2,
            init_win=init_win,
            cap=cap,
            enable_cap=sw.enable_cap,
            enable_multi=sw.enable_multi_collect,
            coin_values=coin_vals,
            cum_w=vault_cum,
            tot_w=vault_tot,
            jp_set=jp_set,
            p_coin=rules.p_coin_vault,
            p_col=rules.p_col_vault,
            rng=rng,
            trace=trace,
        )
        cond_mask |= step_m
        if final_k > n2:
            cond_mask |= ROUND_VAULT_UPGRADE
        if v_steps >= 10:
            cond_mask |= ROUND_VAULT_LONG_RUN
        if cond_mask & STEP_JACKPOT_COIN:
            cond_mask |= ROUND_VAULT_JACKPOT
        if capped:
            cond_mask |= ROUND_MAX_CAP
        p_num, p_den = exact_payout_rational(win_b, mode, rules)
        b_idx = classify_bin(mode, win_b, True, n2, final_k, v_steps, True, True)
        return RoundOutcome(mode, s64, win_b, p_num, p_den, b_idx, cond_mask, True, False, capped, v_steps, n2, final_k, (-1, -1, -1), tuple(coins_r1), tuple(coins_r3), v_trace)

    # SUPER_BUY
    k_items = rules.super_k_weights
    k_cum = tuple(itertools.accumulate(x[1] for x in k_items))
    n2 = k_items[rng.weighted_index(k_cum, k_cum[-1])][0]
    use_cum, use_tot = (super_cum, super_tot) if sw.enable_super_floor else (vault_cum, vault_tot)
    coins_r1 = [_draw_coin(coin_vals, use_cum, use_tot, rng) for _ in range(2)]
    coins_r3 = [_draw_coin(coin_vals, use_cum, use_tot, rng) for _ in range(2)]
    if any(v in jp_set for v in coins_r1) or any(v in jp_set for v in coins_r3):
        cond_mask |= STEP_JACKPOT_COIN
    if n2 >= 2:
        cond_mask |= SPIN_MULTI_COLLECT
    cond_mask |= ROUND_VAULT_NATURAL
    eff_k = n2 if sw.enable_multi_collect else 1
    init_win = eff_k * (sum(coins_r1) + sum(coins_r3))
    win_b, v_steps, final_k, capped, step_m, v_trace = _run_vault(
        init_k=n2,
        init_win=init_win,
        cap=cap,
        enable_cap=sw.enable_cap,
        enable_multi=sw.enable_multi_collect,
        coin_values=coin_vals,
        cum_w=use_cum,
        tot_w=use_tot,
        jp_set=jp_set,
        p_coin=rules.p_coin_super,
        p_col=rules.p_col_super,
        rng=rng,
        trace=trace,
    )
    cond_mask |= step_m
    if final_k > n2:
        cond_mask |= ROUND_VAULT_UPGRADE
    if v_steps >= 10:
        cond_mask |= ROUND_VAULT_LONG_RUN
    if cond_mask & STEP_JACKPOT_COIN:
        cond_mask |= ROUND_VAULT_JACKPOT
    if capped:
        cond_mask |= ROUND_MAX_CAP
    p_num, p_den = exact_payout_rational(win_b, mode, rules)
    b_idx = classify_bin(mode, win_b, True, n2, final_k, v_steps, True, True)
    return RoundOutcome(mode, s64, win_b, p_num, p_den, b_idx, cond_mask, True, False, capped, v_steps, n2, final_k, (-1, -1, -1), tuple(coins_r1), tuple(coins_r3), v_trace)
