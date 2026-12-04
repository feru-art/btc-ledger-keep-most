# Strategy

The score is the final BTC multiplied by one minus the worst drawdown of the equity curve, so this bot protects the drawdown first and only risks the minimum trade size.

## Ledger

The bot mirrors its own account from the candle lines it receives. A pending order is applied when its asset's next line arrives, using that candle's open as the fill price and the 0.3% fee. While an order is pending, the bot holds on every other line, so its ledger matches the market at each decision. It tracks cash, quantities, latest closes, its entry price, and the peak of its equity.

## Entry

The bot holds at most one position. It buys 20% of total holdings (the minimum) only when all of these hold for the line's asset:

- at least 37 closes of history,
- the 12-candle exponential moving average is above the 36-candle one,
- the 32-candle return against BTC is at least +1%,
- no other asset has a stronger 32-candle return,
- the bot is not in a cooldown (16 steps after an exit) or a drawdown pause, and the step is not past 278.

## Exit

It sells the whole position (100%) on the held asset's line when any of these fires:

- equity has fallen more than 0.8% below its peak: exit and pause new entries for 32 steps,
- the close is more than 1.5% below the entry fill price,
- the 12-candle EMA falls below the 36-candle EMA.

## Minimum-trade fallback

An entry needs at least one filled trade to be prize-eligible. If no trade has filled by step 60, the bot buys 20% of the asset with the best 4-candle return and sells it on that asset's next line after the fill, keeping the mandatory exposure to about one candle.

## Determinism

The bot is a pure function of the lines it has seen: no randomness, no clock, no network, no files. Two runs on the same candles give identical decisions.
