#!/bin/zsh
# Install the event listener from the repository into ~/.local/bin and restart it.
# The repository is the source: edit fleet/listener/, commit, then run this. The previous copies are kept next to the installed ones.
set -e
here=${0:A:h}
bin=$HOME/.local/bin
ids=$HOME/.config/butler/ids.json
[ -f "$ids" ] || { echo "缺 $ids（workspace_id、project_id、autopilot_id、workspace_slug），先建好再装"; exit 1; }
/opt/homebrew/bin/python3 -c "import sys; compile(open(sys.argv[1], encoding='utf-8').read(), sys.argv[1], 'exec')" "$here/ai-channel-watch"
/opt/homebrew/bin/node --check "$here/ai-channel-watch-events.mjs"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
for f in ai-channel-watch ai-channel-watch-events.mjs; do
  if ! cmp -s "$here/$f" "$bin/$f"; then
    [ -f "$bin/$f" ] && cp -p "$bin/$f" "$bin/$f.before-$stamp"
    cp "$here/$f" "$bin/$f.new" && chmod 755 "$bin/$f.new" && mv "$bin/$f.new" "$bin/$f"
    echo "已装 $f"
  fi
done
launchctl kickstart -k gui/$(id -u)/com.tony.ai-channel-watch
echo "已重启监听。日志：~/.local/state/ai-channel-watch/launchd.err.log（应出现 workspace realtime authenticated）"
