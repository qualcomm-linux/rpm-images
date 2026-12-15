# packages/

Place locally built RPMs here before running `make image` (or `make flash`).

## Typical use: custom kernel

```bash
# Copy the kernel RPMs built by scripts/build_binrpm_pkg.py
cp linux/rpmbuild/RPMS/aarch64/kernel-*.rpm packages/

# Build the image (createrepo_c is run automatically)
make flash
```

## Patched distro RPMs

`scripts/build_patched_rpms.sh` rebuilds the distro packages under
`patched-rpms/` with their downstream patches and writes the RPMs here.
See `patched-rpms/README.md`.

## Cleanup

To remove the generated `repodata/` index (e.g. after swapping in new RPMs):

```bash
make clean-cache
```
