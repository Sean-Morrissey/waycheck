# Runs inside the VM as the test user, before the desktop starts.
set -eu
git clone -q --depth 1 https://github.com/HyDE-Project/HyDE.git "$HOME/HyDE"
echo "HyDE at $(git -C "$HOME/HyDE" rev-parse --short HEAD)"
cd "$HOME/HyDE/Scripts"
# -r: restore (deploy) the configuration only; -n: no Nvidia steps.
# The one question it asks is whether to reboot: no.
printf 'n\n' | ./install.sh -r -n
