The audit scope comprised a manual security review of the Zora [limit-orders](https://github.com/ourzora/zora-protocol-private/tree/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders) system, totaling approximately 2,300 lines of Solidity code within `packages/limit-orders/src/` and its direct integrations.

The following components were included in-scope:

**Core Order Book Contracts**

- `ZoraLimitOrderBook.sol`
- `IZoraLimitOrderBook.sol`

**Access Control**

- `SimpleAccessManaged.sol`
- `SimpleAccessManager.sol`

**Types & Storage**

- `LimitOrderTypes.sol`
- `LimitOrderStorage.sol`

**Order Lifecycle Libraries**

- `LimitOrderCreate.sol`
- `LimitOrderFill.sol`
- `LimitOrderWithdraw.sol`


**Support Libraries**

- `LimitOrderCommon.sol`
- `LimitOrderLiquidity.sol`
- `LimitOrderQueues.sol`
- `LimitOrderBitmap.sol`
- `SwapLimitOrders.sol`
- `Permit2Payments.sol`

**Router & Integrations**

- `SwapWithLimitOrders.sol`
- `ZoraV4CoinHook.sol` (logic related to limit order fills)
- `V3ToV4SwapLib.sol` (only as it relates to the limit order package)
- `CoinRewardsV4.sol` (only as it relates to the limit order package)
