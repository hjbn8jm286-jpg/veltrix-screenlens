"""Host protocol tests + AArch64 metadata compile for Entity 0.0.3 VOS SDK. No downloads/VM."""
import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vos-root", required=True, type=Path)
    args = parser.parse_args()
    root = args.vos_root.resolve()
    source = Path(__file__).resolve().parent
    rustc = shutil.which("rustc")
    if not rustc:
        raise SystemExit("rustc unavailable; no installation attempted")
    if shutil.disk_usage(tempfile.gettempdir()).free < 128 * 1024 * 1024:
        raise SystemExit("Insufficient temporary capacity; refused compilation")
    env = dict(os.environ, RUSTUP_AUTO_INSTALL="0")

    def run(cmd):
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
        print((res.stdout + res.stderr)[-16000:], end="")
        res.check_returncode()

    with tempfile.TemporaryDirectory(prefix="vlens-entity-vos-") as temp:
        out = Path(temp)
        run([rustc, "--edition=2021", "--test", str(source / "protocol.rs"),
             "-o", str(out / "protocol-tests")])
        run([str(out / "protocol-tests")])
        common = [
            rustc, "--edition=2021", "--target", "aarch64-unknown-none",
            "--emit=metadata", "-C", "panic=abort", "-L", "dependency=" + str(out),
        ]

        def lib(name, path, deps=()):
            cmd = common + ["--crate-name", name, "--crate-type=rlib", str(path),
                            "-o", str(out / ("lib" + name + ".rmeta"))]
            for dep in deps:
                cmd += ["--extern", dep + "=" + str(out / ("lib" + dep + ".rmeta"))]
            run(cmd)

        lib("veltrix_abi", root / "crates/abi/src/lib.rs")
        lib("libveltrix", root / "userspace/libveltrix/src/lib.rs", ["veltrix_abi"])
        lib("vlens_vos_entity_protocol", source / "protocol.rs")
        lib("vlens_vos_entity_sdk", source / "sdk.rs",
            ["libveltrix", "vlens_vos_entity_protocol"])
        run(common + [
            "--crate-name", "svc_vlens_entity", "--crate-type=bin",
            str(source / "svc_vlens_entity.rs"),
            "--extern", "libveltrix=" + str(out / "liblibveltrix.rmeta"),
            "--extern", "vlens_vos_entity_protocol="
            + str(out / "libvlens_vos_entity_protocol.rmeta"),
            "-o", str(out / "svc_vlens_entity.rmeta"),
        ])
        size = sum(p.stat().st_size for p in out.iterdir() if p.is_file())
        print(f"PASS Entity 0.0.3 VOS metadata compile; bytes={size}")
        print("NOT RUN: linking, VOS boot, runtime IPC, Federation, native-dev in VOS")


if __name__ == "__main__":
    main()
