"""ctypes binding to the SAME freestanding C validator/flash engine.

No writable device/file backend is exposed. The test DLL has a separate name,
fingerprint and mandatory build-mode check; it cannot be mistaken for production.
"""
import ctypes as C
from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
LAYOUTS = {"f7005": 0, "sg350h": 1, "g7716": 2, "f7015mv3": 3}
STATES = ("idle", "receiving", "validating", "ready", "queued", "writing", "success", "failed", "cancelled")
MAX_UPLOAD = 0x0FA10000


class ValidationError(ValueError):
    pass


class Span(C.Structure):
    _fields_ = [("offset", C.c_uint32), ("capacity", C.c_uint32),
                ("data_offset", C.c_uint64), ("length", C.c_uint64),
                ("name", C.c_char * 16), ("sha256", C.c_char * 65)]


class Result(C.Structure):
    _fields_ = [("kind", C.c_uint32), ("layout", C.c_uint32), ("count", C.c_uint32),
                ("package_bytes", C.c_uint64), ("package_sha256", C.c_char * 65), ("writes", Span * 3),
                ("root_generated", C.c_uint32), ("reserved0", C.c_uint32),
                ("root_source_offset", C.c_uint64), ("root_source_length", C.c_uint64)]

    def report(self):
        return {"kind": "system" if self.kind == 1 else "uboot", "layout": list(LAYOUTS)[self.layout],
                "bytes": self.package_bytes, "sha256": self.package_sha256.decode(),
                "writes": [{"name": s.name.decode(), "offset": f"0x{s.offset:08x}",
                            "capacity": s.capacity, "length": s.length, "sha256": s.sha256.decode()}
                           for s in self.writes[:self.count]],
                "authenticity_verified": False, "hardware_verified": False,
                "flashable_release": False}


class Task(C.Structure):
    _fields_ = [("state", C.c_uint32), ("layout", C.c_uint32), ("id", C.c_uint64),
                ("expected", C.c_size_t), ("received", C.c_size_t), ("capacity", C.c_size_t),
                ("buffer", C.c_void_p), ("token", C.c_char * 65), ("base", C.c_char * 65),
                ("error", C.c_char * 192), ("result", Result)]


class Request(C.Structure):
    _fields_ = [("method", C.c_char * 8), ("path", C.c_char * 32),
                ("token", C.c_char * 65), ("host", C.c_char * 64),
                ("origin", C.c_char * 96), ("length", C.c_uint64)]


class EnvStatus(C.Structure):
    _fields_ = [("crc_ok", C.c_uint32), ("version_ok", C.c_uint32),
                ("needs_repair", C.c_uint32), ("crc_stored", C.c_uint32),
                ("crc_calc", C.c_uint32), ("ethaddr", C.c_char * 18)]


BAD = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_uint32)
READ = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_uint32, C.c_void_p, C.c_size_t)
ERASE = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_uint32)
WRITE = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_uint32, C.c_void_p)
VERIFY_BOOT = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p, C.c_size_t)
WATCH = C.CFUNCTYPE(None, C.c_void_p)
PROGRESS = C.CFUNCTYPE(None, C.c_void_p, C.c_char_p, C.c_uint32, C.c_uint32)


class Port(C.Structure):
    _fields_ = [("context", C.c_void_p), ("capabilities", C.c_uint32),
                ("is_bad", BAD), ("read", READ), ("erase", ERASE),
                ("write_page", WRITE), ("verify_boot", VERIFY_BOOT),
                ("watchdog", WATCH), ("progress", PROGRESS)]


class SelfPort(C.Structure):
    _fields_ = [("context", C.c_void_p), ("offset", C.c_uint32), ("size", C.c_uint32),
                ("is_bad", BAD), ("read", READ), ("erase", ERASE),
                ("write_page", WRITE), ("poll", WATCH)]


class Core:
    def __init__(self, *, testing=False):
        suffix = ".dll" if sys.platform == "win32" else ".so"
        path = ROOT / ".build" / (("bootweb-test" if testing else "bootweb") + suffix)
        if not path.is_file():
            raise RuntimeError("build the C core first: python bootweb/tools/build.py --host-only --test-core")
        self.lib = C.CDLL(str(path))
        self.lib.bw_layout_base.restype = C.c_char_p
        self.lib.bw_layout_base.argtypes = [C.c_uint32]
        self.bases = {name: (self.lib.bw_layout_base(index) or b"").decode()
                      for name, index in LAYOUTS.items()}
        if bool(self.lib.bw_test_build()) != testing:
            raise RuntimeError("refusing mismatched test/production C library")
        self.lock = threading.RLock()
        signatures = {
            "bw_sha256": ([C.c_void_p, C.c_size_t, C.c_void_p], None),
            "bw_crc32": ([C.c_void_p, C.c_size_t], C.c_uint32),
            "bw_validate": ([C.c_void_p, C.c_size_t, C.c_char_p, C.c_uint32, C.POINTER(Result), C.c_void_p], C.c_int),
            "bw_execute": ([C.c_void_p, C.c_size_t, C.c_char_p, C.c_uint32, C.POINTER(Port), C.c_void_p, C.c_size_t, C.c_void_p, C.c_size_t, C.c_void_p], C.c_int),
            "bw_env_check": ([C.POINTER(Port), C.c_void_p, C.c_size_t, C.POINTER(EnvStatus), C.c_void_p], C.c_int),
            "bw_env_check_at": ([C.POINTER(Port), C.c_uint32, C.c_uint32, C.c_void_p, C.c_size_t, C.POINTER(EnvStatus), C.c_int, C.c_void_p], C.c_int),
            "bw_self_check": ([C.POINTER(SelfPort), C.c_void_p, C.c_size_t, C.c_char_p, C.c_char_p, C.c_void_p], C.c_int),
            "bw_self_apply": ([C.POINTER(SelfPort), C.c_void_p, C.c_size_t, C.c_void_p, C.c_size_t, C.c_void_p], C.c_int),
            "bw_task_init": ([C.POINTER(Task), C.c_void_p, C.c_size_t, C.c_char_p, C.c_uint32, C.c_char_p], C.c_int),
            "bw_task_begin": ([C.POINTER(Task), C.c_size_t, C.c_uint64], C.c_int),
            "bw_task_feed": ([C.POINTER(Task), C.c_void_p, C.c_size_t], C.c_int),
            "bw_task_finish": ([C.POINTER(Task)], C.c_int),
            "bw_task_confirm": ([C.POINTER(Task), C.c_uint64, C.c_char_p, C.c_char_p], C.c_int),
            "bw_task_cancel": ([C.POINTER(Task), C.c_char_p], C.c_int),
            "bw_task_run": ([C.POINTER(Task), C.POINTER(Port), C.c_void_p, C.c_size_t], C.c_int),
            "bw_http_parse": ([C.c_void_p, C.c_size_t, C.POINTER(Request), C.c_void_p], C.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self.lib, name)
            fn.argtypes, fn.restype = args, result

    def base_for(self, layout="f7005"):
        return self.bases[layout]

    def validate(self, data, *, base=None, layout="f7005"):
        if not 1536 <= len(data) <= MAX_UPLOAD:
            raise ValidationError("upload length outside fixed limits")
        result, error = Result(), C.create_string_buffer(192)
        if base is None:
            base = self.base_for(layout)
            if not base:
                raise ValidationError("layout has no configured base fingerprint")
        with self.lock:
            rc = self.lib.bw_validate(data, len(data), base.encode(),
                                      LAYOUTS[layout], C.byref(result), error)
        if rc:
            raise ValidationError(error.value.decode())
        return result

    def parse_http(self, header):
        request, error = Request(), C.create_string_buffer(192)
        if self.lib.bw_http_parse(header, len(header), C.byref(request), error):
            raise ValidationError(error.value.decode())
        return request


def read_package(path):
    with Path(path).open("rb") as source:
        size = source.seek(0, 2)
        if not 1536 <= size <= MAX_UPLOAD:
            raise ValidationError("upload length outside fixed limits")
        source.seek(0)
        data = source.read(MAX_UPLOAD + 1)
    if len(data) != size:
        raise ValidationError("package changed while reading")
    return data
