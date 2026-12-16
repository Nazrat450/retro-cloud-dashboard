"""GBA Virtual Console saves on the 3DS: AGB_FIRM's save container, as Checkpoint and GodMode9 read it.

The container (the title's one save file, behind FS's PXI service) holds two slots, each a 0x200-byte header and the
save; the newer slot (higher save count) is the current one. A slot only becomes valid once the game has been
started and closed on the 3DS. Writing a save keeps the slot's header and has the 3DS sign the slot again (VCWRITE):
the CMAC is over the SHA-256 of header bytes 0x30..0x200 and the save, keyed for that console, so only the 3DS can
make it. See https://www.3dbrew.org/wiki/3DS_Virtual_Console#NAND_Savegame.
"""
import hashlib
import struct

HEADER = 0x200
SIZES = (512, 8 * 1024, 32 * 1024, 64 * 1024, 128 * 1024)   # every save size a GBA VC title can have


def header_ok(h):
    if len(h) < HEADER or h[:4] != b".SAV":
        return None
    start, size = struct.unpack_from("<II", h, 0x50)
    return size if start == HEADER and size in SIZES else None


def times_saved(h):
    return struct.unpack_from("<I", h, 0x34)[0]


def current_slot(read):
    """read(offset, length) -> bytes of the container. Returns (slot offset, header, save size, times saved), or None
    when no slot is valid yet (the game hasn't been started and closed on the 3DS)."""
    top = read(0, HEADER)
    size = header_ok(top)
    if size:
        bottom = read(HEADER + size, HEADER)
        if header_ok(bottom) == size and times_saved(bottom) > times_saved(top):
            return HEADER + size, bottom, size, times_saved(bottom)
        return 0, top, size, times_saved(top)
    for size in SIZES:   # the top slot isn't made yet: the bottom one's place depends on the save size
        h = read(HEADER + size, HEADER)
        if header_ok(h) == size:
            return HEADER + size, h, size, times_saved(h)
    return None


def fit(data, size):
    """An emulator's save as this title's save: an emulator's clock data after the save is dropped, a short file is
    filled out as erased memory (0xFF)."""
    return data[:size] if len(data) >= size else data + b"\xff" * (size - len(data))


def slot_hash(header, save):
    """What the 3DS signs (VCWRITE): SHA-256 of the header from 0x30, then the save."""
    return hashlib.sha256(header[0x30:HEADER] + save).hexdigest()


def blank(save):
    return not save or save.count(save[:1]) == len(save)   # all 0xFF or all 0x00: nothing saved yet
