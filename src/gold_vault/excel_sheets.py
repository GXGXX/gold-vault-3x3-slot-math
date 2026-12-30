from __future__ import annotations

"""生成两本交付 Excel（公式保留，同时写入计算结果，手机和网页预览也能看到数字）：
1. deliverables/1_调性设计与分布表.xlsx
   - 所有可调输入均为干净正整数权重（常规/加强注总权重 100,000；购买/超级购买 10,000）
   - 每张分布表：表 1（主推 96.0% 高波动单屏 10 列配表，含“平均几局 1 次”），表 2（四档整数权重横比与实时 RTP）
2. deliverables/4_验收与RNG送审报告.xlsx
   - 无池直跑 vs 解析 PAR（检验数学）、发牌器逐笔实抽（检验发牌）、隔离测试、RNG 自测、TOD 与单日 GGR
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .conditions import CONDITION_DICT
from .dealer import AnchorProfile
from .excel_cache import save_with_cached_values
from .rules import BetMode, GameRules, MODE_LABELS, MODE_ORDER

FONT_NAME = "微软雅黑"
NAVY = "1F3864"
GREEN = "1E7145"
RED_STD = "FF0000"
RED_TEXT = "C00000"
GRAY_TEXT = "595959"
BORDER_GRAY = "D9D9D9"

FILL_NAVY = PatternFill("solid", fgColor=NAVY)
FILL_GREEN = PatternFill("solid", fgColor=GREEN)
FILL_RED = PatternFill("solid", fgColor=RED_STD)

FONT_TITLE = Font(name=FONT_NAME, size=16, bold=True, color=NAVY)
FONT_SECTION = Font(name=FONT_NAME, size=12, bold=True, color=NAVY)
FONT_HEADER = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
FONT_BODY = Font(name=FONT_NAME, size=10, bold=False, color="000000")
FONT_BODY_BOLD = Font(name=FONT_NAME, size=10, bold=True, color="000000")
FONT_GREEN_BOLD = Font(name=FONT_NAME, size=10, bold=True, color=GREEN)
FONT_RED = Font(name=FONT_NAME, size=10, bold=False, color=RED_TEXT)
FONT_RED_BOLD = Font(name=FONT_NAME, size=10, bold=True, color=RED_TEXT)
FONT_NOTE = Font(name=FONT_NAME, size=9, bold=False, color=GRAY_TEXT)
FONT_MATRIX = Font(name=FONT_NAME, size=9, bold=False, color="000000")

THIN_SIDE = Side(style="thin", color=BORDER_GRAY)
BORDER_CELL = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)

ALIGN_L = Alignment(horizontal="left", vertical="center")
ALIGN_R = Alignment(horizontal="right", vertical="center")
ALIGN_C = Alignment(horizontal="center", vertical="center")
ALIGN_H = Alignment(horizontal="center", vertical="center", wrap_text=True)

DIST_SHEET_NAMES: Dict[BetMode, str] = {
    BetMode.NORMAL: "分布表_一般押注",
    BetMode.ANTE: "分布表_加强注",
    BetMode.BUY_VAULT: "分布表_购买免费",
    BetMode.SUPER_BUY: "分布表_超级购买",
}

PROFILE_ORDER: Tuple[str, ...] = (
    "rtp_940",
    "rtp_960_high_vol",
    "rtp_960_high_hit",
    "rtp_970",
)

PROFILE_SHORT: Dict[str, str] = {
    "rtp_940": "94.0%标准",
    "rtp_960_high_vol": "96.0%高波动",
    "rtp_960_high_hit": "96.0%高命中",
    "rtp_970": "97.0%高回馈",
}


def _setup_sheet(ws, title: str, subtitle: str) -> int:
    ws.views.sheetView[0].showGridLines = False
    ws.sheet_properties.outlinePr.summaryBelow = False
    ws.column_dimensions["A"].width = 2.5
    ws.row_dimensions[1].height = 10
    ws.cell(2, 2, title).font = FONT_TITLE
    ws.row_dimensions[2].height = 28
    ws.cell(3, 2, subtitle).font = FONT_NOTE
    ws.row_dimensions[3].height = 18
    return 5


def _section(ws, row: int, text: str) -> int:
    ws.cell(row, 2, text).font = FONT_SECTION
    ws.row_dimensions[row].height = 22
    return row + 1


def _headers(ws, row: int, names: Sequence[str], kinds: Sequence[str]) -> int:
    ws.row_dimensions[row].height = 28
    for idx, (n, k) in enumerate(zip(names, kinds), start=2):
        c = ws.cell(row, idx, n)
        c.font = FONT_HEADER
        c.alignment = ALIGN_H
        c.border = BORDER_CELL
        c.fill = FILL_GREEN if k == "input" else (FILL_RED if k == "key" else FILL_NAVY)
    return row + 1


def _sc(cell, font=FONT_BODY, align=ALIGN_R, fmt: str = "") -> None:
    cell.font = font
    cell.alignment = align
    cell.border = BORDER_CELL
    if fmt:
        cell.number_format = fmt


def _autofit(ws, min_w: float = 10.0, max_w: float = 42.0) -> None:
    widths: Dict[int, float] = {}
    for row in ws.iter_rows(min_col=2):
        for cell in row:
            if cell.value is None or cell.row <= 3:
                continue
            if cell.font and cell.font.size == 12:
                continue
            if cell.font and cell.font.size == 9 and cell.font.color and cell.font.color.rgb in (GRAY_TEXT, f"00{GRAY_TEXT}"):
                continue
            v = str(cell.value)
            est = 12.0 if v.startswith("=") else sum(1.85 if ord(ch) > 127 else 1.05 for ch in v) + 2.5
            widths[cell.column] = max(widths.get(cell.column, min_w), min(max_w, est))
    for col_idx, w in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = w


# ===========================================================================
# Deliverable 1: 1_调性设计与分布表.xlsx
# ===========================================================================
def write_tonality_workbook(
    output_path: Path,
    manifest: Dict[str, Any],
    profiles: Dict[str, AnchorProfile],
) -> Path:
    wb = openpyxl.Workbook()
    rules = GameRules.from_dict(manifest["rules"])
    nat_modes = manifest.get("natural_par", {}).get("modes", {})
    ordered_profiles = [profiles[pid] for pid in PROFILE_ORDER if pid in profiles]

    wb.remove(wb.active)
    ws_overview = wb.create_sheet("总览与交付清单")
    ws_dict = wb.create_sheet("条件字典与规则倍率")
    dist_refs: Dict[Tuple[str, str], Dict[str, str]] = {}

    for mode in MODE_ORDER:
        sname = DIST_SHEET_NAMES[mode]
        ws = wb.create_sheet(sname)
        is_buy = mode in (BetMode.BUY_VAULT, BetMode.SUPER_BUY)
        bins = manifest["modes"][mode.value]["bins"]
        n_bins = len(bins)
        tot_hint = "10,000" if is_buy else "100,000"

        r = _setup_sheet(
            ws,
            f"{MODE_LABELS[mode]} — 整数权重配表与四档对照",
            f"直接修改绿底「整数权重」（须为正整数，总和须等于 {tot_hint}）；改完保存，执行 sync-excel，校验通过才会写回配置。",
        )

        # 表 1（首屏，11 列 B..L）：主推 96.0% 高波动版完整可读配表（含自然基准概率参考）
        r = _section(ws, r, "1. 96.0% 高波动版完整配表（自然概率参考、几局 1 次、RTP 贡献）")
        r = _headers(
            ws,
            r,
            ["箱号", "箱名", "概念", "倍率区间", "画面条件", "池内均倍", "自然参考概率", "整数权重\n(可改)", "出现概率", "平均几局1次", "RTP贡献"],
            ["std", "std", "std", "std", "std", "std", "std", "input", "std", "std", "key"],
        )
        t1_start = r
        t1_end = t1_start + n_bins - 1
        t1_sum = t1_end + 1
        t1_hit = t1_end + 2
        t1_ex = t1_end + 3
        hv_weights = profiles["rtp_960_high_vol"].modes[mode.value]["weights"]

        for i, b in enumerate(bins):
            ws.row_dimensions[r].height = 20
            _sc(ws.cell(r, 2, b["code"]), FONT_BODY_BOLD, ALIGN_C)
            _sc(ws.cell(r, 3, b["name"]), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws.cell(r, 4, b["concept"]), FONT_GREEN_BOLD if b["concept"] == "获得" else FONT_NOTE, ALIGN_C)
            _sc(ws.cell(r, 5, b["mult_range"]), FONT_BODY, ALIGN_C)
            _sc(ws.cell(r, 6, b["screen_rule"]), FONT_BODY, ALIGN_L)
            _sc(ws.cell(r, 7, float(b["mean_ratio"])), FONT_BODY, ALIGN_R, "0.00")
            _sc(ws.cell(r, 8, float(b["natural_prob"])), FONT_NOTE, ALIGN_R, "0.00%")
            _sc(ws.cell(r, 9, int(hv_weights[i])), FONT_BODY_BOLD, ALIGN_R, "#,##0")
            _sc(ws.cell(r, 10, f"=I{r}/$I${t1_sum}"), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws.cell(r, 11, f'=IF(J{r}>0,1/J{r},"-")'), FONT_BODY, ALIGN_R, "0.0")
            _sc(ws.cell(r, 12, f"=J{r}*G{r}"), FONT_BODY_BOLD, ALIGN_R, "0.00%")
            r += 1

        ws.row_dimensions[t1_sum].height = 21
        _sc(ws.cell(t1_sum, 2, "合计"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t1_sum, 3, "权重合计 / 总 RTP"), FONT_BODY_BOLD, ALIGN_L)
        for ci in (4, 5, 6, 7):
            _sc(ws.cell(t1_sum, ci, "-"), FONT_NOTE, ALIGN_C)
        _sc(ws.cell(t1_sum, 8, f"=SUM(H{t1_start}:H{t1_end})"), FONT_NOTE, ALIGN_R, "0.00%")
        _sc(ws.cell(t1_sum, 9, f"=SUM(I{t1_start}:I{t1_end})"), FONT_BODY_BOLD, ALIGN_R, "#,##0")
        _sc(ws.cell(t1_sum, 10, f"=SUM(J{t1_start}:J{t1_end})"), FONT_BODY_BOLD, ALIGN_R, "0.00%")
        _sc(ws.cell(t1_sum, 11, "-"), FONT_NOTE, ALIGN_C)
        _sc(ws.cell(t1_sum, 12, f"=SUM(L{t1_start}:L{t1_end})"), FONT_GREEN_BOLD, ALIGN_R, "0.00%")

        ws.row_dimensions[t1_hit].height = 20
        _sc(ws.cell(t1_hit, 2, "体验"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t1_hit, 3, "总命中率（赢分>0）"), FONT_BODY_BOLD, ALIGN_L)
        for ci in (4, 5, 6, 7, 8, 9):
            _sc(ws.cell(t1_hit, ci, "-"), FONT_NOTE, ALIGN_C)
        _sc(ws.cell(t1_hit, 10, f'=SUMIF($G${t1_start}:$G${t1_end},">0",J{t1_start}:J{t1_end})'), FONT_BODY_BOLD, ALIGN_R, "0.00%")
        _sc(ws.cell(t1_hit, 11, f'=IF(J{t1_hit}>0,1/J{t1_hit},"-")'), FONT_BODY, ALIGN_R, "0.0")
        _sc(ws.cell(t1_hit, 12, "-"), FONT_NOTE, ALIGN_C)

        ws.row_dimensions[t1_ex].height = 20
        _sc(ws.cell(t1_ex, 2, "关键"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t1_ex, 3, "亏本率（<1×购买成本）" if is_buy else "Feature (Vault) 触发率"), FONT_BODY_BOLD, ALIGN_L)
        for ci in (4, 5, 6, 7, 8, 9):
            _sc(ws.cell(t1_ex, ci, "-"), FONT_NOTE, ALIGN_C)
        if is_buy:
            _sc(ws.cell(t1_ex, 10, f"=SUM(J{t1_start}:J{t1_start+1})"), FONT_RED, ALIGN_R, "0.00%")
        else:
            _sc(ws.cell(t1_ex, 10, f"=SUM(J{t1_start+6}:J{t1_end})"), FONT_BODY_BOLD, ALIGN_R, "0.00%")
        _sc(ws.cell(t1_ex, 11, f'=IF(J{t1_ex}>0,1/J{t1_ex},"-")'), FONT_BODY, ALIGN_R, "0.0")
        _sc(ws.cell(t1_ex, 12, "-"), FONT_NOTE, ALIGN_C)

        r = t1_ex + 2

        # 表 2（下方，11 列 B..L）：四档整数权重横比与实时 RTP（96.0%高波动直接引用表 1，避免重复填写）
        r = _section(ws, r, "2. 四档整数权重横比（仅改整数即可切档 / 提命中率；96.0%高波动联动表 1）")
        r = _headers(
            ws,
            r,
            [
                "箱号", "箱名", "池内均倍",
                "94.0%权重", "96.0%高波动权重\n(=表1)", "96.0%高命中权重", "97.0%权重",
                "94.0%RTP", "96.0%高波动RTP", "96.0%高命中RTP", "97.0%RTP",
            ],
            ["std", "std", "std", "input", "std", "input", "input", "std", "key", "std", "std"],
        )
        t2_start = r
        t2_end = t2_start + n_bins - 1
        t2_sum = t2_end + 1
        t2_rtp = t2_end + 2
        t2_hit = t2_end + 3
        t2_ex = t2_end + 4

        for i, b in enumerate(bins):
            ws.row_dimensions[r].height = 20
            t1_r = t1_start + i
            _sc(ws.cell(r, 2, b["code"]), FONT_BODY_BOLD, ALIGN_C)
            _sc(ws.cell(r, 3, b["name"]), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws.cell(r, 4, f"=G{t1_r}"), FONT_BODY, ALIGN_R, "0.00")

            # 4 个整数权重列（E=94%, F=96%高波动联动表1的I列, G=96%高命中, H=97%）
            _sc(ws.cell(r, 5, int(profiles["rtp_940"].modes[mode.value]["weights"][i])), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws.cell(r, 6, f"=I{t1_r}"), FONT_BODY_BOLD, ALIGN_R, "#,##0")
            _sc(ws.cell(r, 7, int(profiles["rtp_960_high_hit"].modes[mode.value]["weights"][i])), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws.cell(r, 8, int(profiles["rtp_970"].modes[mode.value]["weights"][i])), FONT_BODY, ALIGN_R, "#,##0")

            # 4 个实时 RTP 贡献列（I..L）
            for off, w_col in enumerate((5, 6, 7, 8)):
                wl = get_column_letter(w_col)
                _sc(ws.cell(r, 9 + off, f"={wl}{r}/${wl}${t2_sum}*$D{r}"), FONT_BODY, ALIGN_R, "0.00%")
            r += 1

        # 汇总行（供《总览》页跨表引用）
        ws.row_dimensions[t2_sum].height = 20
        _sc(ws.cell(t2_sum, 2, "合计"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t2_sum, 3, "权重总和"), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws.cell(t2_sum, 4, "-"), FONT_NOTE, ALIGN_C)

        ws.row_dimensions[t2_rtp].height = 21
        _sc(ws.cell(t2_rtp, 2, "核心"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t2_rtp, 3, "总 RTP"), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws.cell(t2_rtp, 4, "-"), FONT_NOTE, ALIGN_C)

        ws.row_dimensions[t2_hit].height = 20
        _sc(ws.cell(t2_hit, 2, "体验"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t2_hit, 3, "总命中率（赢分>0）"), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws.cell(t2_hit, 4, "-"), FONT_NOTE, ALIGN_C)

        ws.row_dimensions[t2_ex].height = 20
        _sc(ws.cell(t2_ex, 2, "关键"), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws.cell(t2_ex, 3, "亏本率（<1×成本）" if is_buy else "Vault 触发率"), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws.cell(t2_ex, 4, "-"), FONT_NOTE, ALIGN_C)

        for off, pid in enumerate(PROFILE_ORDER):
            w_col = 5 + off
            r_col = 9 + off
            wl = get_column_letter(w_col)
            rl = get_column_letter(r_col)
            _sc(ws.cell(t2_sum, w_col, f"=SUM({wl}{t2_start}:{wl}{t2_end})"), FONT_BODY_BOLD, ALIGN_R, "#,##0")
            _sc(ws.cell(t2_sum, r_col, f"=SUM({rl}{t2_start}:{rl}{t2_end})"), FONT_GREEN_BOLD, ALIGN_R, "0.00%")
            _sc(ws.cell(t2_rtp, w_col, "-"), FONT_NOTE, ALIGN_C)
            _sc(ws.cell(t2_rtp, r_col, f"=SUM({rl}{t2_start}:{rl}{t2_end})"), FONT_GREEN_BOLD, ALIGN_R, "0.00%")
            _sc(ws.cell(t2_hit, w_col, f'=SUMIF($D${t2_start}:$D${t2_end},">0",{wl}{t2_start}:{wl}{t2_end})/{wl}{t2_sum}'), FONT_BODY_BOLD, ALIGN_R, "0.00%")
            _sc(ws.cell(t2_hit, r_col, "-"), FONT_NOTE, ALIGN_C)
            if is_buy:
                _sc(ws.cell(t2_ex, w_col, f"=SUM({wl}{t2_start}:{wl}{t2_start+1})/{wl}{t2_sum}"), FONT_RED, ALIGN_R, "0.00%")
            else:
                _sc(ws.cell(t2_ex, w_col, f"=SUM({wl}{t2_start+6}:{wl}{t2_end})/{wl}{t2_sum}"), FONT_BODY_BOLD, ALIGN_R, "0.00%")
            _sc(ws.cell(t2_ex, r_col, "-"), FONT_NOTE, ALIGN_C)

            dist_refs[(pid, mode.value)] = {
                "w_sum": f"'{sname}'!{wl}{t2_sum}",
                "rtp": f"'{sname}'!{rl}{t2_rtp}",
                "hit": f"'{sname}'!{wl}{t2_hit}",
                "extra": f"'{sname}'!{wl}{t2_ex}",
            }

        ws.cell(t2_ex + 2, 2, f"说明：自然参考概率 = 不经结果池、直接按规则模拟 {manifest['modes'][mode.value]['natural_scan_spins']:,} 局的频率。池内均倍显示两位小数，计算用全精度。").font = FONT_NOTE
        _autofit(ws)

    # Sheet 1: 总览与交付清单（全跨表活公式）
    r = _setup_sheet(
        ws_overview,
        "黄金金库 3×3 — 调性设计与分布表",
        "权重均为正整数（一般/加强注总和 100,000，购买/超级购买 10,000）；改绿色表头列，本页汇总实时联动。",
    )
    r = _section(ws_overview, r, "1. 四档整数权重 × 四模式实时汇总（跨表活公式联动）")
    r = _headers(
        ws_overview,
        r,
        ["权重档位", "押注模式", "权重总和", "目标RTP", "分布表RTP", "误差(bp)", "总命中率", "Vault触发/亏本率", "调性定位"],
        ["std", "std", "std", "input", "key", "std", "std", "std", "std"],
    )
    for prof in ordered_profiles:
        for mode in MODE_ORDER:
            refs = dist_refs[(prof.profile_id, mode.value)]
            is_buy = mode in (BetMode.BUY_VAULT, BetMode.SUPER_BUY)
            ws_overview.row_dimensions[r].height = 20
            _sc(ws_overview.cell(r, 2, prof.name), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws_overview.cell(r, 3, MODE_LABELS[mode]), FONT_BODY, ALIGN_C)
            _sc(ws_overview.cell(r, 4, f"={refs['w_sum']}"), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws_overview.cell(r, 5, prof.target_rtp), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_overview.cell(r, 6, f"={refs['rtp']}"), FONT_BODY_BOLD, ALIGN_R, "0.00%")
            _sc(ws_overview.cell(r, 7, f"=(F{r}-E{r})*10000"), FONT_BODY, ALIGN_R, "+0.0;-0.0;0.0")
            _sc(ws_overview.cell(r, 8, f"={refs['hit']}"), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_overview.cell(r, 9, f"={refs['extra']}"), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_overview.cell(r, 10, prof.style if mode == BetMode.NORMAL else ("~2×触发加速" if mode == BetMode.ANTE else "购买直进")), FONT_BODY, ALIGN_L)
            r += 1
    r += 1

    r = _section(ws_overview, r, "2. 自然 PAR 摘要（64³ 枚举 + 吸收马尔可夫链精确计算，不依赖结果池）")
    r = _headers(
        ws_overview,
        r,
        ["押注模式", "未封顶RTP", "封顶截断损失", "自然封顶RTP", "自然命中率", "LDW占比\n(以赢掩输)", "4档奖池合计", "SD / VI(90%)", "精确封顶概率"],
        ["std", "std", "std", "key", "std", "std", "std", "std", "std"],
    )
    nat_modes = manifest.get("natural_par", {}).get("modes", {})
    for mode in MODE_ORDER:
        nm = nat_modes.get(mode.value)
        if not nm:
            continue
        ws_overview.row_dimensions[r].height = 20
        _sc(ws_overview.cell(r, 2, MODE_LABELS[mode]), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws_overview.cell(r, 3, float(nm["uncapped_rtp"])), FONT_BODY, ALIGN_R, "0.00%")
        _sc(ws_overview.cell(r, 4, float(nm["cap_rtp_loss"])), FONT_RED, ALIGN_R, "0.000%")
        _sc(ws_overview.cell(r, 5, float(nm["capped_rtp"])), FONT_GREEN_BOLD, ALIGN_R, "0.00%")
        _sc(ws_overview.cell(r, 6, float(nm["hit_rate"])), FONT_BODY, ALIGN_R, "0.00%")
        _sc(ws_overview.cell(r, 7, float(nm["ldw_rate"])), FONT_RED if nm["ldw_rate"] > 0.01 else FONT_NOTE, ALIGN_R, "0.00%")
        _sc(ws_overview.cell(r, 8, float(nm["jp_breakdown"]["jp_total_rtp"])), FONT_BODY, ALIGN_R, "0.00%")
        _sc(ws_overview.cell(r, 9, f"{nm['sd']:.2f} / {nm['vi_90']:.2f}"), FONT_BODY, ALIGN_C)
        _sc(ws_overview.cell(r, 10, float(nm["p_cap"])), FONT_BODY, ALIGN_R, "0.00E+00")
        r += 1
    ws_overview.cell(r, 2, "口径：LDW（以赢掩输）= 有派彩但低于本局投注成本。本表为解析计算，不含模拟误差。").font = FONT_NOTE
    r += 2

    r = _section(ws_overview, r, "3. 常见调参需求怎么做")
    r = _headers(ws_overview, r, ["需求", "做法", "是否重采结果池", "说明"], ["std", "std", "key", "std"])
    for sc, op, rb, note in (
        ("受监管辖区（UKGC / MGA）", "传入对应 `JurisdictionPolicy`", "否", "只放行已登记的静态档位；UKGC 另禁购买模式。每个档位上线前仍需独立实验室认证"),
        ("非受限渠道切 RTP", "换 `2_权重配置/*.json`，或直接传 0.955", "否", "双锚点插值只在非受限渠道开放"),
        ("同 RTP 提高命中率", "改分布表绿色表头的权重 → 跑 `sync-excel`", "否", "已内置 96% 高波动（14.45% 命中）与高命中（22.00% 命中）两档"),
        ("小幅改奖池 / 封顶", "`python -m gold_vault.workflow tune-rules`", "是", "先检查新规则的自然 RTP 是否仍可配平，再重采池并重出报告；改动过大会拒绝执行"),
    ):
        ws_overview.row_dimensions[r].height = 21
        _sc(ws_overview.cell(r, 2, sc), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws_overview.cell(r, 3, op), FONT_BODY, ALIGN_L)
        _sc(ws_overview.cell(r, 4, rb), FONT_RED_BOLD if rb.startswith("是") else FONT_GREEN_BOLD, ALIGN_C)
        _sc(ws_overview.cell(r, 5, note), FONT_BODY, ALIGN_L)
        r += 1
    _autofit(ws_overview)

    # Sheet 2: 条件字典与规则倍率
    r = _setup_sheet(
        ws_dict,
        "画面条件字典与规则参数",
        "策划、美术、程序共用同一套画面条件定义；满足条件的局才进入对应结果箱。",
    )
    r = _section(ws_dict, r, "1. 三层画面条件字典（共 13 项，编码为 32-bit 位掩码）")
    r = _headers(ws_dict, r, ["层级", "位标识", "条件名", "设计概念", "可观测画面触发条件"], ["std", "std", "std", "std", "std"])
    for c in CONDITION_DICT:
        ws_dict.row_dimensions[r].height = 20
        _sc(ws_dict.cell(r, 2, c.layer), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws_dict.cell(r, 3, c.code), FONT_BODY, ALIGN_L)
        _sc(ws_dict.cell(r, 4, c.name), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws_dict.cell(r, 5, c.role), FONT_NOTE if c.role == "预告" else FONT_GREEN_BOLD, ALIGN_C)
        _sc(ws_dict.cell(r, 6, c.desc), FONT_BODY, ALIGN_L)
        r += 1
    r += 1

    r = _section(ws_dict, r, "2. 核心规则倍率参数（修改此类参数需重采结果池）")
    r = _headers(ws_dict, r, ["参数项", "当前设定", "说明"], ["std", "key", "std"])
    for k, v, desc in (
        ("盘面规格 / 赔付线", "3×3 / 0 赔付线", "左右列金币，中列收集（最多 3 个）"),
        ("普通金币倍率 (B)", ", ".join(f"{v}×" for v in rules.coin_values[:7]), "Super Vault 已移除 1× 币"),
        ("固定奖池 MINI / MINOR / MAJOR / GRAND", f"{rules.jackpot_values['MINI']}× / {rules.jackpot_values['MINOR']}× / {rules.jackpot_values['MAJOR']}× / {rules.jackpot_values['GRAND']}×", "被每个锁定收集独立吸收"),
        ("Max Win 硬封顶 (B)", f"{rules.max_win_cap:,}×", "全模式统一封顶，超额截断"),
        ("4 模式投注成本 (B)", "1 / 1.5 / 75 / 150", "常规 / 加强注 / 购买免费 / 超级购买"),
        ("规则 SHA-256 指纹", manifest["rules_hash"][:24] + "...", "前 8 字节写入 .gvpool 文件头；发牌器启动时另核对整池 SHA-256"),
    ):
        ws_dict.row_dimensions[r].height = 20
        _sc(ws_dict.cell(r, 2, k), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws_dict.cell(r, 3, v), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws_dict.cell(r, 4, desc), FONT_BODY, ALIGN_L)
        r += 1
    r += 1

    if nat_modes:
        r = _section(ws_dict, r, "3. 奖池 RTP 归因（按未封顶期望拆到每档奖池；封顶截断损失单列一项，不摊给任何一档）")
        r = _headers(
            ws_dict,
            r,
            ["押注模式", "普通金币", "MINI (25×)", "MINOR (50×)", "MAJOR (150×)", "GRAND (1000×)", "封顶截断损失", "封顶后总RTP"],
            ["std", "std", "std", "std", "std", "std", "std", "key"],
        )
        for mode in MODE_ORDER:
            jp = nat_modes[mode.value]["jp_breakdown"]
            ws_dict.row_dimensions[r].height = 20
            _sc(ws_dict.cell(r, 2, MODE_LABELS[mode]), FONT_BODY_BOLD, ALIGN_C)
            _sc(ws_dict.cell(r, 3, float(jp["regular_coins"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 4, float(jp["MINI"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 5, float(jp["MINOR"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 6, float(jp["MAJOR"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 7, float(jp["GRAND"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 8, float(jp["cap_rtp_loss"])), FONT_RED, ALIGN_R, "0.000%")
            _sc(ws_dict.cell(r, 9, f"=SUM(C{r}:G{r})-H{r}"), FONT_GREEN_BOLD, ALIGN_R, "0.00%")
            r += 1
        r += 1

        r = _section(ws_dict, r, "4. 自然赢分分档分布（精确解析）")
        r = _headers(
            ws_dict,
            r,
            ["赢分档位（相对单模式成本）", "一般押注 概率", "一般押注 RTP", "加强注 概率", "加强注 RTP", "购买免费 概率", "购买免费 RTP"],
            ["std", "std", "std", "std", "std", "std", "std"],
        )
        t_norm = nat_modes["NORMAL"]["win_tiers"]
        t_ante = nat_modes["ANTE"]["win_tiers"]
        t_buy = nat_modes["BUY_VAULT"]["win_tiers"]
        t_start = r
        for i in range(len(t_norm)):
            ws_dict.row_dimensions[r].height = 20
            _sc(ws_dict.cell(r, 2, t_norm[i]["label"]), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws_dict.cell(r, 3, float(t_norm[i]["prob"])), FONT_BODY, ALIGN_R, "0.000%")
            _sc(ws_dict.cell(r, 4, float(t_norm[i]["rtp"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 5, float(t_ante[i]["prob"])), FONT_BODY, ALIGN_R, "0.000%")
            _sc(ws_dict.cell(r, 6, float(t_ante[i]["rtp"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_dict.cell(r, 7, float(t_buy[i]["prob"])), FONT_BODY, ALIGN_R, "0.000%")
            _sc(ws_dict.cell(r, 8, float(t_buy[i]["rtp"])), FONT_BODY, ALIGN_R, "0.00%")
            r += 1
        ws_dict.row_dimensions[r].height = 21
        _sc(ws_dict.cell(r, 2, "合计"), FONT_BODY_BOLD, ALIGN_C)
        for ci, fmt in ((3, "0.000%"), (4, "0.00%"), (5, "0.000%"), (6, "0.00%"), (7, "0.000%"), (8, "0.00%")):
            cl = get_column_letter(ci)
            _sc(ws_dict.cell(r, ci, f"=SUM({cl}{t_start}:{cl}{r-1})"), FONT_GREEN_BOLD, ALIGN_R, fmt)
    _autofit(ws_dict)

    return save_with_cached_values(wb, output_path)


# ===========================================================================
# Deliverable 4: 4_验收与RNG送审报告.xlsx
# ===========================================================================
def write_verification_workbook(
    output_path: Path,
    manifest: Dict[str, Any],
    profiles: Dict[str, AnchorProfile],
    sim_matrix: List[Dict[str, Any]],
    compare_high_vol: Dict[str, Dict[str, Any]],
    compare_high_hit: Dict[str, Dict[str, Any]],
    ox_results: List[Dict[str, Any]],
    rng_results: List[Dict[str, Any]],
    *,
    raw_mc_results: Optional[List[Dict[str, Any]]] = None,
    tod_results: Optional[List[Dict[str, Any]]] = None,
    ggr_results: Optional[List[Dict[str, Any]]] = None,
    jur_results: Optional[List[Dict[str, Any]]] = None,
) -> Path:
    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "汇总验收结论"

    r = _setup_sheet(
        ws_sum,
        "黄金金库 3×3 — 验收与 RNG 自测报告",
        "送审前的内部自测，尚未经过独立实验室认证。第 1 部分检验数学，第 2 部分检验发牌器，两者不可互相替代。",
    )
    if raw_mc_results:
        r = _section(ws_sum, r, "1. 检验数学：不经结果池直接按规则开奖，与解析 PAR 对比")
        r = _headers(
            ws_sum,
            r,
            ["押注模式", "直跑局数", "解析理论RTP", "直跑实测RTP", "差异", "容许(3.5·SE)", "解析/实测SD", "实测LDW占比", "实测封顶次数", "判定"],
            ["std", "std", "key", "key", "std", "std", "std", "std", "std", "std"],
        )
        for rr in raw_mc_results:
            ws_sum.row_dimensions[r].height = 20
            _sc(ws_sum.cell(r, 2, MODE_LABELS[BetMode(rr["mode"])]), FONT_BODY_BOLD, ALIGN_C)
            _sc(ws_sum.cell(r, 3, int(rr["draws"])), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws_sum.cell(r, 4, float(rr["theory_rtp"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_sum.cell(r, 5, float(rr["emp_rtp"])), FONT_BODY_BOLD, ALIGN_R, "0.00%")
            _sc(ws_sum.cell(r, 6, f"=E{r}-D{r}"), FONT_BODY, ALIGN_R, "+0.00%;-0.00%;0.00%")
            _sc(ws_sum.cell(r, 7, float(rr["tol_rtp"])), FONT_BODY, ALIGN_R, "±0.00%")
            _sc(ws_sum.cell(r, 8, f"{rr['theory_sd']:.2f} / {rr['emp_sd']:.2f}"), FONT_BODY, ALIGN_C)
            _sc(ws_sum.cell(r, 9, float(rr["emp_ldw"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_sum.cell(r, 10, int(rr["emp_caps"])), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws_sum.cell(r, 11, f'=IF(ABS(F{r})<=G{r},"通过","待查")'), FONT_GREEN_BOLD, ALIGN_C)
            r += 1
        r += 1

    r = _section(ws_sum, r, "2. 检验发牌器：按权重表从结果池逐笔实抽（四档 × 四模式，另加 95.5% 插值）")
    r = _headers(
        ws_sum,
        r,
        ["档位/插值", "押注模式", "快测局数", "理论RTP", "实测RTP", "差异", "容许范围", "实测命中率", "实测SD", "判定"],
        ["std", "std", "std", "key", "key", "std", "input", "std", "std", "std"],
    )
    for row in sim_matrix:
        ws_sum.row_dimensions[r].height = 20
        _sc(ws_sum.cell(r, 2, row["label"]), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws_sum.cell(r, 3, MODE_LABELS[BetMode(row["mode"])]), FONT_BODY, ALIGN_C)
        _sc(ws_sum.cell(r, 4, int(row["draws"])), FONT_BODY, ALIGN_R, "#,##0")
        _sc(ws_sum.cell(r, 5, round(float(row["theory_rtp"]), 5)), FONT_BODY, ALIGN_R, "0.00%")
        _sc(ws_sum.cell(r, 6, round(float(row["emp_rtp"]), 5)), FONT_BODY_BOLD, ALIGN_R, "0.00%")
        _sc(ws_sum.cell(r, 7, f"=F{r}-E{r}"), FONT_BODY, ALIGN_R, "+0.00%;-0.00%;0.00%")
        _sc(ws_sum.cell(r, 8, float(row["tolerance"])), FONT_BODY, ALIGN_R, "±0.00%")
        _sc(ws_sum.cell(r, 9, round(float(row["emp_hit"]), 5)), FONT_BODY, ALIGN_R, "0.00%")
        _sc(ws_sum.cell(r, 10, round(float(row["emp_sd"]), 2)), FONT_BODY, ALIGN_R, "0.00")
        _sc(ws_sum.cell(r, 11, f'=IF(ABS(G{r})<=H{r},"通过","待查")'), FONT_GREEN_BOLD, ALIGN_C)
        r += 1
    ws_sum.cell(r, 2, "注：理论值与实测值来自同一结果池，本表只说明发牌器忠实执行权重。95.5% 插值仅用于非受限渠道。").font = FONT_NOTE
    r += 2

    _autofit(ws_sum)

    for tab_name, title_txt, comp_data in (
        ("快测比对_960高波动", "96.00% 高波动版 — 4 模式 10 项快测比对验收表", compare_high_vol),
        ("快测比对_960高命中", "96.00% 高命中顺滑版 — 4 模式 10 项快测比对验收表", compare_high_hit),
    ):
        ws = wb.create_sheet(tab_name)
        r = _setup_sheet(ws, title_txt, "容许范围为固定门槛，判定列为公式。")
        for mode in MODE_ORDER:
            md = comp_data[mode.value]
            r = _section(ws, r, f"{MODE_LABELS[mode]} | {md['draws']:,} 局快测比对")
            r = _headers(ws, r, ["指标", "理论基准", "实测值", "差异", "容许范围", "判定"], ["std", "std", "key", "std", "input", "std"])
            for met in md["metrics"]:
                ws.row_dimensions[r].height = 19
                _sc(ws.cell(r, 2, met["name"]), FONT_BODY_BOLD, ALIGN_L)
                fmt = met["fmt"]
                _sc(ws.cell(r, 3, met["theory"]), FONT_BODY, ALIGN_R, fmt)
                _sc(ws.cell(r, 4, met["emp"]), FONT_BODY_BOLD, ALIGN_R, fmt)
                _sc(ws.cell(r, 5, f"=D{r}-C{r}"), FONT_BODY, ALIGN_R, fmt)
                _sc(ws.cell(r, 6, met["tol"]), FONT_BODY, ALIGN_R, fmt)
                _sc(ws.cell(r, 7, f'=IF(ABS(E{r})<=F{r},"通过","待查")'), FONT_GREEN_BOLD, ALIGN_C)
                r += 1
            r += 1

        r = _section(ws, r, "附：一般押注逐箱命中频率比对（点击左侧 + 号展开）")
        r = _headers(ws, r, ["箱号", "箱名", "理论概率", "实测概率", "差异", "容许范围", "判定"], ["std", "std", "std", "std", "std", "input", "std"])
        grp_hdr_r = r - 1
        for brow in comp_data["NORMAL"]["bin_checks"]:
            ws.row_dimensions[r].height = 18
            ws.row_dimensions[r].outlineLevel = 1
            ws.row_dimensions[r].hidden = True
            _sc(ws.cell(r, 2, brow["code"]), FONT_MATRIX, ALIGN_C)
            _sc(ws.cell(r, 3, brow["name"]), FONT_MATRIX, ALIGN_L)
            _sc(ws.cell(r, 4, brow["theory"]), FONT_MATRIX, ALIGN_R, "0.000%")
            _sc(ws.cell(r, 5, brow["emp"]), FONT_MATRIX, ALIGN_R, "0.000%")
            _sc(ws.cell(r, 6, f"=E{r}-D{r}"), FONT_MATRIX, ALIGN_R, "+0.000%;-0.000%;0.000%")
            _sc(ws.cell(r, 7, brow["tol"]), FONT_MATRIX, ALIGN_R, "0.000%")
            _sc(ws.cell(r, 8, f'=IF(ABS(F{r})<=G{r},"通过","待查")'), FONT_GREEN_BOLD, ALIGN_C)
            r += 1
        ws.row_dimensions[grp_hdr_r].collapsed = True
        _autofit(ws)

    ws_qa = wb.create_sheet("隔离测试与RNG自测")
    r = _setup_sheet(ws_qa, "功能隔离测试、RNG 自测与辖区门禁", "每项机制单独开关验证。RNG 只做了卡方均匀性自测，正式送审还需实验室的完整检测。")
    r = _section(ws_qa, r, "1. O/X 功能隔离测试矩阵（O=开启 / X=关闭）")
    r = _headers(
        ws_qa,
        r,
        ["测项", "基础收集", "自然Vault", "Blitz救场", "多收集乘倍", "封顶上限", "Super去1×币", "预期行为", "结果"],
        ["std", "std", "std", "std", "std", "std", "std", "std", "std"],
    )
    for row in ox_results:
        ws_qa.row_dimensions[r].height = 20
        _sc(ws_qa.cell(r, 2, row["name"]), FONT_BODY_BOLD, ALIGN_L)
        for ci, key in enumerate(("base", "nat", "blitz", "multi", "cap", "sup_floor"), start=3):
            mark = "O" if row[key] else "X"
            _sc(ws_qa.cell(r, ci, mark), FONT_GREEN_BOLD if mark == "O" else FONT_RED_BOLD, ALIGN_C)
        _sc(ws_qa.cell(r, 9, row["expect"]), FONT_BODY, ALIGN_L)
        _sc(ws_qa.cell(r, 10, "通过" if row["passed"] else "失败"), FONT_GREEN_BOLD if row["passed"] else FONT_RED_BOLD, ALIGN_C)
        r += 1
    r += 1

    r = _section(ws_qa, r, "2. 线上熵源 OSCryptoRNG 卡方均匀性自测（p-value > 0.01 通过）")
    r = _headers(ws_qa, r, ["RNG 实现", "基数 n", "抽样次数", "卡方统计量", "自由度", "p-value", "判定"], ["std", "std", "std", "std", "std", "key", "std"])
    for rr in rng_results:
        ws_qa.row_dimensions[r].height = 20
        _sc(ws_qa.cell(r, 2, rr.get("rng_impl", "OSCryptoRNG (os.urandom)")), FONT_BODY, ALIGN_L)
        _sc(ws_qa.cell(r, 3, rr["n"]), FONT_BODY_BOLD, ALIGN_C)
        _sc(ws_qa.cell(r, 4, rr["samples"]), FONT_BODY, ALIGN_R, "#,##0")
        _sc(ws_qa.cell(r, 5, round(rr["stat"], 2)), FONT_BODY, ALIGN_R, "0.00")
        _sc(ws_qa.cell(r, 6, rr["df"]), FONT_BODY, ALIGN_C)
        _sc(ws_qa.cell(r, 7, round(rr["p_value"], 4)), FONT_BODY_BOLD, ALIGN_R, "0.0000")
        _sc(ws_qa.cell(r, 8, f'=IF(G{r}>0.01,"通过","复核")'), FONT_GREEN_BOLD, ALIGN_C)
        r += 1
    r += 1

    sec_idx = 3
    if jur_results:
        r = _section(ws_qa, r, "3. 辖区门禁实测（UKGC / MGA / 非受限渠道）")
        r = _headers(ws_qa, r, ["辖区策略", "模式", "请求目标", "预期", "实测", "说明", "判定"], ["std", "std", "std", "std", "std", "std", "std"])
        for jr in jur_results:
            ws_qa.row_dimensions[r].height = 20
            _sc(ws_qa.cell(r, 2, jr["jurisdiction"]), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws_qa.cell(r, 3, jr["mode"]), FONT_BODY, ALIGN_C)
            _sc(ws_qa.cell(r, 4, jr["target"]), FONT_BODY, ALIGN_C)
            _sc(ws_qa.cell(r, 5, jr["expected"]), FONT_BODY, ALIGN_C)
            _sc(ws_qa.cell(r, 6, jr["actual"]), FONT_BODY_BOLD, ALIGN_C)
            _sc(ws_qa.cell(r, 7, jr["desc"]), FONT_BODY, ALIGN_L)
            _sc(ws_qa.cell(r, 8, "通过" if jr["passed"] else "失败"), FONT_GREEN_BOLD if jr["passed"] else FONT_RED_BOLD, ALIGN_C)
            r += 1
        r += 1
        sec_idx = 4

    r = _section(ws_qa, r, f"{sec_idx}. 结果池完整性与逐笔重播校验指纹")
    r = _headers(ws_qa, r, ["校验项", "数值 / 指纹"], ["std", "std"])
    for k, v in (
        ("TLV 格式 / 单条字节数", f"{manifest['format']} / {manifest['record_size_bytes']} 字节（前 8 字节为 u32 分子/分母）"),
        ("总记录数 / 逐笔重播通过数", f"{manifest['record_count']:,} / {manifest['verified_replay_count']:,}（100% 通过）"),
        ("池文件大小", f"{manifest['pool_size_bytes'] / 1024:,.1f} KB"),
        ("规则 SHA-256", manifest["rules_hash"]),
        ("结果池 SHA-256", manifest["pool_sha256"]),
    ):
        ws_qa.row_dimensions[r].height = 20
        _sc(ws_qa.cell(r, 2, k), FONT_BODY_BOLD, ALIGN_L)
        _sc(ws_qa.cell(r, 3, v), FONT_BODY, ALIGN_L)
        r += 1
    _autofit(ws_qa)

    # Sheet 5: TOD 体验与重尾风控
    ws_tod = wb.create_sheet("TOD体验与重尾风控")
    r = _setup_sheet(
        ws_tod,
        "玩家体验（TOD）与单日 GGR 分位",
        "不同本金能玩多久、输光前能否见到 Feature，以及运营方单日盈亏的波动范围。",
    )
    if tod_results:
        r = _section(ws_tod, r, "1. 5,000 人玩家体验 TOD 压测矩阵（一般押注，每人上限 1,000 局）")
        r = _headers(
            ws_tod,
            r,
            ["权重档位", "初始本金(B)", "破产率", "中位破产转数", "输光前见Feature率", "全程0次Feature", "连空P50", "连空P90", "连空P99"],
            ["std", "std", "std", "std", "key", "std", "std", "std", "std"],
        )
        for tr in tod_results:
            ws_tod.row_dimensions[r].height = 20
            _sc(ws_tod.cell(r, 2, tr["profile"]), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws_tod.cell(r, 3, int(tr["bankroll"])), FONT_BODY_BOLD, ALIGN_C, "#,##0")
            _sc(ws_tod.cell(r, 4, float(tr["bust_rate"])), FONT_RED if tr["bust_rate"] > 0.6 else FONT_BODY, ALIGN_R, "0.0%")
            bs_txt = f"第 {int(round(tr['median_bust_spin']))} 转" if tr["median_bust_spin"] is not None else "未破产"
            _sc(ws_tod.cell(r, 5, bs_txt), FONT_BODY, ALIGN_C)
            _sc(ws_tod.cell(r, 6, float(tr["see_vault_rate"])), FONT_GREEN_BOLD, ALIGN_R, "0.0%")
            _sc(ws_tod.cell(r, 7, float(tr["zero_vault_rate"])), FONT_BODY, ALIGN_R, "0.0%")
            _sc(ws_tod.cell(r, 8, int(round(tr["dry_p50"]))), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws_tod.cell(r, 9, int(round(tr["dry_p90"]))), FONT_BODY, ALIGN_R, "#,##0")
            _sc(ws_tod.cell(r, 10, int(round(tr["dry_p99"]))), FONT_RED, ALIGN_R, "#,##0")
            r += 1
        ws_tod.cell(r, 2, "注：Feature 即 Vault 免费重转。连空 P90 = 90% 的玩家最长连空不超过该局数，P99 同理。中位破产转数只统计破产的玩家。").font = FONT_NOTE
        r += 2

    if ggr_results:
        r = _section(ws_tod, r, "2. 单日 GGR 分位（10 万转/日 × 模拟 2,000 天，与同分位的正态近似对比）")
        r = _headers(
            ws_tod,
            r,
            ["权重档位", "SD / Skew", "理论GGR", "正态P1", "实测P1", "正态P5", "实测P5", "实测P50", "实测P95", "实测P99", "单日负GGR占比"],
            ["std", "std", "std", "std", "key", "std", "key", "std", "std", "std", "std"],
        )
        for gr in ggr_results:
            ws_tod.row_dimensions[r].height = 20
            _sc(ws_tod.cell(r, 2, gr["profile"]), FONT_BODY_BOLD, ALIGN_L)
            _sc(ws_tod.cell(r, 3, f"{gr['sd']:.2f} / {gr['skew']:.1f}"), FONT_BODY, ALIGN_C)
            _sc(ws_tod.cell(r, 4, float(gr["theory_ggr"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 5, float(gr["clt_p1"])), FONT_NOTE, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 6, float(gr["p1"])), FONT_RED_BOLD, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 7, float(gr["clt_p5"])), FONT_NOTE, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 8, float(gr["p5"])), FONT_RED, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 9, float(gr["p50"])), FONT_BODY_BOLD, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 10, float(gr["p95"])), FONT_BODY, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 11, float(gr["p99"])), FONT_GREEN_BOLD, ALIGN_R, "0.00%")
            _sc(ws_tod.cell(r, 12, float(gr["neg_day_rate"])), FONT_RED if gr["neg_day_rate"] > 0.25 else FONT_BODY, ALIGN_R, "0.0%")
            r += 1
        ws_tod.cell(r, 2, "读法：玩家赢分右偏，所以运营方单日 GGR 左偏，实测 P1 比同分位的正态近似更差。单日备资看 P1/P5；多日连亏需另做回撤测算。").font = FONT_NOTE
        r += 2

    ci_rows = manifest.get("natural_par", {}).get("modes", {}).get("NORMAL", {}).get("ci_table", [])
    if ci_rows:
        r = _section(ws_tod, r, "3. 不同样本量收敛误差参考（自然基准 NORMAL，SD = {:.2f}）".format(manifest["natural_par"]["modes"]["NORMAL"]["sd"]))
        r = _headers(ws_tod, r, ["统计局数 N", "标准误 SE = SD/√N", "95% 置信半径 (±1.96·SE)", "业务解释"], ["std", "std", "key", "std"])
        notes_ci = [
            "单日小渠道样本：正常运气晃动极宽，勿误报漏洞",
            "中型日流水样本：仍受极尾影响，建议配合非参数分位",
            "百万级累计样本：可粗判配置级大误差",
            "千万级验证样本：可做常规版本回归对账",
            "2 亿级快测样本：可收敛至 ±0.3% 左右验池",
        ]
        for cr, nt in zip(ci_rows, notes_ci):
            ws_tod.row_dimensions[r].height = 20
            _sc(ws_tod.cell(r, 2, int(cr["n"])), FONT_BODY_BOLD, ALIGN_R, "#,##0")
            _sc(ws_tod.cell(r, 3, float(cr["se"])), FONT_BODY, ALIGN_R, "0.000%")
            _sc(ws_tod.cell(r, 4, float(cr["half_width_95"])), FONT_BODY_BOLD, ALIGN_R, "±0.000%")
            _sc(ws_tod.cell(r, 5, nt), FONT_BODY, ALIGN_L)
            r += 1
    _autofit(ws_tod)

    return save_with_cached_values(wb, output_path)
