from __future__ import annotations

"""README 数字与交付物一致、版本号一致、JS 与 Python 重播一致。"""

import json
from pathlib import Path
import re
import subprocess

import openpyxl
import pytest

import gold_vault
from gold_vault.logic import replay
from gold_vault.rules import GameRules, MODE_ORDER

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "deliverables" / "3_结果池" / "pool_manifest.json"
WEIGHTS = ROOT / "deliverables" / "2_权重配置"
VERIFY = ROOT / "deliverables" / "4_验收与RNG送审报告.xlsx"


@pytest.mark.parametrize("name", ["README.md", "README.en.md"])
def test_readme_numbers_match_artifacts(name: str) -> None:
    """中英文 README 表格里的数字必须与最新交付物一致。"""
    txt = (ROOT / name).read_text(encoding="utf-8")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    prof = {p.stem: json.loads(p.read_text(encoding="utf-8"))["modes"] for p in WEIGHTS.glob("*.json")}

    # 自然 PAR：逐模式核对整行
    for mode in MODE_ORDER:
        d = manifest["natural_par"]["modes"][mode.value]
        hit = "100%" if d["hit_rate"] > 0.9999 else f"{d['hit_rate']*100:.2f}%"
        row = (
            f"| **{d['capped_rtp']*100:.2f}%** | {d['cap_rtp_loss']*100:.3f}% | {hit} | {d['ldw_rate']*100:.2f}% "
            f"| {d['jp_breakdown']['jp_total_rtp']*100:.2f}% | {d['sd']:.2f} | {d['p_cap']:.2e} |"
        )
        assert row in txt, f"{name} 的 {mode.value} 自然 PAR 行应为：{row}"

    # 两种手感 + TOD + GGR
    ws = openpyxl.load_workbook(VERIFY, data_only=True)["TOD体验与重尾风控"]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    expect = [f"{manifest['record_count']:,}", f"{manifest['pool_size_bytes']/1024:,.1f} KB"]
    for pid, label in (("rtp_960_high_vol", "96.00% 高波动版"), ("rtp_960_high_hit", "96.00% 高命中顺滑版")):
        n = prof[pid]["NORMAL"]
        tod = next(r for r in rows if r[1] == label and r[2] == 100)
        ggr = next(r for r in rows if r[1] == label and isinstance(r[2], str) and "/" in r[2])
        expect += [f"{n['hit_rate']*100:.2f}%", f"{n['sd']:.2f}", f"{n['vault_rate']*100:.2f}% / {n['vault_rtp']/n['vault_rate']:.1f}B"]
        expect += [f"{tod[3]*100:.1f}%", f"{tod[5]*100:.1f}%", f"{tod[8]} ", f"−{abs(ggr[5])*100:.2f}%"]
        if pid == "rtp_960_high_vol":
            expect += [f"−{abs(ggr[4])*100:.2f}%", f"−{abs(ggr[6])*100:.2f}%", f"−{abs(ggr[7])*100:.2f}%"]
    # 加强注的两种手感，以及购买亏本率
    a_hv, a_hh = prof["rtp_960_high_vol"]["ANTE"], prof["rtp_960_high_hit"]["ANTE"]
    expect.append(f"{a_hv['hit_rate']*100:.2f}% → {a_hh['hit_rate']*100:.2f}%")
    expect.append(f"{a_hv['sd']:.2f} → {a_hh['sd']:.2f}")
    expect += [f"{sum(prof[p]['BUY_VAULT']['probs'][:2])*100:.1f}%" for p in ("rtp_940", "rtp_970")]
    for item in expect:
        assert item in txt, f"{name} 缺少或未更新：{item}"
    for stale in ("29,600", "1.58 MB", "左右两列镜像", "±11.7%", "6.58", "Class II", "剪刀差", "推送前填写", "fill in before"):
        assert stale not in txt, f"{name} 仍残留旧表述：{stale}"


def test_version_is_consistent() -> None:
    declared = re.search(r'^version = "(.+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    rules = json.loads(MANIFEST.read_text(encoding="utf-8"))["rules"]
    assert declared == gold_vault.__version__ == rules["version"]


def test_js_python_bit_exact_replay_parity_all_modes() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    rules = GameRules.from_dict(manifest["rules"])
    seeds = [1, 42, 2026122801, 9876543210123, 1844674407370955161]
    py_cases = []
    for mode in MODE_ORDER:
        for s in seeds:
            out = replay(rules, mode, s)
            py_cases.append(
                {
                    "mode": mode.value,
                    "seed": str(s),
                    "win_b": out.win_b,
                    "payout_num": out.payout_num,
                    "payout_den": out.payout_den,
                    "bin_idx": out.bin_idx,
                    "cond_mask": out.cond_mask,
                    "vault_steps": out.vault_steps,
                    "final_k": out.final_k,
                }
            )

    js_code = (
        f"const {{ replay }} = require({json.dumps(str(ROOT / 'preview' / 'app.js'))});\n"
        f"const rules = {json.dumps(manifest['rules'])};\n"
        f"const cases = {json.dumps(py_cases)};\n"
        "for (const c of cases) {\n"
        "  const r = replay(rules, c.mode, BigInt(c.seed));\n"
        "  for (const k of ['win_b','payout_num','payout_den','bin_idx','cond_mask','vault_steps','final_k']) {\n"
        "    if (r[k] !== c[k]) {\n"
        "      console.error('MISMATCH', c.mode, c.seed, k, r[k], '!=', c[k]);\n"
        "      process.exit(1);\n"
        "    }\n"
        "  }\n"
        "}\n"
        "console.log('PARITY_OK', cases.length);\n"
    )
    proc = subprocess.run(["node", "-e", js_code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"JS/Python 逐位对账失败: {proc.stderr} {proc.stdout}"
    assert "PARITY_OK 20" in proc.stdout
