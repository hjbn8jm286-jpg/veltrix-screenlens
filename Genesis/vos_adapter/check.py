"""Bounded host protocol tests + AArch64 metadata compilation; no download or VM.

Uses the supplied existing VOS SDK read-only. Temporary compiler output is removed.
This is not an ELF link, boot test, IPC runtime test or VOS-native acceptance.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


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
    def run(command):
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        # A compiler error does not become success. Keep bounded, useful diagnostics.
        print((result.stdout + result.stderr)[-16000:], end="")
        result.check_returncode()
    with tempfile.TemporaryDirectory(prefix="vlens-vos-check-") as temp:
        output = Path(temp)
        run([rustc, "--edition=2021", "--test", str(source / "protocol.rs"), "-o", str(output / "protocol-tests")])
        run([str(output / "protocol-tests")])
        common = [rustc, "--edition=2021", "--target", "aarch64-unknown-none",
                  "--emit=metadata", "-C", "panic=abort", "-L", "dependency=" + str(output)]
        def library(name, path, dependencies=()):
            command = common + ["--crate-name", name, "--crate-type=rlib", str(path), "-o", str(output / ("lib"+name+".rmeta"))]
            for dep in dependencies:
                command += ["--extern", dep+"="+str(output / ("lib"+dep+".rmeta"))]
            run(command)
        library("veltrix_abi", root / "crates/abi/src/lib.rs")
        library("libveltrix", root / "userspace/libveltrix/src/lib.rs", ["veltrix_abi"])
        library("vlens_vos_protocol", source / "protocol.rs")
        for name in ["svc_vlens", "u_vlens_probe"]:
            run(common + ["--crate-name", name, "--crate-type=bin", str(source / (name+".rs")),
                          "--extern", "libveltrix="+str(output / "liblibveltrix.rmeta"),
                          "--extern", "vlens_vos_protocol="+str(output / "libvlens_vos_protocol.rmeta"),
                          "-o", str(output / (name+".rmeta"))])
        size = sum(p.stat().st_size for p in output.iterdir() if p.is_file())
        print("PASS VOS AArch64 metadata compilation against existing SDK; bytes=" + str(size))
        print("NOT RUN: linking, VOS boot, runtime IPC, native Agent acceptance")


if __name__ == "__main__":
    main()
