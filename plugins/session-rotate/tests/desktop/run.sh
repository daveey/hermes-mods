#!/usr/bin/env bash
# Self-contained Desktop-half flow test: runs plugin.js in Node against mocked @hermes/plugin-sdk + minimal React JSX shims.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NODE_BIN="$(command -v node || true)"
if [ -z "$NODE_BIN" ]; then
  NODE_DIR="$(ls -d "$HOME"/.nvm/versions/node/v2*/bin 2>/dev/null | tail -1 || true)"
  [ -n "$NODE_DIR" ] && NODE_BIN="$NODE_DIR/node"
fi
WORK="$(mktemp -d "${TMPDIR:-/tmp}/plugin-probe-session-rotate.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/node_modules/react"
cat > "$WORK/node_modules/react/package.json" <<'EOF'
{
  "name": "react",
  "type": "module",
  "exports": {
    ".": "./index.mjs",
    "./jsx-runtime": "./jsx-runtime.mjs"
  }
}
EOF
cat > "$WORK/node_modules/react/index.mjs" <<'EOF'
export const useSyncExternalStore = (_sub, getSnapshot) => getSnapshot()
EOF
cat > "$WORK/node_modules/react/jsx-runtime.mjs" <<'EOF'
export function jsx(type, props = {}) {
  return { type, props }
}
export const jsxs = jsx
export function renderTree(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(renderTree).join('')
  if (typeof node.type === 'function') return renderTree(node.type(node.props || {}))
  const { children, ...attrs } = node.props || {}
  const slots = attrs['data-slot'] ? ` data-slot="${attrs['data-slot']}"` : ''
  const inner = renderTree(children)
  return `<${node.type}${slots}>${inner}</${node.type}>`
}
EOF

sed "s#from '@hermes/plugin-sdk'#from './sdk-mock.mjs'#" "$HERE/../../../../desktop-plugins/session-rotate/plugin.js" > "$WORK/plugin.mjs"
cp "$HERE/run.mjs" "$HERE/sdk-mock.mjs" "$WORK/"
cd "$WORK" && "$NODE_BIN" run.mjs
