# gotek

Read and write floppy images on a USB stick used by a Gotek floppy emulator
with the **stock firmware**.

The stock firmware does not use a filesystem. Disk N is stored raw at
N × stride, where the stride is normally 1.5 MiB (some units use 1.44 MB).
`gotek.py` copies images to and from those slots.

It is not for FlashFloppy or HxC sticks. Those have a normal filesystem, so
mount them and copy the image files directly. The script refuses to open them.

## Requirements

Linux and Python 3. There are no other dependencies. Accessing the stick
usually requires `sudo` or changing permissions on the correct device.

## Initialize
The usb stick is best initialized in the Gotek:
1. Power off computer
2. Insert stick
3. Push and hold both buttons pushed on gotek
4. Power on computer
5. Hold buttons until gotek begins counting 001, 002 and so on.
6. Release buttons and wait til gotek returns to 000
7. Finished. USB stick is initialized and can be used in Gotek and by this script.

## Usage

Give the whole device (`/dev/sdX`), not a partition. Use `lsblk` to find it.
An ordinary file holding an image of the whole stick also works.

```sh
sudo ./gotek.py /dev/sdX list                 # show the disks on the stick
sudo ./gotek.py /dev/sdX read 5 disk5.img     # save slot 5 to a file
sudo ./gotek.py /dev/sdX write 5 disk5.img    # write a file to slot 5
sudo ./gotek.py /dev/sdX dump backup/         # save all non-blank slots
sudo ./gotek.py /dev/sdX restore backup/      # write backup/005.img etc. back
```

Slots are numbered from 0. `restore` only touches slots that have a matching
file, named by slot number with the extension `.img` or `.ima`.

### Options

These go before the command:

| Option | Meaning |
| --- | --- |
| `--stride N` | Bytes between slots (default: detected, else `0x180000`) |
| `--slots N` | Maximum number of slots (default 1000; some units have 100) |

These go after the command:

| Option | Commands | Meaning |
| --- | --- | --- |
| `--all` | `list`, `dump` | Include blank slots |
| `--size N` | `read`, `dump` | Bytes per image (default: from the boot sector, else 1474560) |
| `--force` | `read`, `dump` | Overwrite existing files |
| `--force` | `write`, `restore` | Accept unusual image sizes |
| `--yes` | `write`, `restore` | Do not ask for confirmation |

Images must be raw sector images no larger than a slot.

## Safety

- Block devices that are neither removable nor USB are refused, as are
  partitions and, when writing, mounted devices.
- `write` and `restore` ask before overwriting, and verify what they wrote by
  reading it back.

Writing still replaces the previous contents of a slot, so run `dump` first
to make a backup. Check the line printed at startup: if the stride is shown
as `assumed` and the list looks wrong, set it with `--stride`.

## License

[MIT](LICENSE)
