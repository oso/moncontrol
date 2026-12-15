# SPDX-License-Identifier: GPL-2.0-only
"""Minimal ctypes binding to libddcutil (>= 2.2.1).

libddcutil keeps display handles open, so a VCP read costs ~50-70 ms
instead of several hundred ms for spawning the ddcutil command. All calls
must be made from a single thread (the daemon's DDC worker).
"""

import ctypes as C
import ctypes.util

DDCA_SYSLOG_NOT_SET = -1
DDCA_INIT_OPTIONS_NONE = 0


class DDCError(Exception):
	def __init__(self, func, rc, name):
		super().__init__("%s: %s (%d)" % (func, name, rc))
		self.rc = rc


class _IOPath(C.Structure):
	_fields_ = [("io_mode", C.c_int), ("busno", C.c_int)]


class _VSpec(C.Structure):
	_fields_ = [("major", C.c_uint8), ("minor", C.c_uint8)]


class _DisplayInfo(C.Structure):
	_fields_ = [
		("marker", C.c_char * 4),
		("dispno", C.c_int),
		("path", _IOPath),
		("usb_bus", C.c_int),
		("usb_device", C.c_int),
		("mfg_id", C.c_char * 4),
		("model_name", C.c_char * 14),
		("sn", C.c_char * 14),
		("product_code", C.c_uint16),
		("edid_bytes", C.c_uint8 * 128),
		("vcp_version", _VSpec),
		("dref", C.c_void_p),
	]


class _DisplayInfo2(C.Structure):
	_fields_ = _DisplayInfo._fields_ + [
		("drm_card_connector", C.c_char * 32),
		("drm_card_connector_found_by", C.c_int),
		("drm_connector_id", C.c_int16),
		("unused", C.c_void_p * 8),
	]


class _DisplayInfoList(C.Structure):
	# followed by a flexible array of _DisplayInfo
	_fields_ = [("ct", C.c_int)]


class _NonTableValue(C.Structure):
	_fields_ = [("mh", C.c_uint8), ("ml", C.c_uint8),
		    ("sh", C.c_uint8), ("sl", C.c_uint8)]


class DisplayInfo:
	def __init__(self, bus, mfg, model, serial, connector, dref):
		self.bus = bus
		self.mfg = mfg
		self.model = model
		self.serial = serial
		self.connector = connector
		self.dref = dref


def _s(b):
	return b.decode("utf-8", "replace").strip()


class DDC:
	def __init__(self, libopts=None):
		name = ctypes.util.find_library("ddcutil") or "libddcutil.so.5"
		lib = self.lib = C.CDLL(name)
		vp = C.c_void_p
		lib.ddca_rc_name.restype = C.c_char_p
		lib.ddca_rc_name.argtypes = [C.c_int]
		lib.ddca_init2.argtypes = [C.c_char_p, C.c_int, C.c_int, vp]
		lib.ddca_enable_verify.argtypes = [C.c_bool]
		lib.ddca_enable_verify.restype = C.c_bool
		lib.ddca_redetect_displays.argtypes = []
		lib.ddca_get_display_info_list2.argtypes = [
			C.c_bool, C.POINTER(C.POINTER(_DisplayInfoList))]
		lib.ddca_free_display_info_list.argtypes = [
			C.POINTER(_DisplayInfoList)]
		lib.ddca_get_display_info2.argtypes = [
			vp, C.POINTER(C.POINTER(_DisplayInfo2))]
		lib.ddca_free_display_info2.argtypes = [
			C.POINTER(_DisplayInfo2)]
		lib.ddca_open_display2.argtypes = [vp, C.c_bool,
						   C.POINTER(vp)]
		lib.ddca_close_display.argtypes = [vp]
		lib.ddca_get_non_table_vcp_value.argtypes = [
			vp, C.c_uint8, C.POINTER(_NonTableValue)]
		lib.ddca_set_non_table_vcp_value.argtypes = [
			vp, C.c_uint8, C.c_uint8, C.c_uint8]
		lib.ddca_get_capabilities_string.argtypes = [
			vp, C.POINTER(C.c_void_p)]
		self.libc = C.CDLL(ctypes.util.find_library("c"))
		self.libc.free.argtypes = [vp]

		self._check("ddca_init2", lib.ddca_init2(
			libopts.encode() if libopts else None,
			DDCA_SYSLOG_NOT_SET, DDCA_INIT_OPTIONS_NONE, None))

	def _check(self, func, rc):
		if rc != 0:
			name = self.lib.ddca_rc_name(rc)
			raise DDCError(func, rc,
				       name.decode() if name else "error")

	def disable_verify(self):
		# thread specific: call from the worker thread
		self.lib.ddca_enable_verify(False)

	def redetect(self):
		self._check("ddca_redetect_displays",
			    self.lib.ddca_redetect_displays())

	def displays(self):
		"""DDC capable displays, as DisplayInfo objects."""
		lst = C.POINTER(_DisplayInfoList)()
		self._check("ddca_get_display_info_list2",
			    self.lib.ddca_get_display_info_list2(
				    False, C.byref(lst)))
		res = []
		try:
			# info[] follows ct, aligned on the struct alignment
			off = C.sizeof(C.c_int)
			al = C.alignment(_DisplayInfo)
			off = (off + al - 1) // al * al
			arr = C.cast(C.addressof(lst.contents) + off,
				     C.POINTER(_DisplayInfo))
			for i in range(lst.contents.ct):
				inf = arr[i]
				res.append(DisplayInfo(
					inf.path.busno, _s(inf.mfg_id),
					_s(inf.model_name), _s(inf.sn),
					self._connector(inf.dref), inf.dref))
		finally:
			self.lib.ddca_free_display_info_list(lst)
		return res

	def _connector(self, dref):
		p = C.POINTER(_DisplayInfo2)()
		if self.lib.ddca_get_display_info2(dref, C.byref(p)) != 0:
			return ""
		try:
			c = _s(p.contents.drm_card_connector)
		finally:
			self.lib.ddca_free_display_info2(p)
		# "card1-DP-8" -> "DP-8"
		return c.split("-", 1)[1] if c.startswith("card") else c

	def open(self, dref):
		h = C.c_void_p()
		self._check("ddca_open_display2",
			    self.lib.ddca_open_display2(dref, True, C.byref(h)))
		return h

	def close(self, h):
		self.lib.ddca_close_display(h)

	def get(self, h, code):
		"""Returns (current, max) of a non-table feature."""
		v = _NonTableValue()
		self._check("getvcp 0x%02x" % code,
			    self.lib.ddca_get_non_table_vcp_value(
				    h, code, C.byref(v)))
		return (v.sh << 8 | v.sl, v.mh << 8 | v.ml)

	def set(self, h, code, value):
		self._check("setvcp 0x%02x" % code,
			    self.lib.ddca_set_non_table_vcp_value(
				    h, code, (value >> 8) & 0xff, value & 0xff))

	def capabilities(self, h):
		p = C.c_void_p()
		self._check("capabilities",
			    self.lib.ddca_get_capabilities_string(
				    h, C.byref(p)))
		try:
			return C.string_at(p).decode("ascii", "replace")
		finally:
			self.libc.free(p)


def caps_values(caps, code):
	"""Values listed for a VCP feature in a capabilities string, e.g.
	"...vcp(02 10 12 60(0F 11 1B) ...)" -> [0x0f, 0x11, 0x1b]."""
	i = caps.find("vcp(")
	if i < 0:
		return []
	depth = 0
	prev = ""	# last complete token at depth 1
	tok = ""
	for j in range(i + 3, len(caps)):
		c = caps[j]
		if c in "() " or c.isspace():
			if tok and depth == 1:
				prev = tok
			tok = ""
		else:
			tok += c
			continue
		if c == "(":
			depth += 1
			if depth == 2 and _hex(prev) == code:
				end = caps.find(")", j)
				vals = [_hex(x) for x in caps[j + 1:end].split()]
				return [v for v in vals if v is not None]
		elif c == ")":
			depth -= 1
			prev = ""
			if depth == 0:
				break
	return []


def _hex(s):
	try:
		return int(s, 16)
	except ValueError:
		return None
