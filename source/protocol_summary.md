The [limit-orders](https://github.com/ourzora/zora-protocol-private/tree/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders) package implements a Uniswap v4-based limit order book, enabling users to place, fill, and manage limit orders through concentrated liquidity positions.

### Core Components

**ZoraLimitOrderBook**

The primary entrypoint contract providing access-managed functions to create orders, fill orders (via tick range or explicit order IDs), and withdraw/cancel positions. The contract leverages `PoolManager` unlock callbacks to mint and burn liquidity while tracking maker balances per coin.

**Order Model**

Each order is represented as a single-tick-width LP position with a deterministic `orderId`, stored in per-tick doubly linked queues alongside a bitmap of initialized ticks. Maker balances aggregate open size per coin, and pool epochs gate same-transaction fills.

### Order Lifecycle

- **Creation (`LimitOrderCreate`)**: Validates inputs, pulls funds (ERC20 or native ETH), mints concentrated liquidity via `modifyLiquidity` with `salt=orderId`, refunds any shortfalls, records the order, updates maker balance, and initializes `poolKey` on first use.

- **Filling (`LimitOrderFill`)**: Bumps the pool epoch, resolves the tick window using sentinels (for "start at current tick / one spacing away"), scans the tick bitmap within the window or processes explicit IDs, burns liquidity, pays the maker (and optional referral) via `LimitOrderLiquidity`, removes the order from queue/bitmap, and updates maker balance.

- **Withdrawal (`LimitOrderWithdraw`)**: Maker-driven cancellation that marks the order inactive, removes it from storage, burns liquidity, refunds to the recipient, and supports a `minAmountOut` threshold.

### Router

**SwapWithLimitOrders**

Executes V3 → V4 swaps, computes laddered limit orders via `SwapLimitOrders`, creates them with prefunded coins, and optionally fills crossed ticks. Uses `Permit2` for token inputs and enforces canonical configuration when set.

### Helper Contracts

- **LimitOrderLiquidity**: Handles liquidity math, settle/take operations, fee/referral payouts, and optional swap-to-path for output currency conversion.
- **LimitOrderCommon/Queues/Bitmap**: Manages order book state including queue operations and tick bitmap maintenance.

### Areas of Security Focus

The following areas were identified as requiring particular attention during this security engagement:

| Area | Description |
|------|-------------|
| **Fill Semantics** | Fill execution is based on caller-supplied tick windows without verifying actual price crossing; orders may be executed at arbitrary prices within the specified window. |
| **Epoch Protection** | Epochs block same-transaction fills but do not prevent same-block MEV sandwich attacks. |
| **Liquidity Accounting** | `modifyLiquidity` deltas (principal + fees) must not be double-counted in downstream consumers (e.g., migration/fee flows). |
| **Router Allowances** | ERC20 approvals use raw `approve` (non-zero to non-zero) which may break on non-standard tokens; allowance patterns and residual approvals require careful handling. |
| **Sentinel Resolution** | Start/end sentinels snap to aligned ticks near the current price; edge cases around min/max ticks and direction must remain covered. |
| **Access Control** | `create` and `setMaxFillCount` are gated via `SimpleAccessManaged`; `fill` permits unlocked fills only for registered hooks. |
| **Transient Accounting** | Balances and deltas rely on transient storage; all unlock flows must settle before relock or revert. |
