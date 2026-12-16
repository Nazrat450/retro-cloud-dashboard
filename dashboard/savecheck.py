"""Is a save file broken? Used before a save is allowed to replace the good copies everywhere.

A save is judged against the last copy that was known to be good, so a game with an unusual format (a ROM hack
with its own save layout, say) is never flagged just for being unusual: only for getting worse.

  empty / blank   no data at all, or every byte the same (0x00 or 0xFF): what a failed write or a wiped
                  cartridge leaves behind
  cut short       smaller than the last good copy (battery saves don't shrink; losing only an emulator's clock data
                  after the save, 16-48 bytes, is fine)
  checksum        a Pokemon GBA (gen 3) save whose sections no longer pass the game's own checksums, when the
                  last good copy did
"""
import struct

DSV_COOKIE = b"|-DESMUME SAVE-|"   # the end of the 122-byte footer DraStic and DeSmuME put after a DS save (.dsv)


def dsv_body(data):
    """A DS save without its DraStic/DeSmuME footer: a .dsv and a plain .sav of the same save are the same size."""
    return data[:-122] if data and len(data) > 122 and data.endswith(DSV_COOKIE) else data


GEN3_SECTION_SIZES = (3884, 3968, 3968, 3968, 3848, 3968, 3968, 3968, 3968, 3968, 3968, 3968, 3968, 2000)


def blank(data):
    return len(data) > 0 and data.count(data[:1]) == len(data) and data[:1] in (b"\x00", b"\xff")


def gen3_sections_ok(data):
    """How many sections of the better save slot pass the game's checksum (None if it isn't a gen 3 save).
    A plain Pokemon GBA save passes all 14; ROM hacks that resize a few sections pass fewer, but always the same
    number, so the count is compared with the last good copy rather than with 14."""
    if len(data) < 0x1C000:
        return None
    sig_found, best = 0, 0
    for slot in range(2):
        good = 0
        for s in range(14):
            o = (slot * 14 + s) * 0x1000
            sid, chk, sig = struct.unpack_from("<HHI", data, o + 0xFF4)
            if sig != 0x08012025:
                continue
            sig_found += 1
            if sid >= 14:
                continue
            n = GEN3_SECTION_SIZES[sid]
            total = sum(struct.unpack_from(f"<{n // 4}I", data, o))
            if ((total >> 16) + total) & 0xFFFF == chk:
                good += 1
        best = max(best, good)
    return best if sig_found else None


def clock_dropped(data, last_good):
    """A save that's only lost the clock data an emulator keeps after it (mGBA and VBA-M add 16-48 bytes for games
    with a real-time clock; RetroArch and the handhelds leave it off): what's left is a whole battery save (a power
    of two, 512 bytes or more) and at most 0x200 bytes went. Not a cut-short save."""
    n = len(data)
    return 0 < len(last_good) - n <= 0x200 and n >= 512 and n & (n - 1) == 0


def padding_trimmed(data, last_good):
    """Some emulators write only the used part of the save RAM (RetroArch's Genesis Plus GX drops the blank 0xFF end
    of a Mega Drive / Master System / Game Gear save), so the same save is sometimes shorter. That's no loss when all
    the good copy had past the new length was one blank byte over and over."""
    tail = last_good[len(data):]
    return len(tail) > 0 and tail.count(tail[:1]) == len(tail) and tail[:1] in (b"\x00", b"\xff")


def problem(data, last_good=None, kind=None):
    """Why this save looks broken, in plain words, or None if it looks fine. It's always judged against the last
    copy known to be good: with none (or a blank one, as a game that's never been saved has), nothing is flagged,
    because there'd be nothing better to keep. kind "multi" is one file of a save made of several (3DS, Wii,
    Switch): those files can legitimately shrink, so only "empty" and "blank" count there."""
    data, last_good = dsv_body(data), dsv_body(last_good)   # the footer isn't save data: judged without it
    if not last_good or blank(last_good):
        return None
    if data is None or len(data) == 0:
        return "it's empty"
    if blank(data):
        return "it's blank: every byte is the same, with no save data in it"
    if kind == "multi":
        return None
    if len(data) < len(last_good) and not clock_dropped(data, last_good) and not padding_trimmed(data, last_good):
        return f"it's cut short: {len(data):,} bytes, where the good copy has {len(last_good):,}"
    if kind == "gen3":
        before, now = gen3_sections_ok(last_good), gen3_sections_ok(data)
        if before and before >= 6 and (now or 0) <= before // 2:
            return f"it fails the game's own checksum ({now or 0} of its {before} checked sections pass)"
    return None
