# waycheck

Boot a real Hyprland desktop from a config, in a VM with no GPU, and say what broke.

Rolling distros update the compositor, the bar and the dock independently. Most
desktop breaks come from that direction: nothing in your dotfiles changed, a
package underneath did, and the first person to find out is a user. waycheck
runs your config against today's packages every night, on a free CI runner, and
reports what a person at the machine would see.

**Status: proof of concept.** One compositor (Hyprland), one distro (Arch), five
check types. It works; nobody depends on it yet.

## What it does

1. Starts a throwaway Arch Linux VM with a plain 2D display adapter (QEMU, software rendering).
2. Installs the packages you list: today's, or the Arch archive as of any date.
3. Copies your config into `~/.config` and logs a user into Hyprland on the VM's screen.
4. Runs your checks. Clicks and screenshots go through the VM's own mouse and
   monitor, so they exercise the same path a person does.
5. Writes `report.md`, `results.json`, screenshots and the session log, and exits non-zero on a failure.

## The break it was built around

On 2026-10-28 Arch shipped Hyprland 0.57.0. Waybar 0.15.0 was still current, and
its workspace buttons sent the old dispatch syntax, which Hyprland's Lua
dispatcher rejects (the failure described in Waybar #5008). The bar drew
normally; clicking a workspace did nothing. Waybar 0.16.0 fixed it on 2026-11-05.

```
$ ./waycheck.py run examples/minimal/waycheck.toml --date 2026/11/01
## waycheck: FAIL

Packages: **2026/11/01**  
Versions: `mesa 1:26.2.6-1`, `jq 1.8.2-1`, `ttf-dejavu 2.37+18+g9b5d1b2f-8`, `hyprland 0.57.0-1`, `waybar 0.15.0-3`

| | check | what happened |
|---|---|---|
| ✅ | Hyprland starts and has a monitor | Virtual-1 1280x800 |
| ✅ | Hyprland config has no errors | Hyprland reports no config errors |
| ✅ | the bar is on screen | 'waybar' is on screen at 0,0 1280x30 |
| ❌ | clicking a workspace button switches workspace | clicked every 14px across the 'waybar' bar (x 4-1276, y 15) and the workspace never changed from 1 |

$ ./waycheck.py run examples/minimal/waycheck.toml
## waycheck: PASS

Packages: **latest**  
Versions: `mesa 1:26.3.3-1`, `jq 1.8.2-1`, `ttf-dejavu 2.37+18+g9b5d1b2f-8`, `hyprland 0.57.2-6`, `waybar 0.16.0-3`

| | check | what happened |
|---|---|---|
| ✅ | Hyprland starts and has a monitor | Virtual-1 1280x800 |
| ✅ | Hyprland config has no errors | Hyprland reports no config errors |
| ✅ | the bar is on screen | 'waybar' is on screen at 0,0 1280x30 |
| ✅ | clicking a workspace button switches workspace | clicking the bar at x=46 switched workspace 1 -> 2 |
```

The `selftest` workflow runs both every night.

## Real configs

The `outside configs` workflow runs other projects' public dotfiles against
today's Arch packages every night. These are outside-in looks, not official
tests: each is installed the simple way (repo packages plus the project's config
folder), so a red run means "go and look".

| config | what is checked | where |
|---|---|---|
| [ML4W dotfiles](https://github.com/mylinuxforwork/dotfiles) (main) | config loads with no errors, the `ml4w-statusbar` bar appears, a workspace button switches workspace | `examples/ml4w/` |
| [HyDE](https://github.com/HyDE-Project/HyDE) (master) | installed by HyDE's own `install.sh -r`, session started through uwsm; config loads with no errors, Waybar appears, a workspace button switches workspace | `examples/hyde/` |

## Use it on your dotfiles

```yaml
# .github/workflows/waycheck.yml
on:
  schedule: [{ cron: "0 5 * * *" }]   # every night: did a package update break it?
  pull_request:                        # every change: did this edit break it?
jobs:
  desktop:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: Sean-Morrissey/waycheck@main
        with:
          config: waycheck.toml
```

```toml
# waycheck.toml
[packages]
install = ["hyprland", "waybar"]

optional = ["quickshell"]      # installed when the Arch repos have them, listed in the report when not

[config]
dir = "config"                 # copied to ~/.config in the VM

[setup]
script = "setup.sh"            # runs in the VM as the test user before the desktop starts

[session]
command = "/usr/bin/uwsm start -e -D Hyprland hyprland.desktop"   # optional; default is /usr/bin/Hyprland

[[check]]
type = "no-config-errors"      # hyprctl configerrors is empty

[[check]]
type = "layer"                 # a layer surface with this name is on screen
namespace = "waybar"

[[check]]
type = "workspace-click"       # clicking along the bar switches workspace
namespace = "waybar"           # optional: y, x_from, x_to, step (pixels) to aim the clicks

[[check]]
type = "process"               # a program is running
name_of_process = "waybar"

[[check]]
type = "command"               # any command, run inside the session; exit 0 passes
run = "hyprctl -j clients | jq -e 'length == 0'"
```

Every check takes an optional `name`. `--date YYYY/MM/DD` (or `[snapshot] date`)
pins the packages to a day in the Arch archive, which is how you find the day
something broke. A dated run boots the Arch cloud image published closest before
that day; the mirror keeps about three months of them, so older dates are not
reliable yet.

## Run it locally

Needs `qemu-system-x86_64`, `qemu-img`, `ssh`, Python 3.11+, and one of
`xorriso` / `genisoimage` / `mkisofs`. KVM makes it take minutes instead of an hour.

```
./waycheck.py run examples/minimal/waycheck.toml --out /tmp/out
```

`--keep` leaves the VM running and prints the ssh command to get inside.

## How this was made

Written with AI assistance (Claude), directed and reviewed by a human maintainer.
MIT licensed.
