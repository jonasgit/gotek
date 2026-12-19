#!/usr/bin/env python3
"""Read and write floppy images on a Gotek USB stick (stock firmware layout).

The stock firmware has no filesystem on the stick: disk N is stored raw at
N * stride, where the stride is normally 1.5 MiB (some use 1.44 MB).

  gotek.py /dev/sdX list
  gotek.py /dev/sdX read 5 disk5.img
  gotek.py /dev/sdX write 5 disk5.img
  gotek.py /dev/sdX dump backup/        all non-blank slots -> backup/005.img ...
  gotek.py /dev/sdX restore backup/     backup/005.img ... -> matching slots

DEVICE may also be an ordinary file holding an image of the whole stick.
"""
import argparse
import os
import re
import stat
import sys

SECTOR = 512
CHUNK = 64 * 1024
STRIDES = (0x180000, 1474560)          # first one is the default
DEFAULT_SIZE = 1474560
FLOPPY_SIZES = {k * 1024 for k in (160, 180, 320, 360, 640, 720, 800, 820,
                                   880, 1200, 1280, 1440)} | {1720320}


class GotekError(Exception):
    pass


def u16(b, o):
    return int.from_bytes(b[o:o + 2], "little")


class Bpb:
    """The FAT BIOS parameter block of a floppy boot sector."""

    def __init__(self, s):
        self.reserved, self.fats = u16(s, 14), s[16]
        self.root_entries, self.sectors = u16(s, 17), u16(s, 19)
        self.fat_sectors = u16(s, 22)

    @classmethod
    def parse(cls, s):
        """Return a Bpb, or None if s is not a floppy boot sector."""
        if len(s) < SECTOR or u16(s, 11) != SECTOR:
            return None
        b = cls(s)
        ok = (s[13] in (1, 2, 4, 8) and b.reserved and b.fats in (1, 2)
              and b.root_entries and b.fat_sectors
              and s[21] >= 0xF0 and 320 <= b.sectors <= 5760)
        return b if ok else None

    @property
    def size(self):
        return self.sectors * SECTOR


class Stick:
    def __init__(self, path, writable=False, stride=None, slots=1000):
        # On a block device O_EXCL makes the kernel refuse if it is mounted.
        flags = (os.O_RDWR | os.O_EXCL) if writable else os.O_RDONLY
        self.fd = os.open(path, flags)
        try:
            st = os.fstat(self.fd)
            if stat.S_ISBLK(st.st_mode):
                self._check_removable(st.st_rdev)
            elif not stat.S_ISREG(st.st_mode):
                raise GotekError(f"{path} is not a block device or a file")
            self.size = os.lseek(self.fd, 0, os.SEEK_END)
            if not self.size:
                raise GotekError(f"{path} has size 0: no medium detected "
                                 "(try re-plugging the stick)")
            self._check_filesystem()
            self.detected = False
            self.stride = stride or self._detect_stride()
            self.slots = min(slots, self.size // self.stride)
            if not self.slots:
                raise GotekError(f"{path} is too small to hold a disk")
        except BaseException:
            os.close(self.fd)
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        os.close(self.fd)

    @staticmethod
    def _check_removable(rdev):
        base = f"/sys/dev/block/{os.major(rdev)}:{os.minor(rdev)}"
        if os.path.exists(base + "/partition"):
            raise GotekError("that is a partition; give the whole device")
        real = os.path.realpath(base)
        try:
            with open(base + "/removable") as f:
                removable = f.read().strip() == "1"
        except OSError:
            removable = False
        if not removable and "/usb" not in real:
            raise GotekError("refusing: not a removable or USB device")

    def _check_filesystem(self):
        """Reject sticks that hold a normal filesystem (FlashFloppy/HxC)."""
        s = self.pread(0, SECTOR)
        if len(s) < SECTOR or s[510:512] != b"\x55\xaa" or Bpb.parse(s):
            return
        fat = s[82:87] == b"FAT32" or s[54:59] == b"FAT16" or s[3:8] == b"EXFAT"
        entries = [s[o:o + 16] for o in range(446, 510, 16)]
        mbr = (all(e[0] in (0, 0x80) for e in entries)
               and any(e[4] and any(e[8:12]) and any(e[12:16])
                       for e in entries))
        if fat or mbr:
            raise GotekError(
                "this stick has a normal filesystem or partition table, not "
                "raw Gotek slots.\nIt is probably for FlashFloppy/HxC: mount "
                "it and copy the image files directly.")

    def _detect_stride(self):
        def score(stride):
            return sum(Bpb.parse(self.pread(i * stride, SECTOR)) is not None
                       for i in range(1, min(100, self.size // stride)))
        scores = {s: score(s) for s in STRIDES}
        best = max(STRIDES, key=scores.get)     # ties go to the default
        self.detected = list(scores.values()).count(scores[best]) == 1
        return best

    def pread(self, offset, length):
        out = bytearray()
        while len(out) < length:
            part = os.pread(self.fd, length - len(out), offset + len(out))
            if not part:
                break
            out += part
        return bytes(out)

    def offset(self, slot):
        if not 0 <= slot < self.slots:
            raise GotekError(f"slot {slot} out of range 0-{self.slots - 1}")
        return slot * self.stride

    def bpb(self, slot):
        return Bpb.parse(self.pread(self.offset(slot), SECTOR))

    def is_blank(self, slot):
        """True if the whole slot is one repeated byte."""
        start, first = self.offset(slot), None
        for pos in range(0, self.stride, CHUNK):
            data = self.pread(start + pos, min(CHUNK, self.stride - pos))
            first = data[:1] if first is None else first
            if data.count(first) != len(data):
                return False
        return True

    def read(self, slot, size=None):
        if size is None:
            bpb = self.bpb(slot)
            size = bpb.size if bpb else DEFAULT_SIZE
        if size > self.stride:
            raise GotekError(f"slot {slot}: {size} bytes does not fit in a "
                             f"slot of {self.stride}")
        data = self.pread(self.offset(slot), size)
        if len(data) != size:
            raise GotekError(f"slot {slot}: short read")
        return data

    def write(self, slot, data):
        start, pos = self.offset(slot), 0
        while pos < len(data):
            pos += os.pwrite(self.fd, data[pos:pos + CHUNK], start + pos)
        os.fsync(self.fd)
        # Drop cached pages so that verification reads the stick itself.
        os.posix_fadvise(self.fd, start, len(data), os.POSIX_FADV_DONTNEED)
        if self.pread(start, len(data)) != data:
            raise GotekError(f"slot {slot}: VERIFY FAILED, data read back "
                             "differs from the image")

    def root_dir(self, slot):
        """Return (volume label, root directory names) of a FAT disk."""
        b = self.bpb(slot)
        start = (b.reserved + b.fats * b.fat_sectors) * SECTOR
        raw = self.pread(self.offset(slot) + start, b.root_entries * 32)
        label, names = "", []
        for o in range(0, len(raw), 32):
            e = raw[o:o + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5 or e[11] == 0x0F:
                continue
            text = "".join(chr(c) if 32 <= c < 127 else "?" for c in e[:11])
            if e[11] & 0x08:
                label = text.strip()
                continue
            name, ext = text[:8].strip(), text[8:].strip()
            names.append(name + ("." + ext if ext else "")
                         + ("/" if e[11] & 0x10 else ""))
        return label, names


def load_image(path, stride, force):
    with open(path, "rb") as f:
        data = f.read(stride + 1)
    if not data or len(data) > stride:
        raise GotekError(f"{path}: empty, or larger than a slot ({stride})")
    if len(data) % SECTOR:
        raise GotekError(f"{path}: not a multiple of {SECTOR} bytes, so not a "
                         "raw sector image")
    if len(data) not in FLOPPY_SIZES and not force:
        raise GotekError(f"{path}: {len(data)} bytes is not a known floppy "
                         "size (use --force to write it anyway)")
    return data


def save(path, data, force):
    with open(path, "wb" if force else "xb") as f:
        f.write(data)


def confirm(question, yes):
    if not yes and input(f"{question} [y/N] ").strip().lower() != "y":
        raise GotekError("aborted, nothing written")


def describe(stick, slot):
    b = stick.bpb(slot)
    if b:
        label, names = stick.root_dir(slot)
        more = " ..." if len(names) > 5 else ""
        return (f"{b.size // 1024:5}K  {label:11}  "
                f"{' '.join(names[:5]) or '(empty disk)'}{more}")
    return "blank" if stick.is_blank(slot) else "non-FAT data"


def cmd_list(stick, args):
    for slot in range(stick.slots):
        text = describe(stick, slot)
        if text != "blank" or args.all:
            print(f"{slot:03}  {text}")


def cmd_read(stick, args):
    data = stick.read(args.slot, args.size)
    save(args.image, data, args.force)
    print(f"slot {args.slot} -> {args.image} ({len(data)} bytes)")


def cmd_write(stick, args):
    stick.offset(args.slot)
    data = load_image(args.image, stick.stride, args.force)
    print(f"slot {args.slot} now holds: {describe(stick, args.slot).strip()}")
    confirm(f"Overwrite slot {args.slot} with {args.image}?", args.yes)
    stick.write(args.slot, data)
    print(f"{args.image} -> slot {args.slot} ({len(data)} bytes, verified)")


def cmd_dump(stick, args):
    os.makedirs(args.dir, exist_ok=True)
    count = 0
    for slot in range(stick.slots):
        if not args.all and not stick.bpb(slot) and stick.is_blank(slot):
            continue
        path = os.path.join(args.dir, f"{slot:03}.img")
        save(path, stick.read(slot, args.size), args.force)
        print(f"slot {slot} -> {path}")
        count += 1
    print(f"{count} disks saved")


def cmd_restore(stick, args):
    todo = {}
    for name in sorted(os.listdir(args.dir)):
        m = re.fullmatch(r"(\d+)\.(img|ima)", name, re.I)
        if not m:
            continue
        slot, path = int(m[1]), os.path.join(args.dir, name)
        if slot in todo:
            raise GotekError(f"{path} and {todo[slot]} are both slot {slot}")
        stick.offset(slot)
        load_image(path, stick.stride, args.force)   # check all before writing
        todo[slot] = path
    if not todo:
        raise GotekError(f"no files named like 005.img in {args.dir}")
    confirm(f"Overwrite {len(todo)} slots ({', '.join(map(str, todo))})?",
            args.yes)
    for slot, path in todo.items():
        stick.write(slot, load_image(path, stick.stride, args.force))
        print(f"{path} -> slot {slot} (verified)")


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("device")
    p.add_argument("--stride", type=lambda s: int(s, 0),
                   help="bytes between slots (default: detect, else 0x180000)")
    p.add_argument("--slots", type=int, default=1000,
                   help="maximum number of slots (default 1000; some units have 100)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, func, help):
        s = sub.add_parser(name, help=help)
        s.set_defaults(func=func, writable=name in ("write", "restore"))
        return s

    s = add("list", cmd_list, "show the disks on the stick")
    s.add_argument("--all", action="store_true", help="show blank slots too")
    for name, func, help in (("read", cmd_read, "save one slot to a file"),
                             ("write", cmd_write, "write a file to one slot")):
        s = add(name, func, help)
        s.add_argument("slot", type=int)
        s.add_argument("image")
    for name, func, help in (("dump", cmd_dump, "save all slots to a folder"),
                             ("restore", cmd_restore, "write a folder back")):
        add(name, func, help).add_argument("dir")
    for name in ("read", "dump"):
        s = sub.choices[name]
        s.add_argument("--size", type=lambda s: int(s, 0),
                       help="bytes per image (default: from the boot sector, "
                            "else 1474560)")
        s.add_argument("--force", action="store_true",
                       help="overwrite existing files")
    sub.choices["dump"].add_argument("--all", action="store_true",
                                     help="save blank slots too")
    for name in ("write", "restore"):
        s = sub.choices[name]
        s.add_argument("--yes", action="store_true", help="do not ask")
        s.add_argument("--force", action="store_true",
                       help="accept unusual image sizes")
    args = p.parse_args()
    if args.stride is not None and (args.stride <= 0 or args.stride % SECTOR):
        p.error("--stride must be a positive multiple of 512")
    if args.slots <= 0:
        p.error("--slots must be positive")
    if getattr(args, "size", None) is not None and args.size <= 0:
        p.error("--size must be positive")

    try:
        with Stick(args.device, args.writable, args.stride, args.slots) as st:
            how = ("given" if args.stride else
                   "detected" if st.detected else "assumed")
            print(f"{args.device}: {st.size} bytes, {st.slots} slots, "
                  f"stride {st.stride:#x} ({how})", file=sys.stderr)
            args.func(st, args)
    except PermissionError as e:
        sys.exit(f"error: {e}" + ("\nTry again with sudo."
                                  if e.filename == args.device else ""))
    except FileExistsError as e:
        sys.exit(f"error: {e.filename} exists (use --force to overwrite)")
    except (GotekError, OSError) as e:
        sys.exit(f"error: {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\ninterrupted")


if __name__ == "__main__":
    main()
