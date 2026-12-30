from __future__ import annotations

"""随机数模块：线上用 OS CSPRNG，重播用 xoshiro256**，取模一律走拒绝采样以消除偏差。"""

import bisect
import os
from typing import Protocol, Sequence

MASK64 = 0xFFFFFFFFFFFFFFFF
TWO_POW_64 = 1 << 64


def _rotl64(x: int, k: int) -> int:
    return ((x << k) | (x >> (64 - k))) & MASK64


def splitmix64_next(state: int) -> tuple[int, int]:
    """推进 SplitMix64 状态并返回 (新状态, 64位输出)。"""
    new_state = (state + 0x9E3779B97F4A7C15) & MASK64
    z = new_state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    out = (z ^ (z >> 31)) & MASK64
    return new_state, out


class RNGProtocol(Protocol):
    def next_u64(self) -> int: ...
    def rand_below(self, n: int) -> int: ...
    def bernoulli(self, num: int, den: int) -> bool: ...
    def weighted_index(self, cum_weights: Sequence[int], total_weight: int) -> int: ...


class BaseRNG:
    """基于 64 位均匀整数流实现无偏拒绝采样。"""

    def next_u64(self) -> int:
        raise NotImplementedError

    def rand_below(self, n: int) -> int:
        if n <= 0:
            raise ValueError(f"上界 n 必须为正整数，当前为 {n}")
        if n == 1:
            return 0
        if n > TWO_POW_64:
            raise ValueError(f"上界 n={n} 超过 2^64")
        limit = (TWO_POW_64 // n) * n
        while True:
            x = self.next_u64()
            if x < limit:
                return x % n

    def bernoulli(self, num: int, den: int) -> bool:
        if den <= 0:
            raise ValueError(f"分母必须为正整数，当前为 {den}")
        if num <= 0:
            return False
        if num >= den:
            return True
        return self.rand_below(den) < num

    def weighted_index(self, cum_weights: Sequence[int], total_weight: int) -> int:
        if total_weight <= 0:
            raise ValueError(f"总权重必须为正整数，当前为 {total_weight}")
        return bisect.bisect_right(cum_weights, self.rand_below(total_weight))


class DeterministicRNG(BaseRNG):
    """SplitMix64 + xoshiro256** 确定性 64-bit PRNG，与 preview/app.js 逐位一致。"""

    __slots__ = ("seed", "_s0", "_s1", "_s2", "_s3")

    def __init__(self, seed: int) -> None:
        self.seed = int(seed) & MASK64
        sm = self.seed
        sm, self._s0 = splitmix64_next(sm)
        sm, self._s1 = splitmix64_next(sm)
        sm, self._s2 = splitmix64_next(sm)
        sm, self._s3 = splitmix64_next(sm)

    def next_u64(self) -> int:
        s0, s1, s2, s3 = self._s0, self._s1, self._s2, self._s3
        result = (_rotl64((s1 * 5) & MASK64, 7) * 9) & MASK64
        t = (s1 << 17) & MASK64
        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = _rotl64(s3, 45)
        self._s0, self._s1, self._s2, self._s3 = s0, s1, s2, s3
        return result


class OSCryptoRNG(BaseRNG):
    """基于操作系统熵源（os.urandom）的密码学安全 CSPRNG，供线上出牌调用。"""

    def next_u64(self) -> int:
        return int.from_bytes(os.urandom(8), byteorder="little", signed=False)
