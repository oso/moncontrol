# SPDX-License-Identifier: GPL-2.0-only
"""Built-in panels (laptops) whose backlight is exposed in
/sys/class/backlight.

The brightness file is usually only writable by root, so values are
written through systemd-logind (org.freedesktop.login1.Session.
SetBrightness), which lets the user of the active session change it.
When the file is writable (udev rule), it is written directly.
"""

import os
import subprocess

SYSFS = "/sys/class/backlight"
DRM = "/sys/class/drm"

LOGIND = "org.freedesktop.login1"
SESSION_PATH = "/org/freedesktop/login1/session/auto"
SESSION_IFACE = "org.freedesktop.login1.Session"


class BacklightError(Exception):
	pass


def _read(path):
	with open(path) as f:
		return f.read().strip()


def _edid_info(path):
	"""(mfg, model, serial) from an EDID, empty strings if unknown."""
	try:
		with open(path, "rb") as f:
			edid = f.read(128)
	except OSError:
		return "", "", ""
	if len(edid) < 128 or edid[:8] != b"\0\xff\xff\xff\xff\xff\xff\0":
		return "", "", ""
	v = edid[8] << 8 | edid[9]
	mfg = "".join(chr(ord("A") - 1 + (v >> s & 0x1f)) for s in (10, 5, 0))
	model = serial = text = ""
	for off in (54, 72, 90, 108):
		d = edid[off:off + 18]
		if d[:3] != b"\0\0\0":
			continue	# detailed timing
		# some panels pad with NULs or separate fields with
		# non-ASCII bytes, e.g. "VRX73\x80LQ170N1"
		s = d[5:18].split(b"\n")[0]
		s = " ".join(bytes(c if 0x20 < c < 0x7f else 0x20
				   for c in s).decode("ascii").split())
		if d[3] == 0xfc:
			model = s
		elif d[3] == 0xff:
			serial = s
		elif d[3] == 0xfe and s:
			text = s	# laptop panels: often the part number
	return mfg, model or text, serial


def _connector(name):
	"""DRM connector of a backlight device, e.g. "card1-eDP-1"."""
	try:
		dev = os.path.basename(os.path.realpath(
			os.path.join(SYSFS, name, "device")))
	except OSError:
		return None
	if dev.startswith("card") and os.path.exists(
			os.path.join(DRM, dev, "status")):
		return dev
	return None


def _internal_connector():
	"""First connected built-in panel connector, for backlights not
	linked to one (ACPI firmware or platform interfaces)."""
	try:
		names = sorted(os.listdir(DRM))
	except OSError:
		return None
	for name in names:
		kind = name.split("-", 2)[1] if name.count("-") >= 2 else ""
		if kind not in ("eDP", "LVDS", "DSI"):
			continue
		try:
			if _read(os.path.join(DRM, name, "status")) == "connected":
				return name
		except OSError:
			pass
	return None


class Backlight:
	def __init__(self, name, card_connector):
		self.name = name
		self.path = os.path.join(SYSFS, name)
		self.bus = None
		self.mfg = self.model = self.serial = ""
		self.connector = ""
		if card_connector:
			self.mfg, self.model, self.serial = _edid_info(
				os.path.join(DRM, card_connector, "edid"))
			# "card1-eDP-1" -> "eDP-1"
			self.connector = card_connector.split("-", 1)[1]
		self.model = self.model or "Built-in display"
		self._dbus = None

	def get(self):
		"""Returns (current, max)."""
		try:
			return (int(_read(os.path.join(self.path, "brightness"))),
				int(_read(os.path.join(self.path,
						       "max_brightness"))))
		except (OSError, ValueError) as e:
			raise BacklightError("%s: %s" % (self.name, e))

	def set(self, value):
		path = os.path.join(self.path, "brightness")
		if os.access(path, os.W_OK):
			try:
				with open(path, "w") as f:
					f.write("%d" % value)
				return
			except OSError as e:
				raise BacklightError("%s: %s" % (self.name, e))
		self._logind_set(value)

	def _logind_set(self, value):
		try:
			from gi.repository import Gio, GLib
		except ImportError:
			Gio = None
		if Gio is None:
			r = subprocess.run(
				["busctl", "call", LOGIND, SESSION_PATH,
				 SESSION_IFACE, "SetBrightness", "ssu",
				 "backlight", self.name, str(value)],
				capture_output=True, text=True)
			if r.returncode:
				raise BacklightError("%s: SetBrightness: %s" % (
					self.name, r.stderr.strip()))
			return
		try:
			if self._dbus is None:
				self._dbus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
			self._dbus.call_sync(
				LOGIND, SESSION_PATH, SESSION_IFACE,
				"SetBrightness",
				GLib.Variant("(ssu)", ("backlight", self.name,
						       value)),
				None, Gio.DBusCallFlags.NONE, 2000, None)
		except GLib.Error as e:
			raise BacklightError("%s: SetBrightness: %s" % (
				self.name, e.message))


def backlights():
	"""Backlights of the built-in panels, as Backlight objects.

	Native (GPU driver) backlights are linked to their DRM connector and
	preferred. ACPI firmware or platform ones are only used when there
	is no native one. Other raw backlights (such as those of the ddcci
	driver, for external monitors) are ignored: DDC/CI handles them."""
	try:
		names = sorted(os.listdir(SYSFS))
	except OSError:
		return []
	native = []
	other = []
	for name in names:
		conn = _connector(name)
		if conn:
			native.append(Backlight(name, conn))
			continue
		try:
			kind = _read(os.path.join(SYSFS, name, "type"))
		except OSError:
			continue
		if kind in ("firmware", "platform"):
			other.append((kind != "firmware", name))
	if native:
		return native
	if not other:
		return []
	# a single panel: prefer firmware over platform interfaces
	return [Backlight(min(other)[1], _internal_connector())]
