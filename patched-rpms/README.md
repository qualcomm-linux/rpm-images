# patched-rpms/

Downstream patches for distro packages that need a fix before it reaches
CentOS Stream, and before a dedicated `pkg-rpm-<name>` repository exists.

CI (`.github/workflows/build-rpm.yml`, job *Patched distro RPMs*) runs
`scripts/build_patched_rpms.sh` in the `rpm-builder` container. For each
`<name>/` directory it:

1. downloads the pinned distro SRPM and verifies its SHA256,
2. adds `patches/NNNN-*.patch` to the spec as `PatchNNNN`,
3. appends `RELEASE_SUFFIX` to the release (`1.el10` -> `1.qcom1.el10`),
4. rebuilds it and stages the binary RPMs into `packages/`.

`packages/` is the priority 1 repository of the image build, so the
patched build replaces the distro one in every image profile. The RPMs
and SRPM are also published as a *Patched RPMs* artifact of the run.

## Layout

```
<name>/source.conf     SRPM_URL, SRPM_SHA256, RELEASE_SUFFIX[, BUILDDEP_REPOS]
<name>/patches/*.patch git format-patch files, with Upstream-Status
```

The spec must apply patches with `%autosetup -pN` or `%autopatch`.

## Building locally

On CentOS Stream 10 as root (or in `ghcr.io/qualcomm-linux/rpm-builder:centos10`):

```bash
scripts/build_patched_rpms.sh            # all packages, into packages/
scripts/build_patched_rpms.sh pipewire   # one package
make flash KIWI_PROFILE=gnome
```

## Packages

| Package | Base | Why |
|---|---|---|
| pipewire | 1.6.9-1.el10 | 25 pipewiresrc commits from upstream master: running-time PTS and no clock sync by default. In 1.6.9 a pipewiresrc pipeline with the default provide-clock=true waits about the system uptime and records nothing (CR 4756265). |

## Removing an entry

Drop the directory once the distro (or a `pkg-rpm-<name>` package in the
qli-rpm repository) ships the fix. When bumping the SRPM, update
`SRPM_URL`/`SRPM_SHA256` and re-check that every patch still applies.
