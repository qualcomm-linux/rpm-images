#!/usr/bin/env python3
# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import argparse
from contextlib import redirect_stdout
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--config", required=True)
parser.add_argument("--board", required=True)
parser.add_argument("--download-dir", required=True)
parser.add_argument("--build-dir", required=True)
parser.add_argument("--artifact-dir", required=True)
parser.add_argument("--flash-prefix", default="")
parser.add_argument("--esp", default="")
parser.add_argument("--rootfs", default="")
parser.add_argument("--dtb", default="")
parser.add_argument("--allow-missing-sha", action="store_true")
parser.add_argument("--verbose", action="store_true")
args = parser.parse_args()

with open(args.config, encoding="utf-8") as file:
        config = json.load(file)

qcom_ptool_url = os.environ.get("QCOM_PTOOL_URL") or config["defaults"].get("qcom_ptool_url")
qcom_ptool_sha256 = os.environ.get("QCOM_PTOOL_SHA256") or config["defaults"].get("qcom_ptool_sha256")
board_config = next((board for board in config["boards"] if board.get("name") == args.board), None)

if not qcom_ptool_url:
        print("ERROR: qcom_ptool_url not defined in JSON defaults and not set in environment", file=sys.stderr)
        sys.exit(3)
if not board_config:
        print(f"ERROR: Board '{args.board}' not found in {args.config}", file=sys.stderr)
        sys.exit(3)

ptool_flavor = board_config.get("ptool_flavor")
if not ptool_flavor:
        print(f"ERROR: Board '{args.board}' missing 'ptool_flavor'", file=sys.stderr)
        sys.exit(3)

download_dir = Path(args.download_dir)
download_dir.mkdir(parents=True, exist_ok=True)
qcom_ptool_tarball = download_dir / f"qcom-ptool-{hashlib.sha256(qcom_ptool_url.encode()).hexdigest()[:16]}.tar.gz"

if qcom_ptool_sha256:
        if qcom_ptool_tarball.is_file():
                cur_sha = hashlib.sha256(qcom_ptool_tarball.read_bytes()).hexdigest()
                if cur_sha != qcom_ptool_sha256.lower():
                        qcom_ptool_tarball.unlink()
elif not args.allow_missing_sha:
        print(f"ERROR: No SHA256 provided for {qcom_ptool_tarball.name}", file=sys.stderr)
        sys.exit(10)

if not qcom_ptool_tarball.is_file():
        try:
                subprocess.run([
                        "curl", "-L", "--fail", "--retry", "5", "--retry-all-errors",
                        "--connect-timeout", "15", "--max-time", "1200",
                        "-o", str(qcom_ptool_tarball), qcom_ptool_url,
                ], check=True, stdout=sys.stderr)
        except subprocess.CalledProcessError:
                qcom_ptool_tarball.unlink(missing_ok=True)
                raise

if qcom_ptool_sha256:
        cur_sha = hashlib.sha256(qcom_ptool_tarball.read_bytes()).hexdigest()
        if cur_sha != qcom_ptool_sha256.lower():
                qcom_ptool_tarball.unlink()
                print(f"ERROR: SHA256 mismatch for {qcom_ptool_tarball.name} downloaded from {qcom_ptool_url}", file=sys.stderr)
                sys.exit(10)
else:
        print(f"WARNING: No SHA256 provided for {qcom_ptool_tarball.name} (continuing due to --allow-missing-sha=true)", file=sys.stderr)
        cur_sha = hashlib.sha256(qcom_ptool_tarball.read_bytes()).hexdigest()

qcom_ptool_dir = (download_dir / "qcom-ptool").resolve()
sha_file = qcom_ptool_dir / ".ptool.sha256"

if not (sha_file.is_file()
        and sha_file.read_text().strip() == cur_sha
        and (qcom_ptool_dir / "qcom_ptool/gen_partition.py").is_file()):
        if qcom_ptool_dir.exists():
                shutil.rmtree(qcom_ptool_dir)
        qcom_ptool_dir.mkdir(parents=True)
        with tarfile.open(qcom_ptool_tarball, "r:gz") as archive:
                members = archive.getmembers()
                for member in members:
                        parts = Path(member.name).parts
                        member.name = str(Path(*parts[1:])) if len(parts) > 1 else ""
                archive.extractall(qcom_ptool_dir, members=(member for member in members if member.name), filter="data")

        if not (qcom_ptool_dir / "qcom_ptool/gen_partition.py").is_file():
                print("qcom-ptool unpack failed (gen_partition.py missing)", file=sys.stderr)
                sys.exit(3)
        sha_file.write_text(f"{cur_sha}\n")

board_file = qcom_ptool_dir / "platforms/boards" / f"{args.board}.yaml"
flavor_file = qcom_ptool_dir / "platforms/flavors" / f"{ptool_flavor}.yaml"

if not board_file.is_file():
        print(f"ERROR: Missing qcom-ptool board definition: {board_file}", file=sys.stderr)
        sys.exit(4)
if not flavor_file.is_file():
        print(f"ERROR: Missing qcom-ptool flavor definition: {flavor_file}", file=sys.stderr)
        sys.exit(4)

partition_map = []
if args.dtb:
        partition_map += [f"dtb_a={Path(args.dtb).name}", f"dtb_b={Path(args.dtb).name}"]
if args.esp:
        partition_map.append(f"efi={Path(args.esp).name}")
if args.rootfs:
        partition_map.append(f"rootfs={Path(args.rootfs).name}")

output_root = Path(args.build_dir) / "ptool" / args.board
if output_root.exists():
        shutil.rmtree(output_root)
output_root.mkdir(parents=True)

env = os.environ.copy()
env["PYTHONPATH"] = str(qcom_ptool_dir)
command = [
        sys.executable, str(qcom_ptool_dir / "qcom_ptool/gen_partition.py"),
        "--board", str(board_file),
        "--flavor", str(flavor_file),
        "-C", str(output_root),
]
if partition_map:
        command += ["-m", ",".join(partition_map)]

subprocess.run(command, env=env, check=True, stdout=sys.stderr)
partition_files = list(output_root.rglob("partitions.xml"))
if len(partition_files) != 1:
        print(f"ERROR: qcom-ptool board '{args.board}' generated {len(partition_files)} partition layouts; expected exactly one", file=sys.stderr)
        sys.exit(5)

ptool_output = partition_files[0].parent
disk_type = ptool_output.name
subprocess.run(
        [sys.executable, "-m", "qcom_ptool.ptool", "-x", "partitions.xml"],
        cwd=ptool_output, env=env, check=True, stdout=sys.stderr,
)

if not list(ptool_output.glob("rawprogram*.xml")):
        print(f"ERROR: No rawprogram XML generated for {args.board}/{disk_type}", file=sys.stderr)
        sys.exit(5)
if not list(ptool_output.glob("patch*.xml")):
        print(f"ERROR: No patch XML generated for {args.board}/{disk_type}", file=sys.stderr)
        sys.exit(5)

platform_file = qcom_ptool_dir / "platforms" / f"{args.board}.yaml"
if not platform_file.is_file():
        print(f"ERROR: Missing qcom-ptool platform definition: {platform_file}", file=sys.stderr)
        sys.exit(4)

sys.path.insert(0, str(qcom_ptool_dir))
from qcom_ptool.board import config_to_specs, resolve_platform
from qcom_ptool.gen_contents import generate_configuration

configs = resolve_platform(str(platform_file))
if len(configs) != 1:
        print(f"ERROR: Expected one platform configuration for {args.board}, found {len(configs)}", file=sys.stderr)
        sys.exit(5)

storages = config_to_specs(configs[0])
if len(storages) != 1 or storages[0][0] != disk_type:
        print(f"ERROR: Platform storage does not match generated layout for {args.board}/{disk_type}", file=sys.stderr)
        sys.exit(5)

with redirect_stdout(sys.stderr):
        contents_file = generate_configuration(configs[0], str(output_root), "")
if not contents_file or not Path(contents_file).is_file():
        print(f"ERROR: No contents.xml generated for {args.board}/{disk_type}", file=sys.stderr)
        sys.exit(5)

flash_dir = Path(args.artifact_dir) / f"{args.flash_prefix}flash_{args.board}_{disk_type}"
if flash_dir.exists():
        shutil.rmtree(flash_dir)
shutil.copytree(ptool_output, flash_dir)

for pattern in (
        "rawprogram*_BLANK_GPT.xml",
        "rawprogram*_WIPE_PARTITIONS.xml",
        "wipe_rawprogram_PHY*.xml",
        "gpt_empty*.bin",
        "partitions*",
):
        for path in flash_dir.glob(pattern):
                path.unlink()

print(f"{disk_type}|{flash_dir}")
