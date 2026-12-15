#!/bin/bash
# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
#
# Rebuild distro source RPMs with downstream patches.
#
# Each patched-rpms/<name>/ directory holds:
#   source.conf   SRPM_URL, SRPM_SHA256, RELEASE_SUFFIX and optional
#                 BUILDDEP_REPOS (space-separated dnf repo URLs that are
#                 only used to resolve BuildRequires)
#   patches/      NNNN-*.patch, applied in order as PatchNNNN
#
# The SRPM is downloaded and checksummed, the patches are added as
# PatchNNNN lines (the spec must use %autosetup -pN or %autopatch),
# RELEASE_SUFFIX is inserted before %{?dist}, and the result is built
# with rpmbuild. Binary RPMs (without debuginfo) go to --out, which
# defaults to packages/ so that 'make image' installs them from the
# priority 1 local repository.
#
# Must run as root on CentOS Stream 10 (e.g. the rpm-builder container),
# because the BuildRequires are installed with dnf.
#
# Usage: scripts/build_patched_rpms.sh [--out DIR] [--srpm-out DIR] [NAME...]

set -euo pipefail

TOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PATCHED_DIR="${TOP_DIR}/patched-rpms"
OUT_DIR="${TOP_DIR}/packages"
SRPM_OUT_DIR=""

die() { echo "ERROR: $*" >&2; exit 1; }

usage() {
    sed -n 's/^# \{0,1\}//; /^Usage:/p' "$0"
    exit "${1:-0}"
}

while (( $# )); do
    case "$1" in
        --out)      OUT_DIR="$2"; shift 2 ;;
        --srpm-out) SRPM_OUT_DIR="$2"; shift 2 ;;
        -h|--help)  usage 0 ;;
        -*)         echo "Unknown option: $1" >&2; usage 1 ;;
        *)          break ;;
    esac
done

names=("$@")
if (( ${#names[@]} == 0 )); then
    shopt -s nullglob
    for conf in "${PATCHED_DIR}"/*/source.conf; do
        names+=("$(basename "$(dirname "${conf}")")")
    done
    shopt -u nullglob
fi
(( ${#names[@]} )) || { echo "Nothing to build in ${PATCHED_DIR}"; exit 0; }

mkdir -p "${OUT_DIR}"
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"
if [[ -n "${SRPM_OUT_DIR}" ]]; then
    mkdir -p "${SRPM_OUT_DIR}"
    SRPM_OUT_DIR="$(cd "${SRPM_OUT_DIR}" && pwd)"
fi

build_one() {
    local name="$1"
    local dir="${PATCHED_DIR}/${name}"
    local SRPM_URL="" SRPM_SHA256="" RELEASE_SUFFIX="" BUILDDEP_REPOS=""
    local key value

    [[ -f "${dir}/source.conf" ]] || die "${dir}/source.conf not found"
    # Parse key=value lines instead of sourcing the file.
    while IFS='=' read -r key value; do
        [[ -z "${key}" || "${key}" == \#* ]] && continue
        case "${key}" in
            SRPM_URL|SRPM_SHA256|RELEASE_SUFFIX|BUILDDEP_REPOS)
                printf -v "${key}" '%s' "${value}" ;;
            *) die "${name}: unknown key '${key}' in source.conf" ;;
        esac
    done < "${dir}/source.conf"
    [[ -n "${SRPM_URL}" && -n "${SRPM_SHA256}" && -n "${RELEASE_SUFFIX}" ]] \
        || die "${name}: SRPM_URL, SRPM_SHA256 and RELEASE_SUFFIX are required"
    [[ "${RELEASE_SUFFIX}" =~ ^[A-Za-z0-9_.+]+$ ]] \
        || die "${name}: invalid RELEASE_SUFFIX '${RELEASE_SUFFIX}'"

    local patches=()
    shopt -s nullglob
    patches=("${dir}"/patches/*.patch)
    shopt -u nullglob
    (( ${#patches[@]} )) || die "${name}: no patches in ${dir}/patches"

    local work top spec
    work="$(mktemp -d)"
    # shellcheck disable=SC2064 # expand now: work is local
    trap "rm -rf -- '${work}'" RETURN
    top="${work}/rpmbuild"

    echo "==> ${name}: fetching ${SRPM_URL}"
    curl -fsSL --retry 3 -o "${work}/src.rpm" "${SRPM_URL}"
    echo "${SRPM_SHA256}  ${work}/src.rpm" | sha256sum -c -
    # SRPMs name a mockbuild owner that doesn't exist here; rpm warns.
    rpm -i --define "_topdir ${top}" "${work}/src.rpm" 2>"${work}/rpm-i.log" \
        || { cat "${work}/rpm-i.log" >&2; die "${name}: failed to unpack the SRPM"; }
    spec="$(find "${top}/SPECS" -maxdepth 1 -name '*.spec')"
    [[ -n "${spec}" && "$(wc -l <<< "${spec}")" -eq 1 ]] \
        || die "${name}: expected exactly one spec in the SRPM"

    grep -qE '^%autosetup.*-p[0-9]|^%autopatch' "${spec}" \
        || die "${name}: spec applies patches by number; only %autosetup -pN/%autopatch is supported"

    # Release: ...%{?dist} -> Release: ....<suffix>%{?dist}
    [[ "$(grep -cE '^Release:.*%\{\?dist\}' "${spec}")" -eq 1 ]] \
        || die "${name}: could not find a single 'Release: ...%{?dist}' line"
    sed -i -E "s/^(Release:.*)%\{\?dist\}/\1.${RELEASE_SUFFIX}%{?dist}/" "${spec}"

    # PatchNNNN lines go after the last Source/Patch tag.
    local patch_lines="" p base num
    for p in "${patches[@]}"; do
        base="$(basename "${p}")"
        [[ "${base}" =~ ^([0-9]+)- ]] || die "${name}: ${base} lacks an NNNN- prefix"
        num=$((10#${BASH_REMATCH[1]}))
        grep -qiE "^Patch${num}:" "${spec}" \
            && die "${name}: Patch${num} already exists in the spec"
        cp "${p}" "${top}/SOURCES/"
        patch_lines+="Patch${num}: ${base}"$'\n'
    done
    local last
    last="$(grep -nE '^(Source|Patch)[0-9]*:' "${spec}" | tail -1 | cut -d: -f1)"
    [[ -n "${last}" ]] || die "${name}: no Source/Patch tags found"
    printf '%s' "${patch_lines}" > "${work}/patch-lines"
    sed -i "${last}r ${work}/patch-lines" "${spec}"

    local repo_args=() i=0 url
    for url in ${BUILDDEP_REPOS}; do
        repo_args+=("--repofrompath=builddep-${i},${url}" "--setopt=builddep-${i}.gpgcheck=0")
        i=$((i + 1))
    done

    echo "==> ${name}: installing BuildRequires"
    dnf builddep -y "${repo_args[@]}" "${spec}"

    echo "==> ${name}: building $(rpmspec -q --srpm --qf '%{name}-%{version}-%{release}' "${spec}")"
    rpmbuild -ba --define "_topdir ${top}" "${spec}"

    find "${top}/RPMS" -name '*.rpm' ! -name '*-debuginfo-*' ! -name '*-debugsource-*' \
        -exec cp -v {} "${OUT_DIR}/" \;
    if [[ -n "${SRPM_OUT_DIR}" ]]; then
        cp -v "${top}"/SRPMS/*.src.rpm "${SRPM_OUT_DIR}/"
    fi
}

for n in "${names[@]}"; do
    build_one "${n}"
done
