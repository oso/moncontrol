# moncontrol

Control brightness, contrast and input source of external monitors over
DDC/CI, and the backlight of laptop panels: a daemon with a tray icon and
a slider popup, and a command line client suitable for key bindings.

## Design

DDC/CI is slow: spawning `ddcutil` costs 0.3 to 1.5 s per read. The daemon
links libddcutil directly and keeps the displays open (about 60 ms per
read), caches every value and serves clients over a Unix socket
(`$XDG_RUNTIME_DIR/moncontrol/socket`), so the CLI answers immediately.

The daemon:

- detects monitors at start-up and on hotplug (kernel DRM uevents, plus a
  check of `/sys/class/drm/*/status`);
- notices changes made with the monitors' own buttons: it polls the MCCS
  "new control value" flag (VCP 0x02) every 2 s, a single cheap read, and
  re-reads the values when it is set. Monitors lacking that flag are fully
  re-read every 10 s. Everything is re-read every 60 s anyway;
- coalesces writes: holding a brightness key never queues up DDC writes,
  only the latest target value is sent;
- serialises all DDC traffic in one thread (monitors behind the same
  dock/MST hub fail when accessed concurrently);
- shows a tray icon (StatusNotifierItem, displayed by waybar's `tray`
  module) whose sun fills up with the average brightness.

As the daemon keeps the displays open, libddcutil holds a lock on their
I2C buses: `ddcutil` and other programs based on it can't access the
monitors while it runs. Stop it first with `moncontrol quit`.

Built-in panels (laptops) are listed alongside the external monitors,
with their brightness only. It is read from `/sys/class/backlight` and
written through systemd-logind (`SetBrightness`), which lets the user of
the active session change it without a udev rule. Changes made by other
tools or the brightness keys are noticed through backlight uevents.

The popup's "All monitors" sliders move every monitor by the same amount;
double-clicking one sets them all to the value shown.

Tray icon: left click toggles the popup, scrolling changes the brightness
of all monitors, right click opens a menu (brightness/contrast presets,
input source, re-detect, quit), middle click re-reads the monitors.

## Requirements

- libddcutil >= 2.2.1 (`ddcutil` package) and access to `/dev/i2c-*`
  (see below)
- systemd-logind, for the backlight of laptop panels
- Python 3; PyGObject with GTK 3, libdbusmenu-glib and pycairo for the
  tray icon and popup
- optional: gtk-layer-shell, to dock the popup to a screen corner

The `ddcutil` package normally ships a udev rule giving the user of the
active local session access to the I2C buses of the graphics cards, so
moncontrol doesn't install one. Check it with `getfacl /dev/i2c-*`. If
access is missing, e.g. outside of a local session, use the `i2c` group
instead, with `/etc/udev/rules.d/60-i2c-group.rules`:

    SUBSYSTEM=="i2c-dev", KERNEL=="i2c-[0-9]*", ATTRS{class}=="0x03*", GROUP="i2c", MODE="0660"

then create the group, join it, reboot:

    sudo groupadd -f -r i2c
    sudo usermod -aG i2c $USER

The `i2c-dev` kernel module must be loaded as well. If there is no
`/dev/i2c-*` at all, load it at boot:

    echo i2c-dev | sudo tee /etc/modules-load.d/i2c-dev.conf

## Install

    make install              # ~/.local/bin/moncontrol + ~/.local/lib/moncontrol
    make install-service      # optional systemd user unit

or build a package, which installs into `/usr` with the systemd user unit
in `/usr/lib/systemd/user`:

    make arch                 # build/arch/moncontrol-*.pkg.tar.zst (makepkg)
    make deb                  # build/deb/moncontrol_*_all.deb (dpkg-buildpackage)

Both build from a tarball of the tracked files as they are in the working
tree (`make dist`). The version is set in the `Makefile` and substituted
for `@VERSION@` in `contrib/arch/PKGBUILD` and `debian/changelog`. The
Debian package needs debhelper and dh-python, and libddcutil5 >= 2.2.1 to
install (Debian trixie only has 2.2.0).

`make release VERSION=x.y.z` tags `HEAD` as `vx.y.z`, pushes the tag and
creates the GitHub release with the packages attached (needs `gh`). The
Debian package is left out when `dpkg-buildpackage` is not installed.

Start the daemon from the sway config:

    exec moncontrol daemon

or as a systemd user service:

    systemctl --user enable --now moncontrol

The service is started with `graphical-session.target`, which sway does
not activate on its own: once enabled, it is not started at the next
login. Bind a target to it, `~/.config/systemd/user/sway-session.target`:

    [Unit]
    Description=sway session
    BindsTo=graphical-session.target
    Wants=graphical-session-pre.target
    After=graphical-session-pre.target

and start it from the sway config once the environment is imported, and
stop it when sway exits:

    exec "dbus-update-activation-environment --systemd WAYLAND_DISPLAY SWAYSOCK DISPLAY XDG_CURRENT_DESKTOP=sway && systemctl --user start sway-session.target"
    exec swaymsg -t subscribe '["shutdown"]' && systemctl --user stop sway-session.target

## CLI

    moncontrol list                       # monitors and their settings
    moncontrol brightness                 # print brightness
    moncontrol brightness +5              # all monitors, relative
    moncontrol brightness 40              # all monitors, absolute
    moncontrol -d DP-8 brightness -10     # a single monitor
    moncontrol -d backlight brightness 30 # the laptop panel
    moncontrol contrast 70
    moncontrol input                      # input sources (* = active)
    moncontrol -d U2724 input HDMI-1      # switch input (or hex: 0x11)
    moncontrol gui                        # toggle the popup
    moncontrol refresh                    # re-detect monitors
    moncontrol quit                       # stop the daemon

`-d` accepts the index shown by `list`, the I2C bus number, the connector
(`DP-8`, `eDP-1`), the serial number, the configured name, a substring of
the model name, or `backlight` for the laptop panels. `-q` silences the
output of `brightness`/`contrast`.

The manual page, `man moncontrol`, describes every command and setting.

## sway

    bindsym $mod+F5 exec moncontrol brightness -5 -q
    bindsym $mod+F6 exec moncontrol brightness +5 -q
    bindsym $mod+F7 exec moncontrol gui

## waybar

The tray icon only needs waybar's `tray` module. A text module is also
available:

    "custom/moncontrol": {
        "exec": "moncontrol waybar",
        "return-type": "json",
        "on-click": "moncontrol gui",
        "on-scroll-up": "moncontrol brightness +5 -q",
        "on-scroll-down": "moncontrol brightness -5 -q"
    }

It shows the brightness (`25/35%` when monitors differ) and survives
daemon restarts.

## Configuration

Optional, `~/.config/moncontrol/config.json`:

    {
        "step": 5,
        "gui_position": "center",
        "gui_keep_open": false,
        "tray_icon_color": "#ffffff",
        "tray_icon": "",
        "tray_scroll_invert": false,
        "waybar_format": "{icon} {brightness}",
        "waybar_icons": [""],
        "libddcutil_options": "",
        "backlight": true,
        "input_names": { "0x19": "Thunderbolt", "0x1b": "USB-C" },
        "displays": {
            "CRD7GH3": { "name": "Left", "input_names": { "0x11": "Desktop" } }
        }
    }

- `step`: brightness step when scrolling on the tray icon.
- `gui_position`: `center` (default), a window that can be moved by its
  title bar, or the screen edges the popup is docked to (`top`, `bottom`,
  `left`, `right`), e.g. `bottom right`. sway and i3 float the centered
  window; other tiling compositors may tile it unless a rule matching the
  app_id (Wayland) or class (X11) `moncontrol` makes it float, e.g. with
  river `riverctl rule-add -app-id moncontrol float`. Docking it to a
  corner avoids the question.
- `tray_icon`: an icon theme name to use instead of the drawn sun.
- `backlight`: set to `false` to leave laptop panels alone.
- `displays` keys are matched against serial number, model or connector.

## License

GPL-2.0-only, see [LICENSE](LICENSE).
