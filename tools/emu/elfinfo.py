"""Symbols and structure layouts from the firmware's ELF, for the emulator scripts.

Offsets come from the debug info (DWARF) the build writes with -g, so a change
to a structure can't leave a script writing to the wrong place: a missing
structure or field stops the script with an error naming it.
GPL v3 or later.
"""
import subprocess, sys
from elftools.elf.elffile import ELFFile


def symbols(elf):
    """name -> address, demangled; each C++ function under its full and its short name."""
    syms = {}
    out = subprocess.run(['arm-none-eabi-nm', '-C', elf], capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        p = line.split(' ', 2)
        if len(p) == 3:
            a = int(p[0], 16)
            if '(' in p[2] and not p[2].startswith('('):
                syms.setdefault(p[2].split('(')[0], a)
            syms.setdefault(p[2], a)
    return syms


class Layouts:
    """Structure sizes and member offsets, read on first use."""

    def __init__(self, elf):
        self.elf, self._types = elf, None

    def _load(self):
        self._types = {}
        with open(self.elf, 'rb') as f:
            dwarf = ELFFile(f).get_dwarf_info()
            for cu in dwarf.iter_CUs():
                for die in cu.iter_DIEs():
                    if die.tag not in ('DW_TAG_structure_type', 'DW_TAG_class_type'):
                        continue
                    name = die.attributes.get('DW_AT_name')
                    size = die.attributes.get('DW_AT_byte_size')
                    if not name or not size:
                        continue                      # declarations only: no layout here
                    name = name.value.decode()
                    if name in self._types:
                        continue
                    members = {}
                    for m in die.iter_children():
                        if m.tag == 'DW_TAG_member' and 'DW_AT_name' in m.attributes and 'DW_AT_data_member_location' in m.attributes:
                            loc = m.attributes['DW_AT_data_member_location'].value
                            if isinstance(loc, int):
                                members[m.attributes['DW_AT_name'].value.decode()] = loc
                    self._types[name] = (size.value, members)

    def _type(self, struct):
        if self._types is None:
            self._load()
        if struct not in self._types:
            sys.exit(f'elfinfo: no layout for {struct} in {self.elf} (built without -g, or renamed?)')
        return self._types[struct]

    def size(self, struct):
        return self._type(struct)[0]

    def offset(self, struct, member):
        members = self._type(struct)[1]
        if member not in members:
            sys.exit(f'elfinfo: {struct} has no member {member} (renamed?)')
        return members[member]
