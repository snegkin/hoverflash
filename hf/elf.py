"""Minimal ELF32 little-endian reader: data symbols and the flash image, without binutils.

test/monitor/verify need only this, so they work without the ARM compiler installed.
"""

import struct
from pathlib import Path

SHF_WRITE, SHF_ALLOC = 0x1, 0x2
SHT_SYMTAB, SHT_NOBITS = 2, 8
PT_LOAD = 1


class ElfError(Exception):
    pass


class Elf:
    def __init__(self, path: Path):
        self.data = Path(path).read_bytes()
        d = self.data
        if d[:4] != b"\x7fELF" or d[4] != 1 or d[5] != 1:
            raise ElfError(f"{path}: not a 32-bit little-endian ELF")
        (self.e_phoff, self.e_shoff) = struct.unpack_from("<II", d, 0x1C)
        (self.e_phentsize, self.e_phnum, self.e_shentsize, self.e_shnum) = struct.unpack_from("<HHHH", d, 0x2A)
        self.sections = [struct.unpack_from("<IIIIIIIIII", d, self.e_shoff + i * self.e_shentsize)
                         for i in range(self.e_shnum)]
        # (name, type, flags, addr, offset, size, link, info, addralign, entsize)

    def symbols(self) -> dict[str, int]:
        """Symbols in writable allocated sections (data/bss) — what `nm` shows as b/B/d/D."""
        out = {}
        for sh in self.sections:
            if sh[1] != SHT_SYMTAB:
                continue
            strtab = self.sections[sh[6]]
            for i in range(sh[5] // 16):
                name_off, value, _size, _info, _other, shndx = struct.unpack_from("<IIIBBH", self.data, sh[4] + i * 16)
                if not name_off or shndx == 0 or shndx >= len(self.sections):
                    continue
                flags = self.sections[shndx][2]
                if flags & SHF_ALLOC and flags & SHF_WRITE:
                    start = strtab[4] + name_off
                    name = self.data[start:self.data.index(b"\0", start)].decode(errors="replace")
                    if not name.startswith("$"):        # ARM mapping symbols ($d, $t)
                        out[name] = value
        return out

    def image(self, base: int = 0x08000000) -> bytes:
        """Flash image like `objcopy -O binary`: loadable segments by load address, gaps filled with 0."""
        segs = []
        for i in range(self.e_phnum):
            p_type, p_offset, _vaddr, p_paddr, p_filesz = struct.unpack_from(
                "<IIIII", self.data, self.e_phoff + i * self.e_phentsize)
            if p_type == PT_LOAD and p_filesz and p_paddr >= base:
                segs.append((p_paddr, self.data[p_offset:p_offset + p_filesz]))
        if not segs:
            raise ElfError("no loadable segments in flash")
        segs.sort()
        start = segs[0][0]
        img = bytearray()
        for addr, chunk in segs:
            pos = addr - start
            if pos > len(img):
                img += b"\0" * (pos - len(img))
            img[pos:pos + len(chunk)] = chunk
        return bytes(img)


def symbols(path: Path) -> dict[str, int]:
    return Elf(path).symbols()
