# Runs inside the VM as the test user, before the desktop starts.
set -eu
git clone -q --depth 1 https://github.com/mylinuxforwork/dotfiles.git "$HOME/ml4w-src"
echo "ml4w dotfiles at $(git -C "$HOME/ml4w-src" rev-parse --short HEAD)"
mkdir -p "$HOME/.config"
rsync -a "$HOME/ml4w-src/dotfiles/.config/" "$HOME/.config/"
xdg-user-dirs-update 2>/dev/null || true
