#!/usr/bin/env python3
# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause-Clear
"""Generate the flash layout of one qcom-ptool platform configuration.

A qcom-ptool platform file (platforms/<board>.yaml) lists the flashable
configurations of a board, one per flavor, each named by its ``name`` or
the platform file's name. This builds the selected configuration's GPT
and flashing artifacts and contents.xml from the same resolved
configuration, and copies them into the flash directory.

On success the only line on stdout is ``<storage-type>|<flash-dir>``;
everything else goes to stderr.
"""

import argparse
import contextlib
import io
import shutil
import sys
from pathlib import Path

# Files ptool emits that do not belong in the flash package.
UNWANTED = (
    "rawprogram*_BLANK_GPT.xml",
    "rawprogram*_WIPE_PARTITIONS.xml",
    "wipe_rawprogram_PHY*.xml",
    "gpt_empty*.bin",
)


class LayoutError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ptool-dir", required=True,
                        help="unpacked qcom-ptool source tree")
    parser.add_argument("--board", required=True,
                        help="board name, selects platforms/<board>.yaml")
    parser.add_argument("--platform", required=True,
                        help="configuration name in the platform file")
    parser.add_argument("--build-dir", required=True)
    parser.add_argument("--artifact-dir", required=True)
    parser.add_argument("--flash-prefix", default="")
    parser.add_argument("--esp", default="",
                        help="filename flashed to the efi partition")
    parser.add_argument("--rootfs", default="",
                        help="filename flashed to the rootfs partition")
    parser.add_argument("--dtb", default="",
                        help="filename flashed to the dtb_a/dtb_b partitions")
    parser.add_argument("--verbose", action="store_true",
                        help="show qcom-ptool output even on success")
    return parser.parse_args(argv)


def image_map(args):
    """The -m style partition-to-filename overrides."""
    mapping = {}
    if args.dtb:
        mapping["dtb_a"] = mapping["dtb_b"] = Path(args.dtb).name
    if args.esp:
        mapping["efi"] = Path(args.esp).name
    if args.rootfs:
        mapping["rootfs"] = Path(args.rootfs).name
    return mapping


@contextlib.contextmanager
def tool_output(verbose):
    """Route qcom-ptool's chatty stdout to stderr, or hold it for errors."""
    if verbose:
        with contextlib.redirect_stdout(sys.stderr):
            yield
        return
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            yield
    except BaseException:
        sys.stderr.write(buf.getvalue())
        raise


def run_ptool(build, config, output_dir, mapping, verbose):
    """Build only the selected configuration, as ``build -b -f`` would.

    Building the whole platform file would also build (and could fail on)
    the board's other configurations.
    """
    with tool_output(verbose):
        failed = build([("", config)], str(output_dir), mapping,
                       verbose=verbose)
        if failed:
            raise LayoutError(
                f"qcom-ptool build failed for '{config['name']}'", 5)


def storage_ids(config):
    return [storage["id"] for storage in config["storage"]]


def select_config(configs, platform, platform_file):
    """Pick the configuration named by ``<name>`` or ``<name>/<storage>``.

    Unnamed flavor entries all take the platform file's name, so e.g. a
    UFS and an eMMC flavor of one board can share a name and differ only
    by storage, as in qcom-ptool's ``<name>/<storage-id>/`` output.
    """
    name, _, storage = platform.partition("/")
    matches = [c for c in configs if c["name"] == name
               and (not storage or storage in storage_ids(c))]
    if len(matches) == 1:
        return matches[0]
    available = ", ".join(f"{c['name']}/{'+'.join(storage_ids(c))}"
                          for c in configs)
    problem = "is ambiguous" if matches else "not found"
    raise LayoutError(
        f"configuration '{platform}' {problem} in {platform_file} "
        f"(available: {available})", 4)


def generate(args):
    ptool_dir = Path(args.ptool_dir).resolve()
    platform_file = ptool_dir / "platforms" / f"{args.board}.yaml"
    if not platform_file.is_file():
        raise LayoutError(
            f"missing qcom-ptool platform definition: {platform_file}", 4)

    sys.path.insert(0, str(ptool_dir))
    from qcom_ptool.board import resolve_platform
    from qcom_ptool.build import build
    try:
        configs = resolve_platform(str(platform_file))
    except Exception as exc:
        raise LayoutError(f"cannot resolve {platform_file}: {exc}", 4) from exc
    config = select_config(configs, args.platform, platform_file)
    mapping = image_map(args)
    if args.verbose:
        print(f"[ptool:{args.platform}] image map: {mapping or '<none>'}",
              file=sys.stderr)
    storages = storage_ids(config)
    if len(storages) != 1:
        raise LayoutError(
            f"configuration '{args.platform}' flashes {len(storages)} storages; "
            "only single-storage configurations are supported", 5)
    disk_type = storages[0]

    # A single configuration builds into <config-dir>/<storage-id>/.
    config_dir = Path(args.build_dir).resolve() / "ptool" / args.platform
    storage_dir = config_dir / disk_type
    if config_dir.exists():
        shutil.rmtree(config_dir)
    config_dir.mkdir(parents=True)
    run_ptool(build, config, config_dir, mapping, args.verbose)

    if not storage_dir.is_dir():
        raise LayoutError(f"missing generated storage directory: {storage_dir}", 5)
    if not list(storage_dir.glob("rawprogram*.xml")):
        raise LayoutError(
            f"no rawprogram XML generated for {args.platform}", 5)
    if not list(storage_dir.glob("patch*.xml")):
        raise LayoutError(f"no patch XML generated for {args.platform}", 5)

    contents = storage_dir / "contents.xml"
    if not contents.is_file():
        if not config.get("contents"):
            raise LayoutError(
                f"no contents.xml generated for {args.platform}: "
                "the configuration has no contents metadata", 5)
        found = sorted(config_dir.rglob("contents.xml"))
        if not found:
            raise LayoutError(
                f"no contents.xml generated for {args.platform}", 5)
        # 'location: /' puts it beside the storage dirs, with paths that
        # would not resolve from inside the flash directory.
        raise LayoutError(
            f"contents.xml of {args.platform} is not in its storage "
            f"directory ({found[0]}); unsupported", 5)

    flash_dir = (Path(args.artifact_dir)
                 / f"{args.flash_prefix}flash_{config['name']}_{disk_type}")
    if flash_dir.exists():
        shutil.rmtree(flash_dir)
    shutil.copytree(storage_dir, flash_dir)
    for pattern in UNWANTED:
        for path in flash_dir.glob(pattern):
            path.unlink()
    return disk_type, flash_dir


def main(argv=None):
    args = parse_args(argv)
    try:
        disk_type, flash_dir = generate(args)
    except LayoutError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exc.code
    print(f"{disk_type}|{flash_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
