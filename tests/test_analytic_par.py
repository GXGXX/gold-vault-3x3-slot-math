from __future__ import annotations

"""精确解析 PAR 引擎（64³ 枚举 + 3 状态 DAG 吸收马尔可夫链）守恒与直跑交叉验证。"""

from math import sqrt

import pytest

from gold_vault.analytic import compute_natural_par
from gold_vault.logic import replay
from gold_vault.rules import BetMode, MODE_ORDER, apply_rule_overrides, default_rules
from gold_vault.workflow import _check_tunable


def test_natural_par_four_modes_near_96_and_conservation() -> None:
    rules = default_rules()
    par = compute_natural_par(rules)
    for mode in MODE_ORDER:
        d = par["modes"][mode.value]
        assert 0.945 <= d["capped_rtp"] <= 0.970, f"{mode.value} 自然封顶 RTP 异常: {d['capped_rtp']}"
        assert d["cap_rtp_loss"] >= 0.0
        assert d["uncapped_rtp"] >= d["capped_rtp"]

        # 精确奖池归因守恒：普通币 + 4 档 JP - 封顶截断损失 == 封顶后总 RTP
        jp = d["jp_breakdown"]
        reconstructed = jp["regular_coins"] + jp["MINI"] + jp["MINOR"] + jp["MAJOR"] + jp["GRAND"] - jp["cap_rtp_loss"]
        assert abs(reconstructed - d["capped_rtp"]) < 1e-10, f"{mode.value} 归因不守恒: {reconstructed} vs {d['capped_rtp']}"

        # 8 档赢分分布守恒
        p_sum = sum(t["prob"] for t in d["win_tiers"])
        r_sum = sum(t["rtp"] for t in d["win_tiers"])
        assert abs(p_sum - 1.0) < 1e-10
        assert abs(r_sum - d["capped_rtp"]) < 1e-10

    assert par["modes"]["NORMAL"]["ldw_rate"] == 0.0
    assert par["modes"]["ANTE"]["ldw_rate"] > 0.05


def test_buy_vault_analytic_matches_direct_replay() -> None:
    rules = default_rules()
    par_buy = compute_natural_par(rules)["modes"][BetMode.BUY_VAULT.value]
    n = 40_000
    tot = 0.0
    for s in range(1, n + 1):
        tot += replay(rules, BetMode.BUY_VAULT, 20260000 + s).payout_ratio
    emp = tot / n
    se = par_buy["sd"] / sqrt(n)
    assert abs(emp - par_buy["capped_rtp"]) <= 4.0 * se, f"BUY 直跑={emp:.4f} vs 解析={par_buy['capped_rtp']:.4f}"


def test_tune_rules_refuses_out_of_range_change_before_touching_files() -> None:
    _check_tunable(apply_rule_overrides(default_rules(), mini=20))
    with pytest.raises(SystemExit, match="未修改任何文件"):
        _check_tunable(apply_rule_overrides(default_rules(), grand=2000, max_win_cap=10_000))
