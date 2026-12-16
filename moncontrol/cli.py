# SPDX-License-Identifier: GPL-2.0-only
"""Command line client. Talks to the daemon over its Unix socket and only
imports the standard library, so key bindings react immediately."""

import argparse
import json
import socket
import sys
import time

from . import common
from .common import FEATURES, input_label, pct


class DaemonError(Exception):
	pass


def connect():
	s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	try:
		s.connect(common.SOCKET_PATH)
	except OSError:
		s.close()
		raise DaemonError("daemon not running (start it with "
				  "'moncontrol daemon')")
	return s


def request(req):
	s = connect()
	try:
		s.sendall((json.dumps(req) + "\n").encode())
		line = s.makefile().readline()
	finally:
		s.close()
	if not line:
		raise DaemonError("no answer from daemon")
	res = json.loads(line)
	if not res.get("ok"):
		raise DaemonError(res.get("error", "request failed"))
	return res


def wait_detected(res):
	"""At daemon start-up, wait for the first detection to finish."""
	deadline = time.monotonic() + 15
	while res.get("detecting") and time.monotonic() < deadline:
		time.sleep(0.2)
		res = request({"cmd": "state"})
	return res


def fmt_pct(f):
	v = pct(f)
	return "?" if v is None else "%d%%" % v


def describe(d, i):
	f = d["features"]
	if d.get("kind") == "backlight":
		where = "backlight"
		rest = ""
	else:
		where = "bus %d" % d["bus"]
		rest = "  contrast %4s  input %s" % (
			fmt_pct(f.get("contrast")), input_label(d, d["input"]))
	return "%d: %-14s %-6s %-9s brightness %4s%s%s" % (
		i, d["name"], d["connector"] or "?", where,
		fmt_pct(f.get("brightness")), rest,
		"  [%s]" % d["error"] if d["error"] else "")


def selected(res, spec):
	ds = common.select(res["displays"], spec)
	if not ds:
		raise DaemonError("no display matching '%s'" % spec)
	return ds


def cmd_list(args):
	res = wait_detected(request({"cmd": "state"}))
	if not res["displays"]:
		print("No DDC/CI capable monitor nor backlight found")
		return 1
	shown = {d["id"] for d in common.select(res["displays"], args.display)}
	for i, d in enumerate(res["displays"], 1):
		if d["id"] in shown:
			print(describe(d, i))
	return 0


def cmd_feature(args):
	feature = args.command
	if args.value is not None:
		res = request({"cmd": "set", "feature": feature,
			       "value": args.value, "display": args.display})
	else:
		res = wait_detected(request({"cmd": "state"}))
	for d in selected(res, args.display):
		v = pct(d["features"].get(feature))
		if args.quiet or (v is None and d.get("kind") == "backlight"):
			continue
		print("%s: %s" % (d["name"], "?" if v is None else v))
	return 0


def cmd_input(args):
	if args.source is not None:
		request({"cmd": "input", "value": args.source,
			 "display": args.display})
		return 0
	res = wait_detected(request({"cmd": "state"}))
	for d in selected(res, args.display):
		if d.get("kind") == "backlight":
			continue
		print("%s:" % d["name"])
		for c in d["inputs"]:
			print("  %s 0x%02x %s" % ("*" if c == d["input"] else " ",
						  c, input_label(d, c)))
	return 0


def cmd_simple(args):
	request({"cmd": args.command})
	return 0


def waybar_json(res, config):
	ds = res["displays"]
	if not ds and res.get("detecting"):
		return {"text": "", "class": "detecting",
			"tooltip": "detecting monitors…"}
	if not ds:
		return {"text": "", "class": "none",
			"tooltip": "No DDC/CI monitor nor backlight"}
	vals = [pct(d["features"].get("brightness")) for d in ds]
	vals = [v for v in vals if v is not None]
	if not vals:
		btxt = "?"
	elif len(set(vals)) == 1:
		btxt = "%d%%" % vals[0]
	else:
		btxt = "/".join("%d" % v for v in vals) + "%"
	avg = sum(vals) / len(vals) if vals else 0
	icons = config.get("waybar_icons", [""])
	icon = icons[min(len(icons) - 1, int(avg * len(icons) / 101))]
	tip = "\n".join("<b>%s</b> (%s)\n%s" % (
		d["name"], d["connector"], common.summary(d, "  "))
		for d in ds)
	fmt = config.get("waybar_format", "{icon} {brightness}")
	return {"text": fmt.format(icon=icon, brightness=btxt),
		"tooltip": tip, "percentage": int(avg),
		"class": "error" if any(d["error"] for d in ds) else "ok"}


def cmd_waybar(args):
	"""Waybar custom module: one JSON line per state change. Survives
	daemon restarts."""
	config = common.load_config()
	last = None
	while True:
		try:
			s = connect()
			s.sendall(b'{"cmd": "subscribe"}\n')
			for line in s.makefile():
				out = json.dumps(waybar_json(json.loads(line),
							     config),
						 ensure_ascii=False)
				if out != last:
					print(out, flush=True)
					last = out
			s.close()
		except (DaemonError, OSError, ValueError):
			pass
		out = json.dumps({"text": "", "class": "stopped",
				  "tooltip": "moncontrol daemon not running"})
		if out != last:
			print(out, flush=True)
			last = out
		time.sleep(2)


def cmd_daemon(args):
	from . import daemon
	return daemon.main(args)


def main(argv=None):
	p = argparse.ArgumentParser(
		prog="moncontrol",
		description="Control monitor brightness, contrast and input "
			    "source over DDC/CI, and the backlight of "
			    "built-in panels.")
	p.add_argument("-d", "--display", default=None,
		       help="monitor: index, bus, connector (DP-8), serial, "
			    "name, model substring or 'backlight'; "
			    "default all")
	common_args = argparse.ArgumentParser(add_help=False)
	common_args.add_argument("-d", "--display", default=argparse.SUPPRESS,
				 help="monitor selection, see above")
	sub = p.add_subparsers(dest="command", required=True, metavar="CMD")

	def add(name, func, help):
		sp = sub.add_parser(name, parents=[common_args], help=help)
		sp.set_defaults(func=func)
		return sp

	sp = add("daemon", cmd_daemon, "run the daemon (with tray icon)")
	sp.add_argument("--no-tray", action="store_true",
			help="no tray icon nor popup")
	sp.add_argument("-v", "--verbose", action="store_true")

	add("list", cmd_list, "list monitors and their settings")
	for name in FEATURES:
		sp = add(name, cmd_feature,
			 "get or set %s in percent: 50, +5, -10" % name)
		sp.add_argument("value", nargs="?")
		sp.add_argument("-q", "--quiet", action="store_true",
				help="print nothing when setting")
	sp = add("input", cmd_input, "list or select the input source")
	sp.add_argument("source", nargs="?",
			help="name (HDMI-1, DP-1, USB-C) or hex code (0x11)")
	add("gui", cmd_simple, "toggle the popup with sliders")
	add("refresh", cmd_simple, "re-detect and re-read monitors")
	add("quit", cmd_simple, "stop the daemon")
	add("waybar", cmd_waybar, "run as a waybar custom module")

	args = p.parse_args(argv)
	if getattr(args, "value", None) is not None:
		try:
			common.compute(0, 100, args.value)
		except ValueError:
			p.error("invalid value '%s'" % args.value)
	try:
		return args.func(args) or 0
	except DaemonError as e:
		print("moncontrol: %s" % e, file=sys.stderr)
		return 1
	except KeyboardInterrupt:
		return 130
	except BrokenPipeError:
		return 0
