#!/usr/bin/env bash
# Run on the existing Agent Reach VM only; never creates infrastructure.
set -euo pipefail
ROOT=/opt/agent-reach
SOURCE="$ROOT/source"
PY="$ROOT/mcp-venv/bin/python"
UNIT=te-agent-reach-tunnel.service
BRANCH=feature/read-only-chatgpt-mcp
SHA="${1:?Usage: deploy-marketplace.sh REVIEWED_COMMIT_SHA}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "Expected full commit SHA"; exit 2; }
test "$(id -u)" = 0
test -x "$PY"
test -d "$SOURCE/.git"
test "$(git -C "$SOURCE" branch --show-current)" = "$BRANCH"
test -z "$(git -C "$SOURCE" status --porcelain)" || { echo "Dirty deployment checkout"; exit 2; }
systemctl is-active --quiet "$UNIT"
git -C "$SOURCE" fetch origin "$BRANCH"
git -C "$SOURCE" merge-base --is-ancestor "$SHA" "origin/$BRANCH"
OLD="$(git -C "$SOURCE" rev-parse HEAD)"
git -C "$SOURCE" merge-base --is-ancestor "$OLD" "$SHA"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
git -C "$SOURCE" archive "$SHA" deploy/te-readonly-mcp | tar -x -C "$STAGE"
"$PY" -m unittest discover -s "$STAGE/deploy/te-readonly-mcp" -p 'test_marketplace.py' -v
(cd "$STAGE/deploy/te-readonly-mcp" && "$PY" -c 'import asyncio,server; names={t.name for t in asyncio.run(server.mcp.list_tools())}; assert {"search_web","read_webpage","search_youtube","youtube_video","search_github","list_channels","search_marketplaces","get_marketplace_product","check_marketplace_shipping","compare_marketplace_prices"}==names,names')
rollback() {
    echo "Deployment failed; restoring prior bridge files"
    git -C "$SOURCE" reset --hard "$OLD"
    systemctl restart "$UNIT"
    systemctl is-active --quiet "$UNIT"
}
git -C "$SOURCE" merge --ff-only "$SHA"
if ! systemctl restart "$UNIT"; then rollback; exit 1; fi
sleep 5
if ! systemctl is-active --quiet "$UNIT"; then rollback; exit 1; fi
if ! curl --fail --silent --max-time 5 http://127.0.0.1:8082/healthz >/dev/null; then
    echo "Tunnel health endpoint not verified; rolling back"
    rollback
    exit 1
fi
echo "Bridge deployed at $SHA; tunnel running. Live marketplace access still requires verification."
