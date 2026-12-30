from __future__ import annotations

"""给 openpyxl 生成的工作簿补写公式的计算结果。

openpyxl 只写公式、不写结果，手机、邮箱和网页预览会显示空白。这里在保存后逐个算出公式值并写回，
公式本身保留，用 Excel 打开后仍是活公式。只支持本项目用到的写法：
四则运算、比较、单元格/区域/跨表引用、SUM、SUMIF(区域,">0",区域)、ABS、最外层 IF。
"""

from pathlib import Path
import re
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape
import zipfile

from openpyxl import Workbook

_TOKEN = re.compile(
    r"\"(?P<text>[^\"]*)\"|(?:'(?P<sheet>[^']+)'!)?\$?(?P<c1>[A-Z]{1,3})\$?(?P<r1>\d+)(?::\$?(?P<c2>[A-Z]{1,3})\$?(?P<r2>\d+))?"
)
_CELL_XML = re.compile(r'<c r="([A-Z]+\d+)"((?: s="\d+")?)(?: t="\w+")?><f>(.*?)</f><v\s*(?:/>|></v>)</c>', re.S)


def _split_args(text: str) -> List[str]:
    parts, depth, quoted, start = [], 0, False, 0
    for i, ch in enumerate(text):
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        elif not quoted and ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


class _Evaluator:
    def __init__(self, wb: Workbook) -> None:
        self.wb = wb
        self.memo: Dict[Tuple[str, str], Any] = {}

    def cell(self, sheet: str, ref: str) -> Any:
        key = (sheet, ref)
        if key not in self.memo:
            v = self.wb[sheet][ref].value
            self.memo[key] = self.formula(sheet, v[1:]) if isinstance(v, str) and v.startswith("=") else v
        return self.memo[key]

    def area(self, sheet: str, first: str, last: str) -> List[Any]:
        return [self.cell(sheet, c.coordinate) for row in self.wb[sheet][f"{first}:{last}"] for c in row]

    def formula(self, sheet: str, body: str) -> Any:
        if body.startswith("IF(") and body.endswith(")"):
            cond, yes, no = _split_args(body[3:-1])
            return self.formula(sheet, yes if self.formula(sheet, cond) else no)

        def repl(m: "re.Match[str]") -> str:
            if m.group("text") is not None:
                return repr(m.group("text"))
            sh = m.group("sheet") or sheet
            first = m.group("c1") + m.group("r1")
            if m.group("c2"):
                return f"AREA({sh!r},{first!r},{m.group('c2') + m.group('r2')!r})"
            return f"CELL({sh!r},{first!r})"

        def sumif(test: List[Any], crit: str, values: List[Any]) -> float:
            if crit != ">0":
                raise ValueError(f"SUMIF 只支持 \">0\"，当前为 {crit}")
            return sum(v for t, v in zip(test, values) if isinstance(t, (int, float)) and t > 0)

        names = {
            "CELL": self.cell,
            "AREA": self.area,
            "SUM": lambda xs: sum(x for x in xs if isinstance(x, (int, float))),
            "SUMIF": sumif,
            "ABS": abs,
        }
        return eval(_TOKEN.sub(repl, body), {"__builtins__": {}}, names)  # 仅处理本模块自己写出的公式


def save_with_cached_values(wb: Workbook, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)

    ev = _Evaluator(wb)
    with zipfile.ZipFile(path) as zf:
        items = [(info, zf.read(info.filename)) for info in zf.infolist()]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for info, data in items:
            m = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", info.filename)
            if m:
                sheet = wb.sheetnames[int(m.group(1)) - 1]

                def fill(c: "re.Match[str]") -> str:
                    ref, style, formula = c.group(1), c.group(2), c.group(3)
                    v = ev.cell(sheet, ref)
                    if isinstance(v, str):
                        return f'<c r="{ref}"{style} t="str"><f>{formula}</f><v>{escape(v)}</v></c>'
                    return f'<c r="{ref}"{style}><f>{formula}</f><v>{v!r}</v></c>'

                data = _CELL_XML.sub(fill, data.decode("utf-8")).encode("utf-8")
            out.writestr(info, data)
    return path
