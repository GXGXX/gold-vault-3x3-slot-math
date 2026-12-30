# Gold Vault 3×3 · Slot Math Portfolio

[简体中文](README.md) | **English**  [![CI](https://github.com/GXGXX/gold-vault-3x3-slot-math/actions/workflows/ci.yml/badge.svg)](https://github.com/GXGXX/gold-vault-3x3-slot-math/actions/workflows/ci.yml)

A complete math package for a 3×3 Coin Collect + Hold & Win slot: rules, exact PAR, volatility tuning, a ready-to-deal result pool, and a test report.

> **Contact**: QQ 1026848937 (Tencent QQ)  ·  **Looking for**: Slot game mathematician / math designer roles (Singapore, Hong Kong, Taiwan, international B2B)
>
> **[▶ Play it online](https://gxgxx.github.io/gold-vault-3x3-slot-math/)** (phone or desktop, nothing to install; interface in Chinese)

![Two volatility profiles at the same 96% RTP, 500-player test](preview/screenshot.png)

*Same 96% RTP, two different feels, changed through weights alone. This is the 500-player test in the online simulator.*

---

## In 30 seconds

- **What it is**: four bet modes, natural RTP from 94.97% to 96.49%, a max win of 5,000× the base bet, and four tuned RTP profiles (94% / two at 96% / 97%).
- **Design highlight**: with RTP held at 96.00%, hit rate goes from 14.45% to 22.00% and standard deviation drops from 24.59 to 12.73.
- **Why you can trust the numbers**: the exact solution agrees with direct simulation of up to 200 million spins. The result pool rebuilds to the same SHA-256 on Windows and Linux.
- **What gets handed over**: a workbook designers can edit, configs and a pool the server can use, and a report QA can read, all from one codebase.

## Skills and evidence

| Skill | In this project | Where |
| :--- | :--- | :--- |
| Modelling and PAR | All 64³ base-game stops enumerated; Hold & Win solved as a Markov chain. RTP, hit rate, SD, skew, cap probability and jackpot contribution | [analytic.py](src/gold_vault/analytic.py) · [math workbook](deliverables/1_调性设计与分布表.xlsx) |
| Player experience | Two volatilities at one RTP; 5,000 simulated players for bust rate, session length, dry streaks and feature exposure | [online simulator](https://gxgxx.github.io/gold-vault-3x3-slot-math/) · [test report](deliverables/4_验收与RNG送审报告.xlsx) |
| Operator risk | P1 / P5 of daily GGR, compared with the normal approximation at the same quantile | [test report](deliverables/4_验收与RNG送审报告.xlsx) |
| Engineering | Integer weights, binary result pool, deal and replay API, reproducible builds, automated tests | [dealer.py](src/gold_vault/dealer.py) · [tests/](tests) |
| Regulated markets | Per-jurisdiction limits on feature buy, runtime interpolation and unregistered profiles; denied by default | [rules.py](src/gold_vault/rules.py) |

## The game

3×3 grid, no paylines. Coins land on the outer reels, collectors on the middle reel.

1. **Base game**: with a collector in view, the win is the coin total × the number of collectors.
2. **Vault (Hold & Win)**: symbols on all three reels trigger it with 3 respins. Any new coin or collector resets the count to 3. Collectors lock and raise the multiplier.
3. **Blitz**: a small random chance to fill the missing reels and go straight to the Vault.
4. **Bet modes**: Normal 1×, Ante 1.5× (about twice the trigger rate), Buy 75×, Super Buy 150×.

Fixed jackpots are MINI 25× / MINOR 50× / MAJOR 150× / GRAND 1,000×. Collectors can multiply them, and every mode is capped at 5,000×.

## Key numbers

### Natural PAR (from the rules alone, no result pool)

| Mode | RTP | Lost to cap | Hit rate | Wins below stake (LDW) | Jackpot RTP | SD | Cap probability |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Normal 1× | **96.28%** | 0.046% | 14.43% | 0.00% | 41.01% | 24.12 | 4.73e-07 |
| Ante 1.5× | **96.23%** | 0.057% | 15.06% | 6.13% | 47.14% | 21.56 | 8.80e-07 |
| Buy 75× | **96.49%** | 0.080% | 100% | 83.65% | 59.50% | 3.40 | 6.15e-05 |
| Super Buy 150× | **94.97%** | 0.044% | 100% | 82.25% | 50.92% | 2.25 | 7.14e-05 |

Jackpot RTP is measured before the cap. The cap loss is its own line and is not allocated to any jackpot.

### Two feels at 96% RTP (Normal mode)

| Metric | High volatility | High hit rate |
| :--- | :---: | :---: |
| Hit rate | 14.45% | **22.00%** |
| Standard deviation | 24.59 | **12.73** |
| Vault trigger rate / average win | 0.81% / 74.1B | 0.80% / 70.9B |
| 100B bankroll: bust within 1,000 spins | 91.9% | **80.8%** |
| 100B bankroll: saw the Vault before busting | 71.5% | 73.2% |
| Longest dry streak (90% of players stay within) | 37 spins | **26 spins** |
| Worst 1% daily GGR (100,000 spins/day) | −15.60% | **−6.35%** |

B is the base bet. The high-hit profile adds 1–4B wins, cuts the weight on 500B+ wins from 19 to 2, and restores RTP with 180–500B wins. The cost is far fewer very large wins, so it suits retention-led channels. The high-volatility profile stays closer to the natural distribution. Ante follows the same approach: hit rate 14.83% → 21.50%, standard deviation 22.83 → 12.73.

## How it was checked

Whether the math is right and whether the dealer is accurate are separate questions, so they are tested separately.

| Question | Method | Result |
| :--- | :--- | :--- |
| Is the math right? | 200 million spins played directly from the rules (20 million for buy modes), compared with the exact PAR | All four modes within 3.5 standard errors |
| Is the dealer accurate? | 200 million weighted draws from the pool (20 million for buy modes), 20 combinations | All within tolerance |
| Can each round be reproduced? | All 32,900 records replayed from seed; Python and JavaScript cross-checked | Grids and payouts match |
| Are the mechanics isolated? | Collect, Vault, Blitz, multiplier and cap switched one at a time | 7 of 7 pass, using a seed that really hits the cap |
| Are mistakes caught? | Tampered pool, edited weights, unregistered profile | Refuses to start, write or deal |

## Design decisions

- **Keeping Hold & Win tractable**: the respin counter resets after every hit, so it folds into a single transition. The main state is just the collector count, 1→2→3, which never goes down. One pass over accumulated win gives the full capped distribution.
- **Keeping RTP profiles in order**: Ante and both buy modes start from the natural probabilities and are tilted to the target RTP by one monotonic rule. A higher RTP therefore means fewer losing buys (83.8% at 94% RTP, 83.5% at 97%). In every profile, the average naturally triggered Vault stays within 6% of the 75× Buy value, so buying and waiting are worth about the same.
- **Why a result pool**: a client can change RTP and feel without new reel strips, and every round can be replayed from its seed. The trade-off is that a weighted distribution is a new math model. **Each profile needs its own certification.**
- **Why the normal curve is not enough for daily GGR**: player wins are heavily right-skewed, so the operator's loss tail is fatter. For the high-volatility profile, P1 is −14.09% under the normal approximation and −15.60% in simulation. At P5 the gap is small (−8.79% vs −9.11%).

## Known limits

- **Not lab-certified.** The RNG has only had a chi-square uniformity self-test. The report is a pre-submission check.
- **Demo-sized pool.** There are roughly 4,900 to 11,400 records per mode. The pool average of the top bin (N11) is about 3% above its exact value. Production should use at least 500,000 records per mode.
- **No art, audio or finished client.** The simulator exists to check math and feel.

## Deliverables

The workbooks are in Chinese; the tables above cover their main figures.

| File | For |
| :--- | :--- |
| [1_调性设计与分布表.xlsx](deliverables/1_调性设计与分布表.xlsx): PAR summary, screen conditions, weights and RTP contribution for all modes | Design / math |
| [2_权重配置/](deliverables/2_权重配置): integer weights for four RTP profiles (JSON) | Server / operations |
| [3_结果池/](deliverables/3_结果池): 32,900 replayable results (1,799.2 KB) and a fingerprint manifest | Server |
| [4_验收与RNG送审报告.xlsx](deliverables/4_验收与RNG送审报告.xlsx): math, dealer, isolation, RNG self-test, session and GGR results | QA / math |
| [src/gold_vault/](src/gold_vault): the single source for rules, exact math, outcomes and dealing | Engineering |

---

<details>
<summary><b>For engineers: run it</b></summary>

```bash
pip install -e ".[dev]"
python -m pytest -v

pip install -e ".[dev,fast]"                              # Numba, needed for a full build
python -m gold_vault.workflow build --draws 200000000     # regenerate every deliverable
```

`ResultSetDealer.deal(mode, profile, rng, policy=...)` requires a jurisdiction policy. `replay(mode, seed)` returns the full round. A complete example and the tuning commands are in the [Chinese README](README.md).

</details>

<details>
<summary><b>How jurisdictions are handled</b></summary>

| Rule | UK (UKGC) | Malta (MGA) | Unrestricted |
| :--- | :---: | :---: | :---: |
| Feature buy | Denied | Allowed | Allowed |
| Runtime RTP interpolation | Denied | Denied | Allowed |
| Unregistered or edited profile | Denied | Denied | Allowed |

These are engineering settings for this project, not legal advice. The UK also requires the following, which the platform and client must enforce:

- [Stake limits](https://www.gamblingcommission.gov.uk/licensees-and-businesses/guide/online-slots-stake-limit-guidance): £5 per game cycle at age 25 and over, £2 at 18–24. Ante counts at 1.5×.
- [RTS 14](https://www.gamblingcommission.gov.uk/standards/remote-gambling-and-software-technical-standards/rts-14-responsible-product-design): at least 2.5 seconds between games, and no celebration when the return does not exceed the stake. The simulator shows those rounds as a return, not a win.

No jurisdiction uses adjustments based on a player's wins or losses.

</details>
