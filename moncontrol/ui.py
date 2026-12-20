# SPDX-License-Identifier: GPL-2.0-only
"""Tray icon (StatusNotifierItem, as shown by waybar's tray) and slider
popup. Everything here runs in the GLib main loop thread; state changes
from the core are forwarded with GLib.idle_add."""

import logging
import math
import os
import signal
import struct

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Dbusmenu", "0.4")
from gi.repository import Dbusmenu, Gdk, Gio, GLib, Gtk  # noqa: E402

try:
	gi.require_version("GtkLayerShell", "0.1")
	from gi.repository import GtkLayerShell
except (ValueError, ImportError):
	GtkLayerShell = None

import cairo  # noqa: E402

from . import common  # noqa: E402
from .common import input_label, pct, summary  # noqa: E402

log = logging.getLogger("moncontrol")

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
SNI_XML = """
<node>
 <interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="i" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/>
  <property name="IconThemePath" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <method name="ContextMenu"><arg name="x" type="i" direction="in"/>
   <arg name="y" type="i" direction="in"/></method>
  <method name="Activate"><arg name="x" type="i" direction="in"/>
   <arg name="y" type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/>
   <arg name="y" type="i" direction="in"/></method>
  <method name="Scroll"><arg name="delta" type="i" direction="in"/>
   <arg name="orientation" type="s" direction="in"/></method>
  <signal name="NewTitle"/>
  <signal name="NewIcon"/>
  <signal name="NewToolTip"/>
  <signal name="NewStatus"><arg name="status" type="s"/></signal>
 </interface>
</node>
"""


def esc(s):
	return GLib.markup_escape_text(str(s))


# Messages GDK logs right before calling _exit(1) when the connection to
# the display is lost, e.g. when the compositor goes away at logout
DISPLAY_LOST = (
	"Error reading events from display",
	"Error flushing display",
	"dispatching to Wayland display",
	"lost its connection to the display",
)


def log_writer(level, fields, n_fields, data):
	"""Exit cleanly instead of letting GDK exit with an error when the
	display goes away: it is not a failure, the service must not be
	restarted."""
	ret = GLib.log_writer_default(level, fields, data)
	if level & GLib.LogLevelFlags.LEVEL_MESSAGE:
		msg = GLib.log_writer_format_fields(level, fields, False)
		if any(m in msg for m in DISPLAY_LOST):
			log.info("display connection lost, exiting")
			try:
				os.unlink(common.SOCKET_PATH)
			except OSError:
				pass
			os._exit(0)
	return ret


class UI:
	def __init__(self, core, config):
		# app_id (Wayland) and class (X11) of the popup, for window
		# rules
		GLib.set_prgname("moncontrol")
		GLib.log_set_writer_func(log_writer, None)
		if not Gtk.init_check()[0]:
			raise ValueError("cannot open display")
		self.core = core
		self.config = config
		self.step = config.get("step", 5)
		self.state = core.snapshot()
		self.popup = None
		self.menu_key = None
		self.icon_level = None
		self.pixmaps = []
		self.loop = GLib.MainLoop()
		core.add_listener(
			lambda snap: GLib.idle_add(self._on_state, snap))
		self._setup_sni()

	def run(self):
		try:
			gi.require_version("GLibUnix", "2.0")
			from gi.repository import GLibUnix
			add_signal = GLibUnix.signal_add
		except (ValueError, ImportError):
			add_signal = GLib.unix_signal_add
		for sig in (signal.SIGINT, signal.SIGTERM):
			add_signal(GLib.PRIORITY_DEFAULT, sig, self._quit)
		self.loop.run()

	def quit(self):
		GLib.idle_add(self._quit)

	def _quit(self, *a):
		self.loop.quit()
		return False

	def toggle_popup(self):
		GLib.idle_add(self._toggle_popup)

	def _toggle_popup(self):
		if self.popup:
			self.popup.close()
		else:
			self.popup = Popup(self)
		return False

	def _on_state(self, snap):
		self.state = snap
		self._update_icon()
		self._update_menu()
		self._emit("NewToolTip")
		if self.popup:
			self.popup.update(snap)
		return False

	# ---- actions --------------------------------------------------

	def set_feature(self, display, feature, value):
		try:
			self.core.set_feature(display, feature, value)
		except ValueError as e:
			log.warning("%s", e)

	def set_input(self, display, value):
		try:
			self.core.set_input(display, value)
		except ValueError as e:
			log.warning("%s", e)

	# ---- StatusNotifierItem ---------------------------------------

	def _setup_sni(self):
		self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
		self.bus_name = "org.kde.StatusNotifierItem-%d-1" % os.getpid()
		node = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
		self.bus.register_object(SNI_PATH, node.interfaces[0],
					 self._sni_call, self._sni_prop, None)
		Gio.bus_own_name_on_connection(
			self.bus, self.bus_name, Gio.BusNameOwnerFlags.NONE,
			None, None)
		self.menu_server = Dbusmenu.Server.new(MENU_PATH)
		self._update_icon()
		self._update_menu()
		# (re-)register whenever a tray host (waybar) appears
		Gio.bus_watch_name_on_connection(
			self.bus, "org.kde.StatusNotifierWatcher",
			Gio.BusNameWatcherFlags.NONE, self._register, None)

	def _register(self, *a):
		self.bus.call(
			"org.kde.StatusNotifierWatcher",
			"/StatusNotifierWatcher",
			"org.kde.StatusNotifierWatcher",
			"RegisterStatusNotifierItem",
			GLib.Variant("(s)", (self.bus_name,)), None,
			Gio.DBusCallFlags.NONE, -1, None, None)

	def _emit(self, signal_name):
		try:
			self.bus.emit_signal(None, SNI_PATH,
					     "org.kde.StatusNotifierItem",
					     signal_name, None)
		except GLib.Error:
			pass

	def _sni_prop(self, conn, sender, path, iface, prop):
		if prop == "Category":
			return GLib.Variant("s", "Hardware")
		if prop == "Id":
			return GLib.Variant("s", "moncontrol")
		if prop == "Title":
			return GLib.Variant("s", "Monitor control")
		if prop == "Status":
			return GLib.Variant("s", "Active")
		if prop == "WindowId":
			return GLib.Variant("i", 0)
		if prop == "IconName":
			return GLib.Variant("s", self.config.get("tray_icon", ""))
		if prop == "IconThemePath":
			return GLib.Variant("s", "")
		if prop == "IconPixmap":
			return GLib.Variant("a(iiay)", self.pixmaps)
		if prop == "ToolTip":
			title, text = self._tooltip()
			return GLib.Variant("(sa(iiay)ss)", ("", [], title, text))
		if prop == "ItemIsMenu":
			return GLib.Variant("b", False)
		if prop == "Menu":
			return GLib.Variant("o", MENU_PATH)
		return None

	def _sni_call(self, conn, sender, path, iface, method, params, inv):
		if method == "Activate":
			self._toggle_popup()
		elif method == "SecondaryActivate":
			self.core.request_refresh()
		elif method == "Scroll":
			delta, orientation = params.unpack()
			if orientation == "vertical" and delta:
				# waybar sends a negative delta when scrolling up
				up = delta < 0
				if self.config.get("tray_scroll_invert"):
					up = not up
				self.set_feature(None, "brightness", "%+d" % (
					self.step if up else -self.step))
		inv.return_value(None)

	def _tooltip(self):
		ds = self.state["displays"]
		if not ds:
			return ("Monitors", "detecting…" if self.state["detecting"]
				else "No DDC/CI monitor nor backlight")
		# plain text: waybar's tray does not render markup in tooltips
		lines = []
		for d in ds:
			lines.append("%s (%s)\n%s%s" % (
				d["name"], d["connector"], summary(d),
				"\n%s" % d["error"] if d["error"] else ""))
		return ("Monitors", "\n".join(lines))

	# ---- icon -----------------------------------------------------

	def _level(self):
		vals = [pct(d["features"].get("brightness"))
			for d in self.state["displays"]]
		vals = [v for v in vals if v is not None]
		return sum(vals) / len(vals) if vals else None

	def _update_icon(self):
		level = self._level()
		if self.pixmaps and level == self.icon_level:
			return
		self.icon_level = level
		color = self.config.get("tray_icon_color", "#ffffff")
		self.pixmaps = [draw_icon(size, level, color)
				for size in (16, 22, 24, 32, 48, 64)]
		self._emit("NewIcon")

	# ---- menu -----------------------------------------------------

	def _update_menu(self):
		ds = self.state["displays"]
		key = repr([(d["id"], d["name"], d["input"], d["inputs"],
			     {k: pct(v) for k, v in d["features"].items()},
			     d["error"]) for d in ds])
		if key == self.menu_key:
			return
		self.menu_key = key
		root = Dbusmenu.Menuitem.new()

		def item(parent, label, cb=None, enabled=True, radio=None):
			it = Dbusmenu.Menuitem.new()
			it.property_set("label", label)
			if not enabled:
				it.property_set_bool("enabled", False)
			if radio is not None:
				it.property_set("toggle-type", "radio")
				it.property_set_int("toggle-state",
						    1 if radio else 0)
			if cb:
				it.connect("item-activated",
					   lambda *a: cb())
			parent.child_append(it)
			return it

		def sep(parent):
			it = Dbusmenu.Menuitem.new()
			it.property_set("type", "separator")
			parent.child_append(it)

		def levels(parent, display, feature, cur):
			for v in (100, 75, 50, 25, 0):
				item(parent, "%d%%" % v,
				     lambda v=v: self.set_feature(
					     display, feature, str(v)),
				     radio=(cur == v))

		item(root, "Open controls…", self._toggle_popup)
		if len(ds) > 1:
			for feature in ("brightness", "contrast"):
				if not any(feature in d["features"]
					   for d in ds):
					continue
				sub = item(root, "All monitors: %s" % feature)
				levels(sub, None, feature, None)
		for d in ds:
			sep(root)
			f = d["features"]
			item(root, "%s (%s)" % (d["name"], d["connector"]),
			     enabled=False)
			if d["error"]:
				item(root, "unavailable: %s" % d["error"],
				     enabled=False)
			for feature in ("brightness", "contrast"):
				v = pct(f.get(feature))
				if v is None:
					continue
				sub = item(root, "%s: %d%%"
					   % (feature.capitalize(), v))
				levels(sub, d["id"], feature, v)
			if d["inputs"]:
				sub = item(root, "Input: %s"
					   % input_label(d, d["input"]))
				for code in d["inputs"]:
					item(sub, input_label(d, code),
					     lambda d=d, code=code: self.set_input(
						     d["id"], "0x%02x" % code),
					     radio=(code == d["input"]))
		sep(root)
		item(root, "Re-detect monitors",
		     lambda: self.core.request_redetect())
		item(root, "Quit", self.quit)
		self.menu_server.set_root(root)


def draw_icon(size, level, color):
	"""Sun icon whose disc is filled according to the brightness level.
	Returns an SNI pixmap tuple (w, h, ARGB32 big-endian bytes)."""
	rgba = Gdk.RGBA()
	if not rgba.parse(color):
		rgba.parse("#ffffff")
	surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
	cr = cairo.Context(surf)
	cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, 1)
	c = size / 2.0
	lw = max(1.0, size / 14.0)
	cr.set_line_width(lw)
	cr.set_line_cap(cairo.LINE_CAP_ROUND)
	r = size * 0.24
	for i in range(8):
		a = i * math.pi / 4
		cr.move_to(c + math.cos(a) * (r + size * 0.10),
			   c + math.sin(a) * (r + size * 0.10))
		cr.line_to(c + math.cos(a) * (size / 2.0 - lw),
			   c + math.sin(a) * (size / 2.0 - lw))
	cr.stroke()
	cr.arc(c, c, r, 0, 2 * math.pi)
	cr.stroke()
	if level is None:
		level = 0
	# fill the disc from the bottom, like a gauge
	h = 2 * r * max(0.0, min(100.0, level)) / 100.0
	cr.save()
	cr.arc(c, c, r, 0, 2 * math.pi)
	cr.clip()
	cr.rectangle(0, c + r - h, size, h)
	cr.fill()
	cr.restore()
	surf.flush()
	data = bytes(surf.get_data())
	stride = surf.get_stride()
	out = bytearray()
	for y in range(size):
		row = data[y * stride:y * stride + size * 4]
		for x in range(size):
			# native-endian premultiplied -> big-endian straight ARGB
			px = struct.unpack_from("=I", row, x * 4)[0]
			a = px >> 24
			if a:
				r_ = min(255, ((px >> 16) & 0xff) * 255 // a)
				g_ = min(255, ((px >> 8) & 0xff) * 255 // a)
				b_ = min(255, (px & 0xff) * 255 // a)
				px = a << 24 | r_ << 16 | g_ << 8 | b_
			out += struct.pack(">I", px)
	return (size, size, bytes(out))


def average(ds, feature):
	"""Average percentage of a feature over the displays having it."""
	vals = [pct(d["features"].get(feature)) for d in ds]
	vals = [v for v in vals if v is not None]
	return sum(vals) / len(vals) if vals else None


class Popup:
	"""Window with sliders, centered or anchored to screen edges."""

	def __init__(self, ui):
		self.ui = ui
		cfg = ui.config
		self.sliders = {}	# (id, feature) -> (scale, handler)
		self.masters = {}	# feature -> (scale, handler, last)
		self.combos = {}	# id -> (combo, handler)
		self.touched = {}	# (id, feature) -> time of last user change
		self.structure = None
		win = self.win = Gtk.Window(title="moncontrol")
		win.set_resizable(False)
		win.set_border_width(12)
		# "center", or edges among top, bottom, left and right
		edges = [e for e in cfg.get("gui_position", "center").split()
			 if e in ("top", "bottom", "left", "right")]
		if edges and GtkLayerShell and GtkLayerShell.is_supported():
			# docked: a layer surface, which cannot be moved
			GtkLayerShell.init_for_window(win)
			GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
			GtkLayerShell.set_keyboard_mode(
				win, GtkLayerShell.KeyboardMode.ON_DEMAND)
			for edge in edges:
				e = getattr(GtkLayerShell.Edge, edge.upper())
				GtkLayerShell.set_anchor(win, e, True)
				GtkLayerShell.set_margin(win, e, 4)
		else:
			# a regular window, moved by its title bar. Not being
			# resizable, it floats in sway and i3, which center
			# it; other tiling compositors may need a rule.
			bar = Gtk.HeaderBar(title="Monitors")
			bar.set_show_close_button(True)
			bar.set_decoration_layout(":close")
			win.set_titlebar(bar)
			# X11 tiling window managers float dialogs
			win.set_type_hint(Gdk.WindowTypeHint.DIALOG)
			win.set_position(Gtk.WindowPosition.CENTER)
			win.set_keep_above(True)
			win.set_skip_taskbar_hint(True)
		win.connect("key-press-event", self._on_key)
		win.connect("destroy", self._on_destroy)
		self.focused = False
		self.entered = False
		self.close_timer = 0
		win.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK)
		win.connect("enter-notify-event", self._on_enter)
		self.opened = GLib.get_monotonic_time()
		win.connect("focus-in-event", self._on_focus_in)
		win.connect("focus-out-event", self._on_focus_out)
		self.update(ui.state)
		log.debug("popup: open")
		win.show_all()
		win.present()

	def close(self):
		self.win.destroy()

	def _on_destroy(self, *a):
		log.debug("popup: closed")
		self._cancel_close()
		if self.ui.popup is self:
			self.ui.popup = None

	def _on_key(self, w, ev):
		if ev.keyval == Gdk.KEY_Escape:
			self.close()

	def _on_enter(self, *a):
		self.entered = True

	def _on_focus_in(self, *a):
		log.debug("popup: focus in")
		self.focused = True
		self._cancel_close()

	def _on_focus_out(self, *a):
		log.debug("popup: focus out")
		# sway bounces the focus once right after mapping a layer
		# surface: ignore that
		if GLib.get_monotonic_time() - self.opened < 500000:
			return
		# with focus following the mouse, the pointer crosses other
		# windows on its way from the tray icon to the popup, which
		# then loses the focus: only close once it was reached
		if not self.entered:
			return
		if (self.focused and not self.close_timer
		    and not self.ui.config.get("gui_keep_open")):
			# the focus may come back right away, as with the
			# bounce above when mapping takes longer: close only
			# if it did not
			self.close_timer = GLib.timeout_add(
				300, self._close_if_unfocused)

	def _cancel_close(self):
		if self.close_timer:
			GLib.source_remove(self.close_timer)
			self.close_timer = 0

	def _close_if_unfocused(self):
		self.close_timer = 0
		if not self.win.is_active():
			self.close()
		return False

	def update(self, state):
		ds = state["displays"]
		structure = repr([(d["id"], d["name"], d["inputs"],
				   sorted(d["features"]), bool(d["error"]))
				  for d in ds]) + repr(state["detecting"])
		if structure != self.structure:
			self.structure = structure
			self._build(state)
			return
		now = GLib.get_monotonic_time() / 1e6
		for feature, (scale, h, last) in self.masters.items():
			if now - self.touched.get((None, feature), 0) < 1.5:
				continue
			v = average(ds, feature)
			if v is not None and scale.get_value() != v:
				scale.handler_block(h)
				scale.set_value(v)
				scale.handler_unblock(h)
				last["v"] = scale.get_value()
		for d in ds:
			for feature, f in d["features"].items():
				key = (d["id"], feature)
				if key not in self.sliders:
					continue
				# don't fight the user while dragging
				if now - self.touched.get(key, 0) < 1.5:
					continue
				scale, h = self.sliders[key]
				v = pct(f)
				if int(scale.get_value()) != v:
					scale.handler_block(h)
					scale.set_value(v)
					scale.handler_unblock(h)
			if d["id"] in self.combos and d["input"] is not None:
				combo, h = self.combos[d["id"]]
				combo.handler_block(h)
				combo.set_active_id("%02x" % d["input"])
				combo.handler_unblock(h)

	def _scale(self, value):
		s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,
					     0, 100, 1)
		s.set_value(value)
		s.set_size_request(260, -1)
		s.set_value_pos(Gtk.PositionType.RIGHT)
		s.set_digits(0)
		return s

	def _build(self, state):
		child = self.win.get_child()
		if child:
			self.win.remove(child)
		self.sliders.clear()
		self.masters.clear()
		self.combos.clear()
		box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
		self.win.add(box)
		ds = state["displays"]

		def header(markup):
			lbl = Gtk.Label(xalign=0)
			lbl.set_markup(markup)
			box.pack_start(lbl, False, False, 0)

		if not ds:
			header("detecting monitors…" if state["detecting"]
			       else "No DDC/CI monitor nor backlight "
			       "detected")

		# the "Apply" buttons of the master sliders, and empty
		# columns as wide in the monitors' grids, to line up the
		# sliders
		buttons = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
		if len(ds) > 1:
			header("<b>All monitors</b>")
			grid = Gtk.Grid(column_spacing=8, row_spacing=2)
			row = 0
			for feature in ("brightness", "contrast"):
				v = average(ds, feature)
				if v is None:
					continue
				grid.attach(Gtk.Label(label=feature.capitalize(),
						      xalign=0), 0, row, 1, 1)
				master = self._scale(v)
				last = {"v": master.get_value()}
				h = master.connect("value-changed",
						   self._on_master, feature,
						   last)
				self.masters[feature] = (master, h, last)
				grid.attach(master, 1, row, 1, 1)
				btn = Gtk.Button(label="Apply")
				btn.set_valign(Gtk.Align.CENTER)
				btn.set_tooltip_text("Set all monitors to this "
						     "%s" % feature)
				btn.connect("clicked", self._on_equalize,
					    master, feature)
				grid.attach(btn, 2, row, 1, 1)
				buttons.add_widget(btn)
				row += 1
			box.pack_start(grid, False, False, 0)

		for d in ds:
			if box.get_children():
				box.pack_start(Gtk.Separator(), False, False,
					       4)
			header("<b>%s</b>  <small>%s</small>"
			       % (esc(d["name"]), esc(d["connector"])))
			grid = Gtk.Grid(column_spacing=8, row_spacing=2)
			if len(ds) > 1:
				pad = Gtk.Box()
				buttons.add_widget(pad)
				grid.attach(pad, 2, 0, 1, 1)
			row = 0
			for feature in ("brightness", "contrast"):
				v = pct(d["features"].get(feature))
				if v is None:
					continue
				grid.attach(Gtk.Label(label=feature.capitalize(),
						      xalign=0), 0, row, 1, 1)
				s = self._scale(v)
				h = s.connect("value-changed", self._on_scale,
					      d["id"], feature)
				self.sliders[(d["id"], feature)] = (s, h)
				grid.attach(s, 1, row, 1, 1)
				row += 1
			inputs = list(d["inputs"])
			if d["input"] is not None and d["input"] not in inputs:
				inputs.append(d["input"])
			if inputs:
				grid.attach(Gtk.Label(label="Input", xalign=0),
					    0, row, 1, 1)
				combo = Gtk.ComboBoxText()
				for c in inputs:
					combo.append("%02x" % c, input_label(d, c))
				if d["input"] is not None:
					combo.set_active_id("%02x" % d["input"])
				h = combo.connect("changed", self._on_input,
						  d["id"])
				self.combos[d["id"]] = (combo, h)
				grid.attach(combo, 1, row, 1, 1)
				row += 1
			if d["error"]:
				err = Gtk.Label(xalign=0)
				err.set_markup("<small>%s</small>"
					       % esc(d["error"]))
				grid.attach(err, 0, row, 2, 1)
			box.pack_start(grid, False, False, 0)
		box.show_all()

	def _on_master(self, scale, feature, last):
		# shift all monitors, keeping their offsets
		self.touched[(None, feature)] = GLib.get_monotonic_time() / 1e6
		delta = scale.get_value() - last["v"]
		last["v"] = scale.get_value()
		for (did, feat), (s, h) in self.sliders.items():
			if feat == feature:
				s.set_value(s.get_value() + delta)

	def _on_equalize(self, button, master, feature):
		self.ui.set_feature(None, feature,
				    str(int(master.get_value())))

	def _on_scale(self, scale, did, feature):
		self.touched[(did, feature)] = GLib.get_monotonic_time() / 1e6
		self.ui.set_feature(did, feature, str(int(scale.get_value())))

	def _on_input(self, combo, did):
		self.ui.set_input(did, "0x" + combo.get_active_id())
