# USDB public read API v1

The gateway owns `/api/usdb/v1/` independently of Blockscout's `/api/v2/`.
All routes accept GET only. Responses use `schema_version: usdb-explorer-public:v1`
and `Cache-Control: no-store`. Successful overview and pass responses include
a UTC `updated_at`. Block economics is bound to a specific block hash. Browser pages use
same-origin requests. No private indexer method is added to the public JSON-RPC
allowlist.

The optional faucet uses a separate signer process and `/api/faucet/v1/` routes;
its claim POST does not change this read API or the gateway RPC allowlist.
See [Faucet API](faucet-api.md) and [operator handbook](handbook/faucet.md).

| Route | Query | Result |
| --- | --- | --- |
| `/overview` | none | Public wallet/network identity, USDB head, Blockscout indexed height and indexer readiness |
| `/passes` | optional `height`, `state`, `cursor` | Active Standard candidates, total, exact external state, next cursor |
| `/passes/{inscription_id}` | optional `height`, `state` | Pass profile and inscription relations from one external state |
| `/trends` | none | Up to 120 consecutive verified blocks, newest first, from the optional in-memory sampler |
| `/blocks/{ref}/economics` | none | Validated economics report for a canonical USDB block |
| `/bitcoin/status` | none | Bitcoin mainnet tip, pruning and transaction index status |
| `/bitcoin/stats` | none | Pending transaction aggregates, confirmation fee estimates, difficulty and estimated network hash rate |
| `/bitcoin/blocks` | optional `cursor` | Up to ten consecutive Bitcoin block headers |
| `/bitcoin/block/{ref}` | optional `cursor` | Canonical Bitcoin block and up to 25 transaction IDs |
| `/bitcoin/transactions/{txid}` | optional `block`, `cursor` | Confirmed transaction with paginated inputs and outputs |
| `/bitcoin/addresses/{address}/passes` | optional `height,state` together, required for `cursor` | Up to 10 passes held at the pinned height, ordered by latest event |
| `/bitcoin/addresses/{address}/balance` | none | Stable balance in sat, height, BTC hash, commit and retention floors |
| `/bitcoin/addresses/{address}/history` | required `height,commit,window` | Up to 24 buckets over 144 or 1008 blocks, clipped to retained history |
| `/bitcoin/addresses/{address}/transactions` | optional `cursor` | Up to 25 confirmed transactions, newest first. Follow `next_cursor` only on the same tip |
| `/bitcoin/addresses/{address}/utxos` | none | Up to 1000 outputs with confirmation status. Larger results fail the entire request |
| `/bitcoin/addresses/{address}/mempool` | none | Up to 50 unconfirmed transactions. `limited=true` indicates possible truncation |
| `/bitcoin/blocks/{ref}` | optional `cursor` | Bitcoin block, USDB reference count, covered range and up to 25 canonical USDB blocks |
| `/passes/{inscription_id}/history` | required `height,state`, optional `cursor` | Pinned lifecycle events ordered by descending BTC height and event ID |

The [Bitcoin browser](client/bitcoin.md) advertises `overview.bitcoin_version=1`. Request `/bitcoin/stats` only when `overview.bitcoin_stats_version=1` is also present. Estimates have fixed targets of 2, 6 and 12 blocks. A missing rate means no estimate is available. Use the returned `blocks` for the actual horizon, and divide `sat_kvb` by 1,000 to display sat/vB. Mempool totals represent one node at the indicated sample time. The [response schema](client/bitcoin.schema.json) defines the public fields.

For [address reads](client/bitcoin-addresses.md), check `overview.bitcoin_address_capabilities.version=1` and the corresponding `miner_passes`, `balance`, `balance_history`, `transactions`, `utxos` or `mempool` flag independently of Core. Mainnet addresses only. History uses half-open block intervals and sums positive and negative block deltas separately. Read the [address schema](client/bitcoin-address.schema.json) for field types. A balance can be available without retained history. Address activity uses a separate optional Esplora index. A confirmed page cursor binds the tip hash and last transaction ID. Restart after `STATE_CHANGED`. Treat pending activity as a point-in-time observation and handle `ADDRESS_SPEND_CONFLICT` separately from empty results. No additional public RPC methods are enabled.

The [optional anchor index](client/anchor-index.md) adds `overview.anchors` and the last two routes. A missing summary means the extension is disabled or unavailable on that gateway version. A configured Bitcoin Core supplies the optional mainnet tip and block headers. Without Core, search is limited to historically matched bindings. Missing evidence never means zero references. Bitcoin references use uint32 heights or 64 lowercase hex digits without a prefix. Follow `next_cursor` using the returned `bitcoin_hash`. Its coverage ends at the pinned USDB hash. Pass events require the original height and system state on every page. Check the returned snapshot and Bitcoin hash against the selected profile. Discard the page on `STATE_CHANGED`.

The [trend sampler](client/trends.md) is disabled by default. `GET /api/usdb/v1/trends` returns `updated_at`, `status` and nonempty `items`. Each item contains decimal strings `height`, `timestamp` and `gas_used`, canonical `hash` and `parent_hash`, numeric `transactions` and `failed` counts and the seven decimal atom strings from the block report's `amounts`. The first item is the checked tip. `ready` covers 120 blocks or reaches height one, `collecting` is a partial backfill, and `partial` stops before an unavailable block with a safe `issue` code. Never extrapolate missing values. Readers recheck the sampled tip without starting economic replay. Discard the window on a fork. The endpoint never accepts a custom range or RPC parameters.

USDB block references are canonical decimal uint64 heights or lowercase `0x` hashes
with 64 hex digits. The `economics` object uses `usdb-block-economics:v1`.
For `verified` blocks, bind the report to the displayed `block_hash` and
`block_number`. The report contains the selected pass and BTC state in
`selector`, issuance and fee splits in `amounts`, and an ordered `transactions`
array with per-transaction fees. Amounts in atoms are decimal strings.
Genesis returns `genesis_not_applicable` with no selector, versions or amounts.
On `BLOCK_NOT_CANONICAL`, discard the report and resolve the canonical block
again. See [client contract](client/api.md) for the planned read-only consumers.

Inscription IDs use 64 lowercase hex characters, `i`, and a canonical uint32
index. Height is canonical decimal uint32. State is a lowercase 32-byte hex
system state ID and requires height. Cursor is opaque, at most 4096 bytes, and
requires both height and state. Unknown, duplicate and malformed parameters are
rejected. The fixed page size is 25; order is
`uip-0006:effective-energy-desc-pass-id-asc:v1`. Candidates exclude Collab and
inactive passes; those can still be queried by ID.

Energy and total fields are decimal strings. Chain/indexed heights and chain
timestamps are also decimal strings; BTC heights are uint32 numbers. Clients
must not convert energy to JavaScript Number. Optional address mapping can be
absent; it must not be interpreted as a missing owner.

The private adapter requires `get_rpc_info`, `get_readiness`, historical-state,
pass-snapshot, pass-economic-profile and candidate-set capabilities, API 1.0.0,
and `uip-0006-usdb-economic-state-view:v1`. It compares the BTC network and
activation registry with Explorer's checked-in catalog and verifies chain
ID/genesis before serving data. Profile and inscription reads use the same
height and expected historical identity; cursor queries carry that identity.
These are upstream assertions bound to a specific snapshot, not independently
verified consensus proofs or reward settlement evidence.

The overview's `network.icon_urls` carries the public logo URLs from `network.json`
(`iconUrls` in the wallet format). Older prepared metadata may omit icons or return
null; clients should omit the optional wallet field in that case. The bundled
original is served by the frontend at `/assets/usdb/logo.png`. These are display
hints; wallets may ignore them and no native-token listing is implied.

The overview distinguishes unavailable optional services from the USDB head.
Pass queries require a query-ready and consensus-ready indexer. A chain identity
failure closes every route. Requests share the gateway's peer rate limiter and
eight-request concurrency bound; the full operation is limited to 12 seconds.
The optional indexer part of overview has its own four-second deadline so an
unreachable indexer does not consume the entire overview budget. Upstream bodies
remain bounded by the existing gateway response limit.

Errors have `{ "schema_version": "usdb-explorer-public:v1", "error": { "code": "..." } }`.
They never include upstream endpoint URLs, RPC messages or `error.data`.

| HTTP | Codes |
| --- | --- |
| 400 | `INVALID_QUERY` |
| 404 | `PASS_NOT_FOUND`, `BLOCK_NOT_FOUND`, `NOT_FOUND` |
| 405 | `READ_ONLY` |
| 409 | `STATE_CHANGED`, `BLOCK_NOT_CANONICAL` |
| 429 | `RATE_LIMITED` |
| 502 | `INVALID_UPSTREAM_RESPONSE` |
| 503 | `TRENDS_DISABLED`, `TRENDS_EMPTY`, `TRENDS_UNAVAILABLE`, `INDEXER_NOT_CONFIGURED`, `INDEXER_NOT_READY`, `INDEXER_INCOMPATIBLE`, `INDEXER_NETWORK_MISMATCH`, `HISTORY_UNAVAILABLE`, `UPSTREAM_UNAVAILABLE`, `CHAIN_IDENTITY_UNAVAILABLE`, `ECONOMICS_NODE_UPGRADE_REQUIRED`, `BUSY` |

Public routing is the existing bundled/external Nginx `/api/` route. The local
`/indexer` route exists only on the private socket relay; no host/public indexer
listener is added. Operations and recovery guidance: [USDB pages handbook](handbook/usdb-pages.md).
