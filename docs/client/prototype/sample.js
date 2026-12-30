// Offline review data. Only the expected network identity comes from the catalog.
const identity = {
  bundle_id: "usdb-testnet-v1",
  chain_id: "202610030",
  chain_id_hex: "0xc13956e",
  genesis_hash: "0xb0b6ebc9a6c2e051855c2d61dff9a51635ea1db09c898a3c0126e27b9e779314",
  btc_network: "btc-mainnet",
  btc_index_origin_height: 963800,
};
const head = 154516;
const stable = 967951;
const sampleTime = "2026-12-30T03:18:30Z";

// Generate distinct, repeatable identifiers for links without random or network I/O.
function hash(seed) {
  let hex = "";
  for (let i = 0; i < 8; i++) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    hex += seed.toString(16).padStart(8, "0");
  }
  return "0x" + hex;
}
const accounts = ["1806.4", "361.2", "102.036", "77.03", "11", "0.875"].map((balance, i) => ({
  id: hash(4095 * (i + 1)).slice(0, 42), balance,
}));
const passes = ["966412839129010209", "661281614900320033", "481523849183421011"].map((energy, i) => ({
  id: hash(7129 * (i + 1)).slice(2) + "i0", energy,
}));
const blocks = Array.from({length: 10}, (_, i) => ({
  height: head - i, id: hash((head - i) * 323), miner: accounts[i % 3].id,
  pass: passes[i % 3].id, age: 8 + 15 * i,
}));
const transfers = ["0.01", "12.5", "1", "0.025", "3.8", "0.9", "0.000000000000000123"];
const transactions = [0, 0, 1, 3, 4, 5, 8].map((index, i) => ({
  id: hash(5281 * (i + 1)), block: blocks[index], amount: transfers[i],
  from: accounts[i % accounts.length].id, to: accounts[(i + 1) % accounts.length].id,
}));
function overview(scenario) {
  if (scenario === "offline") return null;
  const top = blocks[scenario === "lag" ? 3 : 0];
  return {
    schema_version: "usdb-explorer-public:v1", updated_at: sampleTime,
    network: {...identity, chain_id: scenario === "mismatch" ? "1" : identity.chain_id},
    chain: {height: String(head), hash: blocks[0].id, timestamp: String(Date.parse(sampleTime) / 1000 - 8)},
    explorer: {status: "ready", height: String(top.height), hash: scenario === "conflict" ? hash(0) : top.id},
    indexer: scenario === "partial" ? {status: "unavailable", error_code: "INDEXER_NOT_READY"} :
      {status: "ready", query_ready: true, consensus_ready: true, btc_height: stable + 10, btc_stable_height: stable},
  };
}
