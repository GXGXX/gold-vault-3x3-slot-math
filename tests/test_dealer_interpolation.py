from __future__ import annotations

"""发牌器：整数权重、辖区门禁（默认拒绝）、结果池防篡改、插值与重播。"""

import json
from pathlib import Path
import shutil
from typing import Dict

import pytest

from gold_vault.dealer import BASE_WEIGHT_TOTAL, BUY_WEIGHT_TOTAL, ResultSetDealer
from gold_vault.rng import DeterministicRNG
from gold_vault.rules import BetMode, JURISDICTION_POLICIES, Jurisdiction, MODE_ORDER
from gold_vault.workflow import cmd_rebalance

ROOT = Path(__file__).resolve().parents[1]
GVPOOL = ROOT / "deliverables" / "3_结果池" / "gold_vault_pool.gvpool"
MANIFEST = ROOT / "deliverables" / "3_结果池" / "pool_manifest.json"
WEIGHTS = ROOT / "deliverables" / "2_权重配置"
B2B = JURISDICTION_POLICIES[Jurisdiction.B2B_UNRESTRICTED]
UKGC = JURISDICTION_POLICIES[Jurisdiction.UKGC]


def test_four_profiles_exact_weights_rtp_and_high_hit_pareto() -> None:
    dealer = ResultSetDealer(GVPOOL, MANIFEST, WEIGHTS)
    for pid, prof in dealer.profiles.items():
        for mode in MODE_ORDER:
            md = prof.modes[mode.value]
            expected_tot = BASE_WEIGHT_TOTAL if mode in (BetMode.NORMAL, BetMode.ANTE) else BUY_WEIGHT_TOTAL
            assert sum(md["weights"]) == expected_tot, f"{pid} {mode.value} 权重和异常: {sum(md['weights'])}"
            assert md["total_weight"] == expected_tot
            assert abs(md["expected_rtp"] - prof.target_rtp) <= 1.5e-4, f"{pid} {mode.value}: {md['expected_rtp']}"

    hv = dealer.profiles["rtp_960_high_vol"].modes["NORMAL"]
    hh = dealer.profiles["rtp_960_high_hit"].modes["NORMAL"]
    assert abs(hv["expected_rtp"] - hh["expected_rtp"]) < 1e-4
    assert hh["hit_rate"] - hv["hit_rate"] >= 0.075
    assert hh["sd"] < hv["sd"]
    assert hh["skew"] <= hv["skew"], f"高命中偏度未降低: hh={hh['skew']:.2f} vs hv={hv['skew']:.2f}"

    # 四档 × 一般押注/加强注：自然触发的 Vault 均倍与本档 75× 购买期望相差不超过 6%
    for pid, prof in dealer.profiles.items():
        buy_mean = prof.modes["BUY_VAULT"]["expected_rtp"] * 75.0
        for mode, cost in (("NORMAL", 1.0), ("ANTE", 1.5)):
            md = prof.modes[mode]
            v_mean = md["vault_rtp"] / md["vault_rate"] * cost
            assert abs(v_mean / buy_mean - 1.0) <= 0.06, f"{pid} {mode} Vault={v_mean:.2f}B vs Buy={buy_mean:.2f}B"


def test_higher_rtp_never_plays_worse() -> None:
    """RTP 越高，购买亏本率必须越低，加强注的命中率与多收集占比必须越高，不允许档位倒挂。"""
    dealer = ResultSetDealer(GVPOOL, MANIFEST, WEIGHTS)
    ladder = [dealer.profiles[pid].modes for pid in ("rtp_940", "rtp_960_high_vol", "rtp_970")]
    for mode in ("BUY_VAULT", "SUPER_BUY"):
        loss = [sum(m[mode]["probs"][:2]) for m in ladder]
        assert loss[0] > loss[1] > loss[2], f"{mode} 亏本率倒挂：{loss}"
    for pick in (lambda m: m["ANTE"]["hit_rate"], lambda m: m["ANTE"]["probs"][5]):
        vals = [pick(m) for m in ladder]
        assert vals[0] < vals[1] < vals[2], f"加强注倒挂：{vals}"

    hv, hh = (dealer.profiles[p].modes["ANTE"] for p in ("rtp_960_high_vol", "rtp_960_high_hit"))
    assert hh["hit_rate"] - hv["hit_rate"] > 0.06 and hh["sd"] < 0.65 * hv["sd"]


def test_jurisdiction_policies_enforced() -> None:
    dealer = ResultSetDealer(GVPOOL, MANIFEST, WEIGHTS)
    rng = DeterministicRNG(20269999)

    ukgc = JURISDICTION_POLICIES[Jurisdiction.UKGC]
    with pytest.raises(PermissionError):
        dealer.deal(BetMode.BUY_VAULT, "rtp_960_high_vol", rng, policy=ukgc)
    with pytest.raises(PermissionError):
        dealer.deal(BetMode.SUPER_BUY, "rtp_960_high_vol", rng, policy=ukgc)
    with pytest.raises(PermissionError):
        dealer.deal(BetMode.NORMAL, 0.955, rng, policy=ukgc)
    assert dealer.deal(BetMode.NORMAL, "rtp_960_high_vol", rng, policy=ukgc).anchor_used == "rtp_960_high_vol"

    mga = JURISDICTION_POLICIES[Jurisdiction.MGA_REGULATED]
    assert dealer.deal(BetMode.BUY_VAULT, "rtp_960_high_vol", rng, policy=mga).mode == BetMode.BUY_VAULT
    with pytest.raises(PermissionError):
        dealer.deal(BetMode.NORMAL, 0.955, rng, policy=mga)

    b2b = JURISDICTION_POLICIES[Jurisdiction.B2B_UNRESTRICTED]
    assert dealer.deal(BetMode.NORMAL, 0.955, rng, policy=b2b).anchor_used in {"rtp_940", "rtp_960_high_vol"}


def test_deal_and_replay_exact_match_including_955_interpolation() -> None:
    dealer = ResultSetDealer(GVPOOL, MANIFEST, WEIGHTS)
    rng = DeterministicRNG(20268888)
    used_anchors = set()
    for _ in range(120):
        t = dealer.deal(BetMode.NORMAL, 0.955, rng, policy=B2B)
        used_anchors.add(t.anchor_used)
        out = dealer.replay(t.mode, t.seed, trace=True)
        assert (out.payout_num, out.payout_den) == (t.payout_num, t.payout_den)
        assert out.bin_idx == t.bin_idx
    assert used_anchors == {"rtp_940", "rtp_960_high_vol"}


def test_rebalance_cli_generates_custom_profile(tmp_path: Path) -> None:
    out = tmp_path / "custom_hit22.json"
    cmd_rebalance(ROOT, "rtp_960_high_vol", 0.960, 0.22, out)
    assert out.exists()
    d = json.loads(out.read_text(encoding="utf-8"))
    nm = d["modes"]["NORMAL"]
    assert nm["total_weight"] == BASE_WEIGHT_TOTAL
    assert abs(nm["expected_rtp"] - 0.960) < 1e-4
    assert abs(nm["hit_rate"] - 0.22) < 1e-3


def _copy_pack(tmp_path: Path) -> Dict[str, Path]:
    out = {"pool": tmp_path / GVPOOL.name, "manifest": tmp_path / MANIFEST.name, "weights": tmp_path / "weights"}
    shutil.copy(GVPOOL, out["pool"])
    shutil.copy(MANIFEST, out["manifest"])
    shutil.copytree(WEIGHTS, out["weights"])
    return out


def test_deal_requires_policy() -> None:
    dealer = ResultSetDealer(GVPOOL, MANIFEST, WEIGHTS)
    with pytest.raises(TypeError):
        dealer.deal(BetMode.NORMAL, "rtp_960_high_vol", DeterministicRNG(1))  # type: ignore[call-arg]


def test_tampered_pool_is_rejected(tmp_path: Path) -> None:
    f = _copy_pack(tmp_path)
    raw = bytearray(f["pool"].read_bytes())
    raw[-60] ^= 1  # 只翻转 1 个比特
    f["pool"].write_bytes(raw)
    with pytest.raises(ValueError, match="SHA-256"):
        ResultSetDealer(f["pool"], f["manifest"], f["weights"])


def test_regulated_policy_rejects_unregistered_or_edited_profile(tmp_path: Path) -> None:
    f = _copy_pack(tmp_path)
    # 1) 新放进来的自定义档位；2) 已登记档位被改了权重
    custom = json.loads((WEIGHTS / "rtp_970.json").read_text(encoding="utf-8"))
    custom["profile_id"] = "custom"
    (f["weights"] / "custom.json").write_text(json.dumps(custom), encoding="utf-8")
    edited = json.loads((WEIGHTS / "rtp_940.json").read_text(encoding="utf-8"))
    w = edited["modes"]["NORMAL"]["weights"]
    w[0], w[10] = w[0] - 1, w[10] + 1
    (f["weights"] / "rtp_940.json").write_text(json.dumps(edited), encoding="utf-8")

    dealer = ResultSetDealer(f["pool"], f["manifest"], f["weights"])
    rng = DeterministicRNG(7)
    for pid in ("custom", "rtp_940"):
        with pytest.raises(PermissionError, match="已登记"):
            dealer.deal(BetMode.NORMAL, pid, rng, policy=UKGC)
        assert dealer.deal(BetMode.NORMAL, pid, rng, policy=B2B).anchor_used == pid
    # 自定义档位不会混进插值梯
    assert [p.profile_id for p in dealer.interp_ladder] == ["rtp_940", "rtp_960_high_vol", "rtp_970"]
