## High Risk


### Unhandled dual-positive deltas can revert `fill`/`withdraw` and lock user liquidity

**Context:** [LimitOrderLiquidity.sol#L205-L221](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L205-L221), [LimitOrderLiquidity.sol#L91-L112](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L91-L112)

**Description:** Both `_payCounterAsset` and `burnAndRefund` implicitly assume that only one token will have a positive delta due to their use of an `if/else if` pattern:

```solidity
function _payCounterAsset(
    IPoolManager poolManager,
    PoolKey memory key,
    int128 amount0,
    int128 amount1,
    address recipient
) private returns (Currency coinOut, uint128 amountOut) {
    if (amount0 > 0) {
        coinOut = key.currency0;
        amountOut = uint128(amount0);
        poolManager.take(coinOut, recipient, amountOut);
    } else if (amount1 > 0) {
        coinOut = key.currency1;
        amountOut = uint128(amount1);
        poolManager.take(coinOut, recipient, amountOut);
    }
}
```

```solidity
function burnAndRefund(
    IPoolManager poolManager,
    PoolKey memory key,
    int24 tickLower,
    int24 tickUpper,
    uint128 liquidity,
    bytes32 salt,
    address recipient,
    bool isCurrency0
) internal returns (uint128 amountOut) {
    (int128 amount0, int128 amount1) = _burnLiquidity(poolManager, key, tickLower, tickUpper, liquidity, salt);

    if (isCurrency0 && amount0 > 0) {
        amountOut = uint128(amount0);
        poolManager.take(key.currency0, recipient, amountOut);
    } else if (!isCurrency0 && amount1 > 0) {
        amountOut = uint128(amount1);
        poolManager.take(key.currency1, recipient, amountOut);
    }

    _settleNegativeDeltas(poolManager, key, amount0, amount1);
}
```

In case fees have accrued in both tokens by crossing the liquidity range in both directions (note that Uniswap v4 fees are always paid in the input token), each of the above functions will leave the `PoolManager` with a non-zero unsettled delta in one of the tokens, causing a revert. As a result, any time the `_payCounterAsset` path must be used to execute a fill while there are positive deltas in both tokens, both filling and withdrawing will revert, causing the user's liquidity to be permanently locked.

**Proof of Concept:** _Written by oveddan._

```solidity
function test_fillRevertsWhenPositionHasFeesInBothTokens() {
    // Setup: Create a hookless pool (no auto-fill on swaps)
    poolKey = PoolKey({
        currency0: tokenA,
        currency1: tokenB,
        fee: 3000,
        tickSpacing: 60,
        hooks: address(0)  // No hook = manual fills only
    });

    // Add initial wide-range liquidity for swaps to execute
    addLiquidity(tickLower: -6000, tickUpper: 6000);

    // Step 1: Create a limit order above current price
    currentTick = 0;
    orderTickLower = 120;
    orderTickUpper = 180;
    createLimitOrder(isCurrency0: true, size: 10e18, tick: 120);

    // Step 2: Swap back and forth through the order's tick range 3 times
    // This allows the position to accumulate fees in BOTH directions
    for (i = 0; i < 3; i++) {
        // Swap UP through range (tokenB -> tokenA)
        // Price moves from ~0 to ~1023, crossing through [120, 180]
        // Position earns fees in tokenB
        swap(zeroForOne: false, amount: 5000e18);

        // Swap DOWN through range (tokenA -> tokenB)
        // Price moves from ~1023 back to ~52-172, crossing through [180, 120]
        // Position now earns fees in tokenA
        swap(zeroForOne: true, amount: 5000e18);
    }

    // Step 3: Position price below order range for fill
    // Current tick: ~172 (within range)
    // Need tick < 120 for sell order to be fillable
    swap(zeroForOne: true, amount: 500e18);
    // Final tick: ~74 (below order range)

    // Step 4: Attempt to fill the order by ID
    // The position has accumulated fees in BOTH tokens from bidirectional crossing
    limitOrderBook.fill(orderIds: [orderId]);

    // Result: Reverts with CurrencyNotSettled()
    // - modifyLiquidity returns positive deltas for BOTH token0 and token1
    // - _payCounterAsset only takes ONE of them (whichever is checked first)
    // - _settleNegativeDeltas ignores the remaining positive delta
    // - Pool manager detects unsettled currency and reverts
}
```

**Recommendation:** Handle both positive deltas in payout logic:
- In `_payCounterAsset`, replace `else if` with a second independent `if` and pay both `currency0` and `currency1` when positive.
- In `burnAndRefund`, do not gate payouts solely on `isCurrency0`. Instead, pay out any positive deltas (both sides if needed) and return the appropriate amount(s) (consider returning two amounts).

Additionally, implement testing to validate that these cases behave as expected after applying fixes.

**Zora:** Fixed in [2b05430](https://github.com/ourzora/zora-protocol-private/commit/2b054307d6ac0f0dc8a6b1304d5a46d1979af94c) and [98e0252](https://github.com/ourzora/zora-protocol-private/commit/98e0252053d865416e981d0d532aece787ad4507).

**Zora Zecurity Zealots:** Verified fix.


### Order fulfilment DoS on native ETH payouts

**Context:** [LimitOrderFill.sol#L200-L208](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderFill.sol#L200-L208), [LimitOrderLiquidity.sol#L82-L86](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L82-L86), [LimitOrderLiquidity.sol#L188-L203](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L188-L203)

**Description:** Order fulfilment executes automatically whenever the pool's current tick crosses the order's target tick by removing the position and paying out the expected amounts to the order recipient. A maker can prevent fulfilment execution when the payout currency is native ETH, by intentionally reverting on the receipt of funds. This is because the `PoolManager.take()` does not silently handle errors but instead bubbles-up reverts, causing the after swap hook in the `ZoraV4CoinHook` contract to fail as well.

Because the queue is FIFO, this will persist for as long as the order is kept open. Considering it's also possible to create an order that is already out of range, this can be injected maliciously to brick the hook and/or force users to withdraw orders which would otherwise be eligible for fulfilment if swaps were executable. Note that users with partially filled orders will be unable to withdraw because the order book implementation does not allow for this currently.

**Recommendation:** It may make sense to use a push-pull pattern where users have to claim their fulfilled maker balances in a separate transaction. There should be no case where order fulfilment fails because this is essential in facilitating swaps via the `ZoraV4CoinHook` contract.

**Zora:** Fixed in [16b3146](https://github.com/ourzora/zora-protocol-private/commit/16b3146c0051b73a9b1404f72e5cc717832c92ec).

**Zora Zecurity Zealots:** Verified fix. Native ETH payouts are now first wrapped as WETH and transferred to prevent recipients from reverting on send.


### Swap to payout currency alters the pool tick and may block automatic order fulfilment

**Context:** [LimitOrderFill.sol#L129-L184](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderFill.sol#L129-L184), [LimitOrderFill.sol#L198-L208](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderFill.sol#L198-L208), [LimitOrderLiquidity.sol#L80-L82](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L80-L82)

**Description:** When the `ZoraV4CoinHook` facilitates a pool swap, the `_afterSwap()` hook automatically fulfils orders that become eligible for fulfilment based on the tick delta caused by the swap. The `_fillAcrossRange()` function iterates through eligible orders that are initialized within this tick range (bounded to `fillCap` number of orders).

Each `_fillOrder()` call burns liquidity and swaps the order's output currency for the payout currency if there is a supported swap path. The first swap always takes place in the same pool where the limit order was created in order to get the backing currency. Considering this, the pool's current tick is being affected in a decreasing fashion with respect to the fillable tick range on each order fill.

Consequently, the hook will attempt to fill orders which are either unfilled or partially filled because there is no validation in `_fillOrder()` to ensure the current tick is still within range after previously fulfilling an order. This leads to unexpected reverts because the `burnAndPayout()` function expects the position to be entirely converted to the output currency.

**Recommendation:** Consider adding additional validation before `_fillOrder()` to ensure each order is still within the valid tick range and halt processing when it no longer is, as no subsequent orders will be considered eligible for fulfilment.

**Zora:** Fixed in [05579fb](https://github.com/ourzora/zora-protocol-private/commit/05579fbc2dcf24494632ba83a4331211d4505111).

**Zora Zecurity Zealots:** When executing a batch fill with specific IDs and the order has not crossed the target tick required for fulfilment, the function attempts to skill the specific order but fails to increment `i`. This always leads to a revert when fulfilment execution includes an unfillable order due to an infinite loop. Additionally, the `_hasCrossed()` internal function does not respect UniV4's tick boundaries in terms of when an order is considered filled. For `!isCurrency0` orders, it is strictly fillable if and only if `currentTick < order.tickLower`.

**Zora:** Fixed in [PR 1625](https://github.com/ourzora/zora-protocol-private/pull/1625) and [91a82b2](https://github.com/ourzora/zora-protocol-private/commit/91a82b2ff42dd5faa155b98fbe82278d5a982623).

**Zora Zecurity Zealots:** Verified fixes.


### Order fulfilment assumes output currency is included in payout swap path

**Context:** [LimitOrderLiquidity.sol#L80-L82](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L80-L82), [LimitOrderLiquidity.sol#L197-L199](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L197-L199)

**Description:** When using `UniV4SwapToCurrency.swapToPath()`, there is an assumption that the counter asset is the first swap output asset in the payout path. i.e. for `order.isCurrency0`, the payout path of `currency1` is meant to be used (if available). However, accrued fees may be non-zero for both assets, hence `amount0` and `amount1` will also be non-zero. Consequently, `UniV4SwapToCurrency.doFirstSwapFromCoinToCurrency()` will overstate the returned `outputAmount` as `initialAmountCurrency = amount0 + uint128(_swap(poolManager, poolKey, zeroForOne, -int128(amount1), bytes(""))`, causing subsequent swaps to fail due to a resultant negative account delta.

Therefore, the payout path can only be supported when `payoutPath.path[0].intermediateCurrency == LimitOrderCommon.getOrderCoin(key, order.isCurrency0)`.

**Recommendation:** Consider only swapping through the output currency's payout path in `burnAndPayout()` when `payoutPath.path[0].intermediateCurrency == LimitOrderCommon.getOrderCoin(key, order.isCurrency0)`, otherwise set `usePath` to false.

**Zora:** Fixed in [0b183d5](https://github.com/ourzora/zora-protocol-private/commit/0b183d5e1c68f73761bb12f8fb08012c0519a464).

**Zora Zecurity Zealots:** Verified fix. The payout path is only resolved when `payoutPath.path[0].intermediateCurrency == payoutCurrency`.

\clearpage
## Medium Risk


### ETH settlement unsupported in `settleDeltas`

**Context:** [LimitOrderLiquidity.sol#L114-L132](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L114-L132)

**Description:** `LimitOrderLiquidity.settleDeltas` repays negative deltas by calling `sync(currency)`, transferring the owed amount to `poolManager`, then calling `poolManager.settle()`. This repayment pattern is valid for ERC20 settlement but is incompatible with native ETH (i.e., when Currency is address(0)), where settlement must be performed by sending ETH along with the `settle` call, e.g. `poolManager.settle{value: amount}()`.

As a result, creating limit orders in ETH will revert unexpectedly due to failing to properly settle.

**Recommendation:** When a currency to settle is native ETH, settle the negative delta by supplying the required ETH via `msg.value`:
```solidity
poolManager.sync(key.currency0);
poolManager.settle{value: amount}();
```

Additionally, implement testing to validate that ETH settlement behaves as expected.

**Zora:** Fixed in [fc1ea4d](https://github.com/ourzora/zora-protocol-private/commit/fc1ea4db81fda8ed075a358db72839daeba6bd3f) and [4159e9f](https://github.com/ourzora/zora-protocol-private/commit/4159e9f46e8fcc09c493e6ea25d048686a645b98).

**Zora Zecurity Zealots:** Verified fixes. Native ETH settlements now parse a `msg.value` value to the `settle()` call.


### Permissionless `fill` enables premature fills and order griefing

**Context:** [ZoraLimitOrderBook.sol#L81](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/ZoraLimitOrderBook.sol#L81), [ZoraLimitOrderBook.sol#L125](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/ZoraLimitOrderBook.sol#L125)

**Description:** `ZoraLimitOrderBook.fill` has three distinct mechanisms for filling:
- Uniswap v4 hook autofill: Automatically fills orders passed via swaps with an autofill enabled Uniswap v4 hook.
- `SwapWithLimitOrders` router autofill: Automatically fills orders passed via router executed swaps.
- Manual fill: Fill to be manually executed for orders that have been swapped through without either autofill mechanism.

The manual fill mechanism is callable without any authorization check and without any explicit on-chain validation that the limit order tick has been crossed. As a result, an attacker can trigger fill processing for orders that are not actually executable yet. This contradicts the intended behavior and creates a griefing vector where orders can be force-processed prematurely, effectively canceling them unexpectedly.

**Recommendation:** Consider implementing an authorization mechanism for manual fills, only allowing trusted parties to execute fills. Alternatively, consider preventing filling of orders which have not yet had their liquidity range fully crossed. Note that there may be side effects to the latter option, e.g. the ability to grief fills by swapping back across the liquidity range.

**Zora:** Fixed in [897cb3b](https://github.com/ourzora/zora-protocol-private/commit/897cb3b202bb77ea4cf0d2224ae7a58d0fcace29) and [e9ffd03](https://github.com/ourzora/zora-protocol-private/commit/e9ffd038ad509436bf1098cfdfa270580de41e66).

**Zora Zecurity Zealots:** Verified fixes. A check has been added that checks the order's tick has been crossed before filling.


### Authority-gated admin functions are uncallable with `SimpleAccessManager`

**Context:** [SimpleAccessManaged.sol#L49-L52](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/access/SimpleAccessManaged.sol#L49-L52), [SwapWithLimitOrders.sol#L155-L156](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/router/SwapWithLimitOrders.sol#L155-L156)

**Description:** `setAuthority(address newAuthority)` and `setLimitOrderConfig(LimitOrderConfig memory config)` gate access by requiring `msg.sender` to equal `authority()` (i.e., the `SimpleAccessManager` contract address):
```solidity
function setAuthority(address newAuthority) public virtual {
    if (msg.sender != authority()) {
        revert AccessManagedUnauthorized();
    }
    ...
```

```solidity
function setLimitOrderConfig(LimitOrderConfig memory config) external {
    require(msg.sender == SimpleAccessManaged(address(zoraLimitOrderBook)).authority(), OnlyAuthority());
    ...
```

This pattern only works if the authority contract can execute calls into the managed contract as the `msg.sender`. However, `SimpleAccessManager` does not include any mechanism to call these functions. As a result, both `setAuthority` and `setLimitOrderConfig` are effectively unreachable, causing `authority` to be effectively immutable and preventing `_limitOrderConfig` from ever being set.

**Recommendation:** Consider either allowing `authority`-managed roles to call these functions, allowing other accounts to call them as authorized, or implement protected logic in the `SimpleAccessManager` contract to be able to call these functions.

Additionally, implement testing to validate that these functions can be called by authorized parties as expected.

**Zora:** Fixed in [PR 1592](https://github.com/ourzora/zora-protocol-private/pull/1592/).

**Zora Zecurity Zealots:** Verified fix. The `AccessManager` and `SimpleAccessManaged` contracts have been removed in favor of gating the `create()` function with permissioned callers.


### Fixed `MIN_LIMIT_ORDER_SIZE` makes many tokens unusable

**Context:** [SwapLimitOrders.sol#L47-L48](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/SwapLimitOrders.sol#L47-L48)

**Description:** `computeOrders()` enforces a hard-coded minimum order size via `MIN_LIMIT_ORDER_SIZE = 1e18`. If `totalSize < MIN_LIMIT_ORDER_SIZE`, it returns no orders and marks the entire `totalSize` as `unallocated`. This effectively assumes “1 token” is `1e18` base units, which is only the case for 18-decimal tokens.

As a result:
- Low-decimal tokens (e.g., 6 decimals like USDC) cannot place orders unless the user supplies an unrealistically large `totalSize` in base units.
- High-value tokens (e.g., WETH) can also be impacted in cases where legitimate order sizes are below `1e18` base units.

This creates inconsistent behavior across tokens and can prevent limit orders from functioning for common tokens.

**Recommendation:** Consider either removing `MIN_LIMIT_ORDER_SIZE` entirely, or implement a dynamic threshold that depends on the given token's `decimals` and maintains support for high-value tokens.

**Zora:** Fixed in [2cb9cb3](https://github.com/ourzora/zora-protocol-private/commit/2cb9cb304058275bf1d61ca241b33bcc0328666a).

**Zora Zecurity Zealots:** Verified fix. The `MIN_LIMIT_ORDER_SIZE` variable has been removed altogether.


### Unsynced ETH settlement can result in DoS

**Context:** [SwapWithLimitOrders.sol#L401](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/router/SwapWithLimitOrders.sol#L401), [V3ToV4SwapLib.sol#L215-L216](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/coins/src/libs/V3ToV4SwapLib.sol#L215-L216)

**Description:** In `SwapWithLimitOrders._transferFundsToPoolManager`, in case the currency to settle for is ETH (`address(0)`), we simply call `poolManager.settle`, passing the value:
```solidity
if (!currency.isAddressZero()) {
    ...
} else {
    poolManager.settle{value: amount}();
}
```

Similarly, in `V3ToV4SwapLib.settleDeltas`, we do the following:
```solidity
if (inputCurrency.isAddressZero()) {
    // For ETH, settle with msg.value
    poolManager.settle{value: inputAmount}();
```

As [noted in `Uniswap/v4-core`](https://github.com/Uniswap/v4-core/blob/d153b048868a60c2403a3ef5b2301bb247884d46/src/PoolManager.sol#L348), integrators should still call `sync` first for native settlement to avoid DoS attack vectors.

**Recommendation:** Call `sync` before `settle` for native ETH settlement in both of the above noted cases:
```diff
if (!currency.isAddressZero()) {
    ...
} else {
+   poolManager.sync(currency);
    poolManager.settle{value: amount}();
}
```

**Zora:** Fixed in [5303b40](https://github.com/ourzora/zora-protocol-private/commit/5303b40642754bdddf84e6a3bbf70aa302dee25b) and [479df7f](https://github.com/ourzora/zora-protocol-private/commit/479df7f0ad4e7e813261fa845f8cd0aec11732e4).

**Zora Zecurity Zealots:** Verified fixes. Native ETH settlements now sync before settling.


### Payout path swaps can be sandwiched

**Context:** [LimitOrderLiquidity.sol#L198](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L198)

**Description:** As part of the mechanism for withdrawing fills we optionally payout tokens in a different currency than the expected output currency from the order. A payout path is resolved via `LimitOrderLiquidity._resolvePayoutPath`. This mechanism works by swapping from the order output token via the resolved swap path before transferring the `coinOut` tokens to the `maker`:
```solidity
function _payoutRecipient(
    IPoolManager poolManager,
    PoolKey memory key,
    address recipient,
    int128 amount0,
    int128 amount1,
    bool usePath,
    IHasSwapPath.PayoutSwapPath memory payoutPath
) private returns (Currency coinOut, uint128 amountOut) {
    if (usePath) {
        (coinOut, amountOut) = UniV4SwapToCurrency.swapToPath(poolManager, uint128(amount0), uint128(amount1), payoutPath.currencyIn, payoutPath.path);
        poolManager.take(coinOut, recipient, amountOut);
```

The problem with this mechanism is that there is no minimum amount out or price impact protection. As a result, it's possible to sandwich attack these swaps, resulting in the `maker` receiving significantly less tokens than expected.

**Recommendation:** The best option to resolve this issue seems to be requiring the user to withdraw their filled tokens manually, after they have been filled but kept in escrow in the contract without swapping, allowing the user to provide a minimum output amount to prevent sandwich attacks.

**Zora:** Acknowledged. We are okay with the trade-off for now.

**Zora Zecurity Zealots:** Acknowledged. This sounds worthwhile in a future iteration where the protocol has:
 1. The ability for users to disable using the payout path even if its available for the output currency.
 2. If slippage fails for user defined slippage (set on order creation), then fallback to sending only the output currency to the user without executing anyh swap.


### `SwapWithLimitOrders` autofill provides the incorrect currency to fill for

**Context:** [SwapWithLimitOrders.sol#L228](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/router/SwapWithLimitOrders.sol#L228)

**Description:** In `SwapWithLimitOrders.swapWithLimitOrders()`, we execute the swap, create limit orders and attempt to fill for existing limit orders that have been swapped through. However, when we call `ZoraLimitOrderBook.fill()`, we provide the incorrect value for the `isCurrency0` parameter:
```solidity
if (!hookSupportsFill && orders.length > 0 && tickBeforeSwap != tickAfterSwap) {
    _fillOrders(targetPool, !isCoinCurrency0, tickBeforeSwap, tickAfterSwap);
}
```

As we can see in the above snippet, we pass `!isCoinCurrency0` to the `isCurrency0` parameter.

As can be seen in `_getTargetPoolInfo`, `isCoinCurrency0` represents the output currency of the swap:
```solidity
coinAddress = Currency.unwrap(outputCurrency);
isCoinCurrency0 = Currency.unwrap(targetPool.currency0) == coinAddress;
```

Similarly, we can see in `_fillAcrossRange` that `isCurrency0` also represents the output currency based on the way that we derive `zeroForOne`:
```solidity
bool zeroForOne = !data.isCurrency0;
```

Since `ZoraLimitOrderBook.fill` expects the output currency to be provided and `isCoinCurrency0` is the output currency, passing `!isCoinCurrency0` results in `ZoraLimitOrderBook.fill` attempting to fill for the incorrect currency. In practice, this results in no fills taking place as the inverted `zeroForOne` direction means that we iterate in the opposite direction, starting and ending with the `startTick`.

**Recommendation:** Provide `isCoinCurrency0` to the `isCurrency0` parameter of `_fillOrders`:
```diff
if (!hookSupportsFill && orders.length > 0 && tickBeforeSwap != tickAfterSwap) {
-    _fillOrders(targetPool, !isCoinCurrency0, tickBeforeSwap, tickAfterSwap);
+    _fillOrders(targetPool, isCoinCurrency0, tickBeforeSwap, tickAfterSwap);
}
```

Additionally, implement testing to ensure that limit orders are correctly filled during execution of `swapWithLimitOrders()`.

**Zora:** Fixed in [3d0bb73](https://github.com/ourzora/zora-protocol-private/commit/3d0bb73cc6ec082e1e012364166249c00422c2bb).

**Zora Zecurity Zealots:** Verified fix. The `isCurrency0` parameter no longer uses a flipped `isCoinCurrency0` value.


### Record creation inserts order into incorrect tick queue

**Context:** [LimitOrderCreate.sol#L161-L177](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderCreate.sol#L161-L177), [LimitOrderCommon.sol#L30-L68](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderCommon.sol#L30-L68)

**Description:** When an order is created by a user, the limit order's tick range is calculated as the following:

```solidity
function _calculateTickRange(bool isCurrency0, int24 orderTick, int24 spacing) private pure returns (int24 tickLower, int24 tickUpper) {
    if (isCurrency0) {
        tickLower = orderTick;
        tickUpper = orderTick + spacing;
    } else {
        tickLower = orderTick - spacing;
        tickUpper = orderTick;
    }
}
```

> Note: It's not necessary to align `orderTick` to tick spacing because `PoolManager.modifyLiquidities()` will revert if lower/upper ticks are not aligned with tick spacing.

Each limit order mints a liquidity position of exactly tick spacing width with `orderTick` above or below the current tick depending on the `isCurrency0` boolean. However, it's important to note that an order isn't fully converted to the counter asset until the tick passes the end of the position's tick range. i.e. for a limit order with `isCurrency0 = True`, the order should not become fillable until the current tick crosses `orderTick + spacing`.

The `LimitOrderCommon.recordCreation()` inserts the limit order into the respective tick queue based on `orderTick`, meaning the order becomes fillable when the pool's current tick crosses `orderTick`. This is not correct and will lead to reverts when the hook attempts to fill orders after each swap. A malicious user can grief the pool by placing small limit orders on each side of the pool's current tick, allowing only swaps which move the current tick by at least `CoinConstants.SENTINEL_DEFAULT_LIMIT_ORDER_FILL_COUNT + 1 * CoinConstants.TICK_SPACING`.

**Recommendation:** Modify the `_createSingleOrder()` function to overwrite `orderTick` after `_calculateTickRange()` to the following:

```solidity
orderTick = ctx.isCurrency0 ? tickUpper : tickLower;
```

**Zora:** Fixed in [928b4f6](https://github.com/ourzora/zora-protocol-private/commit/928b4f6526843b1bdd68f2850c25d1a5ca5e3249).

**Zora Zecurity Zealots:** Verified fix. Limit order creation now enqueues into the correct tick queue.


### Order fulfilment uses wrong currency when resolving payout path

**Context:** [LimitOrderFill.sol#L198-L208](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderFill.sol#L198-L208), [LimitOrderLiquidity.sol#L80](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L80), [LimitOrderLiquidity.sol#L151-L169](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L151-L169)

**Description:** Order fulfilment executes automatically when a pool tick crosses a position's target tick required for full conversion of the input currency to the output currency. Once reached, the position is burnt in the `burnAndPayout()` function, where fees may be returned in one or both currencies but the principal position is entirely represented by the output currency.

This same function has a `coinIn = LimitOrderCommon.getOrderCoin(key, order.isCurrency0)` parameter which is always the input currency which is used to resolve a known payout path (if supported). If a payout path exists, all funds will be swapped to the input currency's payout path when the desired payout currency is the identified payout path of the order's output currency. This leads to undesired fulfilment as the order creator receives an unexpected currency.

**Recommendation:** In the `_fillOrder()` function, calculate `coinIn` and `coinOut` as follows, using `coinOut` as the parameter for the `burnAndPayout()` call and `coinIn` as the parameter for the `removeOrder()` call:

```solidity
function _fillOrder(
    Context memory ctx,
    LimitOrderStorage.Layout storage state,
    PoolKey memory key,
    LimitOrderTypes.Queue storage tickQueue,
    LimitOrderTypes.LimitOrder storage order,
    bytes32 orderId,
    address fillReferral
) private {
    order.status = LimitOrderTypes.OrderStatus.FILLED;

    address coinIn = LimitOrderCommon.getOrderCoin(key, order.isCurrency0);
    address coinOut = LimitOrderCommon.getOrderCoin(key, !order.isCurrency0);

    (Currency coinOutCurrency, uint128 makerAmount, uint128 referralAmount) = LimitOrderLiquidity.burnAndPayout(
        ctx.poolManager,
        key,
        order,
        orderId,
        fillReferral,
        coinOut,
        ctx.versionLookup
    );

    int24 orderTick = LimitOrderCommon.removeOrder(state, key, coinIn, tickQueue, order);

    emit IZoraLimitOrderBook.LimitOrderFilled(
        order.maker,
        coinIn,
        Currency.unwrap(coinOutCurrency),
        order.orderSize,
        makerAmount,
        fillReferral,
        referralAmount,
        order.poolKeyHash,
        orderTick,
        orderId
    );
}
```

**Zora:** Fixed in [b718117](https://github.com/ourzora/zora-protocol-private/commit/b718117b1310fa84fee17e63835e48641579a75d).

**Zora Zecurity Zealots:** Verified fix. Changes were implemented as suggested in the issue recommendation.


### Automatic limit order fulfilment may attempt to process orders in the wrong direction

**Context:** [ZoraV4CoinHook.sol#L385-L386](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/coins/src/hooks/ZoraV4CoinHook.sol#L385-L386), [LimitOrderFill.sol#L129-L184](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderFill.sol#L129-L184)

**Description:** The `ZoraV4CoinHook` contract calls `ZoraLimitOrderBook.fill()` automatically in the `_afterSwap()` hook to automatically fulfil eligible orders on the tick range delta as affected by the user swap action. However, prior to this limit order fill call, the `_afterSwap()` hook function collects LP fees on all LP positions minted in the initial migrate and distributes market rewards to the respective accounts after converting the amounts to the payout currency. This swap is treated as an internal swap, so both swap hooks are not executed, thereby leaving the transient `CoinConstants._BEFORE_SWAP_TICK_SLOT` unaffected.

If the swap amount is strictly less than the collected LP fees which are swapped to the payout currency, then the pool's tick after these actions moves in a direction inverse to what is expected in order fulfilment. A scenario describing what will take place in this instance is as follows:
1. `params.zeroForOne = False` in the user swap, increasing the pool's tick after the swap.
2. Accumulated swap fees in `key.currency0` exceed this initial swap amount.
3. When converting to payout currency, the swap path will execute `key.currency0 -> key.currency1 -> ... -> payoutCurrency`.
4. This evidently decreases the tick, returning tick range values such that `tickBeforeSwap > tickAfterSwap`.
5. `ZoraLimitOrderBook.fill()` executes with parameters `isCurrency0 = True` and `startTick > endTick`.
6. `_fillAcrossRange()` does not process any orders when it should process orders in the other direction.

**Recommendation:** In the case where ticks in the hook call to `ZoraLimitOrderBook.fill()` are unordered as per `!params.zeroForOne`, consider flipping the sign of this and process orders in the other direction.

**Zora:** Fixed in [17bf2b5](https://github.com/ourzora/zora-protocol-private/commit/17bf2b5e9f6f900d80d866fa339e0c7bbd533ce2).

**Zora Zecurity Zealots:** Verified fix. The `ZoraV4CoinHook` contract derives a fill direction before fulfilling limit orders.

\clearpage
## Low Risk


### Inconsistent `orderId` derivation

**Context:** [ZoraLimitOrderBook.sol#L64-L66](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/ZoraLimitOrderBook.sol#L64-L66), [LimitOrderCreate.sol#L190-L200](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderCreate.sol#L190-L200)

**Description:** `getOrderId()` computes the `orderId` using `keccak256(abi.encodePacked(poolKeyHash, coin, tick, maker, nonce))`, which tightly packs smaller types (e.g., `coin` as 20 bytes and `tick` as 3 bytes):
```solidity
function getOrderId(bytes32 poolKeyHash, address coin, int24 tick, address maker, uint256 nonce) internal pure returns (bytes32) {
    return keccak256(abi.encodePacked(poolKeyHash, coin, tick, maker, nonce));
}
```

In contrast, `_generateOrderId()` hashes 32-byte word-aligned values (equivalent to `abi.encode(...)`) by `mstore`-writing each parameter into full 256-bit slots before calling `keccak256`:
```solidity
function _generateOrderId(bytes32 poolKeyHash, address coin, int24 orderTick, address maker, uint256 nonce) private pure returns (bytes32 orderId) {
    assembly ("memory-safe") {
        let ptr := mload(0x40)
        mstore(ptr, poolKeyHash)
        mstore(add(ptr, 0x20), coin)
        mstore(add(ptr, 0x40), orderTick)
        mstore(add(ptr, 0x60), maker)
        mstore(add(ptr, 0x80), nonce)
        orderId := keccak256(ptr, 0xa0)
    }
}
```

As a result, the two functions produce different hashes for the same parameters, meaning they will not return the same `orderId` as intended.

**Recommendation:** Use a consistent `orderId` derivation across both functions, e.g. use `abi.encode` in `getOrderId`. Additionally, include a test asserting that `getOrderId(...) == _generateOrderId(...)`.

**Zora:** Fixed in [0a104aa](https://github.com/ourzora/zora-protocol-private/commit/0a104aa27759543662b496f64e85a01086e9e0a1).

**Zora Zecurity Zealots:** Verified fix. Implemented as suggested. Both functions use `abi.encode()`.


### Orders can be withdrawn after being swapped through

**Context:** [ZoraLimitOrderBook.sol#L141](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/ZoraLimitOrderBook.sol#L141)

**Description:** In `ZoraLimitOrderBook.withdraw`, there exists no mechanism to prevent withdrawing orders that have already been swapped through. For pools that don't support autofill, orders that have been swapped through must be manually filled.

As a result, it's possible to withdraw an order that should be filled before it gets filled. This does not seem to pose significant impact, but may be unexpected behavior as it will mark the order as cancelled in the `LimitOrderUpdated` event.

**Recommendation:** Consider marking withdrawn orders that have been swapped through as filled, instead of cancelled, via `LimitOrderUpdated` event emission.

**Zora:** Fixed in [517d3f7](https://github.com/ourzora/zora-protocol-private/commit/517d3f74c3b257fda2f6035b97a35ec33e6bdcd0) and [91a82b2](https://github.com/ourzora/zora-protocol-private/commit/91a82b2ff42dd5faa155b98fbe82278d5a982623).

**Zora Zecurity Zealots:** Verified fix. Withdrawals on already filled orders will revert.


### Router unexpectedly ignores fills if no limit orders are created

**Context:** [SwapWithLimitOrders.sol#L227](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/router/SwapWithLimitOrders.sol#L227)

**Description:** In `SwapWithLimitOrders.swapWithLimitOrders`, after swapping and creating limit orders, we fill orders that have been passed through according to the following conditions:
```solidity
if (!hookSupportsFill && orders.length > 0 && tickBeforeSwap != tickAfterSwap) {
    _fillOrders(targetPool, !isCoinCurrency0, tickBeforeSwap, tickAfterSwap);
}
```

As we can see in the above snippet, one of the conditions to fill is that `orders.length > 0`. However, it's worth considering here how the `orders` array refers to the limit orders that have been created, and should not be relevant to whether or not fills are processed. As a result, if limit orders are not created, pre-existing limit orders will not be filled as expected.

**Recommendation:** Remove the `orders.length > 0` condition:
```diff
-if (!hookSupportsFill && orders.length > 0 && tickBeforeSwap != tickAfterSwap) {
+if (!hookSupportsFill && tickBeforeSwap != tickAfterSwap) {
    _fillOrders(targetPool, !isCoinCurrency0, tickBeforeSwap, tickAfterSwap);
}
```

**Zora:** Fixed in [851ca56](https://github.com/ourzora/zora-protocol-private/commit/851ca567714cc54e144af160e8595abd0696be4f).

**Zora Zecurity Zealots:** Verified fix. The `orders.length > 0` check has been removed.


### Swapping through remaining liquidity in the router leads to unexpected revert

**Context:** [SwapLimitOrders.sol#L179-L193](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/SwapLimitOrders.sol#L179-L193)

**Description:** Swaps executed by the `SwapWithLimitOrders` router provide a maximum `sqrtPriceLimitX96` parameter, resulting in the pool tick being the min/max tick if all remaining output liquidity is consumed by the swap:
```solidity
// from executeV4MultiHopSwap()
BalanceDelta delta = poolManager.swap(
    poolKey,
    SwapParams(zeroForOne, -(int128(currentAmount)), zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1),
    ""
);
```

In case this occurs it will result in a revert for a couple different reasons.

Firstly, in `SwapLimitOrders._tickForMultiple`, we will bound the `aligned` tick to the min/max tick:
```solidity
int24 maxTick = TickMath.maxUsableTick(key.tickSpacing);
int24 minTick = -maxTick;

if (aligned > maxTick) {
    aligned = maxTick;
} else if (aligned < minTick) {
    aligned = minTick;
}
```

However, when we attempt to create the order, we will place the other tick boundary one `tickSpacing` towards +/- infinity:
```solidity
function _calculateTickRange(bool isCurrency0, int24 orderTick, int24 spacing) private pure returns (int24 tickLower, int24 tickUpper) {
    if (isCurrency0) {
        tickLower = orderTick;
        tickUpper = orderTick + spacing;
    } else {
        tickLower = orderTick - spacing;
        tickUpper = orderTick;
    }
}
```

As a result, the other tick boundary will still exceed the min/max tick, ultimately reverting.

The other cause for a revert in this circumstance is due to the mechanism in which we ensure the limit order is placed at least one `tickSpacing` away from the `baseTick`:
```solidity
int24 minAway = baseTick + (isCurrency0 ? key.tickSpacing : -key.tickSpacing);
if (isCurrency0) {
    if (aligned < minAway) aligned = minAway;
} else {
    if (aligned > minAway) aligned = minAway;
}
```

This will cause `aligned` to exceed the min/max tick due to the `baseTick` already being at the min/max tick, again resulting in a revert.

**Recommendation:** Consider either allowing the user to provide a `sqrtPriceLimitX96` for the final swap, or not placing any limit orders when the swap causes the tick to reach the min/max (constrained to `tickSpacing`) tick.

**Zora:** Fixed in [4f9f480](https://github.com/ourzora/zora-protocol-private/commit/4f9f480db7d2ef79286f28195e078f68ea9a80cc) and [PR 1626](https://github.com/ourzora/zora-protocol-private/pull/1626).

**Zora Zecurity Zealots:** Verified fixes. Order creation is skipped when the aligned base tick is outside of min/max tick or price boundaries.


### Swaps with automatic limit order placement revert when ticks are unordered in `_fillOrders`

**Context:** [SwapWithLimitOrders.sol#L416-L424](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/router/SwapWithLimitOrders.sol#L416-L424)

**Description:** The `SwapWithLimitOrders._fillOrders()` function attempts to validate that ticks are correctly ordered with respect to the order input currency. However, in the case where they are not ordered due to prior swaps, `_fillOrders()` will swap `tickBeforeSwap` and `tickAfterSwap`.

For example, a scenario where `isCurrency0` is true and `tickBeforeSwap > tickAfterSwap` will pass `startTick = tickAfterSwap` and `endTick = tickBeforeSwap` as parameters to the `zoraLimitOrderBook.fill()` when orders in that tick range are not fillable and hence will revert execution.

**Recommendation:** Consider flipping `isCurrency0` when these ticks are not ordered as expected.

**Zora:** Fixed in [d632374](https://github.com/ourzora/zora-protocol-private/commit/d63237490e6f1fb8e1f1ad2e709a894e209cd2c5).

**Zora Zecurity Zealots:** Verified fix. The `_fillOrders()` function first determines the fill direction before executing automatic limit order filling.


### Missing `ZoraV4CoinHook` DoS protection when unable to fulfil limit order execution

**Context:** [ZoraLimitOrderBook.sol#L82-L84](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/ZoraLimitOrderBook.sol#L82-L84), [ZoraV4CoinHook.sol#L386](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/coins/src/hooks/ZoraV4CoinHook.sol#L386)

**Description:** The `ZoraV4CoinHook` contract attempts to fill `CoinConstants.SENTINEL_DEFAULT_LIMIT_ORDER_FILL_COUNT` orders on each pool swap. However, if an order becomes unfillable and reverts for whatever reason, the `setMaxFillCount()` function is unable to overwrite the `maxFillCount` parameter in `fill()`. Hence, the coin order must migrate liquidity to a pool with an upgraded hook to ensure pool swaps become actionable again.

**Recommendation:** Consider bounding the `maxFillCount` parameter in `fill()` to `getMaxFillCount()` to avoid bricking pool swaps.

**Zora:** Fixed in [4ce5e4b](https://github.com/ourzora/zora-protocol-private/commit/4ce5e4b66e13acaf45292d70fd3aca2020bf0be0).

**Zora Zecurity Zealots:** Verified fix. `maxFillCount` now has an upper bound of `getMaxFillCount()`.



### Tick misalignment in `minAway` calculation causes order creation to revert

**Context:** [SwapLimitOrders.sol#L188-L193](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/SwapLimitOrders.sol#L188-L193)

**Description:** The `swapWithLimitOrders()` is the primary entry point for users in the router contract, facilitating swaps with automatic limit order placement. The callback function handles limit order placement in adherence to the caller's limit order config which defines the following:

```solidity
/// @dev Configuration for a limit order ladder
/// @param multiples Price multiples for each order (e.g., 2e18 = 2x current price)
/// @param percentages Percentage of total size for each order (basis points, must sum ≤ 10000)
struct LimitOrderConfig {
    uint256[] multiples;
    uint256[] percentages;
}
```

The `_tickForMultiple()` function calculates the target tick at which the order becomes fillable, enforcing minimum separation from `baseTick` (i.e. the current tick). The `DopplerMath.alignTickToTickSpacing()` function ensures target tick alignment, adjusting the `aligned` value to be bounded within max/min tick. However, while the `minAway` calculation intends to validate minimum separation from `baseTick`, it does not do this in a tick aligned fashion. This causes order creation to revert as the `PoolManager.modifyLiquidities()` call expects lower and upper ticks to be aligned with tick spacing.

**Recommendation:** To enforce minimum tick separation, `minAway` must be calculated by first aligning `baseTick` to tick spacing.

```solidity
int24 minAway = DopplerMath.alignTickToTickSpacing(isCurrency0, baseTick, key.tickSpacing) + (isCurrency0 ? key.tickSpacing : -key.tickSpacing);
```

**Zora:** Fixed in [14f1314](https://github.com/ourzora/zora-protocol-private/commit/14f1314a9f8ed69382c0897ed35db0d498b78196).

**Zora Zecurity Zealots:** Verified fix. The base tick has been corrected to use an aligned value and avoid reverts during order creation.

\clearpage
## Informational


### Limit order sizing uses `remaining` instead of `totalSize`, causing unintended allocation

**Context:** [SwapLimitOrders.sol#L122-L127](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/SwapLimitOrders.sol#L122-L127)

**Description:** In `computeOrders`, each `orderSize` is computed as a percentage of `remaining`:
```solidity
for (uint256 i; i < orderCount; ++i) {
    uint256 orderSize = FullMath.mulDiv(uint256(remaining), config.percentages[i], PERCENT_SCALE);
    if (orderSize == 0) continue;

    allocated += uint128(orderSize);
    remaining -= uint128(orderSize);
```

Because `remaining` decreases after each iteration, later orders are sized as a percentage of a smaller base than earlier orders. Assuming `config.percentages` is intended to represent per-order allocations relative to `totalSize`, this produces incorrect sizing (front-loading early orders), resulting in allocations that materially differ from the intended distribution.

**Recommendation:** Compute each `orderSize` as a percentage of `totalSize` (not `remaining`) and track allocation separately. For example:
- `orderSize = FullMath.mulDiv(uint256(totalSize), config.percentages[i], PERCENT_SCALE)`
- Replace `unallocated = remaining` with `unallocated = totalSize - allocated` to remove the need for `remaining`

Additionally, implement testing to ensure that the limit orders are created with expected order sizes.

**Zora:** Acknowledged. Use of geometric allocation is intended.

**Zora Zecurity Zealots:** Acknowledged.


### Unused internal function

**Context:** [LimitOrderBitmap.sol#L30](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderBitmap.sol#L30)

**Description:** The `LimitOrderBitmap.getExecutableTicks` function is marked as internal and not called by any other functions. As a result, this function is inaccessible and effectively dead code.

**Recommendation:** Consider making the function external, using it internally for some purpose, or removing it altogether.

**Zora:** Fixed in [6ffe19f](https://github.com/ourzora/zora-protocol-private/commit/6ffe19f0e6378a8f604b19a5f9b25c53782edea4).

**Zora Zecurity Zealots:** Verified fix.


### CEI violation

**Context:** [LimitOrderFill.sol#L200-L210](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderFill.sol#L200-L210)

**Description:** In `LimitOrderFill._fillOrder`, we burn liquidity and payout the `maker` via `burnAndPayout` before removing the order via `removeOrder`:
```solidity
(Currency coinOutCurrency, uint128 makerAmount, uint128 referralAmount) = LimitOrderLiquidity.burnAndPayout(
    ctx.poolManager,
    key,
    order,
    orderId,
    fillReferral,
    coin,
    ctx.versionLookup
);

int24 orderTick = LimitOrderCommon.removeOrder(state, key, coin, tickQueue, order);
```

This logical ordering violates the checks-effects-interactions pattern, executing interactions (payout) before executing effects (remove order). In this case, there does not appear to be any impact as the liquidity position, with a unique salt, cannot be withdrawn more than once. However, it is recommended to follow CEI regardless.

**Recommendation:** Swap the order of `removeOrder` and `burnAndPayout` in `LimitOrderFill._fillOrder`, e.g.:
```solidity
int24 orderTick = LimitOrderCommon.removeOrder(state, key, coin, tickQueue, order);

(Currency coinOutCurrency, uint128 makerAmount, uint128 referralAmount) = LimitOrderLiquidity.burnAndPayout(
    ctx.poolManager,
    key,
    order,
    orderId,
    fillReferral,
    coin,
    ctx.versionLookup
);
```

**Zora:** Fixed in [e84a690](https://github.com/ourzora/zora-protocol-private/commit/e84a69025be0b296327de4f8bd7174a40d5b8042).

**Zora Zecurity Zealots:** Verified fix.


### Misleading `liqDelta` return value

**Context:** [LimitOrderLiquidity.sol#L64-L68](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L64-L68)

**Description:** The `PoolManager.modifyLiquidity()` call returns _two_ values, denoted as `callerDelta` and `feesAccrued` respectively. While these values are handled safely in the `burnAndPayout()` function, the naming of `callerDelta` as `liqDelta` is misleading considering this returned value includes both the principal liquidity delta and fees delta.

**Recommendation:** Consider re-naming this variable to be clearer.

**Zora:** Fixed in [948674f](https://github.com/ourzora/zora-protocol-private/commit/9486742faf893be0f61b17530202a900b599260b).

**Zora Zecurity Zealots:** Verified fix.


### Positive account deltas are unnecessarily taken on order creation

**Context:** [LimitOrderLiquidity.sol#L49-L52](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L49-L52), [LimitOrderLiquidity.sol#L114-L132](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L114-L132)

**Description:** The `settleAfterCreate()` function settles any deltas after order creation where funds have already been pulled into the `ZoraLimitOrderBook` contract before minting the limit order position. Considering residual funds are already refunded back to the maker via `refundResidual()`, there should be no positive delta left on the order's input currency. Hence, it should be safe to settle only the negative deltas for both currencies.

**Recommendation:** Consider using `_settleNegativeDeltas()` function to avoid unnecessarily taking positive deltas which will be lost by the contract anyway as they are not passed onto the maker.

**Zora:** Acknowledged.

**Zora Zecurity Zealots:** Acknowledged.

\clearpage
## Gas Optimization


### Redundant `_settleNegativeDeltas` usage

**Context:** [LimitOrderLiquidity.sol#L88](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L88), [LimitOrderLiquidity.sol#L111](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderLiquidity.sol#L111)

**Description:** In `LimitOrderLiquidity.burnAndPayout` and `LimitOrderLiquidity.burnAndRefund`, we end the functions with `_settleNegativeDeltas`, which settles for the `amount0`/`amount1` parameters if they are negative:
```solidity
function _settleNegativeDeltas(IPoolManager poolManager, PoolKey memory key, int128 amount0, int128 amount1) private {
    int256 repay0 = amount0 < 0 ? int256(amount0) : int256(0);
    int256 repay1 = amount1 < 0 ? int256(amount1) : int256(0);

    if (repay0 != 0 || repay1 != 0) {
        settleDeltas(poolManager, key, repay0, repay1, address(0), address(0));
    }
}
```

However, in both cases, the amounts provided to these parameters are deltas from burning liquidity, which are always positive. As a result, the use of `_settleNegativeDeltas` is a noop in both cases.

**Recommendation:** Remove the use of `_settleNegativeDeltas` in both functions. Additionally, since `_settleNegativeDeltas` is not used elsewhere, we can remove the function altogether.

**Zora:** Fixed in [83726a0](https://github.com/ourzora/zora-protocol-private/commit/83726a0e2c46725260839c5951df03caa0523a08).

**Zora Zecurity Zealots:** Verified fix.


### Duplicated validation logic

**Context:** [LimitOrderCreate.sol#L74](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/libs/LimitOrderCreate.sol#L74)

**Description:** In `LimitOrderCreate.create`, we execute `_validateOrderInputs` as part of `_prepareCreateData` before either immediately executing `_create` if the `PoolManager` is already unlocked, or unlocking the `PoolManager` before executing `_create`. In case we have to unlock the `PoolManager`, we execute `_validateOrderInputs` again in `handleCreateCallback` even though it has already been executed.

**Recommendation:** Remove the duplicate execution of `_validateOrderInputs` by removing it from `handleCreateCallback`:
```diff
function handleCreateCallback(LimitOrderStorage.Layout storage state, IPoolManager poolManager, bytes memory payload) internal returns (bytes memory) {
    IZoraLimitOrderBook.CreateCallbackData memory data = abi.decode(payload, (IZoraLimitOrderBook.CreateCallbackData));
-   _validateOrderInputs(data.orderSizes, data.orderTicks, data.maker);

    bytes32[] memory orderIds = _create(state, poolManager, data);

    return abi.encode(orderIds);
}
```

**Zora:** Fixed in [a61e025](https://github.com/ourzora/zora-protocol-private/commit/a61e02509527ccaf3878b66b1e9c91fa238d3458).

**Zora Zecurity Zealots:** Verified fix.


### Unused `Permit2Payments` inheritance

**Context:** [SwapWithLimitOrders.sol#L38](https://github.com/ourzora/zora-protocol-private/blob/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders/src/router/SwapWithLimitOrders.sol#L38)

**Description:** The `SwapWithLimitOrders` router contract inherits the `Permit2Payments` contract which exposes _two_ unused internal functions. Considering the `V3ToV4SwapLib` contract implements its own `permit2TransferFrom()` function which correctly validates the `Permit2` style payment, `Permit2Payments` can be safely removed in favor of storing a `PERMIT2` constant within `SwapWithLimitOrders`.

**Recommendation:** Consider removing `Permit2Payments` from `SwapWithLimitOrders` and exposing `PERMIT2` as a constant within the core contract.

**Zora:** Fixed in [eec53af](https://github.com/ourzora/zora-protocol-private/commit/eec53af35a866ca4f4aee9e385e8715c4d629171).

**Zora Zecurity Zealots:** Verified fix.

\clearpage