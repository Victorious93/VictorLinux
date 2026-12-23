# GPU and edition builds

VictorLinux (Arch edition) builds one ISO per **platform** and **type**. This table lists every combination and the command that builds it.

**Status:** no VictorLinux release is published. Every row is built from source or as a CI artifact. No ISO of this revision has been booted on real hardware, and GPU inference is not yet verified on a physical GPU. See the [boot checklist](BOOT_CHECKLIST.md).

| | Headless (servers) | GUI (desktop) | Empty (OS + drivers only) |
|---|---|---|---|
| **AMD** (Vulkan + CPU) | `scripts/build.sh amd headless` | `scripts/build.sh amd gui` | `scripts/build.sh amd empty` |
| **NVIDIA** (CUDA + Vulkan + CPU) | `scripts/build.sh cuda headless` | `scripts/build.sh cuda gui` (alias: `universal gui`) | `scripts/build.sh cuda empty` |
| **AMD ROCm** (`amd` + experimental `hip` pack) | `scripts/build.sh rocm headless` | `scripts/build.sh rocm gui` | `scripts/build.sh rocm empty` |

Outputs land in `out/`: `victorlinux-*.iso`, `*.iso.sha256`, `manifest-*.json`, `packages-*.txt`, `build-*.log`.

## Notes

- **headless**: no desktop, for servers.
- **gui**: Openbox desktop that autostarts the Control Center.
- **empty**: the OS and GPU drivers only, with no bundled AI projects. Optional packs (`--packs hip,comfyui,automatic,invokeai,sillytavern,vllm`) are all off by default.
- Disk: about 20 GB for the lean image, much more for CUDA, HIP and packs.
- The Debian edition is CPU + Vulkan with an optional NVIDIA driver profile, and is GUI only for now.
- CI: `build-iso.yml` builds Arch AMD GUI on relevant pull requests. Other profiles need a manual run, and CUDA/HIP may need a runner with more storage.

See [build.md](build.md) for pinning, reproducibility and verification gates, and [amd-gpu.md](amd-gpu.md) for AMD specifics.
