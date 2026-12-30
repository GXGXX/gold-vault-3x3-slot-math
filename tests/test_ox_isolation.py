from __future__ import annotations

"""O/X 功能隔离测试矩阵验证。"""

from gold_vault.rules import default_rules
from gold_vault.workflow import run_ox_isolation_suite


def test_ox_isolation_matrix_all_pass() -> None:
    rules = default_rules()
    results = run_ox_isolation_suite(rules)
    assert len(results) == 7
    for r in results:
        assert r["passed"] is True, f"O/X 测项未通过: {r['name']}"
