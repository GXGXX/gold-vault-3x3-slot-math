from __future__ import annotations

"""两本交付 Excel：结构、整数权重、公式、缓存结果，以及 sync-excel 的写入门禁。"""

import json
from pathlib import Path
import shutil

import openpyxl
import pytest

from gold_vault.workflow import _find_header_col, _find_table_headers, cmd_sync_excel

ROOT = Path(__file__).resolve().parents[1]
TONALITY = ROOT / "deliverables" / "1_调性设计与分布表.xlsx"
VERIFY = ROOT / "deliverables" / "4_验收与RNG送审报告.xlsx"


def _check_wb(path: Path, expected_tabs: list[str], min_formulas: int) -> None:
    wb = openpyxl.load_workbook(path, data_only=False)
    assert wb.sheetnames == expected_tabs
    fcount = 0
    for name in expected_tabs:
        ws = wb[name]
        assert ws.views.sheetView[0].showGridLines is False
        for row in ws.iter_rows():
            for cell in row:
                v = cell.value
                if isinstance(v, str):
                    if v.startswith("="):
                        fcount += 1
                    assert not any(tok in v for tok in ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A"))
    assert fcount >= min_formulas


def test_tonality_workbook_valid() -> None:
    _check_wb(
        TONALITY,
        ["总览与交付清单", "条件字典与规则倍率", "分布表_一般押注", "分布表_加强注", "分布表_购买免费", "分布表_超级购买"],
        min_formulas=180,
    )
    wb = openpyxl.load_workbook(TONALITY, data_only=False)
    for sname, n_bins, exp_tot in (
        ("分布表_一般押注", 11, 100_000),
        ("分布表_加强注", 11, 100_000),
        ("分布表_购买免费", 6, 10_000),
        ("分布表_超级购买", 6, 10_000),
    ):
        ws = wb[sname]
        t1_hdr, t2_hdr = _find_table_headers(ws)
        c_mean = _find_header_col(ws, t1_hdr, "池内均倍")
        c_nat = _find_header_col(ws, t1_hdr, "自然参考概率")
        c_w1 = _find_header_col(ws, t1_hdr, "整数权重")
        c_w94 = _find_header_col(ws, t2_hdr, "94.0%权重")
        c_whh = _find_header_col(ws, t2_hdr, "96.0%高命中权重")
        c_w97 = _find_header_col(ws, t2_hdr, "97.0%权重")
        for col, r0 in ((c_w1, t1_hdr + 1), (c_w94, t2_hdr + 1), (c_whh, t2_hdr + 1), (c_w97, t2_hdr + 1)):
            vals = [ws.cell(r0 + i, col).value for i in range(n_bins)]
            assert all(isinstance(v, int) and v >= 0 for v in vals), f"{sname} 存在非整数权重: {vals}"
            assert sum(vals) == exp_tot, f"{sname} 列 {col} 权重总和={sum(vals)} != {exp_tot}"
        for i in range(n_bins):
            assert isinstance(ws.cell(t1_hdr + 1 + i, c_mean).value, (int, float))
            assert isinstance(ws.cell(t1_hdr + 1 + i, c_nat).value, (int, float))


def test_verification_workbook_valid() -> None:
    _check_wb(
        VERIFY,
        ["汇总验收结论", "快测比对_960高波动", "快测比对_960高命中", "隔离测试与RNG自测", "TOD体验与重尾风控"],
        min_formulas=190,
    )


def test_formulas_carry_cached_results() -> None:
    """公式旁必须带计算结果，否则手机、邮箱和网页预览会显示空白。"""
    for path in (TONALITY, VERIFY):
        formulas = openpyxl.load_workbook(path)
        values = openpyxl.load_workbook(path, data_only=True)
        for ws in formulas:
            for row in ws.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and c.value.startswith("="):
                        assert values[ws.title][c.coordinate].value is not None, f"{path.name} {ws.title}!{c.coordinate} 无结果"

    # 抽查：总览页「分布表RTP」的结果与 JSON 权重配置一致
    ws = openpyxl.load_workbook(TONALITY, data_only=True)["总览与交付清单"]
    got = {(ws.cell(r, 2).value, ws.cell(r, 3).value): ws.cell(r, 6).value for r in range(7, 23)}
    assert len(got) == 16
    prof = json.loads((ROOT / "deliverables" / "2_权重配置" / "rtp_960_high_vol.json").read_text(encoding="utf-8"))
    assert got[("96.00% 高波动版", "一般押注 (1×)")] == pytest.approx(prof["modes"]["NORMAL"]["expected_rtp"], abs=1e-9)


def _edit_weights(root: Path, changes: dict) -> None:
    path = root / "deliverables" / TONALITY.name
    wb = openpyxl.load_workbook(path)
    ws = wb["分布表_一般押注"]
    hdr, _ = _find_table_headers(ws)
    col = _find_header_col(ws, hdr, "整数权重")
    for bin_idx, value in changes.items():
        ws.cell(hdr + 1 + bin_idx, col, value)
    wb.save(path)


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({10: 500}, "权重总和"),            # 总和被改坏
        ({0: 33519, 10: 500}, "偏离目标"),  # 总和正确，但 RTP 冲到 800% 以上
        ({10: 19.5}, "正整数"),
        ({10: 0}, "正整数"),
    ],
)
def test_sync_excel_rejects_bad_weights_without_writing(tmp_path: Path, changes: dict, reason: str) -> None:
    shutil.copytree(ROOT / "deliverables", tmp_path / "deliverables")
    (tmp_path / "preview").mkdir()
    watched = sorted((tmp_path / "deliverables").glob("[23]_*/*"))
    before = {f: f.read_bytes() for f in watched}
    _edit_weights(tmp_path, changes)
    with pytest.raises(SystemExit, match=reason):
        cmd_sync_excel(tmp_path)
    assert {f: f.read_bytes() for f in watched} == before


def test_sync_excel_accepts_valid_edit_and_reregisters(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "deliverables", tmp_path / "deliverables")
    (tmp_path / "preview").mkdir()
    _edit_weights(tmp_path, {0: 33990, 1: 39360})  # 两个 0 派彩箱之间搬 10，RTP 不变
    cmd_sync_excel(tmp_path)
    prof = json.loads((tmp_path / "deliverables" / "2_权重配置" / "rtp_960_high_vol.json").read_text(encoding="utf-8"))
    assert prof["modes"]["NORMAL"]["weights"][:2] == [33990, 39360]
    old = json.loads((ROOT / "deliverables" / "3_结果池" / "pool_manifest.json").read_text(encoding="utf-8"))
    new = json.loads((tmp_path / "deliverables" / "3_结果池" / "pool_manifest.json").read_text(encoding="utf-8"))
    assert new["released_profiles"]["rtp_960_high_vol"] != old["released_profiles"]["rtp_960_high_vol"]
    assert new["released_profiles"]["rtp_970"] == old["released_profiles"]["rtp_970"]
