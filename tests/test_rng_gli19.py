from __future__ import annotations

"""线上熵源 OSCryptoRNG 的均匀性自测，以及确定性与边界校验。"""

import pytest

from gold_vault.rng import DeterministicRNG, OSCryptoRNG
from gold_vault.workflow import run_rng_chi_square_suite


def test_gli19_os_crypto_rng_chi_square() -> None:
    results = run_rng_chi_square_suite(samples=100_000)
    assert len(results) == 6
    assert all("OSCryptoRNG" in rr["rng_impl"] for rr in results)
    # 实测线上 os.urandom 存在极小概率统计波动：全项要求 > 0.0005 且至少 5/6 项 > 0.01
    assert all(rr["p_value"] > 0.0005 for rr in results), f"卡方检验异常: {results}"
    assert sum(1 for rr in results if rr["p_value"] > 0.01) >= 5, f"卡方通过项不足: {results}"


def test_deterministic_rng_repeatability() -> None:
    a = DeterministicRNG(20261228123456)
    b = DeterministicRNG(20261228123456)
    assert [a.next_u64() for _ in range(40)] == [b.next_u64() for _ in range(40)]


def test_os_crypto_rng_bounds() -> None:
    rng = OSCryptoRNG()
    vals = [rng.rand_below(1_000_003) for _ in range(200)]
    assert all(0 <= v < 1_000_003 for v in vals)
    assert len(set(vals)) > 190


@pytest.mark.parametrize("num,den", [(0, 100), (100, 100)])
def test_bernoulli_extremes(num: int, den: int) -> None:
    rng = DeterministicRNG(99)
    expected = num == den
    assert all(rng.bernoulli(num, den) is expected for _ in range(20))
