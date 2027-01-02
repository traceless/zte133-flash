"""Sparse, ECC-interface-shaped NAND model. It has NO device/file write backend."""
import ctypes as C
import threading
from .core import BAD, READ, ERASE, WRITE, VERIFY_BOOT, WATCH, PROGRESS, Port

ERASE_SIZE, PAGE_SIZE, FLASH_SIZE = 0x20000, 0x800, 0x10000000


class SparseNand:
    def __init__(self, boot, *, capabilities=0x1ff, progress=None, layout="f7005"):
        if len(boot) != 0x200000:
            raise ValueError("simulated boot seed must be exactly 2 MiB")
        self.layout = layout
        self.blocks = {off: bytearray(boot[off:off + ERASE_SIZE])
                       for off in range(0, len(boot), ERASE_SIZE)}
        self.bad, self.fail_erase, self.fail_write, self.fail_read = set(), set(), set(), set()
        # Model BBT updates after the one-shot preflight. These fixtures let
        # the tests distinguish a cached bad[] snapshot from live queries.
        self.new_bad_after_preflight = set()
        self.new_bad_after_erase = set()
        self.bad_queries = {}
        self.corrupt_readback = None
        # Opt-in window for bootweb self-update tests (e.g. (0x4c0000, 0x40000)).
        self.self_slot = None
        self.mutate_protected = False
        self.events, self.errors = [], []
        self.lock = threading.RLock()
        self.progress = progress or (lambda phase, done, total: None)
        # Keep callback objects alive for the complete C call.
        self.callbacks = (BAD(self._bad), READ(self._read), ERASE(self._erase),
                          WRITE(self._write), VERIFY_BOOT(lambda ctx, data, size: 0),
                          WATCH(lambda ctx: None), PROGRESS(self._progress))
        self.port = Port(None, capabilities, *self.callbacks)

    def read(self, offset, size):
        if offset < 0 or size < 0 or offset + size > FLASH_SIZE:
            raise ValueError("simulated read overflow")
        out = bytearray()
        with self.lock:
            while size:
                block = offset // ERASE_SIZE * ERASE_SIZE
                at = offset - block
                take = min(size, ERASE_SIZE - at)
                out += (self.blocks[block][at:at + take] if block in self.blocks else b"\xff" * take)
                offset, size = offset + take, size - take
        return bytes(out)

    def _bad(self, ctx, off):
        self.bad_queries[off] = self.bad_queries.get(off, 0) + 1
        if off in self.new_bad_after_preflight and self.bad_queries[off] > 1:
            self.bad.add(off)
        return int(off in self.bad)

    def _read(self, ctx, off, dest, size):
        try:
            if any(off <= item < off + size for item in self.fail_read):
                return -1
            data = self.read(off, size)
            if self.corrupt_readback is not None and self.events and off <= self.corrupt_readback < off + size:
                changed = bytearray(data)
                changed[self.corrupt_readback - off] ^= 1
                data = bytes(changed)
            C.memmove(dest, data, size)
            return 0
        except Exception as error:
            self.errors.append(str(error))
            return -1

    def place(self, offset, data):
        """Test fixture: preload flash without going through the write path."""
        if offset % ERASE_SIZE:
            raise ValueError("fixture placement must be erase-block aligned")
        with self.lock:
            for at in range(0, len(data), ERASE_SIZE):
                chunk = data[at:at + ERASE_SIZE]
                self.blocks[offset + at] = bytearray(chunk.ljust(ERASE_SIZE, b"\xff"))

    def writable(self, off, size):
        if self.self_slot and self.self_slot[0] <= off and off + size <= self.self_slot[0] + self.self_slot[1]:
            return True
        if self.layout == "f7015mv3":
            return (0x1700000 <= off and off + size <= 0x2700000 or
                    0x2700000 <= off and off + size <= 0xff00000)
        if self.layout == "g7716":
            # Installer build: the stock partitions stay read-only; only the
            # bootweb slot above may be rewritten.
            return False
        return (0x700000 <= off and off + size <= 0x1700000 or
                0x1700000 <= off and off + size <= FLASH_SIZE)

    def _erase(self, ctx, off):
        try:
            if off % ERASE_SIZE or not self.writable(off, ERASE_SIZE) or off in self.bad:
                raise ValueError("protected/bad/misaligned erase")
            if off in self.new_bad_after_erase:
                self.bad.add(off)
                return -1
            if off in self.fail_erase:
                return -1
            with self.lock:
                self.events.append(("erase", off))
                # An erased block is sparse. Existing zero-filled data disappears.
                self.blocks.pop(off, None)
                if self.mutate_protected:
                    self.blocks[0][0] ^= 1
                    self.mutate_protected = False
            return 0
        except Exception as error:
            self.errors.append(str(error))
            return -1

    def _write(self, ctx, off, src):
        try:
            if off % PAGE_SIZE or not self.writable(off, PAGE_SIZE) or off // ERASE_SIZE * ERASE_SIZE in self.bad:
                raise ValueError("protected/bad/misaligned page write")
            if off in self.fail_write:
                return -1
            with self.lock:
                block = off // ERASE_SIZE * ERASE_SIZE
                page = off - block
                data = C.string_at(src, PAGE_SIZE)
                target = self.blocks.setdefault(block, bytearray(b"\xff" * ERASE_SIZE))
                if any(a & b != b for a, b in zip(target[page:page + PAGE_SIZE], data)):
                    raise ValueError("NAND 0-to-1 write")
                target[page:page + PAGE_SIZE] = data
                self.events.append(("write", off))
            return 0
        except Exception as error:
            self.errors.append(str(error))
            return -1

    def _progress(self, ctx, phase, done, total):
        try:
            self.progress(phase.decode(), done, total)
        except Exception as error:
            self.errors.append(str(error))
