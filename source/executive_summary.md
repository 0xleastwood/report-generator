The security assessment of Zora's [limit-orders](https://github.com/ourzora/zora-protocol-private/tree/bb94168436089bfb9a22d844b38bcad5c499dbc7/packages/limit-orders) package identified several issues requiring attention before production deployment.

### Key Findings

**Liquidity Locking** — The most severe findings involve scenarios where user funds become unrecoverable. Unhandled dual-positive deltas cause `fill` and `withdraw` to revert when positions accrue fees in both tokens, and malicious makers can DoS order fulfilment by reverting on native ETH receipt.

**Currency & Tick Errors** — Orders are inserted into incorrect tick queues, payout paths resolve the wrong currency, and autofill mechanisms provide inverted currency directions—causing silent failures or unexpected reverts.

**Access Control** — The `SimpleAccessManager` lacks mechanisms to call authority-gated functions, rendering `setAuthority` and `setLimitOrderConfig` permanently inaccessible.

**ETH Settlement** — Native ETH is inconsistently handled; `settleDeltas` fails to settle ETH properly and missing `sync` calls create DoS vectors.

### Comments

The package demonstrates sophisticated Uniswap v4 hook integration but requires remediation of delta handling, currency resolution, and access control issues before production use.
