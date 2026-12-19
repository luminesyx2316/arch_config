#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_BIN="${HOME}/.local/bin/arch_config"

mkdir -p "${HOME}/.local/bin"
chmod +x "${SCRIPT_DIR}/bin/arch_config"
ln -sf "${SCRIPT_DIR}/bin/arch_config" "${TARGET_BIN}"

echo "✓ 已安装软链接: ${TARGET_BIN} -> ${SCRIPT_DIR}/bin/arch_config"

case ":${PATH}:" in
  *":${HOME}/.local/bin:"*)
    echo "✓ ~/.local/bin 已在 PATH 中，现在可以直接在终端输入 arch_config 启动！"
    ;;
  *)
    echo "! 提示：~/.local/bin 尚未加入 PATH，请将以下内容添加到 shell 配置中："
    echo '  export PATH="$HOME/.local/bin:$PATH"'
    echo '  (fish 用户可执行: fish_add_path ~/.local/bin)'
    ;;
esac
