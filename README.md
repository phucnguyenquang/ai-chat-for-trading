# XAUUSD intraday reviews

Use this project in Codex to review spot gold against the US dollar. A full review connects current broker prices and completed candles with support, resistance, conditional setups and the economic calendar. All trading decisions remain with the user.

## Chat commands

| Request | Result |
|---|---|
| `check vn` or `check en` | Full intraday review in Vietnamese or English with current prices, levels, event risk, setup conditions and invalidation. |
| `update vn` or `update en` | Same-session follow-up with a fresh quote, changed levels or setup states, and the next relevant trigger or event. |
| `check` or `update` | Uses the current language preference. Both default to XAUUSD. |

Start with `check`, then use `update` in the same conversation. If a baseline is unavailable, the feed changes, or the next trading session begins, Codex rebuilds the full review. Prices come from remote cTrader first, local cTrader second, and a labeled provisional TradingView feed if neither broker connection supplies usable data.

## Running the project

For a live review, open this directory in Codex with the relevant price connectors and external news access. Python 3.10+ runs the local candle helper. The helper reads prepared market data and can also run entirely offline against the included historical fixture.

- [Review workflow and output requirements](AGENTS.md)
- [Candle helper inputs, commands and snapshot handling](docs/candle-helper.md)
- [Replay tests, measured token usage and reproduction commands](docs/validation.md)
