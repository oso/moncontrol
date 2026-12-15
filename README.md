# moncontrol

Control brightness, contrast and input source of external monitors over
DDC/CI, from the command line, from waybar, or from a small popup.

It relies on `ddcutil` and detects monitors automatically: hotplug is
noticed through `/sys/class/drm/*/status` and monitors are re-probed when the
set of connected outputs changes.

## Requirements

- `ddcutil` with access to `/dev/i2c-*` (the `i2c-dev` module loaded and the
  user in the `i2c` group or equivalent)
- Python 3, plus PyGObject/GTK 3 for the popup
- optional: `gtk-layer-shell` so the popup docks to a screen corner

## Install

    make install            # installs to ~/.local/bin/moncontrol

## CLI

    moncontrol list                     # detect monitors
    moncontrol get                      # values of every monitor (cached)
    moncontrol get --fresh              # read them from the monitors
    moncontrol brightness               # print brightness
    moncontrol brightness +5            # all monitors, relative
    moncontrol brightness 40            # all monitors, absolute
    moncontrol -d DP-8 brightness -10   # only one monitor
    moncontrol contrast 70
    moncontrol input                    # list input sources (* = active)
    moncontrol -d U2724 input HDMI-1    # switch input (name or hex: 0x11)
    moncontrol gui                      # toggle the popup
    moncontrol refresh                  # force re-detection

`-d` accepts the index shown by `list`, the I2C bus number, the connector
(`DP-8`), the serial number, or a substring of the model name.

Values are cached in `$XDG_RUNTIME_DIR/moncontrol/state.json`, so a
relative change does not need a slow DDC read first. Writes are coalesced:
holding a key down does not queue dozens of DDC writes, only the latest
value is sent. All DDC traffic is serialised, since monitors behind the
same dock/MST hub fail when accessed concurrently.

## sway

    bindsym $mod+F5 exec moncontrol brightness -5
    bindsym $mod+F6 exec moncontrol brightness +5

## waybar

Add `"custom/moncontrol"` to a modules list, then:

    "custom/moncontrol": {
        "exec": "moncontrol waybar",
        "return-type": "json",
        "format": "{}",
        "on-click": "moncontrol gui",
        "on-scroll-up": "moncontrol brightness +5",
        "on-scroll-down": "moncontrol brightness -5"
    }

The module shows the brightness (`25/35%` when monitors differ), with
brightness, contrast and input of each monitor in the tooltip. It updates
immediately when the CLI or the popup change something, re-reads the
monitors every 60 s (`--interval`) to catch changes made with the OSD
buttons, and checks for hotplug every 2 s (`--poll`). The popup closes
when it loses focus, on Escape, or when clicking the module again.

## Configuration

Optional, `~/.config/moncontrol/config.json`:

    {
        "gui_position": "bottom right",
        "waybar_format": "{icon} {brightness}",
        "waybar_icons": [""],
        "input_names": { "0x19": "Thunderbolt", "0x1b": "USB-C" },
        "displays": {
            "CRD7GH3": { "name": "Left", "input_names": { "0x11": "Desktop" } }
        }
    }

`displays` keys are matched against serial number, model or connector.
