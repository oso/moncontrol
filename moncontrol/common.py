# SPDX-License-Identifier: GPL-2.0-only
"""Shared helpers: paths, configuration, naming. Standard library only, so
that the CLI client starts fast."""

import json
import os
import sys

VCP_NEW_CONTROL = 0x02
VCP_BRIGHTNESS = 0x10
VCP_CONTRAST = 0x12
VCP_INPUT = 0x60

FEATURES = {"brightness": VCP_BRIGHTNESS, "contrast": VCP_CONTRAST}

# MCCS input source codes, plus common vendor extensions (Dell, LG, ...).
INPUT_NAMES = {
	0x01: "VGA-1", 0x02: "VGA-2",
	0x03: "DVI-1", 0x04: "DVI-2",
	0x05: "Composite-1", 0x06: "Composite-2",
	0x07: "S-Video-1", 0x08: "S-Video-2",
	0x09: "Tuner-1", 0x0a: "Tuner-2", 0x0b: "Tuner-3",
	0x0c: "Component-1", 0x0d: "Component-2", 0x0e: "Component-3",
	0x0f: "DP-1", 0x10: "DP-2",
	0x11: "HDMI-1", 0x12: "HDMI-2",
	0x13: "HDMI-3", 0x14: "HDMI-4",
	0x19: "Thunderbolt",
	0x1b: "USB-C",
}


def _xdg(var, default):
	return os.environ.get(var) or os.path.expanduser(default)


RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR")
			   or "/tmp/moncontrol-%d" % os.getuid(), "moncontrol")
SOCKET_PATH = os.path.join(RUNTIME_DIR, "socket")
CACHE_DIR = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "moncontrol")
CONFIG_FILE = os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"),
			   "moncontrol", "config.json")


def load_config():
	"""Optional ~/.config/moncontrol/config.json, see README."""
	try:
		with open(CONFIG_FILE) as f:
			return json.load(f)
	except FileNotFoundError:
		return {}
	except (OSError, ValueError) as e:
		print("moncontrol: bad config %s: %s" % (CONFIG_FILE, e),
		      file=sys.stderr)
		return {}


def parse_int(s):
	"""Parse "0x1b", "x1b" (hex) or "27" (decimal)."""
	s = str(s).strip().lower()
	if s.startswith("0x"):
		return int(s[2:], 16)
	if s.startswith("x"):
		return int(s[1:], 16)
	return int(s)


def compute(cur, mx, spec):
	"""New raw value from a percent spec: "50", "+5", "-10" ("%" ok)."""
	spec = str(spec).strip().rstrip("%")
	mx = mx or 100
	if spec[:1] in ("+", "-"):
		val = cur + float(spec) * mx / 100.0
	else:
		val = float(spec) * mx / 100.0
	return max(0, min(mx, int(round(val))))


def pct(f):
	"""Percentage of a feature dict {"value", "max", "target"}."""
	if not f:
		return None
	return int(round(100.0 * f["target"] / (f["max"] or 100)))


def select(displays, spec):
	"""Displays (dicts) matching spec: None/"all", 1-based index, bus,
	connector, serial, configured name, or model substring. "backlight"
	selects the built-in panels."""
	if spec is None or str(spec).lower() == "all":
		return list(displays)
	s = str(spec).lower()
	res = []
	for i, d in enumerate(displays, 1):
		if s == d.get("kind") or \
		   s in (str(i), str(d.get("bus") or ""), d["id"].lower(),
			 (d.get("connector") or "").lower(),
			 (d.get("serial") or "").lower(),
			 d["name"].lower()) \
		   or s in (d.get("model") or "").lower():
			res.append(d)
	return res


def summary(d, sep=", "):
	"""Settings of a display dict: "brightness 40%, contrast 70%, input
	HDMI-1", leaving out what the display does not have."""
	def fmt(feature):
		v = pct(d["features"].get(feature))
		return "%s %s" % (feature, "?" if v is None else "%d%%" % v)
	if d.get("kind") == "backlight":
		return fmt("brightness")
	return sep.join((fmt("brightness"), fmt("contrast"),
			 "input %s" % input_label(d, d["input"])))


def input_label(d, code):
	"""Name of input code for a display dict as sent by the daemon."""
	if code is None:
		return "?"
	return d.get("input_names", {}).get("%02x" % code, "0x%02x" % code)
