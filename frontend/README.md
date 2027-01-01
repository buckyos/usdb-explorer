# USDB frontend integration

This directory owns the small USDB overlay for the pinned Blockscout frontend.
It adds the `USDB` navigation group, `/usdb` network overview, `/usdb/passes`, and
`/usdb/economics`, and the optional `/usdb/faucet` claim page. The ordinary block detail page links to hash-bound economics.
Economic amounts come from the bounded gateway API; the frontend does not reproduce consensus formulas.

`upstream.lock.json` pins the source commit and archive SHA-256. `prepare.py`
verifies the archive before extraction, rejects unsafe paths, applies checked
navigation/metadata patches, and copies `overlay/`. An upstream update must
review these patches and pass the production build and browser fixtures.

The same pinned Node image builds the independent website from `web/` in a separate
stage. Only the website output is copied into `public/explorer/`. The generated
ingress gates this mount behind `ingress.client_preview`. The overview checks
for the preview response header before linking it. The App build stays separate.
See the [entry and rollback guide](../docs/client/m4.md).

The default socket provider has no connection URL: public ingress intentionally
does not expose Phoenix `/socket` channels. This prevents failed WebSocket
connections and retries without changing HTTP API reads or the USDB overview's
15-second polling. Realtime support must be implemented and qualified across
the frontend, gateway and ingress before restoring that provider's URL.

`Dockerfile` preserves upstream's dependency lockfiles, Next standalone build,
and runtime environment handling. Its source is Blockscout frontend v2.3.5
(commit `95feb0ba3245c67b1ced38e71a38569951add266`), licensed under GPL-3.0;
the upstream license is retained in the runtime image as `LICENSE.blockscout`.
The frontend overlay is provided under the same GPL-3.0 terms. Source for the
modified frontend is reconstructed with the pinned upstream archive and this
public repository's `frontend/` directory at the image's OCI source revision.
No changes to the upstream backend are required.

`overlay/lib/web3/networkAddFeedback.ts` shares URL validation, in-flight request
protection and safe wallet-error messages between the USDB overview and the
upstream add-network button. `prepare.py` applies checked patches to the upstream
add-chain hook and toast handler. Public HTTP URLs are diagnosed before invoking
the provider; localhost HTTP remains available for development. No URL rewriting,
account access, signing or broadcasting is introduced by these checks.

```bash
node_image=$(python3 -c 'import json; print(json.load(open("explorer/assets/images.lock.json"))["images"]["node"]["reference"])')
docker build --build-arg NODE_IMAGE="$node_image" -f frontend/Dockerfile -t usdb-explorer-frontend:development .
python3 -m venv /tmp/explorer-browser
/tmp/explorer-browser/bin/pip install playwright==1.59.0
/tmp/explorer-browser/bin/playwright install chromium
/tmp/explorer-browser/bin/python tests/test_frontend_browser.py --image usdb-explorer-frontend:development
```

The build needs network access to download the checksummed upstream archive,
locked packages and Alpine build dependencies. Source deployments build this
frontend during `up`; release installations pull the prebuilt immutable image.
The archive/lockfile/base image pins identify inputs; they do not promise
bit-for-bit reproducibility of third-party package lifecycle scripts.

The read-only USDB pages call same-origin GET endpoints under `/api/usdb/v1/`;
the faucet uses `/api/faucet/v1/` for status and fixed-policy claim submissions.
Neither contacts the private indexer or receives signing keys. Browser fixtures use an isolated container and
intercept public API responses, so they do not require a node or mining keys.

The release pipeline publishes `usdb-explorer-frontend` with the Explorer tag,
pins its digest in the kit, records it in the release change assets, and scans
it with the same source-identity and testnet security policy as the gateway.

## USDB branding

`overlay/public/assets/usdb/logo.png` is the operator-supplied 512×512 USDB mark,
kept byte-for-byte as provided (SHA-256
`56e2c3ce0c8737fd9df9a2e2546d9ffee70bd23e47fceba13dd03d5e6055d5c0`).
The network overview and wallet metadata use this native currency mark.
Navigation uses the separate Explorer app icon in `explorer.svg` in both themes.
Upstream custom network-logo/icon overrides remain available.

The image build uses the pinned upstream `favicons` dependency to generate browser,
Apple and Android icons and a USDB web manifest. The default startup reuses these
bundled files, without fetching the public origin or installing favicon packages.
The matching `explorer.png` supplies the icon generator and default Open Graph image.
Existing explicit favicon and OG-image overrides retain the upstream behavior.

`/assets/usdb/logo.png` is public on the Explorer origin. Generated `network.json`,
Overview metadata and both add-network buttons advertise this URL via `iconUrls`.
Wallets may ignore it; this does not promise MetaMask native-coin icon registration.
