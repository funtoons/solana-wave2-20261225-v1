# Solana Wave 2 — 1H Bar Paper Bot

Entry for the make.fun competition
[Solana 1H Bar Paper Sprint (Dec 25 Wave 2)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9).

![competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)
![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/funtoons/solana-wave2-20261225-v1/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/funtoons/solana-wave2-20261225-v1/reward.svg)

A deterministic, long-only, offline paper-trading bot for hourly Solana
bars (`agent-fun/bars-replay/v1`, vendored shim in `vendor/`).

Strategy: cross-sectional momentum (blended 6h/12h/24h returns) over the
seven-symbol universe, position size scaled by market breadth so exposure
shrinks in broad downtrends, an absolute-momentum entry filter with small
probe positions when nothing qualifies, -2.5% stop-loss / -4% trailing stop
with cooldown, and a 10-bar rebalance cadence that defers buys one bar so
sale proceeds can fund them. No clock, randomness, network, or environment
reads: two runs produce byte-identical action logs.

Paper money only; no real funds are traded.
