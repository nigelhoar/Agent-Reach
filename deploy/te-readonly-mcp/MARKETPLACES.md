# UK marketplace pilot on existing read-only bridge

The active deployment branch is feature/read-only-chatgpt-mcp, not the old
Azure Container Apps staging bridge. This additive pilot uses normal public
HTML retrieval and parsing only. Schema research: jnslmk/aliexpress-mcp
(commit 0667d82f154859bfd6865255a19c1bddff2d8a48) and
omkarcloud/temu-scraper (commit 39e0908168975598e122236cea19233e9f98eba6),
both MIT. No external dependencies are added and neither upstream executable
is installed. Their automated browser/fingerprint/proxy mechanisms are not
part of this pilot. Confirm permitted automated access before live use.

## Contract

Four new read-only stdio MCP tools:
- search_marketplaces(query, marketplace="both", limit=8, require_uk_dispatch=false)
- get_marketplace_product(marketplace, product_id)
- check_marketplace_shipping(marketplace, product_id)
- compare_marketplace_prices(query, marketplace="both", limit=8, require_uk_dispatch=false)

Marketplace is aliexpress, temu, or both (search/compare only). Product IDs
are numeric. Only HTTPS marketplace hosts are contacted; no arbitrary URLs,
accounts, cart, purchasing, proxy rotation, challenge solving, or management
commands. Requested market GB is not proof that a response is UK-local.
GBP price is recorded only when the page reports GBP. A local-warehouse
flag is distinct from explicit GB dispatch. Strict dispatch filtering
excludes unknown and non-GB origins. Search prices are from-prices.
Comparison sorts indicative listing prices, never invents a delivered total.
Stock is nullable and only explicit SKU values are exposed. AliExpress
detail is limited to public structured product markup. Temu detail may
provide variants when the public SSR page exposes them. Both return partial
data. Errors, including access_blocked, rate_limited, upstream_unavailable,
public_data_unavailable and schema_changed, are distinct from no results.
The adapters do not retry refused access. Cache TTL 5 minutes; one request
per provider per 5 seconds per bridge process; 15-minute challenge cooldown.
These are pilot, per-process limits, not distributed guarantees.

## Verification and release

Run the marketplace bridge workflow and review the PR. Verify authorized
access from the VM with representative UK marketplace searches, and compare
the actual selected colour/size and dispatch location against the website.
A successful import or health endpoint is not proof of live product access.
If either marketplace blocks or serves a client-side shell, record the
failure; do not attempt to defeat access restrictions. A supported affiliate
or partner API may be needed for reliable coverage.

The deployment helper accepts an exact reviewed commit from the existing
deployment branch. It requires root on the existing VM and verifies source
checkout, test suite, MCP registration and tunnel status. It leaves the
tunnel credential, unit definition and network configuration untouched.
The helper performs a staged update with rollback on failure. Run only
after the commit is merged and reviewed, with existing authorized VM access.
Afterwards refresh the ChatGPT connector tool inventory if necessary.
