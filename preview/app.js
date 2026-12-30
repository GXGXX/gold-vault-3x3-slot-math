/* 黄金金库 3x3 — 三标签页手感模拟器与 Seed 精确回放台
 * 与 Python src/gold_vault/rng.py & src/gold_vault/logic.py 严格逐位一致（64-bit BigInt）。
 */
(function () {
  "use strict";

  const MASK64 = (1n << 64n) - 1n;
  const TWO_POW_64 = 1n << 64n;

  function rotl64(x, k) {
    return ((x << k) | (x >> (64n - k))) & MASK64;
  }

  function splitmix64Next(state) {
    const newState = (state + 0x9e3779b97f4a7c15n) & MASK64;
    let z = newState;
    z = ((z ^ (z >> 30n)) * 0xbf58476d1ce4e5b9n) & MASK64;
    z = ((z ^ (z >> 27n)) * 0x94d049bb133111ebn) & MASK64;
    return [newState, (z ^ (z >> 31n)) & MASK64];
  }

  function gcd(a, b) {
    let x = Math.abs(a), y = Math.abs(b);
    while (y !== 0) { const t = x % y; x = y; y = t; }
    return x || 1;
  }

  class DeterministicRNG {
    constructor(seedBig) {
      this.seed = BigInt(seedBig) & MASK64;
      let sm = this.seed;
      [sm, this.s0] = splitmix64Next(sm);
      [sm, this.s1] = splitmix64Next(sm);
      [sm, this.s2] = splitmix64Next(sm);
      [sm, this.s3] = splitmix64Next(sm);
    }
    nextU64() {
      let { s0, s1, s2, s3 } = this;
      const res = (rotl64((s1 * 5n) & MASK64, 7n) * 9n) & MASK64;
      const t = (s1 << 17n) & MASK64;
      s2 ^= s0; s3 ^= s1; s1 ^= s2; s0 ^= s3; s2 ^= t;
      s3 = rotl64(s3, 45n);
      this.s0 = s0; this.s1 = s1; this.s2 = s2; this.s3 = s3;
      return res;
    }
    randBelow(n) {
      const nb = BigInt(n);
      if (nb <= 1n) return 0;
      const limit = (TWO_POW_64 / nb) * nb;
      while (true) {
        const x = this.nextU64();
        if (x < limit) return Number(x % nb);
      }
    }
    bernoulli(num, den) {
      if (num <= 0) return false;
      if (num >= den) return true;
      return this.randBelow(den) < num;
    }
    weightedIndex(cum, tot) {
      const r = this.randBelow(tot);
      let lo = 0, hi = cum.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (cum[mid] <= r) lo = mid + 1;
        else hi = mid;
      }
      return lo;
    }
  }

  function makeCum(weights) {
    const cum = [];
    let acc = 0;
    for (const w of weights) { acc += w; cum.push(acc); }
    return { cum, tot: acc };
  }

  function windowCount(strip, stop, sym) {
    const n = strip.length;
    return (strip[stop] === sym ? 1 : 0) + (strip[(stop + 1) % n] === sym ? 1 : 0) + (strip[(stop + 2) % n] === sym ? 1 : 0);
  }

  function windowSyms(strip, stop) {
    const n = strip.length;
    return [strip[stop], strip[(stop + 1) % n], strip[(stop + 2) % n]];
  }

  function exactRational(winB, mode, rules) {
    const [cn, cd] = rules.bet_costs[mode];
    const num = winB * cd;
    const g = gcd(num, cn);
    return [num / g, cn / g];
  }

  function classifyBin(mode, winB, isVault, initK, finalK, vaultSteps, hasCoin, hasCol) {
    if (mode === "NORMAL" || mode === "ANTE") {
      if (!isVault) {
        if (winB === 0) {
          if (hasCoin && !hasCol) return 1;
          if (hasCol && !hasCoin) return 2;
          return 0;
        }
        if (initK === 1 && winB <= 4) return 3;
        if (initK === 1 && winB <= 15) return 4;
        return 5;
      }
      if (winB < 40) return 6;
      if (winB < 180) return (vaultSteps >= 10 || finalK > initK) ? 7 : 8;
      if (winB < 500) return 9;
      return 10;
    }
    if (mode === "BUY_VAULT") {
      if (winB < 30) return 0;
      if (winB < 75) return 1;
      if (winB < 150) return 2;
      if (winB < 375) return 3;
      if (winB < 1500) return 4;
      return 5;
    }
    if (winB < 75) return 0;
    if (winB < 150) return 1;
    if (winB < 300) return 2;
    if (winB < 750) return 3;
    if (winB < 2000) return 4;
    return 5;
  }

  const COND_DEFS = [
    [1 << 0, "步", "重转落币", "获得"],
    [1 << 1, "步", "新增收集锁定", "获得"],
    [1 << 2, "步", "掉落奖池币", "获得"],
    [1 << 3, "场", "R3 听牌预告", "预告"],
    [1 << 4, "场", "落币未收集", "预告"],
    [1 << 5, "场", "多收集同屏", "获得"],
    [1 << 6, "场", "基础局收集得分", "获得"],
    [1 << 7, "局", "Vault 自然触发", "获得"],
    [1 << 8, "局", "Blitz 救场触发", "获得"],
    [1 << 9, "局", "局内收集升档", "获得"],
    [1 << 10, "局", "长线高潮重转(≥10步)", "获得"],
    [1 << 11, "局", "局内斩获奖池", "获得"],
    [1 << 12, "局", "触顶封顶", "获得"],
  ];

  function runVault(initK, initWin, cap, vals, cum, tot, jpSet, pCoin, pCol, rng) {
    let k = initK, totalWin = Math.min(cap, initWin), capped = initWin >= cap, r = 3, steps = 0, smask = 0;
    const traces = [];
    if (capped) return { totalWin, steps, finalK: k, capped, smask, traces };
    while (r > 0 && totalWin < cap) {
      steps += 1;
      const rBefore = r, kBefore = k;
      let coinSum = 0, hasCoin = false;
      const coinsHere = [];
      for (let ci = 0; ci < 6; ci++) {
        if (rng.bernoulli(pCoin[0], pCoin[1])) {
          const val = vals[rng.weightedIndex(cum, tot)];
          coinSum += val; hasCoin = true; smask |= 1 << 0;
          if (jpSet.has(val)) smask |= 1 << 2;
          coinsHere.push([ci, val]);
        }
      }
      let mp = 0;
      for (let j = 0; j < 3 - k; j++) if (rng.bernoulli(pCol[0], pCol[1])) mp += 1;
      if (mp > 0) smask |= 1 << 1;
      let stepWin = 0;
      if (!hasCoin && mp === 0) r -= 1;
      else {
        k += mp; stepWin = k * coinSum;
        if (totalWin + stepWin >= cap) { totalWin = cap; capped = true; } else totalWin += stepWin;
        r = 3;
      }
      traces.push({ step: steps, rBefore, rAfter: r, kBefore, kAfter: k, mp, coinsHere, stepWin, totalWin, capped });
      if (capped) break;
    }
    return { totalWin, steps, finalK: k, capped, smask, traces };
  }

  function replay(rules, mode, seedBig) {
    const rng = new DeterministicRNG(seedBig);
    const vals = rules.coin_values;
    const jpSet = new Set(Object.values(rules.jackpot_values));
    const cap = rules.max_win_cap;
    const bTab = makeCum(rules.weights.base);
    const vTab = makeCum(rules.weights.vault);
    const sTab = makeCum(rules.weights.super);
    let mask = 0;

    if (mode === "NORMAL" || mode === "ANTE") {
      const r1 = rules.strips.reel1_norm, r2 = rules.strips.reel2_norm;
      const r3 = mode === "NORMAL" ? rules.strips.reel3_norm : rules.strips.reel3_ante;
      const s1 = rng.randBelow(r1.length), s2 = rng.randBelow(r2.length), s3 = rng.randBelow(r3.length);
      const n1 = windowCount(r1, s1, 1), n2 = windowCount(r2, s2, 2), n3 = windowCount(r3, s3, 1);
      const w1 = windowSyms(r1, s1), w2 = windowSyms(r2, s2), w3 = windowSyms(r3, s3);
      const cR1 = []; for (let i = 0; i < n1; i++) cR1.push(vals[rng.weightedIndex(bTab.cum, bTab.tot)]);
      const cR3 = []; for (let i = 0; i < n3; i++) cR3.push(vals[rng.weightedIndex(bTab.cum, bTab.tot)]);
      const cSum = cR1.reduce((a, b) => a + b, 0) + cR3.reduce((a, b) => a + b, 0);
      if (cR1.some((v) => jpSet.has(v)) || cR3.some((v) => jpSet.has(v))) mask |= 1 << 2;
      if (n2 >= 2) mask |= 1 << 5;

      if (n1 >= 1 && n2 >= 1 && n3 >= 1) {
        mask |= 1 << 7;
        const v = runVault(n2, n2 * cSum, cap, vals, vTab.cum, vTab.tot, jpSet, rules.probabilities.p_coin_vault, rules.probabilities.p_col_vault, rng);
        mask |= v.smask;
        if (v.finalK > n2) mask |= 1 << 9; if (v.steps >= 10) mask |= 1 << 10;
        if (mask & (1 << 2)) mask |= 1 << 11; if (v.capped) mask |= 1 << 12;
        const [pn, pd] = exactRational(v.totalWin, mode, rules);
        return { mode, seed: rng.seed.toString(), win_b: v.totalWin, payout_num: pn, payout_den: pd, bin_idx: classifyBin(mode, v.totalWin, true, n2, v.finalK, v.steps, true, true), cond_mask: mask, is_vault: true, is_blitz: false, capped: v.capped, vault_steps: v.steps, init_k: n2, final_k: v.finalK, stops: [s1, s2, s3], w1, w2, w3, cR1, cR3, traces: v.traces };
      }

      if (n1 >= 1 && n2 >= 1 && n3 === 0) mask |= 1 << 3;
      else if (n2 === 0 && (n1 >= 1 || n3 >= 1)) mask |= 1 << 4;

      if (n1 + n2 + n3 >= 1) {
        const pb = mode === "NORMAL" ? rules.probabilities.p_blitz_norm : rules.probabilities.p_blitz_ante;
        if (rng.bernoulli(pb[0], pb[1])) {
          if (n1 === 0) cR1.push(vals[rng.weightedIndex(bTab.cum, bTab.tot)]);
          if (n3 === 0) cR3.push(vals[rng.weightedIndex(bTab.cum, bTab.tot)]);
          if (cR1.some((v) => jpSet.has(v)) || cR3.some((v) => jpSet.has(v))) mask |= 1 << 2;
          const k0 = Math.max(n2, 1), allS = cR1.reduce((a, b) => a + b, 0) + cR3.reduce((a, b) => a + b, 0);
          mask |= 1 << 8;
          const v = runVault(k0, k0 * allS, cap, vals, vTab.cum, vTab.tot, jpSet, rules.probabilities.p_coin_vault, rules.probabilities.p_col_vault, rng);
          mask |= v.smask;
          if (v.finalK > k0) mask |= 1 << 9; if (v.steps >= 10) mask |= 1 << 10;
          if (mask & (1 << 2)) mask |= 1 << 11; if (v.capped) mask |= 1 << 12;
          const [pn, pd] = exactRational(v.totalWin, mode, rules);
          return { mode, seed: rng.seed.toString(), win_b: v.totalWin, payout_num: pn, payout_den: pd, bin_idx: classifyBin(mode, v.totalWin, true, k0, v.finalK, v.steps, true, true), cond_mask: mask, is_vault: true, is_blitz: true, capped: v.capped, vault_steps: v.steps, init_k: k0, final_k: v.finalK, stops: [s1, s2, s3], w1, w2, w3, cR1, cR3, traces: v.traces };
        }
      }

      if (n2 >= 1 && cSum > 0) {
        const rw = n2 * cSum, capped = rw >= cap, wb = capped ? cap : rw;
        mask |= 1 << 6; if (capped) mask |= 1 << 12;
        const [pn, pd] = exactRational(wb, mode, rules);
        return { mode, seed: rng.seed.toString(), win_b: wb, payout_num: pn, payout_den: pd, bin_idx: classifyBin(mode, wb, false, n2, n2, 0, true, true), cond_mask: mask, is_vault: false, is_blitz: false, capped, vault_steps: 0, init_k: n2, final_k: n2, stops: [s1, s2, s3], w1, w2, w3, cR1, cR3, traces: [] };
      }

      return { mode, seed: rng.seed.toString(), win_b: 0, payout_num: 0, payout_den: 1, bin_idx: classifyBin(mode, 0, false, n2, n2, 0, (n1 + n3) > 0, n2 > 0), cond_mask: mask, is_vault: false, is_blitz: false, capped: false, vault_steps: 0, init_k: n2, final_k: n2, stops: [s1, s2, s3], w1, w2, w3, cR1, cR3, traces: [] };
    }

    if (mode === "BUY_VAULT") {
      const rTab = makeCum(rules.buy_entry_rows.map((r) => r[3]));
      const [n1, n2, n3] = rules.buy_entry_rows[rng.weightedIndex(rTab.cum, rTab.tot)];
      const cR1 = []; for (let i = 0; i < n1; i++) cR1.push(vals[rng.weightedIndex(bTab.cum, bTab.tot)]);
      const cR3 = []; for (let i = 0; i < n3; i++) cR3.push(vals[rng.weightedIndex(bTab.cum, bTab.tot)]);
      if (cR1.some((v) => jpSet.has(v)) || cR3.some((v) => jpSet.has(v))) mask |= 1 << 2;
      if (n2 >= 2) mask |= 1 << 5; mask |= 1 << 7;
      const cSum = cR1.reduce((a, b) => a + b, 0) + cR3.reduce((a, b) => a + b, 0);
      const v = runVault(n2, n2 * cSum, cap, vals, vTab.cum, vTab.tot, jpSet, rules.probabilities.p_coin_vault, rules.probabilities.p_col_vault, rng);
      mask |= v.smask; if (v.finalK > n2) mask |= 1 << 9; if (v.steps >= 10) mask |= 1 << 10;
      if (mask & (1 << 2)) mask |= 1 << 11; if (v.capped) mask |= 1 << 12;
      const [pn, pd] = exactRational(v.totalWin, mode, rules);
      return { mode, seed: rng.seed.toString(), win_b: v.totalWin, payout_num: pn, payout_den: pd, bin_idx: classifyBin(mode, v.totalWin, true, n2, v.finalK, v.steps, true, true), cond_mask: mask, is_vault: true, is_blitz: false, capped: v.capped, vault_steps: v.steps, init_k: n2, final_k: v.finalK, stops: null, w1: null, w2: null, w3: null, cR1, cR3, traces: v.traces };
    }

    const kTab = makeCum(rules.super_k_weights.map((x) => x[1]));
    const n2 = rules.super_k_weights[rng.weightedIndex(kTab.cum, kTab.tot)][0];
    const cR1 = [vals[rng.weightedIndex(sTab.cum, sTab.tot)], vals[rng.weightedIndex(sTab.cum, sTab.tot)]];
    const cR3 = [vals[rng.weightedIndex(sTab.cum, sTab.tot)], vals[rng.weightedIndex(sTab.cum, sTab.tot)]];
    if (cR1.some((v) => jpSet.has(v)) || cR3.some((v) => jpSet.has(v))) mask |= 1 << 2;
    if (n2 >= 2) mask |= 1 << 5; mask |= 1 << 7;
    const cSum = cR1[0] + cR1[1] + cR3[0] + cR3[1];
    const v = runVault(n2, n2 * cSum, cap, vals, sTab.cum, sTab.tot, jpSet, rules.probabilities.p_coin_super, rules.probabilities.p_col_super, rng);
    mask |= v.smask; if (v.finalK > n2) mask |= 1 << 9; if (v.steps >= 10) mask |= 1 << 10;
    if (mask & (1 << 2)) mask |= 1 << 11; if (v.capped) mask |= 1 << 12;
    const [pn, pd] = exactRational(v.totalWin, mode, rules);
    return { mode, seed: rng.seed.toString(), win_b: v.totalWin, payout_num: pn, payout_den: pd, bin_idx: classifyBin(mode, v.totalWin, true, n2, v.finalK, v.steps, true, true), cond_mask: mask, is_vault: true, is_blitz: false, capped: v.capped, vault_steps: v.steps, init_k: n2, final_k: v.finalK, stops: null, w1: null, w2: null, w3: null, cR1, cR3, traces: v.traces };
  }

  if (typeof window === "undefined") {
    module.exports = { DeterministicRNG, replay };
    return;
  }

  // ================= Browser Workbench UI =================
  const DATA = window.GOLD_VAULT_PREVIEW;
  const el = (id) => document.getElementById(id);
  const COST_MAP = { NORMAL: 1.0, ANTE: 1.5, BUY_VAULT: 75.0, SUPER_BUY: 150.0 };
  const JP_SET = new Set(Object.values(DATA.rules.jackpot_values));
  const JP_NAMES = Object.fromEntries(Object.entries(DATA.rules.jackpot_values).map(([k, v]) => [v, k]));

  el("rulesHash").textContent = `规则 SHA-256: ${DATA.rules_hash.slice(0, 12)}… · 池规模 ${DATA.pool_record_count.toLocaleString()} 条`;

  // Create 3x3 boards for Tab 1 & Tab 3
  function initBoard(id) {
    const arr = [];
    for (let i = 0; i < 9; i++) {
      const d = document.createElement("div");
      d.className = "cell"; d.textContent = "—";
      el(id).appendChild(d); arr.push(d);
    }
    return arr;
  }
  const playCells = initBoard("playBoard");
  const replayCells = initBoard("replayBoard");

  function renderBoard(cells, res) {
    for (let i = 0; i < 9; i++) { cells[i].className = "cell"; cells[i].textContent = "—"; }
    const r1Rows = [], r2Rows = [], r3Rows = [];
    if (res.w1) {
      for (let i = 0; i < 3; i++) {
        if (res.w1[i] === 1) r1Rows.push(i);
        if (res.w2[i] === 2) r2Rows.push(i);
        if (res.w3[i] === 1) r3Rows.push(i);
      }
    }
    res.cR1.forEach((v, idx) => {
      const row = r1Rows[idx] !== undefined ? r1Rows[idx] : idx;
      const c = cells[row * 3];
      c.className = "cell coin" + (JP_SET.has(v) ? " jp" : "");
      c.innerHTML = `${v}×` + (JP_NAMES[v] ? `<span class="tag">${JP_NAMES[v]}</span>` : "");
    });
    res.cR3.forEach((v, idx) => {
      const row = r3Rows[idx] !== undefined ? r3Rows[idx] : idx;
      const c = cells[row * 3 + 2];
      c.className = "cell coin" + (JP_SET.has(v) ? " jp" : "");
      c.innerHTML = `${v}×` + (JP_NAMES[v] ? `<span class="tag">${JP_NAMES[v]}</span>` : "");
    });
    for (let i = 0; i < res.init_k; i++) {
      const row = r2Rows[i] !== undefined ? r2Rows[i] : i;
      const c = cells[row * 3 + 1];
      c.className = "cell collect"; c.textContent = "收集";
    }
  }

  // Tabs
  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${tabName}`));
  }
  el("tabNav").addEventListener("click", (e) => {
    const b = e.target.closest(".tab-btn");
    if (b) switchTab(b.dataset.tab);
  });

  // Active weights helper
  let customWeights = {}; // mode -> int[]
  function getModeWeights(mode, pid) {
    if (pid === "__CUSTOM__") {
      if (customWeights[mode]) return customWeights[mode];
      return DATA.profiles.rtp_960_high_vol.modes[mode].weights.slice();
    }
    if (pid === "__INTERP_955__") {
      return null; // special dual-anchor draw
    }
    return DATA.profiles[pid].modes[mode].weights.slice();
  }

  function calcTheoryStats(mode, pid) {
    const bins = DATA.modes_bins[mode];
    if (pid === "__INTERP_955__") {
      const a = DATA.profiles.rtp_940.modes[mode];
      const b = DATA.profiles.rtp_960_high_vol.modes[mode];
      return { rtp: 0.25 * a.expected_rtp + 0.75 * b.expected_rtp, hit: 0.25 * a.hit_rate + 0.75 * b.hit_rate };
    }
    const w = getModeWeights(mode, pid);
    const tot = w.reduce((x, y) => x + y, 0) || 1;
    let rtp = 0, hit = 0;
    for (let i = 0; i < w.length; i++) {
      const p = w[i] / tot;
      rtp += p * bins[i].mean_ratio;
      if (bins[i].mean_ratio > 0) hit += p;
    }
    return { rtp, hit };
  }

  function pickSampleFromProfile(mode, pid) {
    let usePid = pid, label = pid;
    if (pid === "__INTERP_955__") {
      const pick94 = Math.random() < 0.25;
      usePid = pick94 ? "rtp_940" : "rtp_960_high_vol";
      label = pick94 ? "95.5%→94.0%" : "95.5%→96.0%";
    } else if (pid === "__CUSTOM__") {
      label = "自定义权重";
    } else {
      label = DATA.profiles[pid].name;
    }
    const w = getModeWeights(mode, usePid);
    const tot = w.reduce((a, b) => a + b, 0);
    let r = Math.random() * tot, bIdx = w.length - 1;
    for (let i = 0; i < w.length; i++) {
      r -= w[i];
      if (r <= 0) { bIdx = i; break; }
    }
    const bObj = DATA.modes_bins[mode][bIdx];
    const sArr = bObj.samples;
    const picked = sArr[Math.floor(Math.random() * sArr.length)];
    // picked: [seedStr, winB, vaultSteps, isVault]
    return { seed: picked[0], win_b: picked[1], steps: picked[2], is_vault: picked[3] === 1, bin_idx: bIdx, bin_code: bObj.code, bin_name: bObj.name, anchor: label };
  }

  function updateHeaderMeta() {
    const mode = el("modeSel").value, pid = el("profileSel").value;
    const th = calcTheoryStats(mode, pid);
    el("profileMeta").textContent = `理论 RTP ${(th.rtp * 100).toFixed(2)}% · 理论命中率 ${(th.hit * 100).toFixed(2)}%`;
  }

  // 按设备像素比放大画布，避免高清屏上文字和线条发糊；绘制代码仍用逻辑尺寸 W × H
  function prepCanvas(canvas) {
    if (!canvas.dataset.w) { canvas.dataset.w = canvas.width; canvas.dataset.h = canvas.height; }
    const W = Number(canvas.dataset.w), H = Number(canvas.dataset.h);
    const d = Math.max(2, window.devicePixelRatio || 1);
    canvas.width = W * d; canvas.height = H * d;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(d, 0, 0, d, 0, 0);
    return { ctx, W, H };
  }

  // ================= Tab 1: Single Player Feel Simulator =================
  let playState = null;
  let stopFlag = false;
  let running = false;

  function resetPlay() {
    stopFlag = true;
    const startBal = Number(el("bankrollSel").value);
    playState = {
      startBal, bal: startBal, spins: 0, wager: 0, won: 0, hits: 0, vaults: 0,
      curDry: 0, maxDry: 0, maxWinMult: 0, ruinSpin: null,
      history: [startBal], vaultMarks: [], events: [],
    };
    el("playStatus").className = "spin-status";
    el("playStatus").textContent = `已重置：本金 ${startBal.toFixed(0)} B`;
    el("eventList").innerHTML = `<div class="muted">暂无关键事件</div>`;
    for (let i = 0; i < 9; i++) { playCells[i].className = "cell"; playCells[i].textContent = "—"; }
    updatePlayUI();
  }

  function updatePlayUI() {
    const st = playState, mode = el("modeSel").value, pid = el("profileSel").value;
    const th = calcTheoryStats(mode, pid);
    const diff = st.bal - st.startBal;
    const balEl = el("kpiBal");
    if (st.ruinSpin !== null) {
      balEl.className = "red"; balEl.textContent = `${st.bal.toFixed(1)} B（第${st.ruinSpin}转破产）`;
    } else {
      balEl.className = diff >= 0 ? "green" : "";
      balEl.textContent = `${st.bal.toFixed(1)} B (${diff >= 0 ? "+" : ""}${diff.toFixed(1)})`;
    }
    el("kpiRtp").textContent = `${st.wager > 0 ? ((st.won / st.wager) * 100).toFixed(1) + "%" : "—"} / ${(th.rtp * 100).toFixed(1)}%`;
    el("kpiHit").textContent = `${st.spins > 0 ? ((st.hits / st.spins) * 100).toFixed(1) + "%" : "—"} / ${(th.hit * 100).toFixed(1)}%`;
    el("kpiVault").textContent = st.vaults > 0 ? `${st.vaults} 次（约 ${(st.spins / st.vaults).toFixed(0)} 局/次）` : "0 次";
    el("kpiDry").textContent = `${st.curDry} / ${st.maxDry} 局`;
    el("kpiMax").textContent = `${st.maxWinMult.toFixed(1)}×`;
    el("ruinTag").textContent = st.ruinSpin !== null ? `已于第 ${st.ruinSpin} 转破产` : `已转 ${st.spins} 局`;
    drawBalChart();
  }

  function drawBalChart() {
    const { ctx, W, H } = prepCanvas(el("balChart"));
    ctx.clearRect(0, 0, W, H);
    const st = playState, vals = st.history;
    const padL = 48, padR = 14, padT = 16, padB = 26;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const maxY = Math.max(st.startBal * 1.4, ...vals, 10);
    const minY = 0;
    const xOf = (i) => padL + (vals.length <= 1 ? 0 : (i / (vals.length - 1)) * plotW);
    const yOf = (v) => padT + plotH - ((v - minY) / (maxY - minY)) * plotH;

    // Grid & Y labels
    ctx.strokeStyle = "#e5e7eb"; ctx.lineWidth = 1; ctx.fillStyle = "#595959"; ctx.font = "11px 'Microsoft YaHei'";
    for (let g = 0; g <= 4; g++) {
      const yv = (maxY * g) / 4, yy = yOf(yv);
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(W - padR, yy); ctx.stroke();
      ctx.fillText(yv.toFixed(0), 6, yy + 4);
    }

    // Start bankroll line
    ctx.strokeStyle = "#94a3b8"; ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(padL, yOf(st.startBal)); ctx.lineTo(W - padR, yOf(st.startBal)); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#64748b"; ctx.fillText(`本金 ${st.startBal}`, padL + 4, Math.max(padT + 10, yOf(st.startBal) - 4));

    // 0B bankruptcy line
    ctx.strokeStyle = "rgba(192,0,0,0.45)"; ctx.beginPath(); ctx.moveTo(padL, yOf(0)); ctx.lineTo(W - padR, yOf(0)); ctx.stroke();

    // Trajectory
    if (vals.length > 1) {
      ctx.strokeStyle = "#1f3864"; ctx.lineWidth = 2;
      ctx.beginPath();
      vals.forEach((v, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(v)); else ctx.lineTo(xOf(i), yOf(v)); });
      ctx.stroke();
    }

    // Vault dots (green)
    ctx.fillStyle = "#1e7145";
    for (const sp of st.vaultMarks) {
      if (sp < vals.length) {
        ctx.beginPath(); ctx.arc(xOf(sp), yOf(vals[sp]), 3.5, 0, Math.PI * 2); ctx.fill();
      }
    }

    // Ruin X (red)
    if (st.ruinSpin !== null && st.ruinSpin < vals.length) {
      const rx = xOf(st.ruinSpin), ry = yOf(vals[st.ruinSpin]);
      ctx.strokeStyle = "#c00000"; ctx.lineWidth = 2.5;
      ctx.beginPath(); ctx.moveTo(rx - 5, ry - 5); ctx.lineTo(rx + 5, ry + 5); ctx.moveTo(rx + 5, ry - 5); ctx.lineTo(rx - 5, ry + 5); ctx.stroke();
    }
    ctx.fillStyle = "#595959"; ctx.fillText("转数 (Spin)", W - 72, H - 6);
  }

  function pushEvent(ev) {
    playState.events.unshift(ev);
    if (playState.events.length > 30) playState.events.pop();
    const wrap = el("eventList");
    wrap.innerHTML = "";
    for (const e of playState.events) {
      const row = document.createElement("div");
      row.className = "ev-item " + (e.kind || "");
      row.innerHTML = `<span>#${e.spin} · ${e.text}</span><button data-seed="${e.seed}" data-mode="${e.mode}">回放此局</button>`;
      row.querySelector("button").addEventListener("click", (evt) => {
        const s = evt.target.dataset.seed, m = evt.target.dataset.mode;
        el("modeSel").value = m; renderQuickBins();
        showReplay(m, s, `试玩第 #${e.spin} 局`);
        switchTab("replay");
      });
      wrap.appendChild(row);
    }
  }

  function stepOneSpin(renderFull) {
    const mode = el("modeSel").value, pid = el("profileSel").value, cost = COST_MAP[mode];
    const st = playState;
    if (st.bal < cost) {
      if (st.ruinSpin === null) {
        st.ruinSpin = st.spins;
        el("playStatus").className = "spin-status ruin";
        el("playStatus").textContent = `资产不足 ${cost}B，已于第 ${st.spins} 转破产！`;
        pushEvent({ spin: st.spins, text: `破产（剩余 ${st.bal.toFixed(1)}B < ${cost}B）`, seed: st.lastSeed || "1", mode, kind: "ruin" });
      }
      return { stopped: true, hitVault: false };
    }
    const pick = pickSampleFromProfile(mode, pid);
    st.lastSeed = pick.seed;
    st.spins += 1; st.wager += cost; st.bal = st.bal - cost + pick.win_b; st.won += pick.win_b;
    const mult = pick.win_b / cost;
    if (mult > st.maxWinMult) st.maxWinMult = mult;
    if (pick.win_b > 0) { st.hits += 1; st.curDry = 0; } else { st.curDry += 1; if (st.curDry > st.maxDry) st.maxDry = st.curDry; }
    if (pick.is_vault) { st.vaults += 1; st.vaultMarks.push(st.spins); }
    st.history.push(st.bal);

    const winWord = pick.win_b > cost ? "赢" : pick.win_b > 0 ? "返还（未超过注额）" : "未中奖";
    if (pick.is_vault) pushEvent({ spin: st.spins, text: `进 Feature (Vault) ${pick.bin_name} · ${winWord} ${pick.win_b}B (${mult.toFixed(1)}×)`, seed: pick.seed, mode, kind: "vault" });
    else if (mult >= 10) pushEvent({ spin: st.spins, text: `${pick.bin_name} · 赢 ${pick.win_b}B (${mult.toFixed(1)}×)`, seed: pick.seed, mode, kind: "" });

    if (st.bal < cost && st.ruinSpin === null) {
      st.ruinSpin = st.spins;
      pushEvent({ spin: st.spins, text: `破产（剩余 ${st.bal.toFixed(1)}B）`, seed: pick.seed, mode, kind: "ruin" });
    }

    if (renderFull) {
      const full = replay(DATA.rules, mode, BigInt(pick.seed));
      renderBoard(playCells, full);
      el("playStatus").className = "spin-status " + (st.ruinSpin === st.spins ? "ruin" : pick.win_b > cost ? "win" : "");
      el("playStatus").textContent = `#${st.spins} · ${pick.bin_code} ${pick.bin_name}${pick.win_b > 0 ? ` · ${winWord} ${pick.win_b}B，${mult.toFixed(2)}×注额` : ` · ${winWord}`}${pick.is_vault ? ` · Vault ${pick.steps}步` : ""}`;
    }
    return { stopped: st.ruinSpin !== null, hitVault: pick.is_vault };
  }

  function setBusy(b) {
    running = b;
    ["spin1Btn", "spin50Btn", "spin200Btn", "spinUntilBtn"].forEach((id) => el(id).disabled = b);
    el("stopBtn").disabled = !b;
  }

  async function runBatchSpins(count, stopOnVault) {
    if (running) return;
    stopFlag = false; setBusy(true);
    const fast = el("fastChk").checked;
    for (let i = 0; i < count; i++) {
      if (stopFlag) break;
      const isLast = i === count - 1;
      const r = stepOneSpin(!fast || isLast || stopOnVault);
      if (!fast || i % 10 === 9 || isLast || r.stopped || (stopOnVault && r.hitVault)) updatePlayUI();
      if (r.stopped || (stopOnVault && r.hitVault)) break;
      if (!fast) await new Promise((res) => setTimeout(res, 70));
    }
    updatePlayUI(); setBusy(false);
  }

  el("spin1Btn").addEventListener("click", () => { if (!running) { stepOneSpin(true); updatePlayUI(); } });
  el("spin50Btn").addEventListener("click", () => runBatchSpins(50, false));
  el("spin200Btn").addEventListener("click", () => runBatchSpins(200, false));
  el("spinUntilBtn").addEventListener("click", () => runBatchSpins(1000, true));
  el("stopBtn").addEventListener("click", () => { stopFlag = true; });
  el("resetPlayBtn").addEventListener("click", resetPlay);

  // ================= Tab 2: 500-Player Stress Test & Online Weight Editor =================
  function pct(arr, q) {
    if (!arr.length) return 0;
    const s = arr.slice().sort((a, b) => a - b);
    return s[Math.min(s.length - 1, Math.floor((s.length - 1) * q))];
  }

  function runSessionStress(mode, pid, startBal, maxSpins, nPlayers) {
    const cost = COST_MAP[mode];
    let ruined = 0, profit = 0, doubled = 0, totalVaults = 0, zeroVault = 0, sawVaultBeforeBust = 0;
    const ruinSpins = [], maxDrys = [], samplePaths = [];
    const balBySpin = Array.from({ length: maxSpins + 1 }, () => new Float32Array(nPlayers));

    for (let p = 0; p < nPlayers; p++) {
      let bal = startBal, alive = true, curDry = 0, mDry = 0, vCnt = 0;
      balBySpin[0][p] = bal;
      for (let s = 1; s <= maxSpins; s++) {
        if (alive && bal >= cost) {
          const pick = pickSampleFromProfile(mode, pid);
          bal = bal - cost + pick.win_b;
          if (pick.win_b > 0) curDry = 0;
          else { curDry += 1; if (curDry > mDry) mDry = curDry; }
          if (pick.is_vault) vCnt += 1;
          if (bal < cost) { alive = false; ruined += 1; ruinSpins.push(s); }
        }
        balBySpin[s][p] = bal;
      }
      if (bal > startBal) profit += 1;
      if (bal >= 2 * startBal) doubled += 1;
      totalVaults += vCnt;
      if (vCnt === 0) zeroVault += 1;
      else sawVaultBeforeBust += 1;
      maxDrys.push(mDry);
      if (p < 20) samplePaths.push(Array.from({ length: maxSpins + 1 }, (_, i) => balBySpin[i][p]));
    }

    const p10 = [], p50 = [], p90 = [];
    for (let s = 0; s <= maxSpins; s++) {
      const col = Array.from(balBySpin[s]).sort((a, b) => a - b);
      p10.push(col[Math.floor(nPlayers * 0.1)]);
      p50.push(col[Math.floor(nPlayers * 0.5)]);
      p90.push(col[Math.floor(nPlayers * 0.9)]);
    }
    return {
      ruinRate: ruined / nPlayers,
      ruinSpinMed: ruinSpins.length ? pct(ruinSpins, 0.5) : null,
      profitRate: profit / nPlayers,
      doubleRate: doubled / nPlayers,
      avgVaults: totalVaults / nPlayers,
      zeroVaultRate: zeroVault / nPlayers,
      seeVaultBeforeBustRate: sawVaultBeforeBust / nPlayers,
      dryP50: pct(maxDrys, 0.5),
      dryP90: pct(maxDrys, 0.9),
      dryP99: pct(maxDrys, 0.99),
      startBal, maxSpins, samplePaths, p10, p50, p90,
    };
  }

  function renderStressTable(nameA, resA, nameB, resB) {
    el("colA").textContent = nameA;
    el("colB").classList.toggle("hidden", !resB);
    if (resB) el("colB").textContent = nameB;
    const rows = [
      ["破产率", (r) => `${(r.ruinRate * 100).toFixed(1)}%`],
      ["中位破产转数（第几转破产）", (r) => r.ruinSpinMed !== null ? `第 ${r.ruinSpinMed} 转` : "未破产"],
      ["盈利占比（期末 > 初始本金）", (r) => `${(r.profitRate * 100).toFixed(1)}%`],
      ["翻倍占比（期末 ≥ 2× 本金）", (r) => `${(r.doubleRate * 100).toFixed(1)}%`],
      ["每人平均进 Feature (Vault) 次数", (r) => `${r.avgVaults.toFixed(2)} 次`],
      ["输光前见到 Feature (Vault) 率", (r) => `${(r.seeVaultBeforeBustRate * 100).toFixed(1)}%`],
      ["全程未进 Feature", (r) => `${(r.zeroVaultRate * 100).toFixed(1)}%`],
      ["最大连空 P50（中位）", (r) => `${r.dryP50} 局`],
      ["最大连空 P90", (r) => `${r.dryP90} 局`],
      ["最大连空 P99", (r) => `${r.dryP99} 局`],
    ];
    el("stressTbody").innerHTML = rows.map(([lbl, fn]) =>
      `<tr><td class="left"><strong>${lbl}</strong></td><td>${fn(resA)}</td>${resB ? `<td>${fn(resB)}</td>` : ""}</tr>`
    ).join("");
    drawFanChart(resA);
  }

  function drawFanChart(res) {
    const { ctx, W, H } = prepCanvas(el("fanChart"));
    ctx.clearRect(0, 0, W, H);
    const padL = 46, padR = 14, padT = 16, padB = 26;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const maxY = Math.max(res.startBal * 2.2, ...res.p90, 20);
    const xOf = (i) => padL + (i / res.maxSpins) * plotW;
    const yOf = (v) => padT + plotH - Math.min(1, v / maxY) * plotH;

    ctx.strokeStyle = "#e5e7eb"; ctx.fillStyle = "#595959"; ctx.font = "11px 'Microsoft YaHei'";
    for (let g = 0; g <= 4; g++) {
      const yv = (maxY * g) / 4, yy = yOf(yv);
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(W - padR, yy); ctx.stroke();
      ctx.fillText(yv.toFixed(0), 6, yy + 4);
    }

    // 20 translucent player paths
    ctx.strokeStyle = "rgba(31,56,100,0.14)"; ctx.lineWidth = 1;
    for (const path of res.samplePaths) {
      ctx.beginPath();
      path.forEach((v, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(v)); else ctx.lineTo(xOf(i), yOf(v)); });
      ctx.stroke();
    }

    // P90 / P10 dashed
    ctx.setLineDash([5, 4]); ctx.lineWidth = 1.6;
    ctx.strokeStyle = "#1e7145";
    ctx.beginPath(); res.p90.forEach((v, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(v)); else ctx.lineTo(xOf(i), yOf(v)); }); ctx.stroke();
    ctx.strokeStyle = "#c00000";
    ctx.beginPath(); res.p10.forEach((v, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(v)); else ctx.lineTo(xOf(i), yOf(v)); }); ctx.stroke();
    ctx.setLineDash([]);

    // P50 bold
    ctx.strokeStyle = "#1f3864"; ctx.lineWidth = 2.6;
    ctx.beginPath(); res.p50.forEach((v, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(v)); else ctx.lineTo(xOf(i), yOf(v)); }); ctx.stroke();

    ctx.fillStyle = "#1e7145"; ctx.fillText("P90", W - 40, Math.max(14, yOf(res.p90[res.maxSpins]) - 4));
    ctx.fillStyle = "#1f3864"; ctx.fillText("P50", W - 40, Math.max(26, yOf(res.p50[res.maxSpins]) - 4));
    ctx.fillStyle = "#c00000"; ctx.fillText("P10", W - 40, Math.min(H - 30, yOf(res.p10[res.maxSpins]) - 4));
  }

  el("runStressBtn").addEventListener("click", () => {
    const mode = el("modeSel").value, pid = el("profileSel").value;
    const bal = Number(el("bankrollSel").value), maxSp = Number(el("stressSpinsSel").value);
    const label = pid === "__INTERP_955__" ? "95.5% 插值" : pid === "__CUSTOM__" ? "自定义权重" : DATA.profiles[pid].name;
    const res = runSessionStress(mode, pid, bal, maxSp, 500);
    renderStressTable(label, res, null, null);
  });

  el("compareBtn").addEventListener("click", () => {
    const mode = el("modeSel").value, bal = Number(el("bankrollSel").value), maxSp = Number(el("stressSpinsSel").value);
    const rHV = runSessionStress(mode, "rtp_960_high_vol", bal, maxSp, 500);
    const rHH = runSessionStress(mode, "rtp_960_high_hit", bal, maxSp, 500);
    renderStressTable("96.0% 高波动（14.5%命中）", rHV, "96.0% 高命中（22.0%命中）", rHH);
  });

  // Online Weight Editor
  function renderWeightEditor() {
    const mode = el("modeSel").value, pid = el("profileSel").value;
    const srcPid = (pid === "__INTERP_955__" || pid === "__CUSTOM__") ? (customWeights[mode] ? "__CUSTOM__" : "rtp_960_high_vol") : pid;
    const weights = getModeWeights(mode, srcPid).slice();
    const bins = DATA.modes_bins[mode];
    const tb = el("weightTbody");
    tb.innerHTML = "";
    bins.forEach((b, i) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td class="center"><strong>${b.code}</strong></td><td class="left">${b.name}</td><td class="center ${b.concept === "获得" ? "green-txt" : "muted"}">${b.concept}</td><td>${b.mean_ratio.toFixed(2)}</td><td><input class="w-in" type="number" min="0" step="10" data-idx="${i}" value="${weights[i]}" /></td><td id="wp_${i}">—</td><td id="wc_${i}">—</td><td id="wr_${i}">—</td>`;
      tb.appendChild(tr);
    });
    tb.querySelectorAll("input.w-in").forEach((inp) => inp.addEventListener("input", refreshWeightCalc));
    refreshWeightCalc();
  }

  function readEditorWeights() {
    return Array.from(el("weightTbody").querySelectorAll("input.w-in")).map((inp) => Math.max(0, Math.round(Number(inp.value) || 0)));
  }

  function refreshWeightCalc() {
    const mode = el("modeSel").value, bins = DATA.modes_bins[mode];
    const w = readEditorWeights(), tot = w.reduce((a, b) => a + b, 0) || 1;
    let rtp = 0, hit = 0, vRate = 0;
    bins.forEach((b, i) => {
      const p = w[i] / tot, rc = p * b.mean_ratio;
      rtp += rc; if (b.mean_ratio > 0) hit += p; vRate += p * b.is_vault_rate;
      el(`wp_${i}`).textContent = `${(p * 100).toFixed(2)}%`;
      el(`wc_${i}`).textContent = p > 0 ? (1 / p).toFixed(1) : "—";
      el(`wr_${i}`).textContent = `${(rc * 100).toFixed(2)}%`;
    });
    el("weightTfoot").innerHTML = `<tr><td colspan="4" class="left">合计（实时重算）</td><td>${tot.toLocaleString()}</td><td>100.00%</td><td>命中 ${(hit * 100).toFixed(2)}%</td><td class="${Math.abs(rtp - 0.96) < 0.002 ? "green-txt" : ""}">RTP ${(rtp * 100).toFixed(2)}% · Vault ${(vRate * 100).toFixed(2)}%</td></tr>`;
  }

  el("applyWeightBtn").addEventListener("click", () => {
    const mode = el("modeSel").value, w = readEditorWeights();
    if (w.reduce((a, b) => a + b, 0) <= 0) return;
    customWeights[mode] = w;
    el("profileSel").value = "__CUSTOM__";
    updateHeaderMeta();
    resetPlay();
    switchTab("play");
  });

  el("resetWeightBtn").addEventListener("click", () => {
    const mode = el("modeSel").value;
    delete customWeights[mode];
    if (el("profileSel").value === "__CUSTOM__") el("profileSel").value = "rtp_960_high_vol";
    renderWeightEditor(); updateHeaderMeta();
  });

  el("copyWeightBtn").addEventListener("click", async () => {
    const txt = JSON.stringify(readEditorWeights());
    try { await navigator.clipboard.writeText(txt); el("copyWeightBtn").textContent = "已复制！"; setTimeout(() => el("copyWeightBtn").textContent = "复制权重 JSON", 1400); }
    catch (_) { prompt("请复制整数权重数组：", txt); }
  });

  // ================= Tab 3: Exact Seed Replay =================
  function renderQuickBins() {
    const mode = el("modeSel").value, wrap = el("quickBins");
    wrap.innerHTML = "";
    for (const b of DATA.modes_bins[mode]) {
      const btn = document.createElement("button");
      btn.className = "bin-btn" + (b.concept === "获得" ? "" : " tease");
      btn.textContent = `${b.code} ${b.name}`;
      btn.addEventListener("click", () => {
        const s = b.sample_seeds[0];
        el("seedInput").value = s;
        showReplay(mode, s, "样本直看");
      });
      wrap.appendChild(btn);
    }
  }

  function showReplay(mode, seedStr, anchorLabel) {
    const res = replay(DATA.rules, mode, BigInt(seedStr));
    el("seedInput").value = res.seed;
    renderBoard(replayCells, res);
    const binObj = DATA.modes_bins[mode][res.bin_idx];
    el("kvAnchor").textContent = anchorLabel;
    el("kvBin").textContent = `${binObj.code} ${binObj.name}`;
    el("kvRational").textContent = `${res.payout_num} / ${res.payout_den} (${(res.payout_num / res.payout_den).toFixed(2)}×)`;
    el("kvWinB").textContent = `${res.win_b}B`;
    el("kvSteps").textContent = res.is_vault ? `${res.vault_steps} 步` : "—";
    el("kvK").textContent = `${res.init_k} → ${res.final_k}`;

    const tagsWrap = el("condTags"); tagsWrap.innerHTML = "";
    let any = false;
    for (const [bit, layer, name, role] of COND_DEFS) {
      if (res.cond_mask & bit) {
        any = true;
        const s = document.createElement("span");
        s.className = "ctag" + (role === "预告" ? " tease" : "");
        s.textContent = `[${layer}] ${name}`;
        tagsWrap.appendChild(s);
      }
    }
    if (!any) tagsWrap.innerHTML = `<span class="muted">无特殊条件（纯空转）</span>`;

    const lines = [
      `Seed: ${res.seed} | 停位: ${res.stops ? res.stops.join(", ") : "直进"}`,
      `触发金币 R1=[${res.cR1.join(",")}] R3=[${res.cR3.join(",")}] | Blitz=${res.is_blitz ? "是" : "否"} | 封顶=${res.capped ? "是" : "否"}`,
    ];
    if (res.traces.length) {
      lines.push(`--- Vault 重转明细 (${res.traces.length} 步) ---`);
      for (const t of res.traces.slice(0, 24)) {
        const cs = t.coinsHere.length ? t.coinsHere.map((x) => `格${x[0]}:${x[1]}×`).join(" ") : "空";
        lines.push(`第${t.step}步 r:${t.rBefore}->${t.rAfter} k:${t.kBefore}->${t.kAfter} [${cs}] +${t.stepWin}B = ${t.totalWin}B`);
      }
      if (res.traces.length > 24) lines.push(`...（其余 ${res.traces.length - 24} 步略）`);
    }
    el("traceOut").textContent = lines.join("\n");
  }

  el("replayBtn").addEventListener("click", () => {
    const raw = el("seedInput").value.trim();
    if (!/^\d+$/.test(raw)) return;
    showReplay(el("modeSel").value, raw, "手动重播");
  });

  // Global selector bindings
  ["modeSel", "profileSel", "bankrollSel"].forEach((id) => {
    el(id).addEventListener("change", () => {
      updateHeaderMeta(); renderQuickBins(); renderWeightEditor(); resetPlay();
    });
  });

  updateHeaderMeta(); renderQuickBins(); renderWeightEditor(); resetPlay();
})();
