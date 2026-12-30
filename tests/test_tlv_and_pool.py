from __future__ import annotations

"""紧凑二进制 TLV 结果池编解码、SHA-256 与全量抽检重播一致性测试。"""

import hashlib
import json
from pathlib import Path

from gold_vault.logic import replay
from gold_vault.pool_tlv import PoolRecord, RECORD_SIZE, read_gvpool
from gold_vault.rules import GameRules, ID_TO_MODE

ROOT = Path(__file__).resolve().parents[1]
GVPOOL = ROOT / "deliverables" / "3_结果池" / "gold_vault_pool.gvpool"
MANIFEST = ROOT / "deliverables" / "3_结果池" / "pool_manifest.json"


def test_tlv_record_roundtrip_56_bytes() -> None:
    rec = PoolRecord(payout_num=10, payout_den=3, seed=12345678901234567, mode_id=1, bin_idx=4, cond_mask=0x55, vault_steps=11, final_k=2)
    packed = rec.pack()
    assert len(packed) == RECORD_SIZE == 56
    assert PoolRecord.unpack(packed) == rec


def test_pool_hash_and_replay_integrity() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    rules = GameRules.from_dict(manifest["rules"])
    actual_sha = hashlib.sha256(GVPOOL.read_bytes()).hexdigest()
    assert actual_sha == manifest["pool_sha256"]

    h8, records = read_gvpool(GVPOOL)
    assert rules.rules_hash().startswith(h8)
    assert len(records) == manifest["record_count"]

    # 锁定全 4 模式均含真实 5,000B 硬封顶样本
    for m_idx, mode in enumerate((ID_TO_MODE[0], ID_TO_MODE[1], ID_TO_MODE[2], ID_TO_MODE[3])):
        m_info = manifest["modes"][mode.value]
        cost = m_info["cost_num"] / m_info["cost_den"]
        max_w = max(round((r.payout_num / r.payout_den) * cost) for r in records if r.mode_id == m_idx)
        assert max_w == rules.max_win_cap, f"{mode.value} 缺少 5,000B 封顶样本 (max={max_w})"

    # 按步长抽检 600 条跨全模式全分箱记录，逐笔重播必须完全一致
    step = max(1, len(records) // 600)
    for rec in records[::step]:
        mode = ID_TO_MODE[rec.mode_id]
        out = replay(rules, mode, rec.seed)
        assert (out.payout_num, out.payout_den) == (rec.payout_num, rec.payout_den)
        assert out.bin_idx == rec.bin_idx
        assert out.cond_mask == rec.cond_mask
        assert out.vault_steps == rec.vault_steps


def test_preview_quantile_samples_low_drift() -> None:
    p_js = ROOT / "preview" / "preview_data.js"
    txt = p_js.read_text(encoding="utf-8")
    data = json.loads(txt.split("window.GOLD_VAULT_PREVIEW = ", 1)[1].rstrip(";\n"))
    assert data["max_sample_mean_drift"] < 0.02, f"preview 分位抽样漂移过大: {data['max_sample_mean_drift']}"
