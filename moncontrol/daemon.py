# SPDX-License-Identifier: GPL-2.0-only
"""moncontrol daemon: owns the DDC/CI connections and the built-in panel
backlights, caches monitor state, watches hotplug and changes made with
the monitors' own buttons, and serves clients over a Unix socket (one
JSON request/response per line).

Threads:
  worker   - the only thread touching libddcutil (DDC is slow and monitors
	     behind the same MST hub fail when accessed concurrently) and
	     the backlights
  uevent   - kernel DRM hotplug and backlight change notifications
	     (netlink)
  server   - Unix socket clients (CLI, waybar module)
  main     - GLib main loop running the tray icon and popup, if enabled
"""

import json
import logging
import os
import queue
import signal
import socket
import socketserver
import threading
import time

from . import common
from .common import (FEATURES, INPUT_NAMES, VCP_INPUT, VCP_NEW_CONTROL,
		     compute, parse_int, select)
from .backlight import BacklightError, backlights
from .ddc import DDC, DDCError, caps_values

log = logging.getLogger("moncontrol")

POLL_INTERVAL = 2		# check the "new control value" flag
FALLBACK_INTERVAL = 10		# full re-read if that flag is unsupported
FULL_INTERVAL = 60		# full re-read anyway, belt and braces
RETRY_INTERVAL = 10		# retry an unreachable monitor
HOTPLUG_DELAY = 2		# let the monitor bring DDC up after hotplug
INPUT_TRIES = 3			# input switch attempts before giving up
INPUT_SETTLE = 0.2		# delay before reading the input back

ERRORS = (DDCError, BacklightError)


class Display:
	def __init__(self, info, kind="ddc"):
		self.kind = kind	# "ddc" or "backlight"
		self.bus = info.bus
		self.mfg = info.mfg
		self.model = info.model
		self.serial = info.serial
		self.connector = info.connector
		if kind == "backlight":
			self.id = info.serial or info.connector or info.name
			self.dref = None
		else:
			self.id = info.serial or info.connector or \
				"bus%d" % info.bus
			self.dref = info.dref
		self.handle = None
		self.features = {}	# name -> {"value", "max", "target"}
		self.input = None
		self.inputs = []
		self.error = None
		self.change_flag = None	# VCP 0x02 supported? None: unknown
		self.last_full = 0
		self.last_try = 0

	def to_dict(self, config):
		dcfg = {}
		for key in (self.serial, self.model, self.connector):
			if key and key in config.get("displays", {}):
				dcfg = config["displays"][key]
				break
		names = {}
		for code in set(self.inputs) | (
				{self.input} if self.input is not None else set()):
			names["%02x" % code] = INPUT_NAMES.get(code,
							       "0x%02x" % code)
		for table in (config.get("input_names", {}),
			      dcfg.get("input_names", {})):
			for k, v in table.items():
				try:
					names["%02x" % parse_int(k)] = v
				except ValueError:
					pass
		return {
			"id": self.id, "kind": self.kind, "bus": self.bus,
			"connector": self.connector, "mfg": self.mfg,
			"model": self.model, "serial": self.serial,
			"name": dcfg.get("name") or self.model or self.id,
			"features": {k: dict(v)
				     for k, v in self.features.items()},
			"input": self.input, "inputs": list(self.inputs),
			"input_names": names, "error": self.error,
		}


class Core:
	def __init__(self, config):
		self.config = config
		self.lock = threading.RLock()
		self.displays = []
		self.listeners = []
		self.jobs = queue.Queue()
		self.redetect_at = None
		self.detecting = True
		self.stopping = False
		self.stopped = threading.Event()
		self.caps_file = os.path.join(common.CACHE_DIR,
					      "capabilities.json")

	# ---- public API, thread-safe ----------------------------------

	def snapshot(self):
		with self.lock:
			return {"detecting": self.detecting,
				"displays": [d.to_dict(self.config)
					     for d in self.displays]}

	def add_listener(self, fn):
		with self.lock:
			self.listeners.append(fn)

	def remove_listener(self, fn):
		with self.lock:
			if fn in self.listeners:
				self.listeners.remove(fn)

	def changed(self):
		snap = self.snapshot()
		with self.lock:
			listeners = list(self.listeners)
		for fn in listeners:
			try:
				fn(snap)
			except Exception:
				log.exception("listener failed")

	def _select(self, spec):
		with self.lock:
			snap = [d.to_dict(self.config) for d in self.displays]
			ids = {d["id"] for d in select(snap, spec)}
			return [d for d in self.displays if d.id in ids]

	def set_feature(self, spec, feature, value):
		"""Update the target value; the worker applies it. Requests
		are coalesced, so a held key never queues up DDC writes."""
		if feature not in FEATURES:
			raise ValueError("unknown feature %s" % feature)
		compute(0, 100, value)	# validate early
		res = []
		with self.lock:
			ds = self._select(spec)
			if not ds:
				raise ValueError("no display matching '%s'" % spec)
			for d in ds:
				f = d.features.get(feature)
				if f is None:
					continue
				f["target"] = compute(f["target"], f["max"], value)
				res.append(d)
		if not res:
			raise ValueError("%s unknown on the selected displays"
					 % feature)
		self.jobs.put(("apply",))
		self.changed()

	def set_input(self, spec, source):
		with self.lock:
			ds = self._select(spec)
			if not ds:
				raise ValueError("no display matching '%s'" % spec)
			ds = [d for d in ds if d.kind == "ddc"]
			if not ds:
				raise ValueError("no input selection on the "
						 "selected displays")
			todo = []
			for d in ds:
				code = self._resolve_input(d, source)
				if code is None:
					dd = d.to_dict(self.config)
					raise ValueError(
						"%s: unknown input '%s' (have: %s)" % (
							dd["name"], source, ", ".join(
								common.input_label(dd, c)
								for c in d.inputs)))
				todo.append((d.id, code))
		for t in todo:
			self.jobs.put(("input",) + t)

	def _resolve_input(self, d, source):
		s = source.strip().lower()
		names = d.to_dict(self.config)["input_names"]
		for k, v in names.items():
			if v.lower() == s:
				return int(k, 16)
		s = s[2:] if s.startswith("0x") else s.lstrip("x")
		try:
			code = int(s, 16)
		except ValueError:
			return None
		return code if 0 < code < 0x100 else None

	def request_redetect(self, delay=0):
		with self.lock:
			at = time.monotonic() + delay
			if self.redetect_at is None or at > self.redetect_at:
				self.redetect_at = at
		self.jobs.put(("wake",))

	def request_refresh(self):
		self.jobs.put(("refresh",))

	def request_backlight_refresh(self):
		self.jobs.put(("backlight",))

	def stop(self):
		self.stopping = True
		self.stopped.set()
		self.jobs.put(("wake",))

	# ---- worker ---------------------------------------------------

	def run_worker(self):
		try:
			self.ddc = DDC(self.config.get("libddcutil_options"))
			self.ddc.disable_verify()
		except (OSError, DDCError) as e:
			log.error("cannot initialise libddcutil, no DDC/CI: %s",
				  e)
			self.ddc = None
		self._detect(redetect=False)
		self.connectors = connected_connectors()
		next_poll = time.monotonic() + POLL_INTERVAL
		while not self.stopping:
			now = time.monotonic()
			with self.lock:
				deadline = min(next_poll, self.redetect_at or
					       next_poll)
			kinds = set()
			inputs = []
			try:
				job = self.jobs.get(timeout=max(0, deadline - now))
				while True:
					if job[0] == "input":
						inputs.append(job[1:])
					else:
						kinds.add(job[0])
					job = self.jobs.get_nowait()
			except queue.Empty:
				pass
			if self.stopping:
				break
			try:
				self._iteration(kinds, inputs)
				if time.monotonic() >= next_poll:
					self._poll()
					next_poll = time.monotonic() + POLL_INTERVAL
			except Exception:
				log.exception("worker error")
				time.sleep(1)
		for d in self.displays:
			if d.handle and d.kind == "ddc":
				self.ddc.close(d.handle)

	def _iteration(self, kinds, inputs):
		with self.lock:
			due = self.redetect_at is not None \
				and time.monotonic() >= self.redetect_at
			if due:
				self.redetect_at = None
		if due:
			self._detect(redetect=True)
		for did, code in inputs:
			d = self._by_id(did)
			if d and d.handle:
				self._set_input(d, code)
		if "apply" in kinds:
			self._apply()
		if "refresh" in kinds:
			for d in list(self.displays):
				self._read_all(d)
			self.changed()
		elif "backlight" in kinds:
			changed = False
			for d in list(self.displays):
				if d.kind == "backlight":
					changed |= self._read_all(d)
			if changed:
				self.changed()

	def _set_input(self, d, code):
		"""Switch the input of d to code, reading it back since a
		monitor may silently drop the write."""
		cur = None
		for i in range(INPUT_TRIES):
			if i and cur is not None:
				log.info("%s: input is 0x%02x, not 0x%02x, retrying",
					 d.id, cur, code)
			try:
				self.ddc.set(d.handle, VCP_INPUT, code)
				time.sleep(INPUT_SETTLE)
				cur = self._read(d, VCP_INPUT)[0] & 0xff
			except DDCError as e:
				log.warning("%s: %s", d.id, e)
				time.sleep(INPUT_SETTLE)
				continue
			if cur == code:
				break
		else:
			log.warning("%s: failed to switch input to 0x%02x%s", d.id,
				    code, "" if cur is None else
				    " (still 0x%02x)" % cur)
		if cur is not None:
			with self.lock:
				d.input = cur
			self.changed()

	def _by_id(self, did):
		with self.lock:
			return next((d for d in self.displays if d.id == did),
				    None)

	def _apply(self):
		"""Write pending targets until none is left (new requests
		may arrive while writing)."""
		for _ in range(50):
			todo = []
			with self.lock:
				for d in self.displays:
					for name, f in d.features.items():
						if f["target"] != f["value"] \
						   and d.handle:
							todo.append((d, name,
								     f["target"]))
			if not todo:
				return
			for d, name, target in todo:
				try:
					self._write(d, name, target)
				except ERRORS as e:
					log.warning("%s: %s", d.id, e)
					try:
						self._write(d, name, target)
					except ERRORS:
						# give up, show the real value
						with self.lock:
							f = d.features[name]
							f["target"] = f["value"]
						continue
				with self.lock:
					d.features[name]["value"] = target
			self.changed()

	def _write(self, d, feature, value):
		if d.kind == "backlight":
			d.handle.set(value)
		else:
			self.ddc.set(d.handle, FEATURES[feature], value)

	def _detect(self, redetect):
		log.info("detecting monitors")
		with self.lock:
			self.detecting = True
		self.changed()
		old = {d.id: d for d in self.displays}
		for d in self.displays:
			if d.handle and d.kind == "ddc":
				self.ddc.close(d.handle)
			d.handle = None
		new = []
		infos = []
		if self.ddc:
			try:
				if redetect:
					self.ddc.redetect()
				infos = self.ddc.displays()
			except DDCError as e:
				log.warning("detection failed: %s", e)
		for info in infos:
			d = Display(info)
			prev = old.get(d.id)
			if prev:
				d.features, d.input = prev.features, prev.input
				d.inputs = prev.inputs
				d.change_flag = prev.change_flag
			try:
				d.handle = self.ddc.open(info.dref)
			except DDCError as e:
				d.error = str(e)
			new.append(d)
		if self.config.get("backlight", True):
			for bl in backlights():
				d = Display(bl, kind="backlight")
				prev = old.get(d.id)
				if prev:
					d.features = prev.features
				d.handle = bl
				new.append(d)
		# built-in panels first
		new.sort(key=lambda d: (d.kind != "backlight",
					d.connector or "", d.bus or 0))
		with self.lock:
			self.displays = new
		for d in new:
			if d.handle:
				self._read_all(d)
				if not d.inputs and d.kind == "ddc":
					d.inputs = self._input_sources(d)
		log.info("monitors: %s", ", ".join(
			"%s (%s, %s)" % (d.model, d.connector,
					 "backlight %s" % d.handle.name
					 if d.kind == "backlight"
					 else "bus %d" % d.bus)
			for d in new) or "none")
		with self.lock:
			self.detecting = False
		self.changed()

	def _input_sources(self, d):
		key = "%s:%s:%s" % (d.mfg, d.model, d.serial)
		cache = read_json(self.caps_file, {})
		if key in cache:
			return cache[key]
		try:
			caps = self.ddc.capabilities(d.handle)
		except DDCError as e:
			log.warning("%s: capabilities: %s", d.id, e)
			return []
		codes = sorted(caps_values(caps, VCP_INPUT))
		cache[key] = codes
		write_json(self.caps_file, cache)
		return codes

	def _read(self, d, code):
		try:
			return self.ddc.get(d.handle, code)
		except DDCError:
			time.sleep(0.05)
			return self.ddc.get(d.handle, code)

	def _read_all(self, d):
		"""Read brightness, contrast and input. Returns True if any
		value changed."""
		d.last_full = d.last_try = time.monotonic()
		vals = {}
		inp = None
		try:
			if d.kind == "backlight":
				vals["brightness"] = d.handle.get()
			else:
				for name, code in FEATURES.items():
					vals[name] = self._read(d, code)
				inp = self._read(d, VCP_INPUT)[0] & 0xff
		except ERRORS as e:
			with self.lock:
				changed = d.error != str(e)
				d.error = str(e)
			if changed:
				log.warning("%s: %s", d.id, e)
			return changed
		changed = False
		with self.lock:
			for name, (cur, mx) in vals.items():
				f = d.features.get(name)
				if f is None:
					d.features[name] = {"value": cur, "max": mx,
							    "target": cur}
					changed = True
					continue
				pending = f["target"] != f["value"]
				if f["value"] != cur or f["max"] != mx:
					changed = True
				f["value"], f["max"] = cur, mx
				if not pending:
					f["target"] = cur
			if d.input != inp or d.error:
				changed = True
			d.input = inp
			d.error = None
		if d.change_flag is None and d.kind == "ddc":
			d.change_flag = self._reset_change_flag(d)
			log.info("%s: changes made on the monitor are %s", d.id,
				 "notified (VCP 0x02)" if d.change_flag else
				 "polled every %ds" % FALLBACK_INTERVAL)
		return changed

	def _reset_change_flag(self, d):
		"""Reset VCP 0x02 ("new control value", set by the monitor when
		its own buttons are used). Returns whether it is supported."""
		try:
			if self._read(d, VCP_NEW_CONTROL)[0] & 0xff not in (1, 2):
				return False
			self.ddc.set(d.handle, VCP_NEW_CONTROL, 1)
			return True
		except DDCError:
			return False

	def _poll(self):
		conns = connected_connectors()
		if conns != self.connectors:
			self.connectors = conns
			self.request_redetect(HOTPLUG_DELAY)
			return
		now = time.monotonic()
		changed = False
		for d in list(self.displays):
			if not d.handle:
				continue
			if d.kind == "backlight":
				# a cheap sysfs read, but uevents usually tell
				# first
				changed |= self._read_all(d)
				continue
			if d.error:
				if now - d.last_try >= RETRY_INTERVAL:
					changed |= self._read_all(d)
				continue
			if now - d.last_full >= FULL_INTERVAL:
				changed |= self._read_all(d)
			elif d.change_flag:
				try:
					flag = self._read(d, VCP_NEW_CONTROL)[0]
				except DDCError:
					continue
				if flag & 0xff == 2:
					log.debug("%s: changed on the monitor",
						  d.id)
					changed |= self._read_all(d)
					self._reset_change_flag(d)
			elif now - d.last_full >= FALLBACK_INTERVAL:
				changed |= self._read_all(d)
		if changed:
			self.changed()


# ---- helpers ---------------------------------------------------------

def read_json(path, default):
	try:
		with open(path) as f:
			return json.load(f)
	except (OSError, ValueError):
		return default


def write_json(path, data):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	tmp = "%s.%d.tmp" % (path, os.getpid())
	with open(tmp, "w") as f:
		json.dump(data, f)
	os.replace(tmp, path)


def connected_connectors():
	res = []
	try:
		names = sorted(os.listdir("/sys/class/drm"))
	except OSError:
		return res
	for name in names:
		try:
			with open("/sys/class/drm/%s/status" % name) as f:
				if f.read().strip() == "connected":
					res.append(name)
		except OSError:
			pass
	return res


def uevent_thread(core):
	"""Kernel uevents: re-detect when a DRM device reports a hotplug,
	re-read the backlights when one of them changes."""
	try:
		s = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM,
				  15)	# NETLINK_KOBJECT_UEVENT
		s.bind((0, 1))
	except OSError as e:
		log.warning("no uevent socket (%s), relying on polling", e)
		return
	while not core.stopping:
		try:
			msg = s.recv(65536)
		except OSError:
			continue
		fields = msg.split(b"\0")
		if b"SUBSYSTEM=drm" in fields and b"HOTPLUG=1" in fields:
			log.debug("drm hotplug uevent")
			core.request_redetect(HOTPLUG_DELAY)
		elif b"SUBSYSTEM=backlight" in fields:
			log.debug("backlight uevent")
			core.request_backlight_refresh()


# ---- socket server ---------------------------------------------------

class Handler(socketserver.StreamRequestHandler):
	def handle(self):
		core = self.server.core
		for line in self.rfile:
			try:
				req = json.loads(line)
				if req.get("cmd") == "subscribe":
					self.subscribe(core)
					return
				res = self.server.dispatch(req)
			except (ValueError, KeyError, TypeError) as e:
				res = {"ok": False, "error": str(e)}
			try:
				self.wfile.write((json.dumps(res) + "\n").encode())
			except OSError:
				return

	def subscribe(self, core):
		q = queue.Queue()

		def on_change(snap):
			q.put(snap)
		core.add_listener(on_change)
		try:
			snap = core.snapshot()
			while True:
				# only send the latest state
				try:
					while True:
						snap = q.get_nowait()
				except queue.Empty:
					pass
				self.wfile.write((json.dumps(
					dict(snap, ok=True)) + "\n").encode())
				self.wfile.flush()
				snap = q.get()
		except OSError:
			pass
		finally:
			core.remove_listener(on_change)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
	daemon_threads = True

	def __init__(self, core, ui):
		self.core = core
		self.ui = ui
		super().__init__(common.SOCKET_PATH, Handler)

	def dispatch(self, req):
		core = self.core
		cmd = req["cmd"]
		if cmd == "state":
			pass
		elif cmd == "set":
			core.set_feature(req.get("display"), req["feature"],
					 req["value"])
		elif cmd == "input":
			core.set_input(req.get("display"), req["value"])
		elif cmd == "refresh":
			core.request_redetect()
		elif cmd == "gui":
			if not self.ui:
				raise ValueError("daemon runs without GUI")
			self.ui.toggle_popup()
		elif cmd == "quit":
			threading.Thread(target=self.ui.quit if self.ui
					 else core.stop).start()
		else:
			raise ValueError("unknown command %s" % cmd)
		return dict(core.snapshot(), ok=True)


def daemon_running():
	s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	try:
		s.connect(common.SOCKET_PATH)
		return True
	except OSError:
		return False
	finally:
		s.close()


def main(args):
	logging.basicConfig(
		level=logging.DEBUG if args.verbose else logging.INFO,
		format="moncontrol: %(message)s")
	os.makedirs(common.RUNTIME_DIR, exist_ok=True)
	if daemon_running():
		log.error("already running")
		return 1
	try:
		os.unlink(common.SOCKET_PATH)
	except FileNotFoundError:
		pass

	config = common.load_config()
	core = Core(config)
	ui = None
	if not args.no_tray:
		try:
			from .ui import UI
			ui = UI(core, config)
		except (ImportError, ValueError) as e:
			log.warning("no tray/GUI (%s), running headless", e)

	server = Server(core, ui)
	threading.Thread(target=server.serve_forever, daemon=True,
			 name="server").start()
	threading.Thread(target=uevent_thread, args=(core,), daemon=True,
			 name="uevent").start()
	worker = threading.Thread(target=core.run_worker, name="worker")
	worker.start()

	try:
		if ui:
			ui.run()	# returns on quit
		else:
			for sig in (signal.SIGINT, signal.SIGTERM):
				signal.signal(sig, lambda *a: core.stop())
			while not core.stopped.wait(1):
				pass
	finally:
		core.stop()
		server.shutdown()
		server.server_close()
		try:
			os.unlink(common.SOCKET_PATH)
		except OSError:
			pass
		worker.join(5)
	return 0
