# Pyapp Cpu Variant

> x86_64 binary pins v1 Python; PyApp's v3 default exits silently without AVX2

## Embedded Python CPU level

The x86_64 job in .github/workflows/release.yml and the x86_64 branch in build-binary.sh target baseline x86-64 for three components. PYAPP_DISTRIBUTION_VARIANT=v1 selects baseline Python instead of the default v3 runtime. RUSTFLAGS selects the baseline Rust CPU. CFLAGS_x86_64_unknown_linux_gnu passes -march=x86-64 -mtune=generic to native C dependencies, including the TLS CPU probe. The Python variant alone cannot protect the native launcher. None of these x86 settings apply to aarch64.

The release job runs the launcher with --version under qemu-x86_64 -cpu Westmere, using fresh XDG_CACHE_HOME and XDG_DATA_HOME to force the HTTPS path. QEMU user mode covers the launcher. Child Python processes may execute natively. See [the first-download failure](../mistakes.md#non-avx-vm-crashes-on-the-first-https-download).
